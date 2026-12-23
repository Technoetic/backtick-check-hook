"""The launcher's plain-call path, its counter file and the plugin's interpreter search."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

from isolated_home import IsolatedHome, MARKER, REPO, encoded_command
from test_antigravity_backtick_guard import _make_payload
from test_bash_quote_guard import BASH
from test_codex_ps_publish_hook import PROBE

TICK = chr(96)
BLOCKED = 'echo "각 ' + TICK + "x" + TICK + '"'
# Stands in for hook_runtime.py: returns the exact stdin bytes and always asks for a denial.
RECORDER = "import json, sys\nsys.stdout.buffer.write(sys.stdin.buffer.read())\nsys.exit(42)\n"


@unittest.skipUnless(BASH, "requires Git Bash or Bash")
class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.h = IsolatedHome(self)
        self.package = self.h.package("claude")
        for name in ("hooks", "scripts"):
            shutil.copytree(REPO / name, self.package / name)
        (self.package / "state.json").write_bytes(b"{}")
        installer = runpy.run_path(str(REPO / "install.py"))
        _, hooks = installer["installed_files"]("claude", self.package, Path(sys.executable))
        self.line = hooks["PreToolUse"][0]["hooks"][0]["command"]
        self.plain = self.package.parent / ".backtick-check-hook.claude.plain"
        self.runtime = self.package / "scripts/hook_runtime.py"
        planted = self.h.root / "planted"
        planted.mkdir()
        (planted / "json.py").write_text("print('planted module ran')\n", encoding="ascii")
        self.h.env["PYTHONPATH"] = str(planted)

    def launch(self, data, **env):
        # The registered line sets the locale before Bash decodes a path.
        return self.h.run([BASH, "--noprofile", "--norc", "-c", self.line], data, env={**self.h.env, **env})

    def launch_all(self, jobs):
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(lambda job: self.launch(job[0], **job[1]), jobs))

    def test_plain_events_are_counted_without_python_and_others_reach_it_unchanged(self):
        self.runtime.write_text(RECORDER, encoding="ascii")
        lines = "각 텍스트\r\n\t끝  \\ \" x"
        absent = str(self.h.root / "absent")
        counted = [
            (encoded_command("Bash", "echo plain"), {"HOME": absent, "USERPROFILE": absent}),
            (encoded_command("Bash", lines * 700) + b"\r\n", {"LC_ALL": "zh_CN.GBK"}),
            (encoded_command("PowerShell", "Get-Date"), {"LC_ALL": "ko_KR.UTF-8"}),
        ]
        silent = [(encoded_command("Bash", "echo plain"), {name: "1"})
                  for name in ("BACKTICK_CHECK_NO_STATS", "BACKTICK_CHECK_SYNTHETIC")]
        forwarded = [
            (encoded_command("Bash", lines * 7000 + TICK) + b"\r\n", {"LC_ALL": "ko_KR.UTF-8"}),
            (encoded_command("Bash", BLOCKED), {"LC_ALL": "zh_CN.GBK"}),
            (encoded_command("Bash", BLOCKED).replace(TICK.encode(), br"\u0060"), {"LC_ALL": "C"}),
            (encoded_command("Bash", "echo plain-bth-probe-0"), {}),
            (json.dumps({"tool_name": "Monitor", "tool_input": {"ws": {}}}).encode(), {}),
            (b"", {}),
        ]
        self.assertGreater(len(forwarded[0][0]), 200_000)
        results = self.launch_all(counted + silent + forwarded)
        for (data, env), result in zip(counted + silent + forwarded, results):
            if "LC_ALL" not in env:  # Bash itself may report a locale that is not installed.
                self.assertEqual(result.stderr, b"")
        for (data, env), result in zip(counted + silent, results):
            with self.subTest(size=len(data), env=env):
                self.assertEqual((result.returncode, result.stdout), (0, b""), result.stderr)
        for (data, env), result in zip(forwarded, results[len(counted + silent):]):
            with self.subTest(size=len(data), env=env):
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertTrue(result.stdout == data + b"\n", "stdin must arrive unchanged")
        self.assertEqual(self.plain.read_bytes(), b"." * len(counted))
        if os.name == "posix":
            self.assertEqual(self.plain.stat().st_mode & 0o777, 0o600)

    def test_only_status_42_blocks(self):
        # Python itself ends with 1 or 2 when a script fails or is gone. That must not stop the user's work.
        self.runtime.write_text("import re, sys\nsys.exit(int(re.search(rb'status-([0-9]+)', sys.stdin.buffer.read())[1]))\n",
                                encoding="ascii")
        codes = (0, 1, 2, 41, 42, 43, 255)
        results = self.launch_all([(encoded_command("Bash", f"echo {TICK}status-{code}{TICK}"), {}) for code in codes])
        self.assertEqual([p.returncode for p in results], [2 if code == 42 else 0 for code in codes])

    def test_old_bash_and_failed_here_string_keep_the_decision(self):
        # Bash 3.2 answers an unknown read option with the same status 2.
        launcher = self.package / "hooks/python.sh"
        text = launcher.read_text(encoding="utf-8")
        self.assertEqual(text.count("read -r -N "), 1)
        launcher.write_text(text.replace("read -r -N ", "read -r -Y "), encoding="utf-8", newline="\n")
        # Bash reports a here-string it could not store as status 1, before Python starts.
        self.runtime.write_text(
            "import pathlib, sys\nfirst = pathlib.Path(__file__ + '.first')\n"
            "if not first.exists():\n    first.touch()\n    sys.exit(1)\n" + RECORDER, encoding="ascii")
        plain, blocked = encoded_command("Bash", "echo 각"), encoded_command("Bash", BLOCKED)
        results = self.launch_all([(plain, {}), (blocked, {})])
        self.assertEqual([(p.returncode, p.stdout, p.stderr) for p in results], [(0, b"", b""), (2, blocked, b"")])
        self.assertEqual(self.plain.read_bytes(), b".")

    def test_unusable_counter_file_is_left_alone_in_silence(self):
        data = encoded_command("Bash", "echo plain")
        target = self.h.root / "target"

        def link():
            target.write_bytes(b"")
            self.plain.symlink_to(target)

        def read_only():
            self.plain.write_bytes(b"")
            self.plain.chmod(0o400)

        kinds = [read_only, self.plain.mkdir, link]
        if hasattr(os, "mkfifo"):
            kinds.append(lambda: os.mkfifo(self.plain))
        for prepare in kinds:
            with self.subTest(kind=prepare.__name__):
                try:
                    prepare()
                except OSError:
                    continue  # Windows needs a privilege for symbolic links.
                result = self.launch(data)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                if self.plain.is_dir():
                    self.plain.rmdir()
                else:
                    self.plain.chmod(0o600)
                    self.plain.unlink()
        self.assertFalse(target.exists() and target.stat().st_size, "a link must not be followed")
        (self.package / "state.json").unlink()
        self.assertEqual(self.launch(data).returncode, 0)
        self.assertFalse(self.plain.exists(), "only an installed package counts")

    def test_plain_session_probe_is_still_observed(self):
        probe = runpy.run_path(str(REPO / "scripts/session_probe.py"))
        flag, nonce = probe["flag"](self.package.parent, "claude"), "0" * 24
        flag.write_text(f"{nonce} bash {int(time.time())}\n", encoding="ascii")
        line = probe["commands"]("bash", nonce)[2]
        self.assertNotIn(TICK, line)
        result = self.launch(encoded_command("Bash", line))
        self.assertEqual((result.returncode, result.stdout), (0, b""), result.stderr)
        self.assertTrue(probe["marker"](flag, nonce, 2, "allowed").is_file())
        self.assertFalse(self.plain.exists())


@unittest.skipUnless(BASH, "requires Git Bash or Bash")
class PluginInterpreterTests(unittest.TestCase):
    def test_store_alias_and_workspace_interpreters_never_run(self):
        h = IsolatedHome(self)
        project = h.root / "프로젝트"
        sub = project / "sub"
        folders = {name: folder for name, folder in (
            ("store", h.root / "Microsoft/WindowsApps"), ("project", project / "bin"),
            ("cwd", sub), ("below cwd", sub / "bin"))}
        for folder in folders.values():
            folder.mkdir(parents=True)
            fake = folder / ("python.exe" if os.name == "nt" else "python3")
            fake.write_text('#!/bin/sh\n: > "$0.ran"\n', encoding="ascii", newline="\n")
            fake.chmod(0o755)
        h.cwd = sub
        doc = json.loads((REPO / "hooks/hooks.json").read_bytes())
        line = doc["hooks"]["PreToolUse"][0]["hooks"][0]["command"]

        def run(names, project_dir):
            path = os.pathsep.join([*(str(folders[n]) for n in names), h.env["PATH"]])
            env = dict(h.env, PATH=path, CLAUDE_PLUGIN_ROOT=REPO.as_posix())
            if project_dir:
                env["CLAUDE_PROJECT_DIR"] = project_dir
            return h.run([BASH, "--noprofile", "--norc", "-c", line], encoded_command("Bash", BLOCKED), env=env)

        jobs = [(("store", "cwd", "below cwd"), None), (("project",), str(project))]
        if os.name == "nt":
            drive, rest = project.as_posix().split(":", 1)
            jobs += [(("project",), "/" + drive.lower() + rest), (("project",), project.as_posix().upper() + "/")]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda job: run(*job), jobs))
        for job, result in zip(jobs, results):
            with self.subTest(job=job):
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(MARKER, result.stderr.decode("utf-8"))
        self.assertEqual(list(h.root.rglob("*.ran")), [])

    def test_start_notice_names_one_cause(self):
        # A per-user Python lies inside the workspace when a conversation opens in the home directory.
        h = IsolatedHome(self)
        name = "python.exe" if os.name == "nt" else "python3"
        for folder, script in (("python", ': > "$0.ran"'), ("old", "exit 78"), ("failed", "echo report; exit 3"),
                               ("nothing", None)):
            (h.home / folder).mkdir()
            if script:
                (h.home / folder / name).write_text(f"#!/bin/sh\n{script}\n", encoding="ascii", newline="\n")
                (h.home / folder / name).chmod(0o755)
        hooks = json.loads((REPO / "hooks/hooks.json").read_bytes())["hooks"]

        def run(event, folder, cwd):
            env = dict(h.env, PATH=str(h.home / folder), CLAUDE_PLUGIN_ROOT=REPO.as_posix())
            return subprocess.run([BASH, "--noprofile", "--norc", "-c", hooks[event][0]["hooks"][0]["command"]],
                                  input=encoded_command("Bash", BLOCKED), capture_output=True, timeout=45, cwd=cwd, env=env)

        jobs = [("PreToolUse", "python", h.home), ("SessionStart", "python", h.home),
                *(("SessionStart", folder, h.cwd) for folder in ("old", "failed", "nothing"))]
        with ThreadPoolExecutor(max_workers=4) as pool:
            check, *starts = pool.map(lambda job: run(*job), jobs)
        self.assertEqual((check.returncode, check.stdout, check.stderr), (0, b"", b""))
        self.assertEqual(list(h.home.rglob("*.ran")), [])
        install = (b"install.py install --host claude", b"in the folder where you unpacked the package")
        for result, parts in zip(starts, (
                (b"code 79)", b"inside the folder where this conversation was opened", b"open another folder", *install),
                (b"code 78)", b"check is OFF", b"Python 3.11 or later", *install), (b"report",),
                (b"code 127)", b"commands run unchecked", b"If that folder is gone", *install))):
            with self.subTest(notice=parts[0]):
                self.assertEqual((result.returncode, result.stderr), (0, b""))
                self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)
                for part in parts:
                    self.assertIn(part, result.stdout)


class RuntimeContractTests(unittest.TestCase):
    def test_half_a_surrogate_pair_is_checked_for_every_host(self):
        # JSON can carry half of an emoji as an escape, and UTF-8 has no form for it.
        blocked = (PROBE if os.name == "nt" else BLOCKED) + " # \ud83d"
        event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": blocked}}
        claude = {**event, "tool_input": {"command": BLOCKED + " # \ud83d"}}
        for host, script, data in (("claude", ("hook_runtime.py", "--claude", "bash_quote_guard.py"), claude),
                                   ("codex", ("hook_runtime.py",), event),
                                   ("antigravity", ("antigravity_backtick_guard.py",), _make_payload(blocked))):
            with self.subTest(host=host):
                data = json.dumps(data).encode("ascii")
                self.assertIn(br"\ud83d", data)
                result = subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", "-B", script[0], *script[1:]],
                                        input=data, capture_output=True, timeout=45, cwd=REPO / "scripts")
                self.assertEqual(result.returncode, 42 if host == "claude" else 0, result.stderr)
                reply = result.stderr if host == "claude" else result.stdout
                self.assertIn(MARKER.encode(), reply)
                if host != "claude":
                    self.assertIn(b'"deny"', reply)

    def test_checker_process_ignores_pythonpath(self):
        h = IsolatedHome(self)
        (h.cwd / "json.py").write_text(
            "import pathlib\npathlib.Path(__file__ + '.ran').touch()\nraise SystemExit(0)\n", encoding="ascii")
        check = runpy.run_path(str(REPO / "scripts/hook_runtime.py"))["check"]
        with mock.patch.dict(os.environ, PYTHONPATH=str(h.cwd)):
            outcome, reason = check(BLOCKED, "bash")
        self.assertEqual(outcome, "denied")
        self.assertIn(MARKER, reason)
        self.assertFalse((h.cwd / "json.py.ran").exists())

    def test_each_inner_time_limit_ends_before_the_outer_one(self):
        def constant(name, script):
            source = (REPO / "scripts" / script).read_text(encoding="utf-8")
            return float(re.search(rf"^{name} = ([\d.]+)", source, re.M)[1])

        hooks = json.loads((REPO / "hooks/hooks.json").read_bytes())["hooks"]
        limits = {event: min(h["timeout"] for group in groups for h in group["hooks"])
                  for event, groups in hooks.items()}
        runtime = constant("TIMEOUT", "hook_runtime.py")
        self.assertLess(constant("TIME_BUDGET", "bash_quote_guard.py"), runtime)
        self.assertLess(runtime, limits["PreToolUse"])
        self.assertLess(constant("SELF_TEST_BUDGET", "bash_quote_guard.py"), limits["SessionStart"])


if __name__ == "__main__":
    unittest.main()
