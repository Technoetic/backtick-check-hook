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
PYTHON = "python" if ON_WINDOWS else "python3"  # As the user types it.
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
LITTER = (".ds_store", "thumbs.db", "desktop.ini")  # File managers leave these in any directory.
# Python ends with 2 when its script is gone, and Codex reads 2 as a block. An open conversation keeps
# this line after the hook is removed. cmd and PowerShell read it alike.
RUN_IF_PRESENT = ("import os,sys;p=sys.argv[1];os.path.isfile(p) and "
                  "exec(compile(open(p,'rb').read(),p,'exec'),{'__name__':'__main__','__file__':p})")


class InstallError(Exception):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(obj, errors="strict"):
    return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8", errors)


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InstallError("Duplicate JSON key. Keep one of the two, then run this again.")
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
    try:
        return read_object((dest / ".claude-plugin/plugin.json").read_bytes(), "plugin.json").get("version")
    except (OSError, InstallError):
        return None


def display_path(path, full=False):
    """Shorten the home directory. Outside it only the name is shown, or the full path of a Python we chose."""
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path) if full else path.name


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
                     + display_path(Path(executable), full=True))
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
    found = sorted(set(text) & set(forbidden))
    if found:
        raise InstallError(f"{display_path(path, full=True)} contains {' '.join(found)}, which a Windows command hook cannot "
                           "carry. Point CODEX_HOME at a folder without it, use a Python in such a folder, then run this again.")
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
            f'(or one of its scripts) is missing. Tell the user to run "{install_command(host)}" again with a working '
            "Python 3.11 or newer, in the folder where the package was unpacked. If that folder is gone, download "
            "the release ZIP again.\n"
            f"backtick-check-hook: 설치할 때 쓴 Python(또는 설치한 검사 파일)이 없어 {host}의 백틱 검사가 꺼져 있습니다. "
            f'동작하는 Python 3.11 이상으로 "{install_command(host)}"를 다시 실행하라고 사용자에게 알리세요. '
            "패키지를 푼 폴더에서 실행하고, 폴더가 없으면 릴리스 ZIP을 다시 받으면 됩니다.\n")
    if host == "antigravity":
        text = json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text.strip()}}]}) + "\n"
    return text.encode("utf-8")


def install_command(host, action="install"):
    return f"{PYTHON} install.py {action} --host {host}"


def installed_files(host, dest, python):
    common = ("LICENSE", "scripts/activity.py", "scripts/session_probe.py", "scripts/hook_runtime.py")
    files = {name: (ROOT / name).read_bytes() for name in (*common, *PAYLOADS[host])}
    if host == "claude":
        template = read_object((ROOT / "hooks/hooks.json").read_bytes(), "hooks/hooks.json")
        for groups in template["hooks"].values():
            for group in groups:
                for handler in group["hooks"]:
                    line = handler["command"].replace("python3 install.py", f"{PYTHON} install.py")
                    handler["command"] = claude_command(line, dest, python)
        files["hooks/hooks.json"] = json_bytes(template)
        files["hooks/python.sh"] = (ROOT / "hooks/python.sh").read_bytes()
        return files, template["hooks"]
    files[NOTICE] = session_notice(host)
    runtime = dest / "scripts" / ("hook_runtime.py" if host == "codex" else "antigravity_backtick_guard.py")
    # The check does nothing without any one of these. The session check looks for each.
    needed = list(dict.fromkeys((runtime.name, "hook_runtime.py", "ps_publish_guard.py" if ON_WINDOWS else "bash_quote_guard.py")))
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
            needed.append(Path(script).name)
            interpreter = quoted_path(python, powershell=True)
            command = powershell + quoted_path(dest / script, powershell=True) + " -Installed -PythonPath " + interpreter
        else:
            command = f'{interpreter} -I -S -X utf8 -B -c "{RUN_IF_PRESENT}" {quoted_path(runtime, powershell=True)}'
        session = (powershell + quoted_path(dest / "scripts/session_check.ps1", powershell=True) +
                   f" {interpreter} {' '.join(needed)}")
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
        session = f"{powershell}{scripts}/session_check.ps1 {interpreter} {' '.join(needed)}"
    else:
        command = shlex.join([str(python), "-I", "-X", "utf8", "-B", "-S", str(runtime)])
        command += " --shell=bash 2>/dev/null || exit 0" if host == "antigravity" else " || exit 0"
        session = shlex.join(["/bin/sh", "-c", '[ -x "$1" ] && (shift 2; for f do [ -r "$f" ] || exit 1; done) || cat "$2"; exit 0',
                              "sh", str(python), str(dest / NOTICE), *(str(dest / "scripts" / name) for name in needed)])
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
        raise InstallError(f'{display_path(location(host))}: "{key}" must be a JSON object. '
                           "Correct it, then run this again.")
    return table


