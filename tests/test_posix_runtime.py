"""Exercise installed POSIX command declarations with synthetic host events."""
import json
import os
import unittest

from isolated_home import IsolatedHome, MARKER, encoded_command
from test_antigravity_backtick_guard import _make_manage_task_payload, _make_payload


def event(tool, sample):
    if tool == "run_command":
        return json.dumps(_make_payload(sample)).encode()
    if tool == "manage_task":
        return json.dumps(_make_manage_task_payload("send_input", sample)).encode()
    return encoded_command(tool, sample)


@unittest.skipUnless(os.name == "posix", "requires POSIX hook declarations")
class PosixRuntimeTests(unittest.TestCase):
    def check_denial(self, host, result):
        self.assertEqual(result.returncode, 2 if host == "claude" else 0, result.stderr)
        if host == "claude":
            self.assertEqual(result.stdout, b"")
            self.assertIn(MARKER.encode(), result.stderr)
        elif host == "codex":
            output = json.loads(result.stdout)["hookSpecificOutput"]
            self.assertEqual(output["hookEventName"], "PreToolUse")
            self.assertEqual(output["permissionDecision"], "deny")
            self.assertIn(MARKER, output["permissionDecisionReason"])
        else:
            output = json.loads(result.stdout)
            self.assertEqual(output["decision"], "deny")
            self.assertIn(MARKER, output["reason"])

    def test_fresh_install_dispatch_and_cleanup(self):
        for host, matcher, tools in (
            ("claude", "Bash|Monitor", ("Bash", "Monitor")),
            ("codex", "^Bash$", ("Bash",)),
            ("antigravity", "run_command|manage_task", ("run_command", "manage_task")),
        ):
            with self.subTest(host=host):
                home = IsolatedHome(self)
                home.install(host)
                report = json.loads(home.manage("doctor", host, "--json").stdout)
                self.assertEqual(report["synthetic"], "passed")
                command = home.declared(host, "PreToolUse", matcher)["command"]
                # Only the installed declaration goes to the shell. All event
                # samples are stdin data and must never run in the workspace.
                for shell in ("/bin/sh", "/bin/bash"):
                    for tool in tools:
                        with self.subTest(shell=shell, tool=tool):
                            runner = [shell, "-c", command]
                            blocked = event(tool, 'echo "테스트 `touch unexpected`"')
                            escaped = blocked.replace(b"`", br"\u0060")
                            self.check_denial(host, home.run(runner, escaped))
                            quoted = event(tool, "echo '테스트 `touch unexpected`'")
                            for data in (quoted, b"{"):
                                result = home.run(runner, data)
                                self.assertEqual((result.returncode, result.stdout), (0, b""), result.stderr)
                            self.assertFalse((home.cwd / "unexpected").exists())
                home.manage("uninstall", host)
                self.assertFalse(home.configs[host].exists())
                self.assertFalse(home.package(host).exists())
