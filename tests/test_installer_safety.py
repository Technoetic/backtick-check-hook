"""Fault, tamper and round-trip tests that run install.change in this process on a temporary home."""
from contextlib import contextmanager
import copy
import errno
import hashlib
import importlib.util
import itertools
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from isolated_home import INSTALLER


NAME = "backtick-check-hook"
SPEC = importlib.util.spec_from_file_location("installer_under_test", INSTALLER)
install = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(install)

# (name, action, settings before the first install: True, False or "removed" later, an older version is installed)
SCENARIOS = (
    ("first install", "install", True, False),
    ("first install without settings", "install", False, False),
    ("upgrade", "install", True, True),
    ("upgrade without settings", "install", False, True),
    ("uninstall", "uninstall", True, True),
    ("uninstall of settings the installer created", "uninstall", False, True),
    ("uninstall after the settings were removed", "uninstall", "removed", True),
)


def standard(obj):
    """The two-space format that the README promises to keep byte for byte."""
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def reformatted(raw):
    """The same values in a format the installer never writes, so any rewrite shows."""
    return json.dumps(json.loads(raw), indent=4).replace("\n", "\r\n").encode("utf-8")


def with_command(value, command):
    if isinstance(value, dict):
        return {k: command if k == "command" else with_command(v, command) for k, v in value.items()}
    return [with_command(item, command) for item in value] if isinstance(value, list) else value


def tree(directory):
    """Every path below a directory with its bytes, or None when the directory is absent."""
    if not directory.exists():
        return None
    return {path.relative_to(directory).as_posix(): path.read_bytes() if path.is_file() else "directory"
            for path in directory.rglob("*")}


