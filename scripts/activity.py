"""Bounded, local-only adapter totals. No event, tool input or denial text is accepted."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import time

OUTCOMES = ("allowed", "denied", "error", "timeout")
APP_ID = 0x42544331  # BTC1
DISABLE = "BACKTICK_CHECK_NO_STATS"


def database(directory, host):
    return directory / (".backtick-check-hook." + host + ".sqlite3")


def plain(directory, host):
    """The file, count and last event of the calls that hooks/python.sh allowed without Python."""
    path = directory / (".backtick-check-hook." + host + ".plain")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path, 0, 0
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Expected a private statistics file.")
    return path, info.st_size, int(info.st_mtime)


@contextmanager
def connection(path, create=False):
    import sqlite3

    if create and not path.exists():
        try:
            os.close(os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Expected a private statistics file.")
    # The installer and runtime share this file across upgrades, outside the
    # immutable payload. Never open the current workspace or a missing DB by URI.
    # Cold starts can overlap the first schema commit, particularly on Windows.
    # Serialize initialization and updates with a bounded wait.
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=1.0)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        if create:
            db.execute("PRAGMA synchronous=NORMAL")
        db.execute("BEGIN IMMEDIATE" if create else "BEGIN")
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        if create and not app_id and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
            db.execute(f"PRAGMA application_id={APP_ID}")
            db.execute("CREATE TABLE counts (outcome TEXT PRIMARY KEY, n INTEGER, last_utc INTEGER)")
        elif app_id != APP_ID:
            raise ValueError("Unexpected statistics format.")
        yield db
        db.commit()
    finally:
        db.close()


def record(host, outcome):
    """Never change a hook decision if diagnostics are disabled, busy or unavailable."""
    if os.environ.get(DISABLE) == "1" or outcome not in OUTCOMES:
        return
    try:
        package = Path(__file__).resolve().parents[1]
        if not (package / "state.json").is_file():
            return
        import sqlite3
        path = database(package.parent, host)
        timestamp = int(time.time())
        for attempt in range(3):
            try:
                with connection(path, create=True) as db:
                    db.execute("INSERT INTO counts VALUES (?, 1, ?) ON CONFLICT(outcome) DO UPDATE "
                               "SET n=n+1, last_utc=max(last_utc, excluded.last_utc)", (outcome, timestamp))
                break
            except (PermissionError, sqlite3.OperationalError) as exc:
                # File creation can race with a sharing lock before SQLite's busy
                # handler is active. Never retry a failed or ambiguous commit.
                if isinstance(exc, sqlite3.OperationalError) and getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_CANTOPEN:
                    break
                if attempt < 2:
                    time.sleep(0.02 * (attempt + 1))
    except Exception:
        pass


def totals(directory, host, *, reset=False):
    path = database(directory, host)
    plain_path, plain_count, plain_last = plain(directory, host)
    counts = dict.fromkeys(OUTCOMES, 0)
    last = {}
    if path.exists() or path.is_symlink():
        with connection(path) as db:
            if reset:
                db.execute("DELETE FROM counts")
            for outcome, n, timestamp in db.execute("SELECT outcome, n, last_utc FROM counts LIMIT 5"):
                if outcome not in counts or type(n) is not int or n < 0 or type(timestamp) is not int:
                    raise ValueError("Invalid statistics.")
                counts[outcome] = n
                last[outcome] = timestamp
    if reset:
        plain_path.unlink(missing_ok=True)
    elif plain_count:
        counts["allowed"] += plain_count
        last["allowed"] = max(last.get("allowed", 0), plain_last)
    last = {outcome: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(n)) for outcome, n in last.items()}
    return {**counts, "checked": counts["allowed"] + counts["denied"],
            "last_utc": max(last.values(), default=None), "last_by_outcome_utc": last}
