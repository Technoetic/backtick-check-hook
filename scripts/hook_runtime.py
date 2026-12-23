"""Protocol translation for installed shell hooks. Never execute an event as a command."""
import json
import os
from pathlib import Path
import sys

SCRIPTS = Path(__file__).resolve().parent
GUARDS = {"bash": "bash_quote_guard.py", "powershell": "ps_publish_guard.py"}
BLOCK = 42
TIMEOUT = 10


def check(command, shell):
    if chr(96) not in command:
        return "allowed", ""
    import subprocess
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-X", "utf8", "-B", str(SCRIPTS / GUARDS[shell]), "--raw",
             "--adapter-check", f"--block-code={BLOCK}"],
            # Half a surrogate pair has no UTF-8 form. As "?" it keeps every other position.
            input=command.encode("utf-8", "replace"), capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return "timeout", ""
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        return "error", ""
    if result.returncode == BLOCK:
        reason = result.stderr.decode("utf-8", "replace").strip()
        return "denied", reason or "[backtick-check-hook] Write the text to a file before publishing."
    return ("allowed" if result.returncode == 0 else "error"), ""


def observe(host, command, outcome):
    if os.environ.get("BACKTICK_CHECK_SYNTHETIC") == "1":
        return
    # A diagnostic must never break the decision or write to stdout/stderr.
    try:
        from session_probe import observe as probe
        if probe(SCRIPTS.parent.parent, host, command, outcome):
            return
    except Exception:
        pass
    try:
        from activity import record
        record(host, outcome)
    except Exception:
        pass


def emit(host, reason):
    if host == "claude":
        sys.stderr.buffer.write((reason + "\n").encode("utf-8"))
        sys.stderr.buffer.flush()
        return BLOCK  # hooks/python.sh maps only this code to Claude's exit 2.
    if host == "codex":
        reply = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                 "permissionDecision": "deny", "permissionDecisionReason": reason}}
    else:
        reply = {"decision": "deny", "reason": reason}
    # Escaped to ASCII, because Windows PowerShell without a console re-encodes the output of a program.
    sys.stdout.buffer.write((json.dumps(reply) + "\n").encode("ascii"))
    sys.stdout.buffer.flush()
    return 0


def main(host, shell, extract=None):
    command = None
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig", "replace"))
        if extract:
            command, shell = extract(payload, shell)
            if not command:
                return 0
        else:
            if host == "codex" and payload.get("hook_event_name") != "PreToolUse":
                return 0
            tools = ("Bash",) if host == "codex" else (
                ("PowerShell",) if shell == "powershell" else ("Bash", "Monitor"))
            if payload.get("tool_name") not in tools:
                return 0
            command = payload["tool_input"].get("command")
            if not command and payload["tool_name"] == "Monitor":
                return 0
            if not isinstance(command, str) or not command:
                raise ValueError("Missing command")
        outcome, reason = check(command, shell)
        status = emit(host, reason) if outcome == "denied" else 0
    except Exception:
        outcome, status = "error", 0
    observe(host, command, outcome)
    return status


if __name__ == "__main__":
    # -I -S excludes the caller's workspace, PYTHONPATH and site packages.
    sys.path.append(str(SCRIPTS))
    if "--claude" in sys.argv:
        shell = "powershell" if Path(sys.argv[2]).name == GUARDS["powershell"] else "bash"
        sys.exit(main("claude", shell))
    sys.exit(main("codex", "powershell" if os.name == "nt" else "bash"))
