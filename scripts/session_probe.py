"""Observe only the three exact, expiring commands printed by verify_session.py."""
import time

TTL = 600
EXPECTED = ("denied", "allowed", "allowed")
OUTCOMES = ("denied", "allowed", "error", "timeout")
PREFIX = "bth-probe-"


def commands(shell, nonce):
    marker = PREFIX + nonce
    if shell == "powershell":
        return ('if ($false) { git commit --dry-run -m "' + marker + ' `x` text" }',
                'Write-Output "' + marker + ' a`tb"', 'echo plain-' + marker)
    return ('if false; then echo "' + marker + ' `:` text"; fi',
            "echo 'literal `x` " + marker + "'", 'echo plain-' + marker)


def flag(directory, host):
    return directory / (".backtick-check-hook." + host + ".probe")


def read_session(path):
    if path.is_symlink() or not path.is_file():
        return None
    with path.open("rb") as stream:
        raw = stream.read(128)
        if len(raw) == 128:
            raise ValueError("Invalid session probe")
        nonce, shell, started = raw.decode("ascii").split()
    if (len(nonce) != 24 or any(c not in "0123456789abcdef" for c in nonce)
            or shell not in ("powershell", "bash") or not started.isdecimal()):
        raise ValueError("Invalid session probe")
    return nonce, shell, int(started)


def active(started):
    return 0 <= time.time() - started < TTL


def marker(path, nonce, index, outcome):
    return path.with_name(f"{path.name}.{nonce}.{index}.{outcome}")


def results(path, nonce):
    """(label, expected outcome, outcomes seen) for each command. Only the expected outcome on its own passes."""
    rows = []
    for index, expected in enumerate(EXPECTED):
        seen = []
        for outcome in OUTCOMES:
            file = marker(path, nonce, index, outcome)
            if not file.is_symlink() and file.is_file() and file.stat().st_size == 0:
                seen.append(outcome)
        rows.append(("PASS" if seen == [expected] else "FAIL" if seen else "MISSING", expected, seen))
    return rows


def observe(directory, host, command, outcome):
    """True only for a matching probe. Never record arbitrary command or event text."""
    if not isinstance(command, str) or PREFIX not in command or outcome not in OUTCOMES:
        return False
    try:
        path = flag(directory, host)
        probe = read_session(path)
        if not probe or not active(probe[2]):
            return False
        nonce, shell, _ = probe
        index = commands(shell, nonce).index(command.strip())
    except (OSError, ValueError):
        return False
    # Exclusive, empty markers keep simultaneous observations independent and
    # preserve any unexpected decision even when the same probe later passes.
    try:
        marker(path, nonce, index, outcome).touch(mode=0o600, exist_ok=False)
    except OSError:
        pass
    return True