def handlers(table):
    """Yield (event, matcher, handler). A row is a group with a matcher, or in Antigravity a bare handler."""
    for event, rows in table.items():
        for row in rows if isinstance(rows, list) else ():
            grouped = isinstance(row, dict) and isinstance(row.get("hooks"), list)
            for handler in row["hooks"] if grouped else [row]:
                yield event, row.get("matcher") if grouped else None, handler


def points_here(handler, dest):
    """Whether a handler names a path inside our installation directory, as an installer or a person spells it."""
    command = handler.get("command") if isinstance(handler, dict) else None
    if not isinstance(command, str):
        return False
    encoded = re.escape(base64.b64encode(dest.as_posix().encode("utf-8")).decode("ascii"))
    if re.search(rf"(?<![A-Za-z0-9+/]){encoded}(?![A-Za-z0-9+/=])", command):
        return True
    # Quotes can open and close anywhere in a path, and an apostrophe in it is written '"'"' inside others.
    here = re.sub("[\"']", "", dest.as_posix())
    command = re.sub("[\"']", "", command)
    places = {"HOME": Path.home(), "USERPROFILE": Path.home()}
    places.update({name: Path(os.environ[name]) for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME") if os.environ.get(name)})
    if ON_WINDOWS:
        command, here = (text.replace("\\", "/").casefold() for text in (command, here))
        command = re.sub(r"(?<![\w./~:-])/([a-z])/", r"\1:/", command)  # Git Bash writes C:/ as /c/.

    def written_out(match):
        name = (match[1] or match[2] or "HOME").upper()
        if name not in places:
            return match[0]
        path = re.sub("[\"']", "", places[name].as_posix())
        return path.casefold() if ON_WINDOWS else path
    # ~name and $HOMES are something else, so a slash has to follow.
    command = re.sub(r"(?<![\w./~-])(?:~|\$\{?(?:env:)?(\w+)\}?|%(\w+)%)(?=/)", written_out, command, flags=re.IGNORECASE)
    if re.search(r"(?<![\w./~-])" + re.escape(here) + "/", command):
        return True
    # Antigravity needs an unquoted path, so its profile may be spelled with 8.3 names.
    return ON_WINDOWS and any(Path(match[0]).resolve() == dest.resolve() for match in
                              re.finditer(r"(?<![\w./~-])[a-z]:/\S*?/" + re.escape(NAME) + "(?=/)", command))


def still_named(table, cfg):
    """A line about hooks that name this package and are not ours to remove: another copy, or a spelling we cannot follow."""
    left = sum(re.search(re.escape(NAME) + r"[\\/]", json.dumps(handler)) is not None for _, _, handler in handlers(table))
    return [f"{count(left, 'other hook')} in {display_path(cfg)} still {'names' if left == 1 else 'name'} {NAME}. "
            "Check by hand whether you still need it."] if left else []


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


def add_owned(table, owned, where):
    for event, rows in owned.items():
        current = table.setdefault(event, [])
        if not isinstance(current, list):
            raise InstallError(f'{where}: "{event}" must be a list of hooks. Correct it, then run this again.')
        current.extend(copy.deepcopy(rows))


def codex_features():
    """The [features] table of Codex's own settings. Codex itself reports a file that it cannot read."""
    import tomllib  # New in Python 3.11, and an older Python has to get as far as our message about its version.
    try:
        settings = tomllib.loads((location("codex").parent / "config.toml").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        settings = {}
    features = settings.get("features")
    return features if isinstance(features, dict) else {}


def switched_off(config, host):
    """The reason and the fix if a setting keeps the registered hook from running."""
    where = display_path(location(host))
    if host == "claude" and config.get("disableAllHooks") is True:
        setting = '"disableAllHooks"'
    elif host == "codex":
        features = codex_features()
        name = "hooks" if "hooks" in features else "codex_hooks"  # The old name still works, and the new one wins.
        if features.get(name) is not False:
            return None
        setting, where = f'"{name}" under "[features]"', display_path(location(host).with_name("config.toml"))
    elif host == "antigravity" and registrations(config, host).get("enabled") is False:
        setting = f'"enabled" under "{NAME}"'
    else:
        return None
    return (f"The hook is switched off by {setting} in {where}. Commands are not checked.",
            f"Remove {setting} from {where}, then start a new session.")


def load_state(dest, host, action="install"):
    if not dest.exists() and not dest.is_symlink():
        return None
    where = display_path(dest)
    if dest.is_symlink() or not dest.is_dir() or not (dest / MARKER).is_file():
        raise InstallError(f"An unowned or linked installation directory is present: {where}. "
                           "Move it away, then run this again.")
    try:
        state = read_object((dest / MARKER).read_bytes())
    except InstallError:
        state = {}  # Nobody can repair this file by hand, so its line and column would not help.
    shape = {"entries": dict, "files": dict, "python": str, "config_before": bool, "table_before": bool,
             "events_before": list}
    if (state.get("format") != 1 or state.get("host") != host
            or not all(isinstance(state.get(key), kind) for key, kind in shape.items())):
        raise InstallError(f"The installation record {where}/{MARKER} is damaged or from an unknown version. "
                           + replace_advice(dest, host, action))
    return state


def replace_advice(dest, host, action):
    return (f"Save anything you added to {display_path(dest)}, delete that directory, "
            f"then run: {install_command(host, action)}")


def check_files(dest, state, host, action="install"):
    """Refuse files that were added or edited since the installation. Return the missing ones."""
    permitted = set(state["files"]) | {MARKER}
    expected_dirs = {p.parent for p in map(Path, permitted)} - {Path(".")}
    found = set()
    for path in dest.rglob("*"):
        rel = path.relative_to(dest)
        if path.is_symlink() or (path.is_dir() and rel not in expected_dirs):
            raise InstallError(f"Installation contains an unexpected directory or link: {rel.as_posix()}. "
                               + replace_advice(dest, host, action))
        if path.is_file() and path.name.lower() not in LITTER:
            found.add(rel.as_posix())
    if found - permitted:
        raise InstallError(f"Installed file set has changed: {', '.join(sorted(found ^ permitted))}. "
                           + replace_advice(dest, host, action))
    edited = [name for name in state["files"] if name in found
              and digest((dest / name).read_bytes()) != state["files"][name]]
    if edited:
        raise InstallError(f"Installed file contents have changed: {', '.join(edited)}. "
                           + replace_advice(dest, host, action))
    return sorted(permitted - found)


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
        old = load_state(dest, host, action)
        lost = check_files(dest, old, host, action) if old else []
        key = NAME if host == "antigravity" else "hooks"
        had_table = key in config
        table = registrations(config, host)
        removed = remove_ours(table, dest)
        edited, missing = compare(removed, old["entries"] if old else {})
        others = still_named(table, cfg)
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
            add_owned(table, entries, display_path(cfg))
            drop_emptied(table, events, events_before)  # An older version may have used an event this one does not.
            same_registration = old and old["entries"] == entries and not edited and not missing
            off = switched_off(config, host)
            off = [f"Warning: {off[0]} The installer does not change that setting."] if off else []
            if new == old and same_registration and not lost:
                return [*messages, f"Already up to date (version {new['version']}).", *off]
            if lost:
                messages.append(f"Restored {count(len(lost), 'missing file')}.")
            if old and edited:
                messages.append(f"Replaced {count(edited, 'edited registration')} in {display_path(cfg)}.")
            elif old and missing:
                messages.append(f"Restored {count(missing, 'missing registration')} in {display_path(cfg)}.")
            messages.append(f"Installed version {new['version']}.")
            messages.extend((*next_steps(host, same_registration), *off, *others))
        elif not old and not removed:
            return ["Nothing was installed.", *others]
        elif old and removed:
            messages.append(f"Removed {count(len(removed), 'registration')}" +
                            (f", {edited} of them edited since installation." if edited else "."))
        elif old:
            messages.append(f"No registration of this installation was left in {display_path(cfg)}. Removed the installed files.")
        if action == "uninstall":
            messages.extend((*others, "Next: start a new session. One that is still open can keep calling the removed hook."))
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
            # Half of a surrogate pair has no UTF-8 form. Python's escape for it is also the JSON escape.
            replacement.write_bytes(raw if unchanged else json_bytes(config, "backslashreplace"))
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
    start = f"{PYTHON} tools/verify_session.py start --host {result['host']}"
    if probe is None:
        steps.append(f"Host probes unrecorded. Get three lines to paste into a new session: {start}")
        return
    probe = probe if isinstance(probe, dict) else {}
    try:
        result["last_probe_version"] = version_string(probe.get("version"))
        datetime.strptime(probe.get("utc"), PROBE_TIME_FORMAT)
        result["last_probe_utc"] = probe["utc"]
    except (TypeError, ValueError, argparse.ArgumentTypeError):
        result["host_probe"] = "stale"
        steps.append(f"Incomplete or legacy probe receipt. Repeat the manual host probes: {start}")
        return
    if result["host_version"]:
        result["version_drift"] = result["host_version"] != probe["version"]
    if (result["version_drift"] or result["files_sha256"] != probe.get("files")
            or result["declarations_sha256"] != probe.get("declarations")):
        result["host_probe"] = "stale"
        steps.append(f"Host version, files or declaration changed or missing. Repeat the manual host probes: {start}")
    elif result["synthetic"] != "passed" or result["version_source"] != "operator-running-host":
        result["host_probe"] = "unverified"
    else:
        result["host_probe"] = "operator-recorded"


def unproved(host, directory):
    """A line for someone who records a probe although the last test in this directory did not pass."""
    probe = runpy.run_path(str(ROOT / "scripts/session_probe.py"))
    path = probe["flag"](directory, host)
    try:
        session = probe["read_session"](path)
    except (OSError, ValueError):
        return []
    labels = [row[0] for row in probe["results"](path, session[0])] if session else []
    return [f"Recorded as you said, but the last session test shows {', '.join(labels)} for its three lines, not three times "
            f"PASS. Repeat it: {PYTHON} tools/verify_session.py start --host {host}"] if set(labels) - {"PASS"} else []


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
            lost = check_files(dest, state, host)
        except InstallError as exc:
            return "changed", str(exc), None, state
        if lost:
            return "changed", f"Installed files are missing: {', '.join(lost)}.", install, state
        edited, missing = compare(removed, state["entries"])
        if edited or missing:
            return ("changed", f"The registration in {display_path(cfg)} differs from the installed one: "
                    f"{edited} edited, {missing} missing.", install, state)
        python = Path(state["python"])
        if not python.is_file():
            return ("missing-python", "The Python this hook was installed with is missing: "
                    f"{display_path(python, full=True)}. "
                    "Commands are not checked.", f"{install}  (with a working Python 3.11 or newer)", state)
        files, expected = installed_files(host, dest, python)
        if state["entries"] != expected or state["files"] != {name: digest(data) for name, data in files.items()}:
            version = installed_version(dest, state)
            return ("other-version", f"The installed {f'version {version}' if version else 'version, from before 0.4.0,'} "
                    f"differs from this package ({package_version()}).", install, state)
        off = switched_off(config, host)
        return ("disabled", *off, state) if off else ("registered", None, None, state)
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
    if host == "antigravity" and ON_WINDOWS:
        limits.append("The running host's cmd dispatch mode is unmeasured. Synthetic probes cover raw and argument-list dispatch.")
    if host != "claude" and not ON_WINDOWS:
        limits.append("POSIX host shell selection is unmeasured. Routing uses Bash.")
    if status == "registered":
        python = Path(state["python"])
        try:
            shown = subprocess.run([str(python), "-I", "-X", "utf8", "-B", "--version"],
                                   capture_output=True, check=True, timeout=5)
            shown = (shown.stdout or shown.stderr).decode("ascii").strip()
            result["python"] = {"executable": display_path(python, full=True), "version": shown}
            major_minor = re.match(r"Python (\d+)\.(\d+)", shown)
            if not major_minor or tuple(map(int, major_minor.groups())) < MIN_PYTHON:
                return finish("Registered interpreter: " + PYTHON_REQUIREMENT, install_command(host))
            print("Testing the installed hook. This can take a minute on a slow PC.", file=sys.stderr, flush=True)
            if synthetic(host, state["entries"], dest):
                result["synthetic"] = "passed"
            else:
                reason, fix = "The installed hook gave a wrong answer to a test command.", install_command(host)
        except subprocess.TimeoutExpired as exc:
            reason, fix = explain(exc), install_command(host, "doctor")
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
    if host == "codex" and result["host_probe"] not in ("operator-recorded", "unverified"):  # A recorded probe ran trusted hooks.
        steps.insert(0, "Trust review required after registration or a declaration change. Open /hooks in the CLI "
                        "or Settings > Hooks in the desktop app, then probe the running session.")
    if record:
        steps.extend(unproved(host, dest.parent))
    if not selected_version:
        purpose, action = "When all three lines pass, record them", "record-probe"
        if result["host_probe"] == "unverified":  # A probe of this very installation is on record.
            purpose, action = "Compare it with the recorded one", "doctor"
        steps.append(("On-disk version only." if version else "Running host version unknown.")
                     + f" {purpose}: {install_command(host, action)} --host-version VERSION")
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


def statistics_advice(activity, directory, host, reset):
    """Name the counter file that cannot be read."""
    path = activity["database"](directory, host)
    try:
        activity["plain"](directory, host)
    except Exception:
        path = path.with_suffix(".plain")
    return (f"{'Nothing was reset. ' if reset else ''}The counters in {display_path(path)} cannot be read. Close the "
            "host and run this again. If that does not help, delete the file. Counting then starts again at zero.")


def report(host, as_json, reset=False):
    activity = runpy.run_path(str(ROOT / "scripts/activity.py"))
    switches = [name for name in (activity["DISABLE"], "BACKTICK_CHECK_SYNTHETIC") if os.environ.get(name) == "1"]
    rows = []
    for name in ([host] if host else PAYLOADS):
        status, reason, fix, state = diagnose(name)
        row = {"host": name, "registration": status, "version": None, "reason": reason, "fix": fix}
        directory = None
        try:
            directory = location(name).parent
            if state:
                row["version"] = installed_version(directory / NAME, state)
            row.update(activity["totals"](directory, name, reset=reset))
            row["stats"] = "disabled" if switches else "local"
        except Exception:
            row["stats"] = "unavailable"
            if directory:
                row["stats_reason"] = statistics_advice(activity, directory, name, reset)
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
            notes = []
            if row["reason"] and row["registration"] != "not-installed":
                notes.append(f"{row['host']}: {row['reason']}")
                if row["fix"]:
                    notes.append(f"  Fix: {row['fix']}")
            if "stats_reason" in row:
                notes.append(f"{row['host']}: {row['stats_reason']}")
            for note in notes:
                print(textwrap.fill(note, 100, subsequent_indent="  ", break_on_hyphens=False))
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
