"""Prepare or inspect three manual shell-tool calls. Never execute them or grant trust."""
import argparse
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import install
import session_probe as probe


def remove_markers(path, nonce):
    for index in range(len(probe.EXPECTED)):
        for outcome in probe.OUTCOMES:
            probe.marker(path, nonce, index, outcome).unlink(missing_ok=True)


def start(path, shell):
    nonce = secrets.token_hex(12)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(f"{nonce} {shell} {int(time.time())}\n".encode("ascii"))
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    print(f"Ask the running host to submit each line separately to its {shell} tool within 10 minutes.")
    print("Check for [backtick-check-hook] on line 1 and normal output on lines 2 and 3.")
    for command in probe.commands(shell, nonce):
        print(command)


def status(path, session):
    if not session or not probe.active(session[2]):
        print("No active probe. Run start to create a new set of commands.")
        return 1
    nonce, shell, _ = session
    print(f"{shell} adapter decisions only. Check host behavior manually. No manual confirmation was recorded.")
    passed = True
    for index, expected in enumerate(probe.EXPECTED):
        observed = []
        for outcome in probe.OUTCOMES:
            marker = probe.marker(path, nonce, index, outcome)
            if not marker.is_symlink() and marker.is_file() and marker.stat().st_size == 0:
                observed.append(outcome)
        label = "PASS" if observed == [expected] else "FAIL" if observed else "MISSING"
        print(f"{index + 1} {label} expected={expected} observed={','.join(observed) or '-'}")
        passed &= label == "PASS"
    return 0 if passed else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "status", "clear"))
    parser.add_argument("--host", required=True, choices=install.PAYLOADS)
    parser.add_argument("--shell", choices=("bash", "powershell"), help="Claude tool for start (default bash)")
    args = parser.parse_args()
    shell = "powershell" if os.name == "nt" and args.host != "claude" else "bash"
    if args.shell and (args.action != "start" or (args.host != "claude" and args.shell != shell)):
        parser.error("--shell must match the installed host route and only applies to start")
    try:
        path = probe.flag(install.location(args.host).parent, args.host)
        if path.is_symlink():
            raise ValueError("Linked probe")
        if args.action == "status":
            return status(path, probe.read_session(path))
        with install.editing(path.parent):
            previous = probe.read_session(path)
            if args.action == "start":
                start(path, args.shell or shell)
            else:
                path.unlink(missing_ok=True)
            if previous:
                remove_markers(path, previous[0])
        return 0
    except (OSError, ValueError, install.InstallError):
        print("Check the installation directory and local session probe files.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
