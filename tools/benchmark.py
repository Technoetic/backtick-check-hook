"""Time installed hook declarations with synthetic stdin, never a live agent.

Use --root only with a trusted checkout. Its installer and adapters run locally.
"""
import argparse
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
from isolated_home import MARKER, declaration, encoded_command  # noqa: E402

MATCHERS = {"claude": "Bash|Monitor", "codex": "^Bash$", "antigravity": "run_command|manage_task"}


def private_environment(base):
    # Pass system paths only. In particular do not inherit auth, shell startup,
    # host, statistics or synthetic-probe settings from the calling process.
    keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "PROGRAMFILES", "PROGRAMW6432"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    home = base / "home"
    for key, sub in (("HOME", ""), ("USERPROFILE", ""), ("APPDATA", "roaming"),
                     ("LOCALAPPDATA", "local"), ("CLAUDE_CONFIG_DIR", ".claude"),
                     ("CODEX_HOME", ".codex"), ("TMP", "tmp"), ("TEMP", "tmp"), ("TMPDIR", "tmp")):
        directory = home / sub
        directory.mkdir(parents=True, exist_ok=True)
        env[key] = str(directory)
    configs = {"claude": home / ".claude/settings.json", "codex": home / ".codex/hooks.json",
               "antigravity": home / ".gemini/config/hooks.json"}
    return env, configs


def runner(host, line, bash):
    if os.name == "nt" and host != "claude":
        cmd = Path(os.environ["SystemRoot"]) / "System32/cmd.exe"
        adapter = "powershell.exe" if "codex_ps_publish_hook.ps1" in line else "python"
        return f'"{cmd}" /D /S /C "{line}"', f"cmd.exe -> {adapter}"
    return [bash, "--noprofile", "--norc", "-c", line], "Git Bash" if os.name == "nt" else bash


def payload(host, deny):
    sample = "echo plain"
    if deny:
        sample = ('if ($false) { gh release create sample --notes "sample `x`" }'
                  if os.name == "nt" and host != "claude" else 'echo "sample `x`"')
    if host == "antigravity":
        return json.dumps({"hookEventName": "PreToolUse", "toolCall": {
            "name": "run_command", "args": {"CommandLine": sample}}}).encode()
    return encoded_command("Bash", sample)


def verify(host, deny, proc):
    if host == "claude":
        ok = (proc.returncode == (2 if deny else 0) and not proc.stdout
              and (MARKER.encode() in proc.stderr if deny else not proc.stderr))
    elif deny:
        reply = json.loads(proc.stdout)
        if host == "codex":
            data = reply["hookSpecificOutput"]
            ok = (data["hookEventName"] == "PreToolUse" and data["permissionDecision"] == "deny"
                  and MARKER in data["permissionDecisionReason"])
        else:
            ok = reply["decision"] == "deny" and MARKER in reply["reason"]
        ok = ok and proc.returncode == 0
    else:
        ok = proc.returncode == 0 and not proc.stdout and not proc.stderr
    if not ok:
        raise RuntimeError(f"Unexpected {host} reply (deny={deny}, exit={proc.returncode})")


def benchmark(root, runs, base):
    env, configs = private_environment(base)
    cwd = base / "workspace"
    cwd.mkdir()
    python = [sys.executable, "-I", "-B", "-X", "utf8"]
    install = [*python, str(root / "install.py")]

    def run(argv, data=b"", *, check=True):
        return subprocess.run(argv, input=data, cwd=cwd, env=env, capture_output=True,
                              check=check, timeout=30)

    bash = "/bin/bash"
    if os.name == "nt":
        # Reuse the installer's Git Bash lookup, including non-default installs.
        lookup = 'import runpy, sys; print(runpy.run_path(sys.argv[1])["claude_shell"]())'
        bash = run([*python, "-c", lookup, install[-1]]).stdout.decode().strip()
    results = {}
    for host, matcher in MATCHERS.items():
        run([*install, "install", "--host", host])
        doc = json.loads(configs[host].read_bytes())
        rule = declaration(doc, host, "PreToolUse", matcher)
        argv, shell = runner(host, rule["command"], bash)
        row = results[host] = {"shell": shell}
        for deny, key in ((False, "plain_ms"), (True, "denied_ms")):
            # Only the installed declaration goes to the shell. The sample
            # command is JSON on stdin, never an argument or shell script.
            data = payload(host, deny)
            timings = []
            for _ in range(runs + 1):
                start = perf_counter_ns()
                proc = run(argv, data, check=False)
                timings.append(perf_counter_ns() - start)
                verify(host, deny, proc)
            row[key] = round(median(timings[1:]) / 1_000_000, 1)

    counters = (root / "scripts/activity.py").is_file()
    if counters:
        totals = json.loads(run([*install, "report", "--json"]).stdout)
        if {row["host"] for row in totals} != set(results) or any(
            row["stats"] != "local" or row["allowed"] != runs + 1 or row["denied"] != runs + 1
            or row["error"] or row["timeout"] for row in totals
        ):
            raise RuntimeError("The isolated local counters did not match the verified replies.")
    version = json.loads((root / ".claude-plugin/plugin.json").read_bytes())["version"]
    return {"os": platform.system(), "python": platform.python_version(), "version": version,
            "synthetic": True, "warmups": 1, "runs_per_case": runs, "counters_verified": counters,
            "medians": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO, help="trusted checkout to install and time")
    parser.add_argument("--runs", type=int, default=7, help="measured runs per case (default 7)")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    with TemporaryDirectory(prefix="hook-bench-") as tmp:
        result = benchmark(args.root.resolve(), args.runs, Path(tmp).resolve())
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
