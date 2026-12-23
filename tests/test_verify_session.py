"""The probes are tool inputs only. Never submit their contents to a shell here."""
import os
import runpy
import sys
import unittest

from isolated_home import IsolatedHome, REPO, encoded_command


probe = runpy.run_path(str(REPO / "scripts/session_probe.py"))
observe = probe["observe"]


class VerifySessionTests(unittest.TestCase):
    def setUp(self):
        self.h = IsolatedHome(self)
        self.h.install("codex")
        self.directory = self.h.configs["codex"].parent
        self.flag = probe["flag"](self.directory, "codex")

    def cli(self, action, *args, host="codex", code=0):
        proc = self.h.run([sys.executable, "-I", "-X", "utf8", "-B", str(REPO / "tools/verify_session.py"),
                           action, "--host", host, *args])
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        return (proc.stdout + proc.stderr).decode("utf-8")

    def test_both_sets_match_the_real_guards(self):
        self.h.install("claude")
        for shell, guard in (("bash", "bash_quote_guard.py"), ("powershell", "ps_publish_guard.py")):
            with self.subTest(shell=shell):
                lines = self.cli("start", "--shell", shell, host="claude").splitlines()[-3:]
                self.assertEqual(len(set(lines)), 3)
                for line, code in zip(lines, (42, 0, 0)):
                    result = self.h.run([sys.executable, "-I", "-B", str(REPO / "scripts" / guard),
                                         "--raw", "--block-code=42"], data=line.encode())
                    self.assertEqual(result.returncode, code, result.stderr)

    def test_start_prints_a_request_that_can_be_pasted_as_it_is(self):
        self.h.install("claude")
        routes = [("claude", ("--shell", "bash"), "Bash"), ("claude", ("--shell", "powershell"), "PowerShell"),
                  ("claude", (), "Bash"), ("codex", (), "shell")]
        for host, args, tool in routes:
            with self.subTest(host=host, args=args):
                advice, request = self.cli("start", *args, host=host).split("-" * 40)
                self.assertIn("in your own terminal does not test the hook", advice)
                self.assertIn("터미널에서 실행하면 훅을 거치지 않아", advice)
                english, korean, *lines = request.strip().splitlines()
                self.assertIn(f"with your {tool} tool", english)
                self.assertIn(f"{tool} 도구로", korean)
                flag = probe["flag"](self.h.configs[host].parent, host)
                nonce, shell, _ = probe["read_session"](flag)
                self.assertEqual(tuple(lines), probe["commands"](shell, nonce))
                # The adapter recognizes the exact lines only, so the text around them must not hold a probe.
                self.assertNotIn(probe["PREFIX"], advice + english + korean)

    def test_start_survives_a_code_page_without_korean(self):
        proc = self.h.run([sys.executable, "-B", str(REPO / "tools/verify_session.py"), "start", "--host", "codex"],
                          env={**self.h.env, "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stdout.splitlines()), 11)

    def test_start_needs_an_installed_hook(self):
        text = self.cli("start", host="claude", code=1)
        self.assertIn("install.py install --host claude", text)
        self.assertNotIn(probe["PREFIX"], text)
        self.assertEqual(list(self.h.configs["claude"].parent.iterdir()), [])
        (self.directory / ".backtick-check-hook.lock").touch()
        self.assertIn("An install lock exists", self.cli("start", code=1))

    def test_installed_observations_are_separate_from_statistics_and_receipts(self):
        package = self.h.package("codex")
        receipt = package / "state.json"
        before = receipt.read_bytes()
        runtime = [sys.executable, "-I", "-B", str(package / "scripts/hook_runtime.py")]
        lines = self.cli("start").splitlines()[-3:]
        for line in lines:
            event = encoded_command("Bash", line)
            self.h.run(runtime, event, env={**self.h.env, "BACKTICK_CHECK_SYNTHETIC": "1"})
        self.assertEqual(self.cli("status", code=1).count("MISSING"), 3)
        for line in lines:
            result = self.h.run(runtime, encoded_command("Bash", line))
            self.assertEqual(result.returncode, 0, result.stderr)
        text = self.cli("status")
        self.assertEqual(text.count("PASS"), 3)
        self.assertNotIn("10 minutes", text)
        python = "python" if os.name == "nt" else "python3"
        self.assertIn(f"All three lines passed. To record it: {python} install.py record-probe --host codex "
                      "--host-version VERSION", text.splitlines())
        self.assertIn("세 줄을 모두 확인했습니다", text)
        self.assertEqual(receipt.read_bytes(), before)
        self.assertFalse(list(self.directory.glob("*.sqlite3")))
        for path in self.directory.glob(self.flag.name + "*"):
            for line in lines:
                self.assertNotIn(line.encode(), path.read_bytes())
        self.cli("clear")
        self.assertFalse(list(self.directory.glob(self.flag.name + "*")))

    def test_failed_or_replayed_probes_cannot_earn_a_pass(self):
        lines = self.cli("start").splitlines()[-3:]
        self.assertFalse(observe(self.directory, "codex", None, "error"))
        self.assertFalse(observe(self.directory, "codex", lines[0] + " extra", "denied"))
        self.assertFalse(observe(self.directory, "claude", lines[0], "denied"))
        self.assertEqual(self.cli("status", code=1).count("MISSING"), 3)
        for line, outcome in zip(lines, ("allowed", "error", "timeout")):
            self.assertTrue(observe(self.directory, "codex", line, outcome))
        self.assertTrue(observe(self.directory, "codex", lines[0], "denied"))
        text = self.cli("status", code=1)
        self.assertEqual(text.count("FAIL"), 3)
        self.assertNotIn("record-probe", text)
        fresh = self.cli("start").splitlines()[-3:]
        self.assertNotEqual(lines, fresh)
        self.assertFalse(observe(self.directory, "codex", lines[0], "denied"))
        self.assertEqual(self.cli("status", code=1).count("MISSING"), 3)
        nonce, shell, _ = probe["read_session"](self.flag)
        self.flag.write_text(f"{nonce} {shell} 0", encoding="ascii")
        self.assertFalse(observe(self.directory, "codex", fresh[0], "denied"))
        self.assertIn("No active probe", self.cli("status", code=1))
        self.assertEqual(list(self.directory.glob(self.flag.name + "*")), [self.flag])

    def test_results_stay_visible_after_ten_minutes(self):
        lines = self.cli("start").splitlines()[-3:]
        nonce, shell, started = probe["read_session"](self.flag)
        for seen, code in (2, 1), (3, 0):
            with self.subTest(seen=seen):
                self.flag.write_text(f"{nonce} {shell} {started}", encoding="ascii")
                self.assertTrue(observe(self.directory, "codex", lines[seen - 1], probe["EXPECTED"][seen - 1]))
                if seen == 2:
                    self.assertTrue(observe(self.directory, "codex", lines[0], probe["EXPECTED"][0]))
                self.flag.write_text(f"{nonce} {shell} {started - probe['TTL']}", encoding="ascii")
                self.assertFalse(observe(self.directory, "codex", lines[2], "error"))
                text = self.cli("status", code=code)
                self.assertEqual((text.count("PASS"), text.count("MISSING")), (seen, 3 - seen))
                self.assertIn("more than 10 minutes ago", text)
                self.assertIn("run start", text)
                self.assertIn("10분이 지났습니다", text)
                self.assertEqual("record-probe" in text, not code)
