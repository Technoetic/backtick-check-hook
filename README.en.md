# Backtick Check Hook

When a coding assistant sends text through a shell, a backtick can run an unexpected command or damage the text. This hook reads each shell command just before Claude Code, Codex or Antigravity runs it. It never runs or edits the command. It only blocks it or lets it pass.

[한국어 첫 화면](README.md) · [한국어 상세 안내](README.ko.md) · [Security and trust](SECURITY.md) · [Changes](CHANGELOG.md)

<!-- examples:table -->
| Shell | Blocked | Allowed | Not checked |
|---|---|---|---|
| **Bash** | `` echo "run `npm test` first" ``<br>`` now=`date` ``<br>`` ssh host 'echo `date`' `` | `` echo 'run `npm test` first' ``<br>`` echo "run \`npm test\` first" ``<br>`` now=$(date) `` | Commands inside a file, as in `` bash release.sh ``<br>Text piped into `bash`<br>Text changed by `$variable` or `$( )` |
| **PowerShell** | `` gh pr create --title t --body "run `npm test` first" ``<br>`` Set-Content note.md "the `build` folder" `` | `` gh pr create --title t --body "one`n`n- two" ``<br>`` gh pr create --title t --body 'run `npm test` first' ``<br>`` Write-Host "the `build` folder" `` | Commands inside a file, as in `` .\release.ps1 ``<br>`` Invoke-RestMethod $url -Method Post -Body "run `npm test` first" `` |

Quick start on Windows with Codex:

```powershell
python -I -X utf8 -B install.py install --host codex
python -I -X utf8 -B install.py doctor --host codex
```

