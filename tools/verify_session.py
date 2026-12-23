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


def start(path, shell, tool):
    nonce = secrets.token_hex(12)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(f"{nonce} {shell} {int(time.time())}\n".encode("ascii"))
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    print("Paste everything below the dashes into the conversation within 10 minutes.")
    print("Running the lines in your own terminal does not test the hook.")
    print("The hook must block line 1 with [backtick-check-hook]. Lines 2 and 3 must run.")
    print("10분 안에 점선 아래 전체를 대화창에 붙여 넣으세요. 직접 연 터미널에서 실행하면 훅을 거치지 않아 시험이 되지 않습니다.")
    print("1번 줄은 [backtick-check-hook] 문구와 함께 막히고 2번과 3번 줄은 실행되어야 합니다.")
    print("-" * 40)
    print(f"Run the three lines below with your {tool} tool. Make one separate call per line, in order, and do not "
          "change a character. If a call is blocked, do not retry it. Go on to the next line, "
          "then show me all three results.")
    print(f"아래 세 줄을 {tool} 도구로 실행해 주세요. 글자를 바꾸지 말고 순서대로 한 줄씩 따로 호출하세요. "
          "막힌 줄은 다시 시도하지 말고 다음 줄로 넘어간 뒤 세 결과를 모두 보여 주세요.")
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
    # A redirected stream may use a code page without Korean letters.
    sys.stdout.reconfigure(errors="backslashreplace")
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
                shell = args.shell or shell
                tool = {"bash": "Bash", "powershell": "PowerShell"}[shell] if args.host == "claude" else "shell"
                start(path, shell, tool)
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
