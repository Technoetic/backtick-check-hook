"""End-to-end diagnostics use disposable registrations and synthetic events only."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import runpy
import sqlite3
import sys
import time
import unittest
from unittest import mock

from isolated_home import IsolatedHome, INSTALLER, REPO, encoded_command
from test_antigravity_backtick_guard import _make_payload
from test_bash_quote_guard import BASH
from test_codex_ps_publish_hook import PROBE


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.h = IsolatedHome(self)
        self.python = [sys.executable, "-I", "-X", "utf8", "-B"]

    def report(self, host="codex"):
        report = self.h.manage("report", host, "--json")
        row, = json.loads(report.stdout)
        self.assertEqual(row["host"], host)
        return row

    def runtime(self, command, **env):
        script = self.h.package("codex") / "scripts/hook_runtime.py"
        return self.h.run([*self.python, str(script)], encoded_command("Bash", command),
                          env={**self.h.env, **env})

    def test_installed_counters_and_no_payload_persistence(self):
        cases = (
            ("claude", "Bash|Monitor"), ("codex", "^Bash$"),
            ("antigravity", "run_command|manage_task"))
        for host, matcher in cases:
            with self.subTest(host=host):
                self.h.install(host)
                line = self.h.declared(host, "PreToolUse", matcher)["command"]
                if host == "claude" or os.name != "nt":
                    argv = [BASH, "-c", line]
                    blocked = 'echo "sample ' + chr(96) + 'x' + chr(96) + '"'
                else:
                    argv = '"' + os.environ["COMSPEC"] + '" /C "' + line + '"'
                    blocked = PROBE
                for command in ("echo plain", blocked):
                    command += " # Private-Command-DO-NOT-RETAIN"
                    data = (json.dumps(_make_payload(command)).encode() if host == "antigravity"
                            else encoded_command("Bash", command))
                    p = self.h.run(argv, data)
                    self.assertEqual(p.returncode, 2 if command.startswith(blocked) and host == "claude" else 0)
                before = self.report(host)
                self.assertEqual(before["registration"], "registered")
                self.assertEqual((before["checked"], before["allowed"], before["denied"]), (2, 1, 1))
                self.assertRegex(before["last_utc"], "Z$")
                self.h.manage("doctor", host)
                self.assertEqual(before, self.report(host), "synthetic calls must not count")
                database, = self.h.configs[host].parent.glob("*.sqlite3")
                self.assertNotIn(b"DO-NOT-RETAIN", database.read_bytes())
                self.h.manage("reset-stats", host)
                self.assertEqual(self.report(host)["checked"], 0)
        table = self.h.run([*self.python, str(INSTALLER), "report"])
        self.assertEqual(table.returncode, 0)
        for name, _ in cases:
            self.assertIn(name.encode(), table.stdout)
        self.assertNotIn(str(self.h.home).encode(), table.stdout)

    def test_errors_timeouts_and_opt_out_are_distinct(self):
        self.h.install("codex")
        self.assertEqual(self.runtime("echo test", BACKTICK_CHECK_NO_STATS="1").stdout, b"")
        self.assertFalse(list(self.h.configs["codex"].parent.glob("*.sqlite3")))
        scripts = self.h.package("codex") / "scripts"
        guard = scripts / ("ps_publish_guard.py" if os.name == "nt" else "bash_quote_guard.py")
        guard.unlink()
        p = self.runtime(PROBE)
        self.assertEqual((p.returncode, p.stdout), (0, b""))
        row = self.report()
        self.assertEqual((row["error"], row["checked"], row["timeout"]), (1, 0, 0))
        self.assertEqual(row["registration"], "check-doctor")
        # Force a real worker deadline, without sleeping for the production limit.
        guard.write_text("import time; time.sleep(3)", encoding="ascii")
        runtime = scripts / "hook_runtime.py"
        text = runtime.read_text(encoding="utf-8").replace("TIMEOUT = 10", "TIMEOUT = 0.05")
        runtime.write_text(text, encoding="utf-8")
        self.assertEqual(self.runtime(PROBE).stdout, b"")
        row = self.report()
        self.assertEqual((row["error"], row["checked"], row["timeout"]), (1, 0, 1))

    def test_antigravity_invalid_target_is_an_error_but_other_actions_are_ignored(self):
        self.h.install("antigravity")
        adapter = self.h.package("antigravity") / "scripts/antigravity_backtick_guard.py"
        for name, args in (("run_command", {}), ("manage_task", {"Action": "send_input"}),
                           ("manage_task", {"Action": "status"})):
            data = json.dumps({"toolCall": {"name": name, "args": args}}).encode()
            result = self.h.run([*self.python, str(adapter)], data)
            self.assertEqual((result.returncode, result.stdout), (0, b""))
        row = self.report("antigravity")
        self.assertEqual((row["checked"], row["error"]), (0, 2))

    def test_concurrent_updates_and_retention_across_reinstalls(self):
        self.h.install("codex")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.runtime, ["echo plain"] * 12))
        self.assertTrue(all((r.returncode, r.stdout) == (0, b"") for r in results))
        self.assertEqual(self.report()["allowed"], 12)
        self.h.install("codex")
        self.h.manage("uninstall", "codex")
        row = self.report()
        self.assertEqual((row["registration"], row["allowed"]), ("not-installed", 12))
        self.assertNotEqual(self.h.run([*self.python, str(INSTALLER), "reset-stats"]).returncode, 0)

    def test_corrupt_storage_never_suppresses_a_denial(self):
        self.h.install("codex")
        db = self.h.configs["codex"].parent / ".backtick-check-hook.codex.sqlite3"
        db.write_bytes(b"unrelated contents")
        blocked = PROBE if os.name == "nt" else 'echo "bad ' + chr(96) + 'x' + chr(96) + '"'
        response = json.loads(self.runtime(blocked).stdout)
        self.assertEqual(response["hookSpecificOutput"]["permissionDecision"], "deny")
        p = self.h.manage("report", "codex", "--json", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)[0]["stats"], "unavailable")
        self.assertEqual(db.read_bytes(), b"unrelated contents")

    def test_brief_writer_lock_does_not_lose_a_decision(self):
        self.h.install("codex")
        self.runtime("echo one")
        path = self.h.configs["codex"].parent / ".backtick-check-hook.codex.sqlite3"
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute("BEGIN IMMEDIATE")
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(self.runtime, "echo two")
            time.sleep(0.50)
            db.rollback()
            self.assertEqual(result.result().returncode, 0)
        self.assertEqual(self.report()["allowed"], 2)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell interpreter fallback")
    def test_codex_quoted_interpreter_fallback(self):
        self.h.install("codex")
        root = self.h.package("codex")
        installer = runpy.run_path(str(INSTALLER))
        build = installer["installed_files"]
        safe = installer["unquoted_windows_path"]
        def fallback(path):
            if path == installer["WINDOWS_SHELL"]:
                return safe(path)
            raise installer["InstallError"]("simulate unavailable short path")
        with mock.patch.dict(build.__globals__, unquoted_windows_path=fallback):
            files, entries = build("codex", root, Path(sys.executable))
        script = "scripts/codex_ps_publish_hook.ps1"
        (root / script).write_bytes(files[script])
        line = entries["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("-Installed", line)
        for launch in ('"' + os.environ["COMSPEC"] + '" /C "' + line + '"',
                       [str(installer["WINDOWS_SHELL"]), "-NoProfile", "-Command", line]):
            result = self.h.run(launch, encoded_command("Bash", PROBE))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b'"deny"', result.stdout, result.stderr)
        self.assertEqual(self.report()["denied"], 2)