- [What it checks and what it misses](#what-it-checks-and-what-it-misses)
- [Install and update](#install-and-update) · [Hosts](#hosts) · [Diagnosis](#diagnosis) · [Local activity](#local-activity) · [Probe your host](#probe-your-host)
- [Response times](#response-times) · [Remove and troubleshoot](#remove-and-troubleshoot) · [Tests](#tests)

## What it checks and what it misses

A test compares both groups of examples below with the actual decisions.

### Bash

<!-- examples:bash -->
```bash
# Blocked
echo "run `npm test` first"
now=`date`
bash -c 'echo `date`'
ssh host 'echo `date`'

# Allowed
echo 'run `npm test` first'
echo "run \`npm test\` first"
now=$(date)

# Not checked
bash release.sh
printf '%s' 'echo `date`' | bash
```

- **Blocked.** Every backtick that Bash would run: outside quotes, inside double quotes and in a here-document whose delimiter is not quoted. A script passed to `bash -c`, `sh -c`, `eval` or `ssh` is read again the way the receiving shell reads it, up to three levels.
- **Allowed.** Backticks stay literal in single quotes, `$'...'`, comments and here-documents with a quoted delimiter, and after exactly one backslash. Write an intended command substitution as `$(...)`. That form is never blocked.
- **Missed.** Text piped into `bash`, commands inside script files, text given to `su -c`, `trap` or `$SHELL -c`, and text stored in a variable and run later. The hook does not stop `$variable` or `$(...)` from quietly changing text either. The checker's own `--strict` option also finds `$(...)` mixed into text, but the installed hooks cannot use it.
- **Blocked without need.** Claude Code on Windows can halve consecutive backslashes in short commands. The checker reads both the original and the halved form, so a command that looks safe can be blocked. Text after an unfinished here-document counts as executed.
- **Bounds.** Beyond 150 levels of nesting or 3 seconds of reading, the decision uses what was found so far.

### PowerShell

<!-- examples:powershell -->
```powershell
# Blocked
gh pr create --title t --body "run `npm test` first"
$n = "see `config`."; gh release create v1 --notes $n
Set-Content note.md "the `build` folder"
git commit -m "say `"hi`" now"

# Allowed
gh pr create --title t --body 'run `npm test` first'
git commit -m "subject`n`n- one`n- two"
Write-Host "the `build` folder"

# Not checked
.\release.ps1
Invoke-RestMethod $url -Method Post -Body "run `npm test` first"
```

- **Blocked.** A command that sends damaged text out. Two things must be true.
  - **The text is damaged.** A backtick disappears or forms a control character. In `` `build` ``, `` `b `` becomes a backspace, and the closing backtick vanishes together with nothing but the space, punctuation or letter it escapes. `` `n `` and `` `t `` count as damage when they start a code word, as in `` `npm `` or `` `test ``.
  - **The text leaves.** It goes to gh or git, to `Set-Content`, `Add-Content`, `Out-File`, `Tee-Object`, `New-Item -Value` or `Export-Csv`, to `>` or `>>`, or to a .NET file write such as `[IO.File]::WriteAllText`. The checker follows variables, pipes and function parameters backwards. A string given to `iex`, `powershell -Command` or `[scriptblock]::Create` is read once more as code.
- **Allowed.** Clear escapes (`` `n `` `` `r`n `` `` `t `` `` `$ `` ` `` `) pass even in gh and git commands. Backticks stay literal in single quotes, `@'...'@`, comments and after `--%`. `` "$name`_x" ``, which ends a variable name, and line continuations pass. Damaged text that only reaches the screen passes too.
- **Missed.** Commands inside `.ps1` files, PowerShell started from the Bash tool, `-EncodedCommand`, and `bash -c '...'` in single quotes. Text sent anywhere other than gh, git or a file, for example with `Invoke-RestMethod` or `curl.exe`. A `` `n… `` or `` `t… `` without a closing backtick that does not start a known code word counts as a line break or tab.
- **Blocked without need.** `` `" `` in a gh or git argument, because Windows PowerShell 5.1 drops the double quote. PowerShell 7 keeps it, but the hook cannot tell which one will run the command. `` `u{1F680} ``, which only PowerShell 7 understands. A variable that held damaged text once, even if clean text replaced it before sending.
- **Bounds.** A command longer than 400,000 characters, nested too deeply or not read within 3 seconds is blocked if it has a backtick and a gh, git or file write. So is a string that never closes.

### When a command is blocked

Write the text to a file **with a file-writing tool** and pass the path: `--body-file` or `--notes-file` for `gh`, `-F` for `git commit`, `-F body=@file` for `gh api`. Short text can go in single quotes. Creating the file with `Set-Content` or `@"..."@` damages the text in the same way and is blocked for the same reason.

## Install and update

You need **Python 3.11 or newer**. The installer refuses older versions, which are not tested. Run it from the package root with one of the hosts `claude`, `codex` or `antigravity`. With the Windows Python launcher, replace `python` with `py -3`. On Linux and macOS use `python3`.

- **What it does.** The installer copies the files it needs into a `backtick-check-hook` directory beside your host settings and registers the hooks with the path of the Python that runs it. Other settings stay as they are. If the settings file is a link, the link stays and its target is changed.
- **Moving or removing that Python turns the check off.** In a virtual environment the installer registers the Python behind it. Codex and Antigravity announce a missing Python when a conversation starts. Claude Code tests the hook at every start.
- **Update.** Run the same `install` command from the new package. You do not have to uninstall first, and the counters stay. Codex asks for trust again when a declaration changes. Coming from v0.3.0 or older, trust two hooks: the check and the start notice.
- **Go back.** Run `uninstall` before you install an older version. The installers up to v0.3.0 cannot read the Antigravity receipt of v0.4.0.
- **Settings copy.** If a change fails, the installer restores the previous state. It does not create backup files, so that secrets in your settings do not spread to other files. Rewriting the JSON can change its indentation. Keep your own copy if you need the exact formatting.

## Hosts

Every installed hook has a time limit of 30 seconds. Within it, the checker gives up after 10 seconds.

**Claude Code** checks Bash and Monitor calls with the Bash checker and PowerShell calls with the PowerShell checker.

- Windows needs Git Bash. Without it the installer refuses. Linux and macOS use `/bin/sh` and `/bin/bash`.
- At startup, resume, clear, compact and fork, a self-test sends sample input to the registered hooks and reports problems in the conversation. Subagents do not see that report.
- It also works as a native plugin: `claude --plugin-dir` followed by the absolute package path. That covers one conversation and has no counters or session check. The plugin looks for Python on `PATH` outside the workspace. Use either the installer or the plugin, not both.
- Shell commands embedded in a skill are not checked. Claude Code announces them through PreSkillShellCommand instead of PreToolUse, which this hook uses. [Claude Code hook reference](https://code.claude.com/docs/en/hooks)

**Codex** checks shell tool calls, with the PowerShell checker on Windows and the Bash checker on Linux and macOS.

- It skips the hooks until you trust them, in `/hooks` in the CLI or **Settings → Hooks** in the desktop app. If another window recorded the trust, restart Codex.
- Codex does not tell the hook which shell will run a command. On Windows a command meant for `cmd` or Bash is still read as PowerShell, so the decision can be wrong. Pass the text of such commands in a file.
- `write_stdin`, which types into a running process, does not reach the hook. [Codex hook coverage](https://developers.openai.com/codex/hooks/)

**Antigravity** checks `run_command` and the input delivery of `manage_task`, with the same choice of checker as Codex.

- This host cannot use quoted paths. If the Windows profile or the Python path has spaces or non-ASCII letters, the installer uses the 8.3 short name and refuses when there is none.
- Restart the hub to reach conversations that are already open.

On every host a command runs unchecked when the hook is missing, untrusted, fails or times out. A broken checker should not stop your work.

## Diagnosis

`doctor` checks the registration and the installed files and sends sample input to the registered commands. The first line is the result. `Reason` and `Fix` follow if something is wrong. The exit code is 0 when all is well and 1 otherwise. Add `--json` for programs.

`Next steps` are not problems. After you have probed a conversation, `record-probe --host HOST --host-version VERSION` records it. A change of the hook files, the declaration or the host version makes that record `stale`.

## Local activity

```powershell
python -I -X utf8 -B install.py report
python -I -X utf8 -B install.py report --host codex --json
python -I -X utf8 -B install.py reset-stats --host codex
```

| Shown as | Meaning |
|---|---|
| Checked | Allowed plus denied, including commands without a backtick. |
| Denied | Number of blocks. Not the number of prevented accidents. |
| Errors / Timeout | Checker failures / checks longer than 10 seconds. A hook that the host never started or killed cannot be counted. |
| registered | Settings and installed files match the receipt. |
| changed | Settings or installed files were changed after the installation. |
| missing-python | The registered Python is gone and the check is off. |
| other-version | The installed version differs from the package you are running. |
| check-doctor | The state could not be read. `doctor` says why. |

The counters are in `.backtick-check-hook.HOST.sqlite3` beside the host settings. For Claude Code, calls without a backtick add one byte each to `.backtick-check-hook.claude.plain`. Neither file holds commands, paths or conversation details. Automatic checks and the three probe lines are not counted. Updates and removal keep the counters.

To switch them off, set `BACKTICK_CHECK_NO_STATS=1` before you start the host. A failure to count never changes a decision. [Storage and retention](SECURITY.md#local-diagnostics)

## Probe your host

`python -I -X utf8 -B tools/verify_session.py start --host codex` prints a request and three commands. Within ten minutes, paste everything below the dashes into the conversation. Running the lines in your own terminal does not reach the hook. For the PowerShell tool of Claude Code add `--shell powershell`.

`status` should show `PASS` three times. `MISSING` is a call the hook did not see. `FAIL` is an unexpected decision. `clear` removes the markers. This check does not replace the trust decision in Codex.

To see only the principle, send these lines through the shell tool one by one. The first must be blocked with `[backtick-check-hook]` and the positions `1:61, 1:63`. The others must run.

~~~powershell
if ($false) { gh release create v0.0.0-probe --notes "probe `x` text" }
Write-Output "a`tb"
echo plain
~~~

For a Bash tool use these.

~~~bash
if false; then echo "probe `x` text"; fi
echo 'literal `x`'
echo plain
~~~

### Checked on real hosts

| Host | Version | Method | Result |
|---|---|---|---|
| Claude Code | 2.1.355 | `tools/live_check.py --host claude` on Windows | In the Bash and PowerShell tools the blocked command did not run and the allowed one did |
| Codex CLI | 0.180.0-alpha.5 | `tools/live_check.py --host codex` on Windows, once with a model that calls the shell tool (`gpt-5.4`) and once with a model that calls it from code (`gpt-6.2-sol`) | In both ways the blocked command did not run and the allowed one did |
| Antigravity | 1.6.2 | `agy plugin validate --strict` on Windows | No error or warning about the registration. Not tried in a real conversation |
| Codex app | | | Not tried |

`tools/live_check.py` runs the installed CLI in a temporary profile while a scripted model on the same PC requests tool calls. Each command prints a number that only the shell can compute, so a command that is merely quoted never counts as run. No host was run on Linux or macOS. The automatic tests cover Windows with Python 3.11 to 3.15, two code pages, PowerShell 5.1 and 7 and Git Bash, and Ubuntu and macOS with Python 3.11 and 3.15. macOS uses its own Bash 3.2.

## Response times

| Command | Host | v0.3.0 | v0.4.0 |
|---|---|---:|---:|
| No backtick | Claude Code | 100.5 | 31.7 |
| | Codex | 65.4 | 65.7 |
| | Antigravity | 67.7 | 68.5 |
| Blocked | Claude Code | 142.9 | 146.8 |
| | Codex | 117.9 | 113.1 |
| | Antigravity | 119.0 | 113.3 |

Medians of 15 runs after one warmup, in milliseconds. On GitHub's `windows-latest` the older and the newer version took turns within one job. Each run starts the installed hook command in a temporary home and checks its reply. [CI run with these numbers](https://github.com/Technoetic/backtick-check-hook/actions/runs/51233992074)

- Most shell calls of Claude Code have no backtick. v0.3.0 started Python for each of them to count it. v0.4.0 looks for a backtick inside the shell and stops there, so it is about as fast as v0.2.0 with the counters on (medians of 7 alternating runs in another job of that CI run: v0.2.0 28.4, v0.4.0 28.7).
- `python -I -X utf8 -B tools/benchmark.py` measures your own PC. Give `--baseline` the directory of an older version to compare two versions in turn.

## Remove and troubleshoot

`python -I -X utf8 -B install.py uninstall --host HOST` removes the registered hooks and the installed files. It also finds registrations you edited, as long as they point into this package's directory, and leaves all other hooks alone.

- **Files that stay.** The counters (`.backtick-check-hook.HOST.sqlite3` and `.backtick-check-hook.claude.plain`) stay for a later installation. Close the host and delete them if you do not need them. `verify_session.py clear` removes the session markers (`.backtick-check-hook.HOST.probe`).
- **Installed files have changed.** The installer does not overwrite files you edited. Save what you need from the named directory, delete it and install again.
- **`An install lock exists`.** Make sure no other installer is running, then delete the named lock file.
- **Every shell call is blocked.** Claude Code blocks a call when a hook exits with status 2, and a syntax error in the hook command can also end with 2. Repair or remove the registration in a text editor and start a new session.

## Tests

On Windows set `$env:BACKTICK_TIMING_SCALE = '3'`, then run `python -B tools/test_windows.py 65001` and `python -B tools/test_windows.py 949`. Each uses a new console and temporary homes. On Linux and macOS run `python3 -I -X utf8 -B -m unittest discover -s tests`. Tests that need Git Bash or PowerShell 7 are skipped without them. `BACKTICK_TIMING_SCALE` only multiplies the time limits of the tests.

- The Bash checker is compared with the backticks that a real Bash runs. The PowerShell checker is compared with the syntax trees of the real PowerShell 5.1 and 7: strings, commands and assignments.
- `tests/data/powershell_cases.jsonl` holds 386 synthetic commands by an author who did not know the rules. Five decisions differ from the author's answer, each with a reason.
- `tools/check_upgrade.py` updates from an older version, goes back and uninstalls. `tools/live_check.py` tests with the installed Claude Code or Codex CLI.
