"""Time installed hook declarations with synthetic stdin, never a live agent.

Use --root and --baseline only with trusted checkouts. Their installers and adapters run locally.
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
    keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "PROGRAMFILES", "PROGRAMW6432",
            "SYSTEMDRIVE", "PROGRAMDATA", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"}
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
        sample = ('if ($false) { gh release create sample --notes "sample `x` text" }'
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


class Checkout:
    """One trusted package tree with a temporary home of its own."""
    def __init__(self, root, base):
        self.root = root
        self.env, self.configs = private_environment(base)
        self.cwd = base / "workspace"
        self.cwd.mkdir(exist_ok=True)
        self.python = [sys.executable, "-I", "-B", "-X", "utf8"]
        self.version = json.loads((root / ".claude-plugin/plugin.json").read_bytes())["version"]

    def run(self, argv, data=b"", *, check=True):
        return subprocess.run(argv, input=data, cwd=self.cwd, env=self.env, capture_output=True,
                              check=check, timeout=90)  # The first start of a shell is slow on some machines.

    def manage(self, *args, check=True):
        return self.run([*self.python, str(self.root / "install.py"), *args], check=check)

    def adapter(self, host, line=None):
        """How the host would start its registered hook, or the given one."""
        if line is None:
            doc = json.loads(self.configs[host].read_bytes())
            line = declaration(doc, host, "PreToolUse", MATCHERS[host])["command"]
        bash = "/bin/bash"
        if os.name == "nt" and host == "claude":
            # Reuse the installer's Git Bash lookup, including non-default installs.
            lookup = 'import runpy, sys; print(runpy.run_path(sys.argv[1])["claude_shell"]())'
            bash = self.run([*self.python, "-c", lookup, str(self.root / "install.py")]).stdout.decode().strip()
        return runner(host, line, bash)

    def ask(self, host, argv, deny):
        """Return the nanoseconds of one verified reply."""
        # Only the installed declaration goes to the shell. The sample
        # command is JSON on stdin, never an argument or shell script.
        data = payload(host, deny)
        start = perf_counter_ns()
        proc = self.run(argv, data, check=False)
        elapsed = perf_counter_ns() - start
        verify(host, deny, proc)
        return elapsed

    def verify_counters(self, calls, hosts):
        if not (self.root / "scripts/activity.py").is_file():
            return False
        totals = json.loads(self.manage("report", "--json").stdout)
        if {row["host"] for row in totals} != set(MATCHERS) or any(
            row["stats"] != "local" or {row["allowed"], row["denied"]} != {calls if row["host"] in hosts else 0}
            or row["error"] or row["timeout"] for row in totals
        ):
            raise RuntimeError("The isolated local counters did not match the verified replies.")
        return True


def benchmark(checkouts, runs, hosts=tuple(MATCHERS)):
    """Interleave the checkouts, so that a slow spell of the PC reaches all of them."""
    medians = [{} for _ in checkouts]
    for host in hosts:
        adapters = []
        for checkout, rows in zip(checkouts, medians):
            checkout.manage("install", "--host", host)
            argv, shell = checkout.adapter(host)
            adapters.append(argv)
            rows[host] = {"shell": shell}
        for deny, key in ((False, "plain_ms"), (True, "denied_ms")):
            timings = [[] for _ in checkouts]
            for _ in range(runs + 1):
                for checkout, argv, row in zip(checkouts, adapters, timings):
                    row.append(checkout.ask(host, argv, deny))
            for rows, row in zip(medians, timings):
                rows[host][key] = round(median(row[1:]) / 1_000_000, 1)
    results = [{"version": checkout.version, "counters_verified": checkout.verify_counters(runs + 1, hosts),
                "medians": rows} for checkout, rows in zip(checkouts, medians)]
    result = {"os": platform.system(), "python": platform.python_version(), "synthetic": True,
              "warmups": 1, "runs_per_case": runs, **results[0]}
    if len(results) > 1:
        result["baseline"] = results[1]
        result["ratio_to_baseline"] = {
            host: {key: round(row[key] / results[1]["medians"][host][key], 2) for key in ("plain_ms", "denied_ms")}
            for host, row in medians[0].items()}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO, help="trusted checkout to install and time")
    parser.add_argument("--baseline", type=Path, help="second trusted checkout to time in alternation")
    parser.add_argument("--runs", type=int, default=7, help="measured runs per case (default 7)")
    parser.add_argument("--host", choices=MATCHERS, action="append", help="default: all three")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    roots = [args.root, *([args.baseline] if args.baseline else [])]
    for root in roots:
        if not (root / "install.py").is_file():
            parser.error(f"no install.py in {root}")
    with TemporaryDirectory(prefix="hook-bench-") as tmp:
        base = Path(tmp).resolve()
        result = benchmark([Checkout(root.resolve(), base / str(i)) for i, root in enumerate(roots)], args.runs,
                           tuple(dict.fromkeys(args.host or MATCHERS)))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
