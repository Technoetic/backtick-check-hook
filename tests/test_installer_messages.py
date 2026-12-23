"""What the installer tells the user, and which registrations it treats as its own."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock

from isolated_home import INSTALLER, REPO, IsolatedHome, dispatch, has_short_name

HOSTS = ("claude", "codex", "antigravity")
PYTHON = "python" if os.name == "nt" else "python3"
FOREIGN = {"matcher": "OtherTool", "hooks": [{"type": "command", "command": "echo foreign", "timeout": 5}]}
VERSION = json.loads((REPO / ".claude-plugin/plugin.json").read_bytes())["version"]


class InstallerCase(unittest.TestCase):
    """Run the installer in this process, with every user directory redirected."""

    def setUp(self):
        self.h = IsolatedHome(self)
        self.enterContext(mock.patch.dict(os.environ, self.h.env, clear=True))
        spec = importlib.util.spec_from_file_location("installer_under_test", INSTALLER)
        self.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.installer)

    def run_cli(self, action, *options, code=0):
        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.object(sys, "argv", ["install.py", action, *options]),
              redirect_stdout(out), redirect_stderr(err)):
            result = self.installer.main()
        self.assertEqual(result, code, (out.getvalue(), err.getvalue()))
        self.assertNotIn(str(self.h.home), out.getvalue() + err.getvalue())
        return out.getvalue() if "--json" in options else out.getvalue() + err.getvalue()

    def need_host(self, host):
        if host == "antigravity" and os.name == "nt" and not has_short_name(self.h.home):
            self.skipTest("Antigravity needs an 8.3 short name for this test profile, and its drive has none")

    def install(self, host, **options):
        self.need_host(host)
        return self.run_cli("install", "--host", host, **options)

    def write(self, host, config):
        path = self.h.configs[host]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(config if isinstance(config, bytes) else json.dumps(config, ensure_ascii=False).encode())
        return path

    def table(self, config, host):
        return config["backtick-check-hook" if host == "antigravity" else "hooks"]

    def receipt(self, host):
        return self.h.package(host) / "state.json"

    def status(self, host):
        row, = json.loads(self.run_cli("report", "--host", host, "--json"))
        return row

    def fake_python(self):
        """An interpreter that only has to exist. No test in this class starts it."""
        python = self.h.root / "py" / ("python.exe" if os.name == "nt" else "python3")
        python.parent.mkdir(exist_ok=True)
        python.write_bytes(b"")
        python.chmod(0o755)
        self.enterContext(mock.patch.object(self.installer, "pinned_python", lambda: (python, [])))
        return python


class InterpreterTests(InstallerCase):
    def test_virtual_environment_registers_its_base_python(self):
        venv = self.h.root / "project venv"
        created = self.h.run([sys.executable, "-I", "-B", "-m", "venv", "--without-pip", str(venv)])
        self.assertEqual(created.returncode, 0, created.stderr)
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        result = self.h.run([str(python), "-I", "-X", "utf8", "-B", str(INSTALLER), "install", "--host", "codex"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"virtual environment. Registered its base Python instead", result.stdout)
        shutil.rmtree(venv)
        pinned = Path(json.loads(self.receipt("codex").read_bytes())["python"])
        self.assertTrue(pinned.samefile(sys._base_executable))
        self.assertIn(str(pinned).encode(), result.stdout)  # Outside the home, so in full.
        self.assertEqual(self.status("codex")["registration"], "registered")

    def test_unverified_base_python_is_refused_before_writing(self):
        script = self.h.root / "not-python.txt"
        script.write_text("text", encoding="ascii")
        for base in (None, "", "python", str(self.h.root / "absent/python.exe"), str(script)):
            with (self.subTest(base=base), mock.patch.object(sys, "prefix", str(self.h.root)),
                  mock.patch.object(sys, "_base_executable", base)):
                message = self.run_cli("install", "--host", "codex", code=1)
                self.assertIn("regular Python 3.11 or newer that is not a virtual environment", message)
                self.assertFalse(self.h.configs["codex"].exists())

    def test_base_that_is_itself_unsuitable_is_refused(self):
        reply = mock.Mock(stdout=b"False\n")
        with (mock.patch.object(sys, "prefix", str(self.h.root)),
              mock.patch.object(self.installer.subprocess, "run", return_value=reply)):
            self.assertIsNone(self.installer.verified_base_python())
            reply.stdout = b"True\r\n"
            self.assertEqual(self.installer.verified_base_python(), sys._base_executable)

    def test_only_a_removable_conda_environment_is_mentioned(self):
        root = self.h.root / "envs/sample-env"
        (root / "conda-meta").mkdir(parents=True)
        with mock.patch.object(sys, "prefix", str(root)), mock.patch.object(sys, "base_prefix", str(root)):
            self.assertIn("conda environment sample-env", self.install("codex"))
            (root / "condabin").mkdir()
            self.assertNotIn("conda", self.install("codex"))


class SessionNoticeTests(InstallerCase):
    def outputs(self, host):
        rows = self.table(self.h.config(host), host)["SessionStart"]
        self.assertEqual(len(rows), 1)
        if host == "codex":
            self.assertEqual(rows[0]["matcher"], "startup|resume")
            handler, = rows[0]["hooks"]
        else:
            handler, = rows
            self.assertNotIn('"', handler["command"] if os.name == "nt" else "")
        self.assertEqual((handler["type"], handler["timeout"]), ("command", 30))
        for argv in dispatch(host, handler["command"]):
            result = self.h.run(argv, b'{"hookEventName":"SessionStart","source":"startup"}')
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            yield result.stdout

    def assert_notice(self, host, output):
        text = output.decode("utf-8")
        if host == "codex":
            # Codex discards plain text that begins like JSON as an invalid reply.
            self.assertNotIn(text[0], "[{")
        else:
            step, = json.loads(text)["injectSteps"]
            text = step["systemMessage"]["systemMessage"]
        self.assertEqual(len(text.strip().splitlines()), 2)
        for expected in ("is OFF for " + host, "missing", f'"{PYTHON} install.py install --host {host}"',
                         "download the release ZIP again", "백틱 검사가 꺼져", "릴리스 ZIP을 다시 받으면"):
            self.assertIn(expected, text)

    def test_notice_appears_only_when_python_or_a_needed_script_is_missing(self):
        python = self.fake_python()
        checker = "ps_publish_guard.py" if os.name == "nt" else "bash_quote_guard.py"
        for host, scripts in (("codex", ("hook_runtime.py", checker)),
                              ("antigravity", ("antigravity_backtick_guard.py", "hook_runtime.py", checker))):
            with self.subTest(host=host):
                python.write_bytes(b"")
                python.chmod(0o755)
                self.install(host)
                for output in self.outputs(host):
                    self.assertEqual(output, b"")
                python.unlink()
                for output in self.outputs(host):
                    self.assert_notice(host, output)
                self.assertEqual(self.status(host)["registration"], "missing-python")
                python.write_bytes(b"")
                python.chmod(0o755)
                for script in scripts:
                    (self.h.package(host) / "scripts" / script).unlink()
                    self.assert_notice(host, next(self.outputs(host)))
                    self.assertIn(script, self.status(host)["reason"])
                    self.assertIn("Restored 1 missing file.", self.install(host))  # As the notice says.
                self.assertEqual(next(self.outputs(host)), b"")

    @unittest.skipUnless(os.name == "nt", "Windows interpreter path without a short name")
    def test_notice_with_a_quoted_interpreter(self):
        python = self.fake_python()
        safe = self.installer.unquoted_windows_path

        def no_short_name(path, *advice):
            if path == python:
                raise self.installer.InstallError("simulated")
            return safe(path, *advice)
        with mock.patch.object(self.installer, "unquoted_windows_path", no_short_name):
            self.install("codex")
        self.assertEqual(list(self.outputs("codex")), [b"", b""])
        adapter = self.h.package("codex") / "scripts/codex_ps_publish_hook.ps1"
        kept = adapter.read_bytes()
        adapter.unlink()
        self.assert_notice("codex", next(self.outputs("codex")))
        adapter.write_bytes(kept)
        python.unlink()
        for output in self.outputs("codex"):
            self.assert_notice("codex", output)

    def test_hosts_wait_longer_than_the_checker(self):
        spec = importlib.util.spec_from_file_location("runtime_under_test", REPO / "scripts/hook_runtime.py")
        runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runtime)
        for host in ("codex", "antigravity"):
            with self.subTest(host=host):
                self.install(host)
                group, = self.table(self.h.config(host), host)["PreToolUse"]
                self.assertEqual(group["hooks"][0]["timeout"], 30)
                self.assertLess(runtime.TIMEOUT, group["hooks"][0]["timeout"])


class NextStepTests(InstallerCase):
    def age(self, host):
        """Make the installation look like one from another version, with a valid receipt."""
        script = self.h.package(host) / "scripts/activity.py"
        script.write_bytes(b"# another version\n")
        state = json.loads(self.receipt(host).read_bytes())
        state["files"]["scripts/activity.py"] = hashlib.sha256(script.read_bytes()).hexdigest()
        state["version"] = "0.0.1"
        self.receipt(host).write_text(json.dumps(state), encoding="utf-8")

    def test_install_says_what_to_do_next(self):
        for host in HOSTS:
            with self.subTest(host=host):
                first = self.install(host)
                self.assertIn("Installed version " + VERSION, first)
                self.assertIn("start a new session", first)
                self.assertEqual("/hooks" in first and "Settings > Hooks" in first, host == "codex")
                again = self.install(host)
                self.assertIn(f"Already up to date (version {VERSION})", again)
                self.assertNotIn("Next:", again)

    def test_codex_trust_is_requested_only_for_a_new_or_changed_declaration(self):
        path = self.write("codex", {"hooks": {"PreToolUse": [FOREIGN]}})
        self.install("codex")
        # An untouched registration keeps its position and even the user's formatting.
        path.write_bytes(path.read_bytes() + b"\n\n")
        before = path.read_bytes()
        self.age("codex")
        message = self.install("codex")
        self.assertIn("earlier trust decision still applies", message)
        self.assertNotIn("/hooks", message)
        self.assertEqual(path.read_bytes(), before)
        config = self.h.config("codex")
        config["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] = 5
        self.write("codex", config)
        self.assertIn("/hooks", self.install("codex"))

    def test_upgrade_from_a_receipt_without_version_or_session_hook(self):
        for host in ("codex", "antigravity"):
            with self.subTest(host=host):
                self.write(host, {"example": True})
                self.install(host)
                current = self.h.config(host)
                config = copy.deepcopy(current)
                table = self.table(config, host)
                del table["SessionStart"]
                table["PreToolUse"][0]["hooks"][0]["timeout"] = 15
                self.write(host, config)
                state = json.loads(self.receipt(host).read_bytes())
                del state["version"]
                state["entries"] = {"PreToolUse": table["PreToolUse"]}
                for name in [name for name in state["files"] if "session_check" in name or "session_notice" in name]:
                    (self.h.package(host) / name).unlink()
                    del state["files"][name]
                self.receipt(host).write_text(json.dumps(state), encoding="utf-8")
                row = self.status(host)
                self.assertEqual((row["registration"], row["version"]), ("other-version", None))
                self.assertIn("before 0.4.0", row["reason"])
                message = self.install(host)
                self.assertNotIn("edited", message)
                self.assertEqual(self.h.config(host), current)
                self.assertEqual(json.loads(self.receipt(host).read_bytes())["version"], VERSION)
                self.run_cli("uninstall", "--host", host)
                self.assertEqual(self.h.config(host), {"example": True})

    def test_statuses_name_the_state_and_the_table_fits_100_columns(self):
        self.assertEqual(self.status("codex")["registration"], "not-installed")
        self.install("codex")
        self.assertEqual((self.status("codex")["registration"], self.status("codex")["version"]), ("registered", VERSION))
        self.age("codex")
        row = self.status("codex")
        self.assertEqual((row["registration"], row["version"]), ("other-version", "0.0.1"))
        self.assertIn("install --host codex", row["fix"])
        self.install("codex")
        config = self.h.config("codex")
        config["hooks"]["PreToolUse"][0]["matcher"] = "Bash"
        self.write("codex", config)
        self.assertEqual(self.status("codex")["registration"], "changed")
        self.assertIn("1 edited, 0 missing", self.status("codex")["reason"])
        self.install("codex")
        with (self.h.package("codex") / "scripts/activity.py").open("ab") as stream:
            stream.write(b"\n")
        self.assertEqual(self.status("codex")["registration"], "changed")
        self.assertIn("scripts/activity.py", self.status("codex")["reason"])
        self.write("claude", b"{ // note\n}")
        self.assertEqual(self.status("claude")["registration"], "check-doctor")
        self.assertIn("line 1, column 3", self.status("claude")["reason"])
        for line in self.run_cli("report").splitlines():
            self.assertLessEqual(len(line), 100, line)

    def test_version_option(self):
        self.assertEqual(self.run_cli("--version").strip(), "backtick-check-hook " + VERSION)

    def test_report_names_the_variable_that_stops_the_counters(self):
        self.assertNotIn("Statistics are off", self.run_cli("report"))
        for name in ("BACKTICK_CHECK_SYNTHETIC", "BACKTICK_CHECK_NO_STATS"):
            with self.subTest(name=name), mock.patch.dict(os.environ, {name: "1"}):
                self.assertIn(f"Statistics are off in this environment: {name}=1.", self.run_cli("report"))
                self.assertEqual(self.status("codex")["stats"], "disabled")


class DoctorTextTests(InstallerCase):
    def setUp(self):
        super().setUp()
        # The real probes run in test_installed_hooks.
        self.synthetic = self.enterContext(mock.patch.object(self.installer, "synthetic", return_value=True))

    def test_fresh_installation_reads_as_healthy(self):
        for host in HOSTS:
            with self.subTest(host=host):
                self.install(host)
                lines = self.run_cli("doctor", "--host", host).splitlines()
                self.assertTrue(lines[0].startswith(f"{host}: OK. The installed hook passed"), lines[0])
                self.assertIn("version " + VERSION, lines[0])
                self.assertEqual(lines[1], "Next steps (not problems):")
                self.assertFalse(any(line.startswith(("Reason", "Fix")) for line in lines))
                self.assertEqual(any("Trust review" in line for line in lines), host == "codex")
                # Standard error comes last here.
                self.assertEqual(lines[-1], "Testing the installed hook. This can take a minute on a slow PC.")

    def test_next_steps_name_the_command_to_run(self):
        self.install("codex")
        start, doctor = f"{PYTHON} tools/verify_session.py start --host codex", ("doctor", "--host", "codex")
        text = self.run_cli(*doctor)
        self.assertIn(start, text)
        self.assertIn(f"{PYTHON} install.py record-probe --host codex --host-version VERSION", text)
        self.run_cli("record-probe", "--host", "codex", "--host-version", "1.2.3")
        text = self.run_cli(*doctor)
        self.assertNotIn(start, text)
        self.assertNotIn("Trust review", text)  # The recorded probe ran trusted hooks.
        self.assertIn(f"{PYTHON} install.py doctor --host codex --host-version VERSION", text)
        text = self.run_cli(*doctor, "--host-version", "1.2.3")
        self.assertNotIn("VERSION", text)
        self.assertNotIn("Next steps", text)
        text = self.run_cli(*doctor, "--host-version", "1.2.4")
        self.assertIn(start, text)
        self.assertIn("Trust review", text)

    def test_recording_a_probe_after_a_test_that_did_not_pass_warns(self):
        self.install("codex")
        record = ("record-probe", "--host", "codex", "--host-version", "1.2.3")
        self.assertNotIn("last session test", self.run_cli(*record))  # No test is on file.
        flag = self.h.configs["codex"].parent / ".backtick-check-hook.codex.probe"
        nonce = "0123456789abcdef01234567"
        flag.write_bytes(f"{nonce} bash 1\n".encode())
        for outcome, shown in ((None, "MISSING, MISSING, MISSING"), ("denied", "PASS, MISSING, MISSING"),
                               ("allowed", "FAIL, MISSING, MISSING")):
            if outcome:
                flag.with_name(f"{flag.name}.{nonce}.0.{outcome}").touch()
            text = self.run_cli(*record)
            self.assertIn(f"the last session test shows {shown} for its three lines", text)
            self.assertIn("Manual probe recorded for host version 1.2.3", text)
        flag.with_name(f"{flag.name}.{nonce}.0.allowed").unlink()
        for index in (1, 2):
            flag.with_name(f"{flag.name}.{nonce}.{index}.allowed").touch()
        self.assertNotIn("last session test", self.run_cli(*record))
        flag.write_bytes(b"x" * 200)  # Not a test this package wrote.
        self.assertNotIn("last session test", self.run_cli(*record))

    def test_hook_that_a_setting_switches_off_is_a_problem(self):
        for host, key, off in (("claude", "disableAllHooks", True), ("antigravity", "enabled", False)):
            with self.subTest(host=host):
                self.install(host)
                config = self.h.config(host)
                for value in (off, not off):
                    (config if host == "claude" else self.table(config, host))[key] = value
                    before = self.write(host, config).read_bytes()
                    warned = f'Warning: The hook is switched off by "{key}"' in self.install(host)
                    self.assertEqual(self.h.configs[host].read_bytes(), before)
                    text = self.run_cli("doctor", "--host", host, code=int(value == off))
                    self.assertEqual((warned, f'Remove "{key}"' in text, self.status(host)["registration"]),
                                     (True, True, "disabled") if value == off else (False, False, "registered"))
                    for line in self.run_cli("report").splitlines():
                        self.assertLessEqual(len(line), 100, line)

    def test_codex_settings_that_switch_every_hook_off(self):
        self.install("codex")
        settings = self.h.configs["codex"].with_name("config.toml")
        for text, name in (("[features]\nhooks = false\n", "hooks"), ("\ufefffeatures.hooks = false\n", "hooks"),
                           ("[features]\ncodex_hooks = false\n", "codex_hooks"), ("[features]\nhooks = true\ncodex_hooks = false\n", None),
                           ("[features]\nhooks = true\n", None), ("[features]\nother = false\n", None), ("features = false\n", None),
                           ("model = \"x\"\n", None), ("[features\n", None), (b"\xff", None)):
            with self.subTest(text=text):
                settings.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
                self.assertEqual(self.status("codex")["registration"], "disabled" if name else "registered")
                shown = self.run_cli("doctor", "--host", "codex", code=int(name is not None))
                self.assertEqual(f'Remove "{name}" under "[features]" from ' in shown, name is not None)
                self.assertEqual(f'Warning: The hook is switched off by "{name}"' in self.install("codex"), name is not None)
        self.assertIn("config.toml", str(settings))
        settings.unlink()
        self.assertEqual(self.status("codex")["registration"], "registered")

    def test_json_keeps_the_earlier_fields(self):
        self.install("codex")
        result = json.loads(self.run_cli("doctor", "--host", "codex", "--json"))
        for field in ("host", "configuration", "synthetic", "host_probe", "host_version", "version_source",
                      "version_drift", "last_probe_version", "last_probe_utc", "trust", "warnings", "python",
                      "files_sha256", "declarations_sha256"):
            self.assertIn(field, result)
        self.assertEqual((result["registration"], result["version"]), ("registered", VERSION))
        self.assertEqual((result["problems"], result["warnings"]), ([], result["next_steps"] + result["limits"]))
        recorded = self.run_cli("record-probe", "--host", "codex", "--host-version", "1.2.3")
        self.assertIn("Manual probe recorded for host version 1.2.3", recorded)
        result = json.loads(self.run_cli("record-probe", "--host", "codex", "--host-version", "1.2.4", "--json"))
        self.assertEqual(result["last_probe_version"], "1.2.4")

    def test_problem_comes_with_its_reason_and_the_command_that_fixes_it(self):
        self.assertIn("NOT INSTALLED", self.run_cli("doctor", "--host", "codex", code=1))
        python = self.fake_python()
        self.install("codex")
        python.unlink()
        text = self.run_cli("doctor", "--host", "codex", code=1)
        self.assertIn(f"Reason: The Python this hook was installed with is missing: {python}.", text)
        self.assertEqual(self.installer.display_path(self.h.home / "py/python", full=True), "~/py/python")
        self.assertRegex(text, rf"Fix: +{PYTHON} install\.py install --host codex")
        self.assertNotIn("Next steps", text)
        python.write_bytes(b"")
        with mock.patch.object(self.installer.subprocess, "run", return_value=mock.Mock(stdout=b"Python 3.12.1")):
            self.synthetic.return_value = False
            self.assertIn("wrong answer", self.run_cli("doctor", "--host", "codex", code=1))
            self.synthetic.side_effect = self.installer.subprocess.TimeoutExpired("x", 1)
            text = self.run_cli("doctor", "--host", "codex", code=1)
            self.assertIn("did not finish in time", text)
            self.assertIn(f"{PYTHON} install.py doctor", text)


class ConfigurationErrorTests(InstallerCase):
    def test_error_names_the_place_and_the_action_but_not_the_content(self):
        cases = (
            (b'{\n  "secret": 1, // private\n  "b": 2\n}', ("line 2", "Remove the comment")),
            (b'{\n  "secret": 1,\n}', ("line ", "trailing comma")),
            (b'{"secret": [1, 2, ]}', ("line 1", "trailing comma")),
            (b'{"secret" 1}', ("line 1, column 11", "not valid JSON")),
            ('{"secret": 1}'.encode("utf-16"), ("UTF-16", "Save it as UTF-8")),
            ('{"secret": 1}'.encode("utf-16-le"), ("UTF-16", "Save it as UTF-8")),
            ('{\n"secret": "\uac00"}'.encode("cp949"), ("line 2, column 12", "not UTF-8")),
            (b'{"secret": 1, "secret": 2}', ("Duplicate JSON key",)),
            (b'["secret"]', ("expected a JSON object",)),
            (b'{"secret": 1, "hooks": null}', ('"hooks" must be a JSON object',)),
            (b'{"secret": 1, "hooks": {"PreToolUse": null}}', ('"PreToolUse" must be a list',)),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                path = self.write("codex", raw)
                message = self.run_cli("install", "--host", "codex", code=1)
                for text in ("hooks.json", *expected):
                    self.assertIn(text, message)
                self.assertNotIn("secret", message)
                self.assertNotRegex(message, r"\w+Error")
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_half_of_a_surrogate_pair_is_kept(self):
        raw = b'{"text": "\\ud83d", "\\udc00": 1}'
        path = self.write("codex", raw)
        self.install("codex")
        self.run_cli("uninstall", "--host", "codex")
        self.assertEqual(json.loads(path.read_bytes()), json.loads(raw))

    def test_refusal_ends_with_the_command_for_the_same_action(self):
        self.install("codex")
        package = self.h.package("codex")
        for name, content, expected in (("scripts/activity.py", b"# mine", "contents have changed: scripts/activity.py"),
                                        ("notes.txt", b"mine", "file set has changed: notes.txt"),
                                        ("state.json", b'{"a', "~/.codex/backtick-check-hook/state.json is damaged")):
            path = package / name
            before = path.read_bytes() if path.exists() else None
            path.write_bytes(content)
            for action in ("install", "uninstall"):
                with self.subTest(name=name, action=action):
                    message = self.run_cli(action, "--host", "codex", code=1)
                    self.assertIn(expected, message)
                    self.assertIn(f"delete that directory, then run: {PYTHON} install.py {action} --host codex", message)
            path.unlink() if before is None else path.write_bytes(before)
        shutil.rmtree(package)
        self.run_cli("uninstall", "--host", "codex")
        self.assertEqual(self.h.config("codex"), {})

    def test_unreadable_counters_are_named_with_a_way_out(self):
        self.install("claude")
        # The version comes from the manifest here. Damage to that must not be blamed on the counters.
        state = json.loads(self.receipt("claude").read_bytes())
        del state["version"]
        self.receipt("claude").write_text(json.dumps(state), encoding="utf-8")
        (self.h.package("claude") / ".claude-plugin/plugin.json").write_bytes(b"{")
        self.assertEqual((self.status("claude")["version"], self.status("claude")["stats"]), (None, "local"))
        for kind, damage in (("sqlite3", lambda path: path.write_bytes(b"no database" * 50)), ("plain", Path.mkdir)):
            with self.subTest(kind=kind):
                path = self.h.configs["claude"].parent / f".backtick-check-hook.claude.{kind}"
                damage(path)
                row, = json.loads(self.run_cli("report", "--host", "claude", "--json", code=1))
                self.assertEqual(row["stats"], "unavailable")
                self.assertIn(f"~/.claude/{path.name} cannot be read", row["stats_reason"])
                self.assertIn("delete the file", self.run_cli("report", code=1))
                self.assertIn("Nothing was reset", self.run_cli("reset-stats", "--host", "claude", code=1))
                path.rmdir() if path.is_dir() else path.unlink()
                self.assertNotIn("cannot be read", self.run_cli("reset-stats", "--host", "claude"))

    def test_blank_file_counts_as_an_empty_object(self):
        for raw in (b"", b" \r\n\t", b"\xef\xbb\xbf"):
            with self.subTest(raw=raw):
                self.write("codex", raw)
                self.install("codex")
                self.assertEqual(self.status("codex")["registration"], "registered")
                self.run_cli("uninstall", "--host", "codex")
                self.assertEqual(self.h.config("codex"), {})

    @unittest.skipUnless(os.name == "nt", "Windows refuses to replace these files")
    def test_open_and_read_only_files_are_told_apart(self):
        path = self.write("codex", {"example": True})
        before = path.read_bytes()
        with path.open("rb"):
            message = self.run_cli("install", "--host", "codex", code=1)
        self.assertRegex(message, r"^~/\.codex/hooks\.json is in use .*Close the program")
        path.chmod(0o444)
        message = self.run_cli("install", "--host", "codex", code=1)
        path.chmod(0o666)
        self.assertRegex(message, r"^~/\.codex/hooks\.json is read-only\. Make it writable")
        self.assertEqual((path.read_bytes(), list(path.parent.iterdir())), (before, [path]))
        self.install("codex")

    def test_lock_message_names_the_file(self):
        path = self.write("codex", {})
        lock = path.with_name(".backtick-check-hook.lock")
        lock.touch()
        message = self.run_cli("install", "--host", "codex", code=1)
        self.assertIn("~/.codex/.backtick-check-hook.lock", message)
        self.assertIn("delete that file", message)

    def test_only_leftovers_of_a_crashed_installer_are_removed(self):
        folder = self.write("codex", {}).parent
        stale = folder / ".backtick-check-hook-ab12_xyz"
        others = [folder / name for name in (".backtick-check-hook-backup", ".backtick-check-hook-ab12_xyz9", "other")]
        for path in (stale, *others):
            path.mkdir()
            (path / "file.txt").write_text("keep", encoding="ascii")
        shared = folder / ".backtick-check-hook-abcdefgh"
        shared.write_text("a file, not a directory", encoding="ascii")
        self.install("codex")
        self.assertFalse(stale.exists())
        self.assertTrue(all((path / "file.txt").is_file() for path in others) and shared.is_file())


class OwnershipTests(InstallerCase):
    def original(self, host):
        # A foreign Antigravity hook has its own named table.
        return {"other-helper": {"PreToolUse": [FOREIGN]}} if host == "antigravity" else {
            "hooks": {"PreToolUse": [FOREIGN]}, "example": True}

    def test_edited_registrations_are_removed_and_counted(self):
        for host in HOSTS:
            with self.subTest(host=host):
                self.write(host, self.original(host))
                self.install(host)
                installed = self.h.config(host)
                edited = copy.deepcopy(installed)
                rows = self.table(edited, host)
                rows["PreToolUse"][-1]["matcher"] = "Changed"
                last = rows["SessionStart"][0]
                (last if host == "antigravity" else last["hooks"][0])["timeout"] = 1
                self.write(host, edited)
                self.assertIn("Replaced 2 edited registrations", self.install(host))
                self.assertEqual(self.h.config(host), installed)
                self.write(host, edited)
                self.assertIn("2 of them edited", self.run_cli("uninstall", "--host", host))
                self.assertEqual(self.h.config(host), self.original(host))
                self.assertFalse(self.h.package(host).exists())

    def test_uninstall_and_install_after_the_registration_was_deleted(self):
        for host in HOSTS:
            with self.subTest(host=host):
                self.write(host, self.original(host))
                self.install(host)
                installed = self.h.config(host)
                self.write(host, self.original(host))
                self.assertIn("missing registration", self.install(host))
                self.assertEqual(self.h.config(host), installed)
                path = self.write(host, self.original(host))
                before = path.read_bytes()
                self.assertIn("No registration of this installation was left", self.run_cli("uninstall", "--host", host))
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(self.h.package(host).exists())
                self.assertIn("Nothing was installed", self.run_cli("uninstall", "--host", host))

    def test_dead_registration_is_replaced_without_a_duplicate(self):
        for host in HOSTS:
            with self.subTest(host=host):
                self.write(host, self.original(host))
                self.install(host)
                current = self.h.config(host)
                # An older version registered a slightly different line.
                old = copy.deepcopy(current)
                self.table(old, host)["PreToolUse"][-1]["hooks"][0]["timeout"] = 7
                self.write(host, old)
                shutil.rmtree(self.h.package(host))
                self.assertIn("directory was already gone", self.install(host))
                self.assertEqual(self.h.config(host), current)
                self.run_cli("uninstall", "--host", host)
                self.assertEqual(self.h.config(host), self.original(host))

    def test_registration_with_a_shortened_home_is_replaced_and_removed(self):
        for short in ("~", "$HOME", "$env:USERPROFILE"):
            with self.subTest(short=short):
                self.write("codex", self.original("codex"))
                self.install("codex")
                installed = self.h.config("codex")
                text = json.dumps(installed, ensure_ascii=False)
                edited = text.replace(self.h.home.as_posix() + "/.codex", short + "/.codex")
                self.assertNotEqual(edited, text)
                self.write("codex", edited.encode())
                self.assertIn("Replaced 2 edited registrations", self.install("codex"))
                self.assertEqual(self.h.config("codex"), installed)
                self.write("codex", edited.encode())
                self.run_cli("uninstall", "--host", "codex")
                self.assertEqual(self.h.config("codex"), self.original("codex"))

    def test_hooks_that_still_name_the_package_are_reported(self):
        other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "sh /other/backtick-check-hook/x.sh"}]}
        for number, line in ((0, None), (1, "1 other hook in ~/.codex/hooks.json still names backtick-check-hook."),
                             (2, "2 other hooks in ~/.codex/hooks.json still name backtick-check-hook.")):
            with self.subTest(number=number):
                self.write("codex", {"hooks": {"PreToolUse": [FOREIGN, *[other] * number]}})
                for text in (self.install("codex"), self.run_cli("uninstall", "--host", "codex"),
                             self.run_cli("uninstall", "--host", "codex")):
                    self.assertEqual(line in text if line else "still name" not in text, True, text)
                self.assertEqual(len(self.h.config("codex")["hooks"]["PreToolUse"]), number + 1)

    def test_uninstall_says_that_open_sessions_keep_the_hook(self):
        for host in HOSTS:
            with self.subTest(host=host):
                self.install(host)
                self.assertIn("still open can keep calling the removed hook", self.run_cli("uninstall", "--host", host))

    def test_a_path_that_a_command_hook_cannot_carry_is_named(self):
        with self.assertRaises(self.installer.InstallError) as caught:
            self.installer.quoted_path(Path("C:/a%b$c/x.py"), powershell=True)
        for part in ("a%b$c", "contains $ %, which", "CODEX_HOME"):
            self.assertIn(part, str(caught.exception))
        self.assertEqual(self.installer.quoted_path(Path("C:/a b$c/x.py")), '"C:/a b$c/x.py"')

    def test_handler_added_to_our_group_survives(self):
        self.install("codex")
        config = self.h.config("codex")
        config["hooks"]["PreToolUse"][0]["hooks"].insert(0, FOREIGN["hooks"][0])
        self.write("codex", config)
        self.run_cli("uninstall", "--host", "codex")
        self.assertEqual(self.h.config("codex"),
                         {"hooks": {"PreToolUse": [{"matcher": "^Bash$", "hooks": FOREIGN["hooks"]}]}})

    def test_foreign_antigravity_table_is_refused_and_kept(self):
        self.need_host("antigravity")
        path = self.write("antigravity", {"backtick-check-hook": {"PreToolUse": [FOREIGN]}})
        before = path.read_bytes()
        self.assertIn("belongs to another installation", self.install("antigravity", code=1))
        self.assertIn("Nothing was installed", self.run_cli("uninstall", "--host", "antigravity"))
        self.assertEqual(path.read_bytes(), before)

    def test_disabled_antigravity_table_does_not_outlive_the_hook(self):
        self.install("antigravity")
        config = self.h.config("antigravity")
        config["backtick-check-hook"]["enabled"] = False
        self.write("antigravity", config)
        self.assertIn("Already up to date", self.install("antigravity"))
        self.run_cli("uninstall", "--host", "antigravity")
        self.assertFalse(self.h.configs["antigravity"].exists() and self.h.config("antigravity"))
        self.install("antigravity")

    def test_only_paths_inside_our_directory_are_ours(self):
        dest = self.h.package("codex")
        ours = dest.as_posix()
        points = self.installer.points_here
        for command, expected in (
            (f'python "{ours}/scripts/hook_runtime.py"', True), (f"python {ours}/scripts/x.py", True),
            (f"sh {ours}-backup/x.sh", False), (f"sh {ours}", False), (f"sh /mnt{ours}/x.sh", False),
            (f"sh /mnt/{ours}/x.sh", False), ("sh /other/backtick-check-hook/x.sh", False),
        ):
            with self.subTest(command=command):
                self.assertIs(points({"command": command}, dest), expected)
        for handler in (None, "text", {}, {"command": 1}):
            self.assertFalse(points(handler, dest))
        home, inside = self.h.home.as_posix(), ".codex/backtick-check-hook"
        git_bash = [f"/{home[0].lower()}{home[2:]}"] if os.name == "nt" else []
        for short in ("~", "$HOME", "${HOME}", "%USERPROFILE%", "$env:USERPROFILE", *git_bash):
            for command, expected in (
                (f'python "{short}/{inside}/scripts/x.py"', True), (f"python {short}/{inside}/x.py", True),
                (f"sh {short}/{inside}-backup/x.sh", False), (f"sh {short}/other/{inside}/x.sh", False),
                (f"sh {short}/.claude/backtick-check-hook/x.sh", False), (f"sh {short}other/{inside}/x.sh", False),
                (f"sh /mnt{short}/{inside}/x.sh", False),
            ):
                with self.subTest(command=command):
                    self.assertIs(points({"command": command}, dest), expected)
        for command in (f'sh "$HOME"/{inside}/x.sh', 'sh "$HOME/.codex"/"backtick-check-hook/x.sh"', f"sh '{home}'/\"{inside}\"/x.sh"):
            with self.subTest(command=command):
                self.assertTrue(points({"command": command}, dest))
        for name in ("$CODEX_HOME", "${CODEX_HOME}", "$env:CODEX_HOME", "%CODEX_HOME%"):
            for command, expected in ((f'python "{name}/backtick-check-hook/x.py"', True), (f'sh "{name}"/backtick-check-hook/x.sh', True),
                                      (f"sh {name}/other/backtick-check-hook/x.sh", False), (f"sh /mnt{name}/backtick-check-hook/x.sh", False),
                                      ("sh $CODEX_HOMES/backtick-check-hook/x.sh", False)):
                with self.subTest(command=command):
                    with mock.patch.dict(os.environ, {"CODEX_HOME": str(dest.parent)}):
                        self.assertIs(points({"command": command}, dest), expected)
                    with mock.patch.dict(os.environ, {"CODEX_HOME": ""}):
                        self.assertFalse(points({"command": command}, dest))
        if os.name == "nt":
            self.assertTrue(points({"command": str(dest).upper() + "\\X.PS1"}, dest))
        else:
            self.assertFalse(points({"command": ours.upper() + "/x"}, dest))


class LinkedConfigurationTests(InstallerCase):
    def link(self, target):
        path = self.h.configs["codex"]
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.symlink_to(target)
        except OSError as exc:
            if os.name == "nt" and exc.winerror == 1314:
                self.skipTest("this Windows account may not create symbolic links")
            raise
        return path

    def test_link_is_kept_and_its_target_replaced(self):
        target = self.h.root / "dotfiles/hooks.json"
        target.parent.mkdir()
        for original in ({"example": True}, {}):
            with self.subTest(original=original):
                target.write_text(json.dumps(original), encoding="utf-8")
                path = self.link(target)
                self.install("codex")
                self.assertTrue(path.is_symlink())
                self.assertIn("PreToolUse", json.loads(target.read_bytes())["hooks"])
                self.assertEqual(self.status("codex")["registration"], "registered")
                self.run_cli("uninstall", "--host", "codex")
                self.assertTrue(path.is_symlink())
                self.assertEqual(json.loads(target.read_bytes()), original)
                self.assertEqual(list(target.parent.iterdir()), [target])
                path.unlink()

    def test_replacement_happens_next_to_the_target(self):
        # Runs without the right to create links. Only the resolution is simulated.
        target = self.h.root / "dotfiles/hooks.json"
        target.parent.mkdir()
        target.write_text("{}", encoding="ascii")
        path = self.h.configs["codex"]
        replace, moved = os.replace, []
        with (mock.patch.object(self.installer, "config_file", return_value=target),
              mock.patch.object(self.installer.os, "replace", side_effect=lambda a, b: (moved.append((a, b)), replace(a, b)))):
            self.install("codex")
            self.assertIn("PreToolUse", json.loads(target.read_bytes())["hooks"])
            self.run_cli("uninstall", "--host", "codex")
        self.assertEqual((target.read_bytes(), path.exists()), (b"{}\n", False))
        for source, destination in moved:
            if destination == target:
                self.assertEqual(source.parent.parent, target.parent)
        self.assertEqual([target in pair for pair in moved].count(True), 2)
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_broken_link_loop_and_directory_are_refused(self):
        for target in (self.h.root / "absent.json", self.h.configs["codex"], self.h.root):
            with self.subTest(target=target.name):
                path = self.link(target)
                message = self.run_cli("install", "--host", "codex", code=1)
                self.assertIn("~/.codex/hooks.json is a symbolic link that does not lead to a regular file", message)
                self.assertTrue(path.is_symlink())
                self.assertFalse(self.h.package("codex").exists())
                path.unlink()


if __name__ == "__main__":
    unittest.main()
