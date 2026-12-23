"""Install, check and remove a per-user backtick-check-hook registration."""
import argparse
import base64
from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap

NAME = "backtick-check-hook"
ROOT = Path(__file__).resolve().parent
ON_WINDOWS = os.name == "nt"
WINDOWS_SHELL = Path(os.environ.get("SystemRoot", "/")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
PAYLOADS = {
    "claude": ("scripts/bash_quote_guard.py", "scripts/ps_publish_guard.py", ".claude-plugin/plugin.json"),
    "codex": ("scripts/ps_publish_guard.py", "scripts/session_check.ps1") if ON_WINDOWS
    else ("scripts/bash_quote_guard.py",),
    "antigravity": ("scripts/antigravity_backtick_guard.py", "scripts/ps_publish_guard.py",
                    "scripts/session_check.ps1") if ON_WINDOWS
    else ("scripts/antigravity_backtick_guard.py", "scripts/bash_quote_guard.py"),
}
MARKER = "state.json"
NOTICE = "session_notice.txt"  # Written by the installer, like the receipt. scripts/ holds only copies.
TEMP_PREFIX = "." + NAME + "-"
MIN_PYTHON = (3, 11)
PYTHON_REQUIREMENT = "Python 3.11 or newer is required for these hooks."


class InstallError(Exception):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InstallError("Duplicate JSON key; inspect the configuration.")
        result[key] = value
    return result


def finite_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise InstallError("Non-finite JSON number; inspect the configuration.")
    return number


def read_object(raw, source="The hook reply"):
    """Parse a JSON object. Errors name the place, never the content, which may be a private setting."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" in raw[:4]:
        raise InstallError(f"{source}, line 1, column 1: the file is UTF-16. Save it as UTF-8, then run this again.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        before = raw[:exc.start]
        line, column = before.count(b"\n") + 1, exc.start - before.rfind(b"\n")
        raise InstallError(f"{source}, line {line}, column {column}: the text is not UTF-8. "
                           "Save the file as UTF-8, then run this again.") from None
    if not text.strip():
        return {}
    try:
        obj = json.loads(text, object_pairs_hook=unique_keys, parse_constant=finite_number, parse_float=finite_number)
    except InstallError as exc:
        raise InstallError(f"{source}: {exc}") from None
    except json.JSONDecodeError as exc:
        before, rest = text[:exc.pos].rstrip(), text[exc.pos:].lstrip()
        # Python 3.13 points at the comma itself, older versions behind it.
        if rest.startswith(","):
            before, rest = before + ",", rest[1:].lstrip()
        if rest.startswith(("//", "/*", "#")):
            advice = "comments are not plain JSON. Remove the comment"
        elif before.endswith(",") and rest[:1] in ("}", "]"):
            advice = "there is a trailing comma. Remove it"
        else:
            advice = "this is not valid JSON. Correct it"
        raise InstallError(f"{source}, line {exc.lineno}, column {exc.colno}: {advice}, "
                           "then run this again.") from None
    if not isinstance(obj, dict):
        raise InstallError(f"{source}: expected a JSON object.")
    return obj


def package_version():
    return read_object((ROOT / ".claude-plugin/plugin.json").read_bytes(), "plugin.json")["version"]


def installed_version(dest, state):
    """Receipts have named the version since 0.4.0. The Claude payload also holds its manifest."""
    if isinstance(state.get("version"), str):
        return state["version"]
    manifest = dest / ".claude-plugin/plugin.json"
    return read_object(manifest.read_bytes(), "plugin.json").get("version") if manifest.is_file() else None


def display_path(path):
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return path.name


def explain(exc):
    """Say what stopped the command and what to do, without quoting any file."""
    if isinstance(exc, InstallError):
        return str(exc)
    if isinstance(exc, RecursionError):
        return "The configuration is nested too deeply to read safely. Inspect it."
    if isinstance(exc, subprocess.TimeoutExpired):
        return "A test command did not finish in time. The computer may be busy. Run this again."
    if isinstance(exc, OSError):
        # A failed replacement names both ends. Our temporary one means nothing to the user.
        named = [Path(name) for name in (exc.filename2, exc.filename)
                 if isinstance(name, str) and TEMP_PREFIX not in name]
        place = display_path(named[0]) if named else "A file"
        if isinstance(exc, PermissionError):
            if named and named[0].is_file() and not os.access(named[0], os.W_OK):
                return f"{place} is read-only. Make it writable, then run this again."
            return f"{place} is in use or access is denied. Close the program that has it open, then run this again."
        return f"{place}: {exc.strerror or 'the file operation failed'}."
    return f"Unexpected problem ({type(exc).__name__}). Inspect the configuration and the installation directory."


def location(host):
    home = Path.home()
    if host == "claude":
        path = Path(os.environ.get("CLAUDE_CONFIG_DIR", home / ".claude")) / "settings.json"
    elif host == "codex":
        path = Path(os.environ.get("CODEX_HOME", home / ".codex")) / "hooks.json"
    else:
        path = home / ".gemini/config/hooks.json"
    if not path.is_absolute():
        raise InstallError("The host configuration directory must be absolute.")
    return path


def config_file(path):
    """Follow a linked configuration, as dotfile managers create, so that the link survives a replacement."""
    if not path.is_symlink():
        return path
    try:
        target = path.resolve(strict=True)
    except (OSError, RuntimeError):  # Python before 3.13 reports a loop as RuntimeError.
        target = None
    if target is None or not target.is_file():
        raise InstallError(f"{display_path(path)} is a symbolic link that does not lead to a regular file. "
                           "Repair or remove the link, then run this again.")
    return target


def read_config(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def verified_base_python():
    """The interpreter behind a virtual environment, or None if it cannot be confirmed by running it."""
    base = getattr(sys, "_base_executable", None)
    if not base or not Path(base).is_absolute():
        return None
    test = f"import sys; print(sys.version_info[:2] >= {MIN_PYTHON} and sys.prefix == sys.base_prefix)"
    try:
        result = subprocess.run([base, "-I", "-S", "-B", "-c", test], capture_output=True, timeout=14)
    except (OSError, subprocess.SubprocessError):
        return None
    return base if result.stdout.strip() == b"True" else None


def pinned_python():
    """Choose the interpreter to register, with notes for the user. It has to outlive this terminal."""
    executable, notes = sys.executable, []
    if sys.prefix != sys.base_prefix:
        executable = verified_base_python()
        if not executable:
            raise InstallError("This is a virtual environment and its base Python could not be verified. Run the "
                               "installer with a regular Python 3.11 or newer that is not a virtual environment.")
        notes.append("This is a virtual environment. Registered its base Python instead: "
                     + display_path(Path(executable)))
    base = Path(sys.base_prefix)
    if (base / "conda-meta").is_dir() and not (base / "condabin").is_dir():
        notes.append(f"Warning: this Python belongs to the conda environment {base.name}. "
                     "Removing that environment turns the check off.")
    return (Path(executable).resolve() if ON_WINDOWS else Path(executable).absolute()), notes


def quoted_path(path, *, powershell=False):
    text = path.as_posix()
    forbidden = '"%!\r\n'
    if powershell:
        forbidden += '$' + chr(96) + '\u201c\u201d\u201e'
    if any(ch in text for ch in forbidden):
        raise InstallError("The installation path cannot be represented in a Windows command hook.")
    return '"' + text + '"'


def unquoted_windows_path(path, advice="The Windows hook needs an unquoted absolute path. Use a directory "
                          "without spaces or shell metacharacters, or with a usable Windows 8.3 name."):
    """Spell an existing absolute path without cmd metacharacters or quotes."""
    token = path.as_posix()
    safe = r"[A-Za-z]:/[\w./~-]+"
    if re.fullmatch(safe, token):
        return token
    import ctypes
    get_short = ctypes.windll.kernel32.GetShortPathNameW
    size = get_short(str(path), None, 0)
    if size:
        buf = ctypes.create_unicode_buffer(size)
        if 0 < get_short(str(path), buf, size) < size:
            short = Path(buf.value)
            if re.fullmatch(safe, short.as_posix()) and short.samefile(path):
                return short.as_posix()
    raise InstallError(advice)


def bash_path(path):
    text = path.as_posix()
    if any(ch in text for ch in ('"', "$", chr(96), "\\", "\n", "\r")):
        return shlex.quote(text)
    return '"' + text + '"'


def claude_command(template, dest, python):
    # MSYS may transcode a -c argument before Bash sees LC_ALL=C. Pin the
    # original UTF-8 bytes once, without launching a decoder in Git Bash.
    special = {}
    for key, path in (("hook_root", dest), ("hook_python", python)):
        text = path.as_posix()
        if ON_WINDOWS and (not text.isascii() or any(ch in text for ch in (chr(96), '"', '$', '\n', '\r'))):
            special[key] = text.encode("utf-8")
    root = r'"\$\{CLAUDE_PLUGIN_ROOT\}/([^"]+)"'
    interpreter = '"$hook_python"' if "hook_python" in special else bash_path(python)
    def asset(m):
        return '"${hook_root}/' + m[1] + '"' if "hook_root" in special else bash_path(dest / m[1])
    command = (" --python " + interpreter + " ").join(re.sub(root, asset, part)
                                                     for part in template.split(" --discover ", 1))
    if not special:
        return command
    # A quoted space is backslash-space in the C locale. Take its first
    # character for printf %b's octal escapes, keeping the declaration itself
    # free of literal backslashes across Windows command-line dispatchers.
    bash = ["printf -v esc %q ' '", "esc=${esc%?}"]
    posix = []
    literal = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 /:.-_"
    for key, data in special.items():
        octets = "".join(chr(b) if b in literal
                         else "${esc}0" + format(b, "03o") for b in data)
        bash.append(f'printf -v {key} %b "{octets}"')
        b64 = base64.b64encode(data).decode("ascii")
        posix.append(f'{key}="$(printf %s {b64} | /usr/bin/base64 -d)"')
    setup = ('if [ -n "${BASH_VERSION-}" ] && command -p -v shopt >/dev/null 2>&1; then '
             + "; ".join(bash) + "; else " + "; ".join(posix) + "; fi; ")
    return command.replace("export LC_ALL=C; ", "export LC_ALL=C; " + setup, 1)


def session_notice(host):
    """The exact output of the session check when the hook cannot run."""
    # Codex rejects plain text that begins like JSON, so the usual bracketed marker cannot come first.
    text = (f"backtick-check-hook: the backtick check is OFF for {host}, because the Python it was installed with "
            f'(or its script) is missing. Tell the user to run "{install_command(host)}" again with a working '
            "Python 3.11 or newer.\n"
            f"backtick-check-hook: 설치할 때 쓴 Python(또는 검사 스크립트)이 없어 {host}의 백틱 검사가 꺼져 있습니다. "
            f'동작하는 Python 3.11 이상으로 "{install_command(host)}"를 다시 실행하라고 사용자에게 알리세요.\n')
    if host == "antigravity":
        text = json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text.strip()}}]}) + "\n"
    return text.encode("utf-8")


def install_command(host):
    return f"python install.py install --host {host}"


def installed_files(host, dest, python):
    common = ("LICENSE", "scripts/activity.py", "scripts/session_probe.py", "scripts/hook_runtime.py")
    files = {name: (ROOT / name).read_bytes() for name in (*common, *PAYLOADS[host])}
    if host == "claude":
        template = read_object((ROOT / "hooks/hooks.json").read_bytes(), "hooks/hooks.json")
        for groups in template["hooks"].values():
            for group in groups:
                for handler in group["hooks"]:
                    handler["command"] = claude_command(handler["command"], dest, python)
        files["hooks/hooks.json"] = json_bytes(template)
        files["hooks/python.sh"] = (ROOT / "hooks/python.sh").read_bytes()
        return files, template["hooks"]
    files[NOTICE] = session_notice(host)
    runtime = dest / "scripts" / ("hook_runtime.py" if host == "codex" else "antigravity_backtick_guard.py")
    if ON_WINDOWS:
        # Windows PowerShell is always present, unlike the interpreter the session check looks for.
        powershell = (unquoted_windows_path(WINDOWS_SHELL) +
                      " -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File ")
    if host == "codex" and ON_WINDOWS:
        # A session can dispatch this declaration through cmd or PowerShell.
        try:
            interpreter = unquoted_windows_path(python)
        except InstallError:
            # A quoted executable is interpreted differently by cmd and PowerShell.
            script = "scripts/codex_ps_publish_hook.ps1"
            files[script] = (ROOT / script).read_bytes()
            interpreter = quoted_path(python, powershell=True)
            command = powershell + quoted_path(dest / script, powershell=True) + " -Installed -PythonPath " + interpreter
        else:
            command = f"{interpreter} -I -S -X utf8 -B {quoted_path(runtime, powershell=True)}"
        session = (powershell + quoted_path(dest / "scripts/session_check.ps1", powershell=True) +
                   f" {interpreter} {runtime.name}")
    elif ON_WINDOWS:
        interpreter = unquoted_windows_path(
            python, "The Python interpreter path requires an unquoted spelling. Run this installer with "
                    "Python 3.11+ at a path without spaces or shell metacharacters, or with a usable 8.3 name.")
        # Only the profile needs to exist. The fixed config and package names
        # can be appended before any part of the installation is created.
        home = Path.home()
        profile = unquoted_windows_path(
            home, "Antigravity uses a fixed settings directory under the Windows profile. Ask an administrator "
                  "for a usable 8.3 name for the profile path, or use an account whose profile path has no "
                  "spaces or shell metacharacters.")
        scripts = (Path(profile) / dest.relative_to(home) / "scripts").as_posix()
        command = f"{interpreter} -I -X utf8 -B -S {scripts}/{runtime.name} 2>nul || exit /b 0"
        session = f"{powershell}{scripts}/session_check.ps1 {interpreter} {runtime.name}"
    else:
        command = shlex.join([str(python), "-I", "-X", "utf8", "-B", "-S", str(runtime)])
        if host == "antigravity":
            command += " --shell=bash 2>/dev/null || exit 0"
        session = shlex.join(["/bin/sh", "-c", '[ -x "$1" ] && [ -r "$2" ] || cat "$3"; exit 0', "sh",
                              str(python), str(runtime), str(dest / NOTICE)])
    check, start = ({"type": "command", "command": line, "timeout": 30} for line in (command, session))
    if host == "codex":
        return files, {"PreToolUse": [{"matcher": "^Bash$", "hooks": [check]}],
                       "SessionStart": [{"matcher": "startup|resume", "hooks": [start]}]}
    # Antigravity lists SessionStart handlers directly, without a group or matcher.
    return files, {"PreToolUse": [{"matcher": "run_command|manage_task", "hooks": [check]}], "SessionStart": [start]}


def registrations(config, host):
    key = NAME if host == "antigravity" else "hooks"
    table = config.setdefault(key, {})
    if not isinstance(table, dict):
        raise InstallError("The host hook table must be a JSON object.")
    return table


def handlers(table):
    """Yield (event, matcher, handler). A row is a group with a matcher, or in Antigravity a bare handler."""
    for event, rows in table.items():
        for row in rows if isinstance(rows, list) else ():
            grouped = isinstance(row, dict) and isinstance(row.get("hooks"), list)
            for handler in row["hooks"] if grouped else [row]:
                yield event, row.get("matcher") if grouped else None, handler


def points_here(handler, dest):
    """Whether a handler names a path inside our installation directory, in any spelling an installer wrote."""
    command = handler.get("command") if isinstance(handler, dict) else None
    if not isinstance(command, str):
        return False
    encoded = re.escape(base64.b64encode(dest.as_posix().encode("utf-8")).decode("ascii"))
    if re.search(rf"(?<![A-Za-z0-9+/]){encoded}(?![A-Za-z0-9+/=])", command):
        return True
    here = dest.as_posix()
    if ON_WINDOWS:
        command, here = command.replace("\\", "/").casefold(), here.casefold()
    for path in {here, here.replace("'", "'\"'\"'")}:  # The second form is inside shlex quotes.
        if re.search(r"(?<![\w./~-])" + re.escape(path) + "/", command):
            return True
    # Antigravity needs an unquoted path, so its profile may be spelled with 8.3 names.
    return ON_WINDOWS and any(Path(match[0]).resolve() == dest.resolve() for match in
                              re.finditer(r"(?<![\w./~-])[a-z]:/[^\s\"']*?/" + re.escape(NAME) + "(?=/)", command))


def remove_ours(table, dest):
    """Take out every handler that points into our directory, edited or not. Never touch any other."""
    removed = [item for item in handlers(table) if points_here(item[2], dest)]
    ours = [handler for _, _, handler in removed]
    for rows in table.values():
        for row in list(rows) if isinstance(rows, list) and ours else ():
            if row in ours:
                rows.remove(row)
            elif isinstance(row, dict) and isinstance(row.get("hooks"), list):
                kept = [handler for handler in row["hooks"] if handler not in ours]
                emptied = row["hooks"] and not kept
                row["hooks"] = kept
                if emptied and set(row) <= {"matcher", "hooks"}:
                    rows.remove(row)
    return removed


def drop_emptied(table, events, kept):
    """Remove event lists that hold nothing any more, unless they were there before the first installation."""
    for event in events:
        if table.get(event) == [] and event not in kept:
            del table[event]


def compare(removed, owned):
    """Count registrations that were edited (or duplicated) and those that are absent."""
    expected, edited = list(handlers(owned)), list(removed)
    for item in expected:
        if item in edited:
            edited.remove(item)
    return len(edited), max(0, len(expected) - len(removed))


def add_owned(table, owned):
    for event, rows in owned.items():
        current = table.setdefault(event, [])
        if not isinstance(current, list):
            raise InstallError("Invalid event declaration.")
        current.extend(copy.deepcopy(rows))


def load_state(dest, host):
    if not dest.exists() and not dest.is_symlink():
        return None
    where = display_path(dest)
    if dest.is_symlink() or not dest.is_dir() or not (dest / MARKER).is_file():
        raise InstallError(f"An unowned or linked installation directory is present: {where}. "
                           "Move it away, then run this again.")
    state = read_object((dest / MARKER).read_bytes(), f"{where}/{MARKER}")
    shape = {"entries": dict, "files": dict, "python": str, "config_before": bool, "table_before": bool,
             "events_before": list}
    if (state.get("format") != 1 or state.get("host") != host
            or not all(isinstance(state.get(key), kind) for key, kind in shape.items())):
        raise InstallError(f"Unrecognized installation receipt. {replace_advice(dest, host)}")
    return state


def replace_advice(dest, host):
    return f"Save anything you added to {display_path(dest)}, delete that directory, then run: {install_command(host)}"


def check_files(dest, state, host):
    """Compare the installed files with their own receipt."""
    permitted = set(state["files"]) | {MARKER}
    expected_dirs = {p.parent for p in map(Path, permitted)} - {Path(".")}
    found = set()
    for path in dest.rglob("*"):
        rel = path.relative_to(dest)
        if path.is_symlink() or (path.is_dir() and rel not in expected_dirs):
            raise InstallError(f"Installation contains an unexpected directory or link: {rel.as_posix()}. "
                               + replace_advice(dest, host))
        if path.is_file():
            found.add(rel.as_posix())
    if found != permitted:
        raise InstallError(f"Installed file set has changed: {', '.join(sorted(found ^ permitted))}. "
                           + replace_advice(dest, host))
    edited = [name for name, value in state["files"].items() if digest((dest / name).read_bytes()) != value]
    if edited:
        raise InstallError(f"Installed file contents have changed: {', '.join(edited)}. "
                           + replace_advice(dest, host))


@contextmanager
def editing(directory):
    lock = directory / ("." + NAME + ".lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise InstallError(f"An install lock exists: {display_path(lock)}. If no other installer is running, "
                           "delete that file and run this again.") from exc
    try:
        os.close(fd)
        # Only a crashed installer leaves these behind while nobody holds the lock.
        for path in directory.iterdir():
            if re.fullmatch(re.escape(TEMP_PREFIX) + r"[a-z0-9_]{8}", path.name) and path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
        yield
    finally:
        lock.unlink()


def count(number, noun):
    return f"{number} {noun}{'' if number == 1 else 's'}"


def change(host, action):
    """Install or uninstall, then return the lines the user should read."""
    if action == "install" and sys.version_info[:2] < MIN_PYTHON:
        raise InstallError(PYTHON_REQUIREMENT)
    if action == "install" and host == "claude":
        claude_shell()
    cfg = location(host)
    dest = cfg.parent / NAME
    messages = []
    if action == "install":
        python, messages = pinned_python()
        files, entries = installed_files(host, dest, python)
    elif not cfg.parent.exists():
        return ["Nothing was installed."]
    cfg.parent.mkdir(parents=True, exist_ok=True)
    with editing(cfg.parent):
        target = config_file(cfg)
        raw = read_config(target)
        config = read_object(raw, display_path(cfg)) if raw is not None else {}
        old = load_state(dest, host)
        if old:
            check_files(dest, old, host)
        key = NAME if host == "antigravity" else "hooks"
        had_table = key in config
        table = registrations(config, host)
        removed = remove_ours(table, dest)
        edited, missing = compare(removed, old["entries"] if old else {})
        if (host == "antigravity" and action == "install" and had_table and not removed
                and (not old or any(handlers(table)))):
            raise InstallError(f"The named hook table {NAME} in {display_path(cfg)} belongs to another installation. "
                               "Rename or remove it, then run this again.")
        if old:
            had_config, had_table, events_before = old["config_before"], old["table_before"], old["events_before"]
        else:
            # The installation directory is gone, and with it the record of what was here before.
            had_config, events_before = raw is not None, []
            if removed:
                messages.append(f"The installation directory was already gone. Removed "
                                f"{count(len(removed), 'leftover registration')} from {display_path(cfg)}.")
        events = {event for event, _, _ in removed} | set(old["entries"] if old else ())
        if not old or action == "uninstall":
            drop_emptied(table, events, events_before)
            if removed and host == "antigravity" and set(table) == {"enabled"}:
                table.clear()  # A switch for our hook alone.
            if not table and (removed or old) and not (old and had_table):
                config.pop(key)
                had_table = False
        if action == "install":
            if not old:
                events_before = list(table) if key in config else []
                table = registrations(config, host)
            new = {"format": 1, "version": package_version(), "host": host, "entries": entries,
                   "files": {name: digest(data) for name, data in files.items()}, "python": str(python),
                   "config_before": had_config, "table_before": had_table, "events_before": events_before}
            if old and "last_probe" in old:
                new["last_probe"] = old["last_probe"]
            add_owned(table, entries)
            drop_emptied(table, events, events_before)  # An older version may have used an event this one does not.
            same_registration = old and old["entries"] == entries and not edited and not missing
            if new == old and same_registration:
                return [*messages, f"Already up to date (version {new['version']})."]
            if old and edited:
                messages.append(f"Replaced {count(edited, 'edited registration')} in {display_path(cfg)}.")
            elif old and missing:
                messages.append(f"Restored {count(missing, 'missing registration')} in {display_path(cfg)}.")
            messages.append(f"Installed version {new['version']}.")
            messages.extend(next_steps(host, same_registration))
        elif not old and not removed:
            return ["Nothing was installed."]
        elif old and removed:
            messages.append(f"Removed {count(len(removed), 'registration')}" +
                            (f", {edited} of them edited since installation." if edited else "."))
        elif old:
            messages.append(f"No registration was left in {display_path(cfg)}. Removed the installed files.")
        unchanged = raw is not None and (same_registration if action == "install" else not removed)
        # Each replacement has to stay on one file system, and a linked configuration can live elsewhere.
        with (tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=cfg.parent) as tmp,
              tempfile.TemporaryDirectory(prefix=TEMP_PREFIX, dir=target.parent) as near):
            stage, previous = Path(tmp) / "new", Path(tmp) / "old"
            if action == "install":
                for name, data in {**files, MARKER: json_bytes(new)}.items():
                    path = stage / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            replacement = Path(near) / "settings"
            replacement.write_bytes(raw if unchanged else json_bytes(config))
            if target.exists():
                shutil.copymode(target, replacement)
            else:
                replacement.chmod(0o600)
            if config_file(cfg) != target or read_config(target) != raw:
                raise InstallError("Configuration changed during installation; retry.")
            if old:
                os.replace(dest, previous)
            try:
                if action == "install":
                    os.replace(stage, dest)
                if action == "uninstall" and (raw is None or (not config and not had_config and target == cfg)):
                    cfg.unlink(missing_ok=True)
                else:
                    os.replace(replacement, target)
            except BaseException:
                if action == "install" and dest.exists():
                    os.replace(dest, stage)
                if old:
                    os.replace(previous, dest)
                raise
    return messages


def next_steps(host, same_registration):
    if host != "codex":
        return ["Next: start a new session."]
    if same_registration:
        return ["The registration did not change, so an earlier trust decision still applies."]
    return ["Next: trust the hooks. Codex skips them silently until you do.",
            "Open /hooks in the CLI, or Settings > Hooks in the desktop app, then start a new session."]


def bash_executable():
    if ON_WINDOWS:
        for root in (os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles")):
            if root and (Path(root) / "Git/bin/bash.exe").is_file():
                return str(Path(root) / "Git/bin/bash.exe")
    for directory in os.get_exec_path():
        path = Path(directory)
        if not path.is_absolute() or path.resolve() == Path.cwd().resolve():
            continue
        if ON_WINDOWS and any(part.lower() in ("system32", "windowsapps") for part in path.parts):
            continue
        binary = path / ("bash.exe" if ON_WINDOWS else "bash")
        if binary.is_file() and os.access(binary, os.X_OK):
            return str(binary)
    raise InstallError("Git Bash or Bash was not found.")


def claude_shell():
    if ON_WINDOWS:
        # Isolated Python does not import modules from the package directory.
        finder = runpy.run_path(str(ROOT / "scripts/bash_quote_guard.py"))["_self_test_shell"]
        shell = finder()
        if not shell:
            raise InstallError("Claude Code hooks on Windows require Git Bash. Install Git for Windows first.")
        return shell
    if not all(os.access(path, os.X_OK) and Path(path).is_file() for path in ("/bin/sh", "/bin/bash")):
        raise InstallError("Claude Code hooks require /bin/sh and /bin/bash.")
    return "/bin/sh"


def synthetic_reply(host, event, deny, cmd, cwd):
    # As long as the hosts wait, so that a slow computer is not reported as a broken hook.
    result = subprocess.run(cmd, input=json_bytes(event), capture_output=True, cwd=cwd, timeout=30,
                            env=dict(os.environ, BACKTICK_CHECK_SYNTHETIC="1"))
    if host == "claude":
        return (result.returncode == (2 if deny else 0)
                and (not deny or b"[backtick-check-hook]" in result.stderr))
    if result.returncode != 0 or not deny:
        return result.returncode == 0 and not result.stdout.strip()
    body = read_object(result.stdout)
    if host == "codex":
        body = body.get("hookSpecificOutput", {})
        decision, reason = body.get("permissionDecision"), body.get("permissionDecisionReason", "")
    else:
        decision, reason = body.get("decision"), body.get("reason", "")
    return decision == "deny" and "[backtick-check-hook]" in reason


def synthetic(host, entries, cwd):
    bash_probe = 'echo "sample ' + chr(96) + 'x' + chr(96) + '"'
    ps_probe = 'if ($false) { gh release create demo --notes "sample ' + chr(96) + 'x' + chr(96) + ' text" }'
    def runners(line):
        if host == "claude" or not ON_WINDOWS:
            return [[claude_shell() if host == "claude" else bash_executable(), "-c", line]]
        cmd = str(WINDOWS_SHELL.parents[2] / "cmd.exe")
        return ['"' + cmd + '" /C "' + line + '"',
                [str(WINDOWS_SHELL), "-NoProfile", "-Command", line] if host == "codex" else [cmd, "/C", line]]

    if host != "claude":
        # Claude checks its registration itself. Elsewhere a working hook has a silent session check.
        start, = [handler["command"] for event, _, handler in handlers(entries) if event == "SessionStart"]
        event = {"hook_event_name": "SessionStart", "hookEventName": "SessionStart", "source": "startup"}
        if not all(synthetic_reply(host, event, False, cmd, cwd) for cmd in runners(start)):
            return False
    for group in entries["PreToolUse"]:
        claude = host == "claude"
        is_bash = group["matcher"] == "Bash|Monitor" if claude else not ON_WINDOWS
        tools = group["matcher"].split("|") if claude else (["Bash"] if host == "codex"
                                                           else ["run_command", "manage_task"])
        line = group["hooks"][0]["command"]
        allowed = "echo plain" if is_bash else 'Write-Output "a' + chr(96) + 'tb"'
        for tool in tools:
            for deny, sample in [(True, bash_probe if is_bash else ps_probe), (False, allowed)]:
                if host == "antigravity":
                    args = {"Input": sample, "Action": "send_input"} if tool == "manage_task" else {"CommandLine": sample}
                    event = {"hookEventName": "PreToolUse", "toolCall": {"name": tool, "args": args}}
                else:
                    event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": sample}}
                if not all(synthetic_reply(host, event, deny, cmd, cwd) for cmd in runners(line)):
                    return False
    return True


def host_version(host):
    if host == "antigravity":
        p = Path.home() / ".gemini/bin/agy.version.json"
        if p.is_file():
            return read_object(p.read_bytes(), p.name).get("version")
    return None


def version_string(text):
    if not re.fullmatch(r"[0-9][A-Za-z0-9.+_-]{0,79}", text):
        raise argparse.ArgumentTypeError("expected a host version number")
    return text


PROBE_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def describe_probe(result, probe):
    """A manual probe applies only to the exact installation and running host."""
    steps = result["next_steps"]
    if probe is None:
        steps.append("Host probes unrecorded. Run the three probes in a fresh host session.")
        return
    probe = probe if isinstance(probe, dict) else {}
    try:
        result["last_probe_version"] = version_string(probe.get("version"))
        datetime.strptime(probe.get("utc"), PROBE_TIME_FORMAT)
        result["last_probe_utc"] = probe["utc"]
    except (TypeError, ValueError, argparse.ArgumentTypeError):
        result["host_probe"] = "stale"
        steps.append("Incomplete or legacy probe receipt. Repeat the manual host probes.")
        return
    if result["host_version"]:
        result["version_drift"] = result["host_version"] != probe["version"]
    if (result["version_drift"] or result["files_sha256"] != probe.get("files")
            or result["declarations_sha256"] != probe.get("declarations")):
        result["host_probe"] = "stale"
        steps.append("Host version, files or declaration changed or missing. Repeat the manual host probes.")
    elif result["synthetic"] != "passed" or result["version_source"] != "operator-running-host":
        result["host_probe"] = "unverified"
    else:
        result["host_probe"] = "operator-recorded"


def diagnose(host):
    """Return (status, reason, fix, receipt) without executing a registered command."""
    install, state = install_command(host), None
    try:
        cfg = location(host)
        dest = cfg.parent / NAME
        state = load_state(dest, host)
        config = read_object(read_config(config_file(cfg)) or b"{}", display_path(cfg))
        removed = remove_ours(registrations(config, host), dest)
        if not state:
            if removed:
                return ("check-doctor", f"A registration remains in {display_path(cfg)}, but the installation "
                        "directory is gone.", install, None)
            return "not-installed", "Registration not installed.", install, None
        try:
            check_files(dest, state, host)
        except InstallError as exc:
            return "changed", str(exc), None, state
        edited, missing = compare(removed, state["entries"])
        if edited or missing:
            return ("changed", f"The registration in {display_path(cfg)} differs from the installed one: "
                    f"{edited} edited, {missing} missing.", install, state)
        python = Path(state["python"])
        if not python.is_file():
            return ("missing-python", f"The Python this hook was installed with is missing: {display_path(python)}. "
                    "Commands are not checked.", f"{install}  (with a working Python 3.11 or newer)", state)
        files, expected = installed_files(host, dest, python)
        if state["entries"] != expected or state["files"] != {name: digest(data) for name, data in files.items()}:
            version = installed_version(dest, state)
            return ("other-version", f"The installed {f'version {version}' if version else 'version, from before 0.4.0,'} "
                    f"differs from this package ({package_version()}).", install, state)
        return "registered", None, None, state
    except Exception as exc:
        return "check-doctor", explain(exc), None, state


def examine(host, selected_version, record=False):
    dest = location(host).parent / NAME
    version = selected_version or host_version(host)
    problems, steps, limits = [], [], []
    result = {"host": host, "configuration": display_path(location(host)), "synthetic": "not-run",
              "host_probe": "unrecorded", "host_version": version,
              "version_source": "operator-running-host" if selected_version else
              ("on-disk" if version else "unknown"), "version_drift": None,
              "last_probe_version": None, "last_probe_utc": None,
              "trust": "review /hooks in the running CLI or Review hooks in the desktop app" if host == "codex"
              else "not-applicable", "registration": None, "version": None, "package_version": package_version(),
              "fix": None, "problems": problems, "next_steps": steps, "limits": limits, "warnings": []}

    def finish(problem=None, fix=None):
        if problem:
            problems.append(problem)
            result["fix"] = fix
        result["warnings"] = problems + steps + limits
        return result, int(result["synthetic"] != "passed")

    if sys.version_info[:2] < MIN_PYTHON:
        return finish(PYTHON_REQUIREMENT)
    if host == "claude":
        try:
            claude_shell()
        except InstallError as exc:
            return finish(str(exc))
    status, reason, fix, state = diagnose(host)
    result["registration"] = status
    if not state:
        return finish(reason, fix)
    result["version"] = installed_version(dest, state)
    if host == "codex":
        steps.append("Trust review required after registration or a declaration change. Open /hooks in the CLI "
                     "or Settings > Hooks in the desktop app, then probe the running session.")
    if host == "antigravity" and ON_WINDOWS:
        limits.append("The running host's cmd dispatch mode is unmeasured. Synthetic probes cover raw and argument-list dispatch.")
    if host != "claude" and not ON_WINDOWS:
        limits.append("POSIX host shell selection is unmeasured. Routing uses Bash.")
    if not version:
        steps.append("Running host version unknown. Supply --host-version from that host.")
    elif not selected_version:
        steps.append("On-disk version only. Supply the running host version after a restart or upgrade.")
    if status == "registered":
        python = Path(state["python"])
        try:
            shown = subprocess.run([str(python), "-I", "-X", "utf8", "-B", "--version"],
                                   capture_output=True, check=True, timeout=5)
            shown = (shown.stdout or shown.stderr).decode("ascii").strip()
            result["python"] = {"executable": display_path(python), "version": shown}
            major_minor = re.match(r"Python (\d+)\.(\d+)", shown)
            if not major_minor or tuple(map(int, major_minor.groups())) < MIN_PYTHON:
                return finish("Registered interpreter: " + PYTHON_REQUIREMENT, install_command(host))
            if synthetic(host, state["entries"], dest):
                result["synthetic"] = "passed"
            else:
                reason, fix = "The installed hook gave a wrong answer to a test command.", install_command(host)
        except subprocess.TimeoutExpired as exc:
            reason, fix = explain(exc), f"python install.py doctor --host {host}"
        except (OSError, ValueError, InstallError, subprocess.SubprocessError) as exc:
            reason = ("The registered Python does not run." if isinstance(exc, subprocess.CalledProcessError)
                      else explain(exc))
            fix = install_command(host)
    if result["synthetic"] != "passed":
        result["synthetic"] = "failed"
    result["files_sha256"] = digest(json_bytes(state["files"]))
    result["declarations_sha256"] = digest(json_bytes(state["entries"]))
    if record and selected_version and result["synthetic"] == "passed":
        state["last_probe"] = {"version": selected_version, "files": result["files_sha256"],
                               "declarations": result["declarations_sha256"],
                               "utc": datetime.now(timezone.utc).strftime(PROBE_TIME_FORMAT)}
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(json_bytes(state))
        try:
            os.replace(tmp, dest / MARKER)
        finally:
            tmp.unlink(missing_ok=True)
    describe_probe(result, state.get("last_probe"))
    return finish(reason, fix)


def print_examination(result):
    """One status line, then the reason and its fix, then what is left for the user to do."""
    python = result.get("python", {}).get("version")
    details = ", ".join(filter(None, (f"version {result['version']}" if result["version"] else "", python)))
    healthy = result["synthetic"] == "passed"
    headline = "OK. The installed hook passed its test commands" if healthy else {
        "not-installed": "NOT INSTALLED",
        "other-version": "UPDATE NEEDED. The installed hook was not tested"}.get(result["registration"], "PROBLEM FOUND")
    print(f"{result['host']}: {headline}" + (f" ({details})." if details else "."))
    for problem in result["problems"]:
        print("Reason:", problem)
    if result["fix"]:
        print("Fix:   ", result["fix"])
    for title, lines in (("Next steps (not problems):", result["next_steps"]), ("Not measured:", result["limits"])):
        if healthy and lines:
            print(title)
            for line in lines:
                print("  -", line)
    if result["host_probe"] == "operator-recorded":
        print(f"Manual probe recorded for host version {result['last_probe_version']} at {result['last_probe_utc']}.")


def report(host, as_json, reset=False):
    activity = runpy.run_path(str(ROOT / "scripts/activity.py"))
    switches = [name for name in (activity["DISABLE"], "BACKTICK_CHECK_SYNTHETIC") if os.environ.get(name) == "1"]
    rows = []
    for name in ([host] if host else PAYLOADS):
        status, reason, fix, state = diagnose(name)
        row = {"host": name, "registration": status, "version": None, "reason": reason, "fix": fix}
        try:
            if state:
                row["version"] = installed_version(location(name).parent / NAME, state)
            row.update(activity["totals"](location(name).parent, name, reset=reset))
            row["stats"] = "disabled" if switches else "local"
        except Exception:
            row["stats"] = "unavailable"
        rows.append(row)
    if as_json:
        print(json.dumps(rows, ensure_ascii=True))
    else:
        print(f"Backtick Check {package_version()}  |  Local adapter totals  |  UTC")
        print("Host        Version  Registration   Checked Allowed  Denied  Errors Timeout  Last event")
        for row in rows:
            version = row["version"] or ("-" if row["registration"] == "not-installed" else "unknown")
            line = f"{row['host']:<11} {version:<8} {row['registration']:<14}"
            if row["stats"] == "unavailable":
                print(line, "statistics unavailable")
                continue
            print(line, f"{row['checked']:>7} {row['allowed']:>7} {row['denied']:>7}",
                  f"{row['error']:>7} {row['timeout']:>7} ", row["last_utc"] or "-")
        print("Checked = allowed + denied. Registration does not confirm host trust or execution.")
        for row in rows:
            if row["reason"] and row["registration"] != "not-installed":
                print(textwrap.fill(f"{row['host']}: {row['reason']}", 100, subsequent_indent="  "))
                if row["fix"]:
                    print("  Fix:", row["fix"])
        for name in switches:
            print(f"Statistics are off in this environment: {name}=1.")
    return int(any(row["stats"] == "unavailable" for row in rows))


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")  # A path may not fit the console's code page.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=["install", "uninstall", "doctor", "record-probe", "report", "reset-stats"])
    parser.add_argument("--host", choices=PAYLOADS, help="report defaults to all three hosts")
    parser.add_argument("--json", action="store_true", help="machine-readable doctor, record-probe and report output")
    parser.add_argument("--host-version", type=version_string, help="version shown by the running host")
    parser.add_argument("--version", action="store_true", help="show the version of this package")
    args = parser.parse_args()
    if args.version:
        print(NAME, package_version())
        return 0
    if not args.action:
        parser.error("choose an action")
    if args.action != "report" and not args.host:
        parser.error("--host is required for this action")
    if args.action in ("report", "reset-stats"):
        return report(args.host, args.json, reset=args.action == "reset-stats")
    if args.json and args.action in ("install", "uninstall"):
        parser.error("--json is not for install and uninstall")
    try:
        if args.action in ("install", "uninstall"):
            messages = change(args.host, args.action)
            print(args.action, args.host, "OK")
            print(*messages, sep="\n")
            return 0
        if args.action == "record-probe":
            if not args.host_version:
                parser.error("record-probe requires --host-version after a successful manual host probe")
            cfg = location(args.host)
            if not cfg.parent.is_dir():
                raise InstallError("Install the hook before recording a probe.")
            with editing(cfg.parent):
                result, code = examine(args.host, args.host_version, record=True)
        else:
            result, code = examine(args.host, args.host_version)
        if args.json:
            print(json.dumps(result, ensure_ascii=True))
        else:
            print_examination(result)
        return code
    except (OSError, ValueError, KeyError, TypeError, RecursionError, InstallError, subprocess.SubprocessError) as exc:
        print(explain(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
