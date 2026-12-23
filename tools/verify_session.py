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


def status(path, host, session):
    nonce, shell, started = session or (None, None, 0)
    expired = not probe.active(started)
    if expired and not any(path.parent.glob(f"{path.name}.{nonce}.*")):
        print("No active probe. Run start to create a new set of commands.")
        return 1
    if expired:
        began = time.strftime("%Y-%m-%d %H:%M", time.localtime(started))
        print(f"This test began more than 10 minutes ago, at {began}. These are its results. For a new test, run start.")
        print(f"시험을 시작한 지({began}) 10분이 지났습니다. 아래는 그때의 결과입니다. 새로 시험하려면 start를 실행하세요.")
    print(f"What the hook decided about each line ({shell} rules). This tool cannot see your conversation. "
          "Check there that line 1 was blocked and that lines 2 and 3 ran.")
    print(f"훅이 각 줄에 내린 판정입니다({shell} 규칙). 이 도구는 대화를 볼 수 없습니다. "
          "대화에서도 1번 줄이 막히고 2번과 3번 줄이 실행됐는지 확인하세요.")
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
    if passed:
        python = "python" if os.name == "nt" else "python3"
        print(f"All three lines passed. To record it: {python} install.py record-probe --host {host} "
              "--host-version VERSION")
        print("세 줄을 모두 확인했습니다. 기록하려면 VERSION에 호스트의 버전을 넣어 위 명령을 실행하세요.")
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
            return status(path, args.host, probe.read_session(path))
        if args.action == "start" and not install.load_state(path.parent / install.NAME, args.host):
            raise install.InstallError(
                f"This check needs the installed hook, and none is installed for {args.host}. "
                f"Install it first: {install.install_command(args.host)}\n"
                "이 확인에는 설치된 훅이 필요합니다. 먼저 위 명령으로 설치하세요.")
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
    except install.InstallError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("Check the installation directory and local session probe files.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
