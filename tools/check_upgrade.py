"""Upgrade an older release to this checkout in a temporary home, then go back and uninstall.

OLD_ROOT must be a trusted, unpacked release. Both installers and the hooks they register run
locally with synthetic stdin. The real home and host settings are never used.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
from benchmark import MATCHERS, REPO, Checkout  # noqa: E402

NAME = "backtick-check-hook"


class CheckFailed(Exception):
    pass


def expect(condition, message):
    if not condition:
        raise CheckFailed(message)


def seed(host):
    """Unrelated settings in the layout that the installer itself writes."""
    foreign = {"matcher": MATCHERS[host], "hooks": [{"type": "command", "command": "echo 다른 훅", "timeout": 7}]}
    config = {"unrelated": {"text": "그대로", "list": [1, 2.5, None, True]},
              "hooks": {"PreToolUse": [foreign], "Stop": [foreign]}}
    return (json.dumps(config, indent=2, ensure_ascii=False) + "\n").encode()


def handlers(raw, host):
    """Every registered (event, matcher, handler), apart from the seeded ones."""
    config, original = json.loads(raw), json.loads(seed(host))
    if host == "antigravity":
        expect(config.get("hooks") == original["hooks"], "another hook table changed")
        table, foreign = config.get(NAME, {}), []
    else:
        table = config["hooks"]
        foreign = rows(original["hooks"])
    found = rows(table)
    for row in foreign:
        expect(found.count(row) == 1, "an unrelated hook changed")
        found.remove(row)
    expect({k: v for k, v in config.items() if k not in ("hooks", NAME)} == {"unrelated": original["unrelated"]},
           "an unrelated setting changed")
    return found


def rows(table):
    return [(event, group.get("matcher"), handler) for event, groups in table.items()
            for group in groups for handler in group.get("hooks", [group])]


def snapshot(config, package):
    files = {p.relative_to(package).as_posix(): p.read_bytes() for p in package.rglob("*") if p.is_file()}
    return config.read_bytes(), files


def check(old, new, host):
    """Raise CheckFailed at the first broken promise. Return how going back ended."""
    config = new.configs[host]
    package = config.parent / NAME
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes(seed(host))

    def manage(checkout, action):
        return checkout.manage(action, "--host", host, check=False)

    def installed(checkout, label, proc=None):
        proc = proc or manage(checkout, "install")
        expect(proc.returncode == 0, f"{label}: exit {proc.returncode} {proc.stderr.decode(errors='replace').strip()}")
        receipt = json.loads((package / "state.json").read_bytes())
        # The receipt lists the current set. Anything else is a leftover or a duplicate.
        found, wanted = handlers(config.read_bytes(), host), rows(receipt["entries"])
        expect(len(found) == len(wanted) and all(found.count(row) == 1 for row in wanted),
               f"{label}: {len(found)} handlers registered, {len(wanted)} expected")
        for path in package.glob("scripts/*"):
            source = checkout.root / "scripts" / path.name
            expect(source.is_file() and path.read_bytes() == source.read_bytes(),
                   f"{label}: {path.name} is not this version's")
        command = next(row[2]["command"] for row in wanted if row[:2] == ("PreToolUse", MATCHERS[host]))
        argv, _ = checkout.adapter(host, command)
        for deny in (True, False):
            try:
                checkout.ask(host, argv, deny)
            except (RuntimeError, ValueError, KeyError) as exc:
                raise CheckFailed(f"{label}: wrong {'denial' if deny else 'plain'} reply: {exc}") from exc

    installed(old, "old install")
    installed(new, "upgrade")
    before = snapshot(config, package)
    back = manage(old, "install")
    if back.returncode:
        expect(snapshot(config, package) == before, "a refused downgrade changed files")
        outcome = "refused without a change"
    else:
        installed(old, "downgrade", back)
        installed(new, "second upgrade")
        outcome = "works"
    proc = manage(new, "uninstall")
    expect(proc.returncode == 0, f"uninstall: exit {proc.returncode} {proc.stderr.decode(errors='replace').strip()}")
    expect(config.read_bytes() == seed(host), "settings differ from the original after uninstall")
    expect(not package.exists(), "the package directory remains after uninstall")
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_root", type=Path, metavar="OLD_ROOT", help="unpacked older release")
    parser.add_argument("--new-root", type=Path, default=REPO, help="trusted newer checkout (default: this one)")
    parser.add_argument("--host", choices=MATCHERS, action="append", help="default: all three")
    args = parser.parse_args()
    for root in (args.old_root, args.new_root):
        if not (root / "install.py").is_file():
            parser.error(f"no install.py in {root}")
    failed = False
    for host in args.host or MATCHERS:
        with TemporaryDirectory(prefix="hook-upgrade-") as tmp:
            old, new = (Checkout(root.resolve(), Path(tmp).resolve()) for root in (args.old_root, args.new_root))
            try:
                print(f"PASS {host} {old.version} -> {new.version}, going back {check(old, new, host)}", flush=True)
            except (CheckFailed, subprocess.SubprocessError) as exc:
                failed = True
                print(f"FAIL {host} {old.version} -> {new.version}, {exc}", flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
