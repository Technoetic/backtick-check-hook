"""Run self-check diagnostics against hooks inside isolated test installations."""
import json
import os
from pathlib import Path
import runpy
import shlex
import sys
import time
import unittest
from unittest import mock

from isolated_home import INSTALLER, REPO, IsolatedHome
from test_bash_quote_guard import BASH, g
from timing_limits import timing_limit
import hook_runtime  # scripts/ is on sys.path after the import of test_bash_quote_guard


class TimeLimitTests(unittest.TestCase):
    """A check that outlives its caller is killed, and the command then runs unchecked."""

    @staticmethod
    def timeouts(groups):
        return [handler["timeout"] for group in groups for handler in group["hooks"]]

    def test_every_limit_is_shorter_than_the_one_around_it(self):
        plugin = json.loads((REPO / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]
        checks, sessions = self.timeouts(plugin["PreToolUse"]), self.timeouts(plugin["SessionStart"])
        h = IsolatedHome(self)
        for host in ("claude", "codex"):
            installed = h.install(host)["hooks"]
            checks += self.timeouts(installed["PreToolUse"])
            if host == "claude":
                sessions += self.timeouts(installed["SessionStart"])
        self.assertGreaterEqual(len(checks), 5)
        self.assertGreaterEqual(len(sessions), 2)
        self.assertLess(g.TIME_BUDGET, hook_runtime.TIMEOUT)
        self.assertLess(hook_runtime.TIMEOUT, min(checks))
        # The self-test also needs time to start, to stop its probes and to print the report.
        self.assertLess(g.SELF_TEST_BUDGET + 5, min(sessions))


class ManualProbeTests(unittest.TestCase):
    def setUp(self):
        self.h = IsolatedHome(self)
        self.h.install("codex")
        self.receipt = self.h.package("codex") / "state.json"
        self.examine = runpy.run_path(str(INSTALLER))["examine"]
        self.enterContext(mock.patch.dict(os.environ, self.h.env, clear=True))
        # Isolate receipt checks from the slow adapter tests in test_installed_hooks.
        self.synthetic = mock.Mock(return_value=True)
        self.enterContext(mock.patch.dict(self.examine.__globals__, synthetic=self.synthetic))

    def check(self, version="1.2.3", record=False):
        report, code = self.examine("codex", version, record=record)
        self.assertEqual(code, 0, report)
        return report

    def test_declaration_change_alone_invalidates_manual_confirmation(self):
        self.assertEqual(self.check()["host_probe"], "unrecorded")
        before = self.check(record=True)
        self.assertEqual(before["host_probe"], "operator-recorded")
        self.assertRegex(before["last_probe_utc"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.h.install("codex")
        self.assertEqual(self.check()["host_probe"], "operator-recorded")

        # Reinstall the same payload with a different Python in the command.
        venv = self.h.root / "venv"
        create = self.h.run([sys.executable, "-I", "-B", "-m", "venv", "--without-pip", str(venv)])
        self.assertEqual(create.returncode, 0, create.stderr)
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        change = runpy.run_path(str(INSTALLER))["change"]
        with mock.patch.dict(change.__globals__, pinned_python=lambda: (python, [])):
            change("codex", "install")
        after = self.check()
        self.assertEqual(before["files_sha256"], after["files_sha256"])
        self.assertNotEqual(before["declarations_sha256"], after["declarations_sha256"])
        self.assertEqual(after["host_probe"], "stale")
        self.assertEqual(after["last_probe_utc"], before["last_probe_utc"])
        self.assertEqual(self.check(record=True)["host_probe"], "operator-recorded")

    def test_legacy_incomplete_and_damaged_receipts_require_new_confirmation(self):
        self.check(record=True)
        state = json.loads(self.receipt.read_bytes())
        probe = state["last_probe"]
        for receipt in ({"version": probe["version"], "files": probe["files"]},
                        {**probe, "declarations": None}, {**probe, "utc": "invalid"},
                        {**probe, "files": "0" * 64}, {}, []):
            with self.subTest(receipt=receipt):
                self.receipt.write_text(json.dumps({**state, "last_probe": receipt}), encoding="utf-8")
                self.assertEqual(self.check()["host_probe"], "stale")

    def test_missing_version_or_failed_checks_cannot_confirm_or_replace_a_probe(self):
        self.check(record=True)
        before = self.receipt.read_bytes()
        self.assertEqual(self.check(version=None)["host_probe"], "unverified")
        with mock.patch.dict(self.examine.__globals__, host_version=lambda host: "1.2.3"):
            self.assertEqual(self.check(version=None)["host_probe"], "unverified")
        self.assertEqual(self.check(version="1.2.4")["host_probe"], "stale")
        self.synthetic.return_value = False
        report, code = self.examine("codex", "1.2.3", record=True)
        self.assertEqual(code, 1)
        self.assertEqual(report["host_probe"], "unverified")
        self.assertEqual(self.receipt.read_bytes(), before)


@unittest.skipUnless(BASH, "no usable bash (Git Bash) on this machine")
class InstalledSelfTestTests(unittest.TestCase):
    """--self-test: 설정에 걸린 훅 명령을 실제로 돌려 보고, 막지 못하면 경고한다."""

    def setUp(self):
        self.h = IsolatedHome(self)
        self.h.install("claude")
        self.env = self.h.env
        self.good = self.h.declared("claude", "PreToolUse", "Bash|Monitor")["command"]

    def settings(self, name, hook=None, matcher="Bash|Monitor", raw=None):
        path = os.path.join(self.h.root, name)
        with open(path, "w", encoding="utf-8") as f:
            if raw is not None:
                f.write(raw)
            else:
                entry = [] if hook is None else [{"matcher": matcher, "hooks": [hook]}]
                json.dump({"hooks": {"PreToolUse": entry}}, f)
        return path

    def check(self, *paths, **kwargs):
        kwargs.setdefault("budget", timing_limit(g.SELF_TEST_BUDGET))
        return g.self_test(list(paths), bash=BASH, env=self.env, **kwargs)

    def test_working_hook_reports_nothing(self):
        path = self.settings("ok.json", {"type": "command", "timeout": 15, "command": self.good})
        self.assertEqual(self.check(path), [])
        # 같은 항목이 두 설정에 있어도 한 번만 본다
        again = self.settings("ok2.json", {"type": "command", "timeout": 15, "command": self.good})
        self.assertEqual(self.check(path, again, os.path.join(self.h.root, "missing.json")), [])

    def test_matchers_are_read_the_way_claude_code_reads_them(self):
        for matcher in ("(Bash|Monitor)", "^(Bash|Monitor)$", "Bash.*|Mon", "*", ""):
            with self.subTest(matcher=matcher):
                path = self.settings("m.json", {"type": "command", "command": self.good}, matcher=matcher)
                self.assertEqual(self.check(path), [])
        broken = self.settings("m.json", {"type": "command", "command": self.good}, matcher="Bash|Monitor|[")
        problems = self.check(broken)
        self.assertTrue(any("is not a valid pattern, so that hook never runs" in p for p in problems), problems)
        self.assertIn("no working hook covers the Bash tool", problems)
        self.assertEqual((g._matcher_covers("Bash", "BashOutput"), g._matcher_covers("Bash.*", "BashOutput")), (False, True))

    def test_no_hook_is_reported(self):
        problems = self.check(self.settings("none.json"))
        self.assertEqual(len(problems), 1)
        self.assertIn("no PreToolUse hook runs bash_quote_guard.py", problems[0])
        self.assertIn("[backtick-check-hook]", g.format_self_test(problems))

    @unittest.skipUnless(os.name == "nt", "Windows shell discovery")
    def test_missing_windows_environment_reports_no_shell(self):
        with mock.patch.dict(os.environ, {"PATH": ""}, clear=True):
            self.assertIsNone(g._self_test_shell())

    def test_hook_that_cannot_find_the_guard_is_reported(self):
        missing = self.h.root.as_posix() + "/nowhere/bash_quote_guard.py"
        broken = 'python -I -X utf8 -B "%s" --block-code=42; [ $? -eq 42 ] && exit 2; exit 0' % missing
        problems = self.check(self.settings("broken.json", {"type": "command", "command": broken}))
        self.assertEqual(len([p for p in problems if "did not block a command with a live backtick" in p]), 2)
        self.assertIn("no working hook covers the Bash tool", problems)
        self.assertIn("no working hook covers the Monitor tool", problems)
        self.assertFalse(any(p.startswith("note: ") for p in problems))

    def test_hook_that_blocks_everything_is_reported(self):
        always = "exit 2  # bash_quote_guard.py"
        problems = self.check(self.settings("always.json", {"type": "command", "command": always}))
        self.assertTrue(any("blocked a harmless command" in p for p in problems), problems)

    def test_async_and_narrow_matcher_are_reported(self):
        hook = {"type": "command", "command": self.good, "async": True}
        problems = self.check(self.settings("async.json", hook, matcher="Bash"))
        self.assertTrue(any("marked async" in p for p in problems), problems)
        self.assertIn("no working hook covers the Monitor tool", problems)
        narrow = self.settings("narrow.json", {"type": "command", "command": self.good}, matcher="Bash")
        self.assertEqual(self.check(narrow), ["no working hook covers the Monitor tool"])

    def test_broken_settings_file_is_a_note_when_another_file_protects(self):
        bad = self.settings("bad.json", raw="{ not json")
        self.assertTrue(any("not valid JSON" in p for p in self.check(bad)))
        good = self.settings("ok.json", {"type": "command", "timeout": 15, "command": self.good})
        problems = self.check(bad, good)
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("note: settings file is not valid JSON"), problems)
        text = g.format_self_test(problems)
        self.assertTrue(text.startswith("[bash-quote-guard] NOTICE: the Bash backtick guard works in this session"))
        self.assertIn("[backtick-check-hook]", text)
        self.assertNotIn("note: ", text)
        self.assertIn("사용자에게 알리세요", text)

    def test_two_different_guard_commands_are_a_note(self):
        one = self.settings("one.json", {"type": "command", "command": self.good})
        two = self.settings("two.json", {"type": "command", "command": self.good + " "})
        problems = self.check(one, two)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("2 different guard commands are wired", problems[0])

    def test_hanging_hook_does_not_hold_the_session_start(self):
        budget = timing_limit(1.5)
        hang = "exec sleep %g  # bash_quote_guard.py" % timing_limit(15)
        path = self.settings("hang.json", {"type": "command", "command": hang})
        started = time.perf_counter()
        problems = self.check(path, budget=budget)
        self.assertLess(time.perf_counter() - started, timing_limit(10))
        self.assertEqual(problems, ["unfinished: the hook in %s did not finish within %g seconds" % (path, budget)])

    def test_timeout_releases_descendants_and_limits_concurrent_probes(self):
        sleeper = self.h.root / "sleeper.py"
        sleeper.write_text(
            """import os, subprocess, sys, time
from pathlib import Path
root = Path(__file__).parent
if len(sys.argv) == 1:
    subprocess.Popen([sys.executable, '-I', '-B', __file__, 'child'])
else:
    name = str(os.getpid())
    held = (root / (name + '.lock')).open('w+b', buffering=0)
    held.write(b'x')
    held.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(held, fcntl.LOCK_EX)
    (root / (name + '.ready')).mkdir()
end = time.monotonic() + LIFETIME
while not (root / 'stop').exists() and time.monotonic() < end:
    time.sleep(.03)
""".replace("LIFETIME", str(timing_limit(20))), encoding="utf-8")
        command = shlex.join([Path(sys.executable).as_posix(), "-I", "-B", sleeper.as_posix()])
        hook = {"type": "command", "command": command + "; exit 0  # bash_quote_guard.py"}
        budget = timing_limit(3)
        try:
            problems = self.check(self.settings("descendants.json", hook), budget=budget)
            self.assertTrue(any("did not finish within %g seconds" % budget in p for p in problems), problems)
            ready = list(self.h.root.glob("*.ready"))
            self.assertGreater(len(ready), 0, "a descendant must hold its own lock before timeout")
            self.assertLessEqual(len(ready), 2, "queued probes must not start after the deadline")
            for marker in ready:
                path = marker.with_suffix(".lock")
                with path.open("r+b", buffering=0) as check:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(check.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)
                path.unlink()
        finally:
            (self.h.root / "stop").touch()

    def report(self, results, *paths):
        with mock.patch.object(g, "_run_self_test_probes", return_value=results):
            problems = self.check(*paths, budget=12)
        return problems, g.format_self_test(problems)

    def test_an_unfinished_check_is_not_reported_as_a_broken_hook(self):
        path = self.settings("ok.json", {"type": "command", "command": self.good})
        for results in ([None] * 4, [2, 2, None, 0], [2, None, 0, 0]):
            with self.subTest(results=results):
                problems, text = self.report(results, path)
                self.assertEqual(problems, ["unfinished: the hook in %s did not finish within 12 seconds" % path])
                self.assertIn("did not finish in time", text)
                self.assertIn("may still work", text)
                self.assertIn("install.py doctor --host claude", text)
                self.assertIn("사용자에게 알리세요", text)
                self.assertNotIn("unfinished: ", text)
                self.assertNotIn("WARNING", text)
                self.assertNotIn("no working hook", text)

    def test_other_failures_keep_the_strong_warning_next_to_an_unfinished_check(self):
        hook = {"type": "command", "command": self.good}
        path, narrow = self.settings("ok.json", hook), self.settings("narrow.json", hook, matcher="Bash")
        bad = self.settings("bad.json", raw="{ not json")
        for results, paths in (([0, None, None, None], [path]), ([None] * 3, [narrow]), ([None] * 4, [path, bad])):
            with self.subTest(results=results):
                problems, text = self.report(results, *paths)
                self.assertIn("no working hook covers the Monitor tool", problems)
                self.assertTrue(any("did not finish within 12 seconds" in p for p in problems), problems)
                self.assertIn("WARNING", text)

    def test_cli_distinguishes_missing_registration_from_healthy_installation(self):
        package = self.h.package("claude")
        path = self.h.configs["claude"]
        working = path.read_bytes()
        path.write_bytes(b'{"hooks": {}}')
        cmd = [sys.executable, "-I", "-X", "utf8", "-B", str(package / "scripts/bash_quote_guard.py"), "--self-test"]
        proc = self.h.run(cmd)
        self.assertEqual(proc.returncode, g.SELF_TEST_FAILED)
        self.assertIn("WARNING", proc.stdout.decode("utf-8"))
        self.assertIn("no PreToolUse hook runs bash_quote_guard.py", proc.stdout.decode("utf-8"))
        self.assertIn("사용자에게 알리세요", proc.stdout.decode("utf-8"))
        path.write_bytes(working)
        proc = self.h.run(cmd)
        if b"did not finish in time" in proc.stdout:   # The command line has no option for a longer budget.
            self.skipTest("this computer is too slow for the fixed self-test budget")
        self.assertEqual((proc.returncode, proc.stdout), (10, b""))
