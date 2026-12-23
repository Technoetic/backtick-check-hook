"""End-to-end diagnostics use disposable registrations and synthetic events only."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import sys
import threading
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
                self.assertEqual([p.read_bytes() for p in database.parent.glob("*.plain")],
                                 [b"."] if host == "claude" else [])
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

    def recorder(self):
        """activity.record in this process, as if it ran from an installed package."""
        package = self.h.package("codex")
        (package / "scripts").mkdir(parents=True)
        (package / "state.json").write_bytes(b"{}")
        script = package / "scripts/activity.py"
        shutil.copyfile(REPO / "scripts/activity.py", script)
        activity = runpy.run_path(str(script))
        return activity["record"], lambda: activity["totals"](package.parent, "codex")["allowed"]

    def test_failed_open_is_retried_but_other_errors_are_not(self):
        record, allowed = self.recorder()
        connect = sqlite3.connect
        for code, attempts, total in ((sqlite3.SQLITE_CANTOPEN, 2, 1), (sqlite3.SQLITE_BUSY, 1, 1)):
            with self.subTest(code=code):
                failure = sqlite3.OperationalError("simulated")
                failure.sqlite_errorcode = code
                calls = []

                def flaky(*args, **kwargs):
                    calls.append(args)
                    if len(calls) == 1:
                        raise failure
                    return connect(*args, **kwargs)
                with mock.patch.object(sqlite3, "connect", flaky):
                    record("codex", "allowed")
                self.assertEqual(len(calls), attempts)
                self.assertEqual(allowed(), total)

    def test_brief_writer_lock_does_not_lose_a_count(self):
        record, allowed = self.recorder()
        record("codex", "allowed")
        path = self.h.configs["codex"].parent / ".backtick-check-hook.codex.sqlite3"
        holder = sqlite3.connect(path, check_same_thread=False)
        self.addCleanup(holder.close)
        holder.execute("BEGIN IMMEDIATE")
        connect = sqlite3.connect
        release = threading.Timer(0.5, holder.rollback)
        self.addCleanup(release.join)

        def connect_then_release(*args, **kwargs):
            # The lock outlives the open, however slowly this computer starts.
            db = connect(*args, **kwargs)
            release.start()
            return db
        with mock.patch.object(sqlite3, "connect", connect_then_release):
            record("codex", "allowed")
        self.assertEqual(allowed(), 2)

    def test_plain_file_and_database_add_up_in_either_order(self):
        activity = runpy.run_path(str(REPO / "scripts/activity.py"))
        folder = self.h.configs["claude"].parent
        plain = folder / ".backtick-check-hook.claude.plain"

        def totals(**options):
            return activity["totals"](folder, "claude", **options)

        self.assertEqual((totals()["checked"], totals()["last_utc"]), (0, None))
        plain.write_bytes(b"...")
        os.utime(plain, (86400, 86400))
        day2 = "1970-01-02T00:00:00Z"
        row = totals()
        self.assertEqual((row["allowed"], row["checked"], row["last_utc"], row["last_by_outcome_utc"]),
                         (3, 3, day2, {"allowed": day2}))
        with activity["connection"](folder / ".backtick-check-hook.claude.sqlite3", create=True) as db:
            db.executemany("INSERT INTO counts VALUES (?, ?, ?)", [("allowed", 2, 3 * 86400), ("denied", 1, 0)])
        row = totals()
        self.assertEqual((row["allowed"], row["denied"], row["checked"]), (5, 1, 6))
        self.assertEqual(row["last_by_outcome_utc"],
                         {"allowed": "1970-01-04T00:00:00Z", "denied": "1970-01-01T00:00:00Z"})
        os.utime(plain, (5 * 86400, 5 * 86400))
        self.assertEqual(totals()["last_utc"], "1970-01-06T00:00:00Z")
        for row in (totals(reset=True), totals()):
            self.assertEqual((row["checked"], row["last_utc"], row["last_by_outcome_utc"]), (0, None, {}))

    def test_plain_file_must_be_a_private_regular_file(self):
        totals = runpy.run_path(str(REPO / "scripts/activity.py"))["totals"]
        folder = self.h.configs["claude"].parent
        plain = folder / ".backtick-check-hook.claude.plain"
        other = self.h.root / "other"
        other.write_bytes(b"....")
        for make in (lambda: os.link(other, plain), lambda: plain.symlink_to(other), plain.mkdir):
            try:
                make()
            except OSError:
                continue  # Windows needs a privilege for symbolic links.
            for reset in (False, True):
                with self.assertRaises(ValueError):
                    totals(folder, "claude", reset=reset)
            plain.rmdir() if plain.is_dir() else plain.unlink()
        self.assertEqual(other.read_bytes(), b"....")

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
