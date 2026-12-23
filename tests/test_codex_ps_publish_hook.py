"""Exercise the installed Codex PreToolUse adapter on Windows PowerShell 5.1."""
import codecs
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
ADAPTER = SCRIPTS / "codex_ps_publish_hook.ps1"
INSTALLED = (ADAPTER, "-Installed", "-PythonPath", sys.executable)  # As install.py registers it.
GUARD = SCRIPTS / "ps_publish_guard.py"
POWERSHELL = shutil.which("powershell.exe")
PROBE = 'if ($false) { gh release create v0.0.0-probe --notes "probe `x` text" }'


def payload(command, tool="Bash", **metadata):
    event = dict(metadata, hook_event_name="PreToolUse", tool_name=tool,
                 tool_input={"command": command})
    return json.dumps(event, ensure_ascii=False).encode("utf-8")


@unittest.skipUnless(POWERSHELL, "requires Windows PowerShell")
class CodexPublishHookTests(unittest.TestCase):
    def run_hook(self, data, *, script_args=INSTALLED):
        proc = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", *script_args], input=data, capture_output=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def assert_probe_denied(self, decision):
        result = decision.get("hookSpecificOutput", {})
        self.assertEqual(result.get("permissionDecision"), "deny")
        self.assertIn("1:61, 1:63", result["permissionDecisionReason"])

    def test_deny_without_attached_console(self):
        # Windows PowerShell 5.1 can exit before -File when started with
        # DETACHED_PROCESS. Detach the running host, then call the real script.
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / "detach.ps1"
            wrapper.write_text("""param($Adapter, $Python)
$ErrorActionPreference = 'Stop'
Add-Type -Name ConsoleTest -Namespace Win32 -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern bool FreeConsole();
[DllImport("kernel32.dll")] public static extern uint GetConsoleCP();
'@
[void][Win32.ConsoleTest]::FreeConsole()
if ([Win32.ConsoleTest]::GetConsoleCP() -ne 0) { throw 'Still attached to a console' }
& $Adapter -Installed -PythonPath $Python
""", encoding="ascii")
            decision = self.run_hook(payload(PROBE + " # 한글"), script_args=(wrapper, ADAPTER, sys.executable))
            self.assert_probe_denied(decision)
            self.assertIn("백틱", decision["hookSpecificOutput"]["permissionDecisionReason"])

    def test_deny_with_utf8_bom_and_long_input(self):
        self.assert_probe_denied(self.run_hook(codecs.BOM_UTF8 + payload(PROBE)))
        self.assert_probe_denied(self.run_hook(payload(PROBE + "\n# " + "긴 글 " * 40_000)))

    def test_deny_matches_shared_guard_for_literal_and_escaped_backticks(self):
        multiline = 'Write-Output "한글"\r\n\tgh issue create --body "⚡한글 `문서`"'
        for command, escaped in [(PROBE, False), (multiline, True)]:
            with self.subTest(command=command, escaped=escaped):
                direct = subprocess.run([sys.executable, str(GUARD), "--raw", "--block-code=42"],
                                        input=command.encode("utf-8"), capture_output=True, timeout=30)
                self.assertEqual(direct.returncode, 42)
                data = payload(command)
                if escaped:
                    data = data.replace(b"`", br"\u0060")
                decision = self.run_hook(data)["hookSpecificOutput"]
                self.assertEqual(decision["hookEventName"], "PreToolUse")
                self.assertEqual(decision["permissionDecision"], "deny")
                self.assertEqual(decision["permissionDecisionReason"], direct.stderr.decode("utf-8").strip())

    def test_allow_normal_powershell_escape_and_unrelated_tools(self):
        for data in [payload('Write-Output "a`tb"'), payload("echo plain"),
                     payload("git commit -m 'use `backticks`'"), payload(PROBE, tool="apply_patch"),
                     payload(PROBE, tool="bash")]:
            with self.subTest(data=data):
                self.assertEqual(self.run_hook(data), {})

    def test_checker_starts_only_for_shell_command_containing_a_backtick(self):
        # A stand-in for the checker records what it is given. This also
        # distinguishes the fast path from starting the checker and allowing.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "한글 scripts"
            folder.mkdir()
            for name in (ADAPTER.name, "hook_runtime.py"):
                shutil.copyfile(SCRIPTS / name, folder / name)
            marker, checker = folder / "checker-input", folder / GUARD.name
            checker.write_text("import pathlib, sys\n"
                               "pathlib.Path(__file__).with_name('checker-input').write_bytes(sys.stdin.buffer.read())\n"
                               "sys.exit(2)\n", encoding="ascii")
            launch = (folder / ADAPTER.name, *INSTALLED[1:])
            for data in [payload("echo plain"), payload("echo plain", other_field="other`field"),
                         payload(r'git commit -m "literal \u0060"'), payload(PROBE, tool="apply_patch")]:
                with self.subTest(data=data):
                    self.assertEqual(self.run_hook(data, script_args=launch), {})
                    self.assertFalse(marker.exists(), "The checker started on the fast path")
            # A child exit of 2 (e.g. missing guard) must pass. Its stdin must
            # preserve all original UTF-8 bytes, including CRLF and tabs.
            command = '\t# 한글\r\n' + PROBE + "\n# " + "긴 글 " * 40_000
            self.assertEqual(self.run_hook(payload(command), script_args=launch), {})
            self.assertEqual(marker.read_bytes(), command.encode("utf-8"))
            # So must a checker that is still running when its time is up.
            runtime = folder / "hook_runtime.py"
            text = runtime.read_text(encoding="utf-8")
            self.assertEqual(text.count("TIMEOUT = 10\n"), 1)
            runtime.write_text(text.replace("TIMEOUT = 10\n", "TIMEOUT = 0.05\n"), encoding="utf-8")
            checker.write_text("import time; time.sleep(20)", encoding="ascii")
            start = time.monotonic()
            self.assertEqual(self.run_hook(payload(PROBE), script_args=launch), {})
            self.assertLess(time.monotonic() - start, 19)


if __name__ == "__main__":
    unittest.main()
