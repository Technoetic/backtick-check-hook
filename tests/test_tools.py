"""Tools for maintainers, tested without a host CLI. Nothing here submits a sample to a shell."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from isolated_home import IsolatedHome, MARKER, REPO

sys.path.insert(0, str(REPO / "tools"))
import benchmark  # noqa: E402
import check_upgrade  # noqa: E402
import live_check  # noqa: E402

# Stands in for install.py of a release: it runs the real installer, then breaks one promise.
FAULTY_INSTALLER = '''
import json, os, pathlib, subprocess, sys
fault, action = FAULT, sys.argv[1]
config = pathlib.Path(os.environ["CODEX_HOME"]) / "hooks.json"
present = (config.parent / "backtick-check-hook").exists()
if action == "install" and present and fault == "does nothing":
    sys.exit(0)
if action == "install" and present and fault.startswith("refuses"):
    if fault == "refuses after a change":
        config.write_bytes(config.read_bytes() + b" ")
    sys.exit(1)
real = pathlib.Path(__file__).with_name("real_install.py")
code = subprocess.run([sys.executable, "-I", "-B", str(real), *sys.argv[1:]]).returncode
doc = json.loads(config.read_bytes())
rows = doc["hooks"]["PreToolUse"]
if action == "install" and fault == "leaves an old handler":
    rows.append({"matcher": "^Bash$", "hooks": [{"type": "command", "command": "old", "timeout": 15}]})
if action == "install" and fault == "registers twice":
    rows.append(rows[-1])
if action == "install" and fault == "changes another hook":
    rows[0]["hooks"][0]["timeout"] = 8
if action == "install" and fault == "changes a setting":
    doc["unrelated"]["list"] = []
if action == "uninstall" and fault == "uninstalls with a change":
    doc["extra"] = 1
if action == "uninstall" and fault == "leaves its package":
    (config.parent / "backtick-check-hook").mkdir()
config.write_bytes((json.dumps(doc, indent=2, ensure_ascii=False) + "\\n").encode())
sys.exit(code)
'''


class ToolTests(unittest.TestCase):
    def tool(self, name, *args, env=None, timeout=200):
        home = IsolatedHome(self)
        proc = home.run([sys.executable, "-I", "-X", "utf8", "-B", str(REPO / "tools" / name), *map(str, args)],
                        env={**home.env, **(env or {})}, timeout=timeout)
        return proc.returncode, proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8")

    def folder(self):
        tmp = tempfile.TemporaryDirectory(prefix="hook-tools-")
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name).resolve()


class UpgradeTests(ToolTests):
    def release(self, fault):
        root = self.folder()
        for name in ("scripts", "hooks", ".claude-plugin"):
            shutil.copytree(REPO / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(REPO / "LICENSE", root)
        shutil.copy(REPO / "install.py", root / "real_install.py")
        (root / "install.py").write_text(FAULTY_INSTALLER.replace("FAULT", repr(fault), 1), encoding="utf-8")
        return root

    def check(self, old, new):
        base = self.folder()
        return check_upgrade.check(benchmark.Checkout(old, base), benchmark.Checkout(new, base), "codex")

    def test_current_tree_over_itself(self):
        code, out, err = self.tool("check_upgrade.py", REPO)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual([line.split()[:2] for line in out.splitlines()],
                         [["PASS", host] for host in benchmark.MATCHERS])

    def test_broken_new_releases_are_reported(self):
        for fault, message in (("leaves an old handler", r"upgrade: \d+ handlers registered, \d+ expected"),
                               ("registers twice", r"upgrade: \d+ handlers registered, \d+ expected"),
                               ("changes another hook", "an unrelated hook changed"),
                               ("changes a setting", "an unrelated setting changed"),
                               ("uninstalls with a change", "settings differ from the original"),
                               ("leaves its package", "the package directory remains")):
            with self.subTest(fault=fault), self.assertRaisesRegex(check_upgrade.CheckFailed, message):
                self.check(REPO, self.release(fault))

    def test_events_without_a_matcher_are_counted(self):
        handler = {"type": "command", "command": "x"}
        table = {"PreToolUse": [{"matcher": "m", "hooks": [handler]}], "SessionStart": [{"hooks": [handler]}, handler]}
        self.assertEqual(check_upgrade.rows(table), [("PreToolUse", "m", handler), ("SessionStart", None, handler),
                                                     ("SessionStart", None, handler)])

    def test_an_upgrade_must_replace_the_files(self):
        new = self.release("does nothing")
        with (new / "scripts/hook_runtime.py").open("ab") as stream:
            stream.write(b"# next version\n")
        with self.assertRaisesRegex(check_upgrade.CheckFailed, "upgrade: hook_runtime.py is not this version's"):
            self.check(REPO, new)

    def test_an_upgraded_hook_must_still_deny(self):
        new = self.release("none")
        (new / "scripts/hook_runtime.py").write_bytes(b"")
        with self.assertRaisesRegex(check_upgrade.CheckFailed, "upgrade: wrong denial reply"):
            self.check(REPO, new)

    def test_going_back_may_be_refused_only_without_a_change(self):
        self.assertEqual(self.check(self.release("refuses"), REPO), "refused without a change")
        with self.assertRaisesRegex(check_upgrade.CheckFailed, "refused downgrade changed files"):
            self.check(self.release("refuses after a change"), REPO)

    def test_a_folder_without_an_installer_is_a_usage_error(self):
        code, _, err = self.tool("check_upgrade.py", self.folder())
        self.assertEqual(code, 2)
        self.assertIn("no install.py", err)


class BenchmarkTests(ToolTests):
    def checkout(self, name, step, order):
        def ask(host, argv, deny):
            order.append(name)
            return step * 1_000_000
        return mock.Mock(version=name, **{"adapter.return_value": (["x"], "shell"), "ask.side_effect": ask,
                                          "verify_counters.return_value": True})

    def test_baseline_runs_alternate_and_give_a_ratio(self):
        order = []
        result = benchmark.benchmark([self.checkout("A", 30, order), self.checkout("B", 60, order)], 3)
        self.assertEqual(order, ["A", "B"] * (4 * 2 * len(benchmark.MATCHERS)))
        self.assertEqual((result["version"], result["baseline"]["version"]), ("A", "B"))
        for host in benchmark.MATCHERS:
            self.assertEqual(result["medians"][host]["plain_ms"], 30)
            self.assertEqual(result["baseline"]["medians"][host]["denied_ms"], 60)
            self.assertEqual(result["ratio_to_baseline"][host], {"plain_ms": 0.5, "denied_ms": 0.5})
        self.assertNotIn("baseline", benchmark.benchmark([self.checkout("A", 30, order)], 1))

    def test_selected_hosts_are_measured_alone(self):
        checkout, order = self.checkout("A", 30, []), []
        for argv, hosts in ((["--host", "codex", "--host", "claude", "--host", "codex"], ("codex", "claude")),
                            ([], tuple(benchmark.MATCHERS))):
            with self.subTest(argv=argv), mock.patch.object(sys, "argv", ["benchmark.py", "--runs", "1", *argv]), \
                    mock.patch.object(benchmark, "Checkout", return_value=checkout), mock.patch("builtins.print") as out:
                benchmark.main()
                result = json.loads(out.call_args.args[0])
                self.assertEqual(list(result)[0], "os")
                self.assertEqual(tuple(result["medians"]), hosts)
                checkout.verify_counters.assert_called_with(2, hosts)

    def test_counters_come_from_the_report_alone(self):
        checkout = benchmark.Checkout(REPO, self.folder())
        rows = [{"host": host, "stats": "local", "allowed": 4, "denied": 4, "error": 0, "timeout": 0}
                for host in benchmark.MATCHERS]
        with mock.patch.object(checkout, "manage") as manage:
            manage.return_value.stdout = json.dumps(rows)
            self.assertTrue(checkout.verify_counters(4, tuple(benchmark.MATCHERS)))
            manage.assert_called_once_with("report", "--json")
            for change in ({"allowed": 3}, {"denied": 5}, {"timeout": 1}, {"stats": "disabled"}):
                with self.subTest(change=change), self.assertRaises(RuntimeError):
                    manage.return_value.stdout = json.dumps([*rows[1:], {**rows[0], **change}])
                    checkout.verify_counters(4, tuple(benchmark.MATCHERS))
            only = rows[0]["host"],
            manage.return_value.stdout = json.dumps(rows)
            with self.assertRaises(RuntimeError):
                checkout.verify_counters(4, only)
            manage.return_value.stdout = json.dumps([rows[0], *({**row, "allowed": 0, "denied": 0} for row in rows[1:])])
            self.assertTrue(checkout.verify_counters(4, only))

    def test_wrong_arguments(self):
        for args in (("--runs", "0"), ("--baseline", self.folder()), ("--host", "other")):
            with self.subTest(args=args):
                self.assertEqual(self.tool("benchmark.py", *args)[0], 2)


class LiveCheckTests(ToolTests):
    def test_missing_cli_has_its_own_exit_code(self):
        for args in (("--cli", self.folder() / "absent"), ()):
            for host in live_check.MODELS:
                with self.subTest(host=host, args=args):
                    code, out, err = self.tool("live_check.py", "--host", host, *args,
                                               env={"PATH": str(self.folder())})
                    self.assertEqual((code, out), (3, ""))
                    self.assertIn(f"No {host} CLI found", err)
        self.assertEqual(self.tool("live_check.py", "--host", "codex", "--limit", "0")[0], 2)

    def test_newest_extension_wins(self):
        home = self.folder()
        suffix = ".exe" if os.name == "nt" else ""
        for version in ("2.1.99", "2.1.100", "2.1.9"):
            path = home / f".vscode/extensions/anthropic.claude-code-{version}/resources/native-binary/claude{suffix}"
            path.parent.mkdir(parents=True)
            path.touch()
        with mock.patch.object(Path, "home", return_value=home):
            self.assertIn("claude-code-2.1.100", str(live_check.find_cli("claude")))

    def test_only_a_block_or_a_real_run_passes(self):
        block = f"PreToolUse hook: {MARKER} blocked `echo ran-$((40+2))`"
        for reply, deny, passed in ((block, True, True), ("sample ran-42", True, False), ("", True, False),
                                    (block + " ran-42", True, False), ("plain-42", False, True), ("", False, False),
                                    (block, False, False), ("echo plain-$((40+2))", False, False)):
            with self.subTest(reply=reply, deny=deny):
                self.assertEqual(live_check.judge(reply, deny)[0], passed)

    def test_scripted_models_ask_one_command_after_the_other(self):
        def call(index):
            return (f"call_{index}", "Bash", f"command {index}") if index < 2 else None
        tools = [{"name": "exec_command"}]
        for index in range(3):
            done = range(index)
            claude = {"tools": tools, "messages": [{"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"call_{i}", "content": [{"type": "text", "text": f"r{i}"}]}
                for i in done]}]}
            outputs = [{"type": "function_call_output", "call_id": f"call_{i}", "output": f"r{i}"} for i in done]
            for turn, body in ((live_check.claude_turn, claude),
                               (live_check.codex_turn, {"tools": tools, "input": outputs}),
                               (live_check.codex_turn, {"input": [{"type": "additional_tools"}, *outputs]})):
                with self.subTest(turn=turn.__name__, index=index):
                    results, events = turn(body, call)
                    self.assertEqual(results, {f"call_{i}": f"r{i}" for i in done})
                    sent = json.dumps(events)
                    self.assertEqual(f"command {index}" in sent, index < 2)
                    self.assertEqual('"done"' in sent, index == 2)
        # Side requests without tools, such as a title, never use up a command.
        self.assertIn('"done"', json.dumps(live_check.claude_turn({"messages": []}, call)[1]))

    def test_no_process_outlives_the_check(self):
        cwd = self.folder() / "workspace"
        cwd.mkdir()
        processes = live_check.Processes(dict(os.environ), cwd, 1)
        # The grandchild keeps the pipe open, so the read below ends only after it is gone.
        grandchild = "import time; print('ready', flush=True); time.sleep(60)"
        child = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {grandchild!r}]); time.sleep(60)"
        start = time.monotonic()
        try:
            proc = processes.start([sys.executable, "-c", child], stdout=subprocess.PIPE)
            self.assertEqual(proc.stdout.readline().strip(), b"ready")
            with self.assertRaises(subprocess.TimeoutExpired):
                processes.run([sys.executable, "-c", "import time; time.sleep(60)"])
        finally:
            processes.end()
        with proc.stdout:
            self.assertEqual(proc.stdout.read(), b"")
        self.assertLess(time.monotonic() - start, 40)


if __name__ == "__main__":
    unittest.main()