class InstallerSafety:
    host = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="safety-")
        self.addCleanup(tmp.cleanup)
        # Resolve once: the runner's temporary directory can be a link or an 8.3 name.
        self.root = Path(tmp.name).resolve()
        self.homes = itertools.count()
        self.enter_new_home()

    def enter_new_home(self):
        home = self.root / f"home{next(self.homes)}"
        temp = home / "temp"
        temp.mkdir(parents=True)
        env = {"HOME": home, "USERPROFILE": home, "CLAUDE_CONFIG_DIR": home / ".claude",
               "CODEX_HOME": home / ".codex", "APPDATA": home / "roaming", "LOCALAPPDATA": home / "local",
               "TEMP": temp, "TMP": temp, "TMPDIR": temp}
        for patch in (mock.patch.dict(os.environ, {k: str(v) for k, v in env.items()}),
                      mock.patch.object(Path, "home", return_value=home)):
            patch.start()
            self.addCleanup(patch.stop)
        self.settings = install.location(self.host)
        self.assertTrue(self.settings.is_relative_to(home), "the test must not reach the real settings")
        self.package = self.settings.parent / NAME
        self.lock = self.settings.parent / f".{NAME}.lock"
        if self.host == "antigravity" and os.name == "nt":
            for path in (home, Path(sys.executable).resolve()):
                try:
                    install.unquoted_windows_path(path)
                except install.InstallError:
                    self.skipTest("Antigravity needs a path without spaces, or a drive with 8.3 names")

    # Fixtures

    def change(self, action):
        install.change(self.host, action)

    def write(self, raw):
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_bytes(raw)

    def read(self):
        return self.settings.read_bytes() if self.settings.exists() else None

    def state(self):
        return json.loads((self.package / "state.json").read_bytes())

    def table(self, config):
        return config[NAME if self.host == "antigravity" else "hooks"]

    def foreign(self, entries):
        """Unrelated settings, with an unrelated hook under every event and matcher of this package."""
        hooks = {event: with_command(groups, "echo unrelated") for event, groups in entries.items()}
        hooks["OtherEvent"] = [{"matcher": "Other", "hooks": [{"type": "command", "command": "echo other"}]}]
        if self.host == "antigravity":
            return {"other-hook": hooks, "설정": [1.5, None, True]}
        return {"model": "sample", "hooks": hooks, "설정": {"nested": [1.5, None, True], "empty": {}}}

    def registered(self):
        """The entries this version registers, read from an installation that is removed again."""
        self.change("install")
        entries = self.state()["entries"]
        self.change("uninstall")
        self.assertTrue(entries)
        return entries

    def make_older(self):
        """Turn the installation into one that another version would have written."""
        state, config = self.state(), json.loads(self.read())
        file = self.package / "scripts/hook_runtime.py"
        file.write_bytes(file.read_bytes() + b"# older\n")
        state["files"]["scripts/hook_runtime.py"] = hashlib.sha256(file.read_bytes()).hexdigest()
        obsolete = self.package / "scripts/obsolete.py"
        obsolete.write_bytes(b"# obsolete\n")
        state["files"]["scripts/obsolete.py"] = hashlib.sha256(obsolete.read_bytes()).hexdigest()
        command = f'echo older "{file.as_posix()}"'  # The installer knows its handlers by this path.
        for event, groups in state["entries"].items():
            rows = self.table(config)[event]
            for group in groups:
                older = with_command(group, command)
                rows[rows.index(group)] = older
                groups[groups.index(group)] = copy.deepcopy(older)
        # The other version also used an event that this one leaves alone.
        extra = with_command(next(iter(state["entries"].values())), command)
        state["entries"]["ObsoleteEvent"] = extra
        self.table(config)["ObsoleteEvent"] = copy.deepcopy(extra)
        (self.package / "state.json").write_bytes(standard(state))
        self.write(standard(config))

    def prepare(self, has_settings, installed):
        if has_settings:
            self.write(standard(self.foreign(self.registered())))
        if installed:
            self.change("install")
            self.make_older()
        if has_settings == "removed":
            self.settings.unlink()
        elif self.read() is not None:
            self.write(reformatted(self.read()))

    @contextmanager
    def scenario(self, name, action, has_settings, installed):
        with self.subTest(name):
            self.enter_new_home()
            self.prepare(has_settings, installed)
            yield action

    def assert_unchanged(self, package, settings):
        self.assertEqual(self.read(), settings)
        self.assertEqual(tree(self.package), package)

    def assert_no_leftovers(self):
        if self.settings.parent.exists():
            self.assertEqual([p.name for p in self.settings.parent.iterdir() if p.name.startswith("." + NAME)], [])

    def assert_refused(self, action):
        before = tree(self.settings.parent)
        with self.assertRaises(install.InstallError):
            self.change(action)
        self.assertEqual(tree(self.settings.parent), before)

    # Failures while files are being replaced

    @contextmanager
    def failing_call(self, number, error):
        """Fail one os.replace call or one removal of the settings file, then behave normally."""
        real_replace, real_unlink = os.replace, os.unlink
        calls = []

        def step(path):
            calls.append(Path(path))
            if len(calls) == number:
                raise error

        def replace(source, target, **options):
            step(target)
            return real_replace(source, target, **options)

        def unlink(path, *args, **options):
            if Path(path) == self.settings:
                step(path)
            return real_unlink(path, *args, **options)

        with mock.patch.object(os, "replace", replace), mock.patch.object(os, "unlink", unlink):
            yield calls

    def test_every_failed_replacement_restores_the_installation_and_settings(self):
        for case in SCENARIOS:
            with self.scenario(*case) as action:
                package, settings = tree(self.package), self.read()
                for number in itertools.count(1):
                    for error in (OSError(errno.EIO, "injected"), KeyboardInterrupt()):
                        with self.failing_call(number, error) as calls:
                            try:
                                self.change(action)
                            except (OSError, KeyboardInterrupt, install.InstallError):
                                failed = True
                            else:
                                failed = False
                        self.assertEqual(failed, len(calls) >= number, "a failed replacement must be reported")
                        if not failed:
                            break
                        self.assert_unchanged(package, settings)
                        self.assert_no_leftovers()
                    if not failed:
                        break
                # The old directory, the new directory and the settings are separate steps.
                self.assertGreaterEqual(len(calls), 3 if case[3] and action == "install" else 2)
                self.assertIn(self.settings, calls)
                self.assertEqual(self.package.exists(), action == "install")
                self.assertEqual(self.settings.exists(), action == "install" or case[2] is True)
                self.assert_no_leftovers()

    # The lock

    def test_an_existing_lock_is_respected_and_kept(self):
        for case in SCENARIOS:
            with self.scenario(*case) as action:
                self.settings.parent.mkdir(parents=True, exist_ok=True)
                self.lock.write_bytes(b"other installer")
                self.assert_refused(action)
                self.lock.unlink()
                self.change(action)
                self.assert_no_leftovers()

    # Settings that change while the installer runs

    @contextmanager
    def edit_while_writing(self, edit):
        """Run edit after the settings were read, when the temporary directory is created."""
        real_mkdtemp = tempfile.mkdtemp
        locked = []

        def mkdtemp(*args, **options):
            locked.append(self.lock.is_file())
            edit()
            return real_mkdtemp(*args, **options)

        with mock.patch.object(tempfile, "mkdtemp", mkdtemp):
            yield
        self.assertEqual(set(locked), {True}, "the edit must happen while the lock is held")

    def test_settings_changed_by_another_program_are_kept(self):
        for case in SCENARIOS:
            absent = case[2] == "removed" or not (case[2] or case[3])
            for changed in (b'{"changed": "elsewhere"}',) if absent else (b'{"changed": "elsewhere"}', None):
                with self.scenario(f"{case[0]}, {'edited' if changed else 'removed'}", *case[1:]) as action:
                    package = tree(self.package)
                    with self.edit_while_writing(
                            lambda: self.write(changed) if changed else self.settings.unlink(missing_ok=True)):
                        with self.assertRaises(install.InstallError):
                            self.change(action)
                    self.assert_unchanged(package, changed)
                    self.assert_no_leftovers()

    # Installed files that are not what the receipt says

    def test_changed_or_extra_files_stop_uninstall_and_upgrade(self):
        self.prepare(True, True)
        names = [name for name in tree(self.package) if (self.package / name).is_file()]
        self.assertGreater(len(names), 4)

        def refuse_both(label):
            for action in ("uninstall", "install"):
                with self.subTest(label, action=action):
                    self.assert_refused(action)

        for name in names:
            path = self.package / name
            original = path.read_bytes()
            path.write_bytes(b'{"format"' if name == "state.json" else bytes([original[0] ^ 1]) + original[1:])
            refuse_both("changed " + name)
            path.write_bytes(original)
        path = self.package / "state.json"
        original = path.read_bytes()
        path.unlink()
        refuse_both("missing state.json")
        path.write_bytes(original)
        for name in ("extra.txt", "scripts/extra.py"):
            path = self.package / name
            path.write_bytes(b"mine")
            refuse_both("extra " + name)
            path.unlink()
        extra = self.package / "extra"
        extra.mkdir()
        refuse_both("extra directory")
        extra.rmdir()
        self.change("uninstall")
        self.assertFalse(self.package.exists())

    def test_missing_files_stop_neither_repair_nor_uninstall(self):
        config = self.foreign(self.registered())
        self.write(standard(config))
        self.change("install")
        package, settings = tree(self.package), self.read()
        names = [name for name in package if (self.package / name).is_file() and name != "state.json"]
        for name in names:
            with self.subTest(name):
                (self.package / name).unlink()
                self.change("install")
                self.assert_unchanged(package, settings)
        for name in names:
            (self.package / name).unlink()
        self.change("uninstall")
        self.assertFalse(self.package.exists())
        self.assertEqual(self.read(), standard(config))

    def test_files_that_a_file_manager_leaves_are_ignored(self):
        for action in ("install", "uninstall"):
            with self.subTest(action=action):
                self.change("install")
                for name in (".DS_Store", "scripts/Thumbs.db", "scripts/desktop.ini"):
                    (self.package / name).write_bytes(b"icons")
                self.change(action)
                self.assertEqual(self.package.exists(), action == "install")

    def test_a_directory_of_another_owner_is_not_replaced(self):
        self.package.mkdir(parents=True)
        (self.package / "notes.txt").write_bytes(b"mine")
        for action in ("install", "uninstall"):
            with self.subTest(action=action):
                self.assert_refused(action)

    def test_an_unknown_receipt_is_refused(self):
        self.change("install")
        for key, value in (("host", "other"), ("format", 999)):
            state = self.state()
            (self.package / "state.json").write_bytes(standard({**state, key: value}))
            for action in ("install", "uninstall"):
                with self.subTest(key, action=action):
                    self.assert_refused(action)
            (self.package / "state.json").write_bytes(standard(state))
        self.change("uninstall")

    # Reading the settings

    def test_settings_with_a_byte_order_mark_are_read(self):
        config = self.foreign(self.registered())
        self.write(b"\xef\xbb\xbf" + standard(config))
        self.change("install")
        self.assertTrue(self.package.is_dir())
        self.write(b"\xef\xbb\xbf" + self.read())
        self.change("uninstall")
        self.assertEqual(json.loads(self.read().decode("utf-8-sig")), config)

    def test_ambiguous_or_non_finite_json_is_refused_unchanged(self):
        members = (b'"a": 1, "a": 2', b'"a": {"b": [{"c": 1, "c": 1}]}', b'"a": NaN', b'"a": [Infinity]',
                   b'"a": -Infinity', b'"a": 1e999')
        self.write(b"{}")
        for state in ("not installed", "installed"):
            if state == "installed":
                self.change("install")
            valid = self.read().strip()
            separator = b", " if json.loads(valid) else b""
            for member in members:
                self.write(b"{" + member + separator + valid[1:])
                for action in ("install", "uninstall"):
                    with self.subTest(state, member=member, action=action):
                        self.assert_refused(action)
            self.write(valid)

    # Unrelated settings and the bookkeeping of what existed before

    def round_trip(self, older):
        before = self.read()
        self.change("install")
        installed = self.read()
        self.change("install")
        self.assertEqual(self.read(), installed)
        if older:
            self.make_older()
            self.change("install")
            self.assertEqual(self.read(), installed)
        config = json.loads(installed)
        for event, groups in self.state()["entries"].items():
            for group in groups:
                self.assertEqual(self.table(config)[event].count(group), 1)
        self.change("uninstall")
        self.assertEqual(self.read(), before)
        self.assertFalse(self.package.exists())
        self.assert_no_leftovers()
        return config

    def test_unrelated_hooks_and_settings_survive_byte_for_byte(self):
        config = self.foreign(self.registered())
        self.write(standard(config))
        for older in (False, True):
            with self.subTest(older=older):
                installed = self.round_trip(older)
                if self.host == "antigravity":
                    del installed[NAME]
                else:
                    self.assertEqual(list(installed), list(config))
                    for event, rows in config["hooks"].items():
                        self.assertEqual(installed["hooks"][event][:len(rows)], rows)
                        installed["hooks"][event] = rows
                self.assertEqual(installed, config)

    def test_uninstall_removes_only_what_the_installation_created(self):
        entries = self.registered()
        self.assertFalse(self.settings.exists())
        cases = {"no file": None, "empty object": {}, "no hook table": {"model": "sample"}}
        if self.host != "antigravity":
            cases["empty hook table"] = {"hooks": {}}
            cases["another event"] = {"hooks": {"OtherEvent": []}}
            cases["every event empty"] = {"hooks": {event: [] for event in entries}}
            for event in entries:
                cases["only " + event + " empty"] = {"hooks": {event: []}}
        for name, config in cases.items():
            for older in (False, True):
                with self.subTest(name, older=older):
                    self.enter_new_home()
                    if config is not None:
                        self.write(standard(config))
                    self.round_trip(older)

    def test_settings_added_after_installation_survive_uninstall(self):
        self.change("install")
        config = json.loads(self.read())
        config["model"] = "sample"
        kept = {"model": "sample"}
        if self.host != "antigravity":
            mine = {"type": "command", "command": "echo mine"}
            event, groups = next(iter(self.state()["entries"].items()))
            row = self.table(config)[event][self.table(config)[event].index(groups[0])]
            row["hooks"].append(mine)
            kept["hooks"] = {event: [{**groups[0], "hooks": [mine]}]}
        self.write(standard(config))
        self.change("uninstall")
        self.assertEqual(json.loads(self.read()), kept)
        self.assertFalse(self.package.exists())

    def test_uninstall_without_an_installation_changes_nothing(self):
        self.change("uninstall")
        self.assertFalse(self.settings.parent.exists())
        self.write(b'{"model":1}')
        self.change("uninstall")
        self.assertEqual(tree(self.settings.parent), {self.settings.name: b'{"model":1}'})


class ClaudeSafetyTests(InstallerSafety, unittest.TestCase):
    host = "claude"


class CodexSafetyTests(InstallerSafety, unittest.TestCase):
    host = "codex"


class AntigravitySafetyTests(InstallerSafety, unittest.TestCase):
    host = "antigravity"

    def test_a_hook_table_with_the_same_name_is_not_taken_over(self):
        self.write(standard({NAME: {"PreToolUse": []}}))
        self.assert_refused("install")


if __name__ == "__main__":
    unittest.main()
