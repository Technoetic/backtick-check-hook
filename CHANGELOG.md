# Changelog

## 0.4.0 - 2026-12-23

**PowerShell**

- The checker judges what a command sends, not which command names appear in it. It blocks text that a backtick damages when the text goes to gh, git or a file, and follows variables, pipes, functions and nested code backwards. Text that only reaches the screen passes. Clear escapes such as `` `n `` pass in every command.
- Writing damaged text to a file with `Set-Content`, `Out-File`, `>` and similar is now blocked. That was the usual way around the old rule, and the file was as damaged as the argument.
- 386 synthetic commands by an author who did not know the rules are part of the tests. Real PowerShell 5.1 and 7 syntax trees check how the text is read.

**Bash**

- Scripts passed to `bash -c`, `sh -c`, `eval` and `ssh` are read as the receiving shell reads them, up to three levels. So is text that `bash`, `sh`, `ssh`, `docker exec` or `chroot` gets from a quoted here-document or `<<<`. When such a script is blocked, the message suggests what works there.
- Rare forms are read correctly: a `case` right after `if ((1)) then` without a semicolon, `if((1))` without a blank, the subscript in `${#name[1]}`, and a backslash in a double-quoted here-document delimiter.
- Reading stops after 3 seconds, and the decision uses what was found until then.
- Doubled backslashes are halved only on Windows, where the launcher of Git Bash does it.

**All hosts**

- A command that holds half of a surrogate pair, such as a cut emoji, is checked. The installed hooks used to let it run unchecked.

**Codex**

- When the hook file is gone, commands run unchecked, as on the other hosts. In 0.3.0, `uninstall` during an open conversation blocked every later shell call in it.
- The reason for a block stays readable when the PowerShell adapter runs without a console.

**Claude Code**

- A call without a backtick no longer starts Python. Such calls are as fast as in 0.2.0 again, with the counters on.
- The self-test at the start of a conversation also reports a missing or damaged PowerShell checker.
- The native plugin still ignores a Python inside the folder you open, such as your home folder. When that turns the check off, the start notice now says why.

**Installer**

- Registers a Python that lasts: the base interpreter instead of a virtual environment, with a warning for conda environments. Codex and Antigravity announce a missing Python or checker file when a conversation starts.
- `doctor` prints a result, a reason and a fix, and reports a hook that your settings switch off. `--json` gives the old machine-readable form. `report` shows the installed version and one of seven states.
- `uninstall` removes registrations that you edited, even with `$HOME`, `$CODEX_HOME`, `~` or `/c/` in the path, and those left after the installation directory was deleted. It reports hooks that still name the package. A settings file that is a link stays a link. Error messages name the file, line and column, never the content.
- `install` restores missing files, and `uninstall` works without them. If you edited or added files, the message gives the command that finishes the job.
- Every hook has a limit of 30 seconds. On a busy PC the old 15 seconds could end the check before it decided.

**Tools and tests**

- `record-probe` warns when the last session test did not show three times `PASS`.
- New: `tools/check_upgrade.py`, `tools/live_check.py`, and `--baseline` and `--host` for `tools/benchmark.py`. `tools/verify_session.py` prints a request to paste, and its `status` shows the results even after ten minutes.
- One table pins each reading rule of the Bash checker. Its commands were compared with Bash 5.3.
- CI adds macOS and updates from 0.2.0 and 0.3.0. A new push cancels the older run of its branch, except on main and tags.

**When you update:** Codex asks for trust again, for two hooks. Uninstall before you go back to 0.3.0 or older.

## 0.3.0 - 2026-12-12

- Added `install.py report` with per-host local totals for allow, deny, errors and timeouts, a JSON mode and `reset-stats`. Set `BACKTICK_CHECK_NO_STATS=1` to opt out.
- Added `tools/verify_session.py` for three expiring shell-tool checks. Automatic diagnostics and active probe commands leave ordinary counts unchanged.
- Bound manual confirmation to the running host version, deployed files, declaration and UTC time. Windows Codex now prefers a direct Python adapter. Review its changed declaration in the host.
- Reduced false positives for static file publication with unrelated literal output and for one newline in a simple commit message. Kept conservative checks for variables, pipelines and indirect execution.
- Added reproducible adapter benchmarks, concurrent writer tests and POSIX runtime CI. Bash fixtures account for differences in carriage-return handling.

## 0.2.0 - 2026-11-27

- Narrowed PowerShell publishing checks to the publishing statement and same-command variables or subexpressions referenced by its inline arguments, eliminating false positives from unrelated escapes in separate statements (such as `` "`t" `` or `` Select-String -Pattern "`r" `` alongside single-quoted notes).
- Excluded text-free commit forms (`git commit --no-edit`, `--amend --no-edit`, `-C`, `--reuse-message` when no `-m`/`-F`/`-e`/`-t` or upstream pipe is present), statement-local read-only `git tag`/`notes`/`merge` and `gh api` calls, and passive publishing verbs appearing solely inside non-evaluated string literals or comments.
- Preserved conservative whole-command blocking for file/stdin/pipe publishing (`-F`, `--notes-file`, `--body-file`, `--input`, `-t`, upstream `|`), splatting (`@var`), pipeline/parameter variables (`$_`, `$PSItem`, `$args`, `$input`), dynamic variable setters (`Set-Variable`, `function`, `param`, `-OutVariable`), indirect execution (expanded with `[scriptblock]::Create`, `InvokeScript`, and code-level `&` on strings/variables/subexpressions), and unterminated or incomplete scans.

## 0.1.0 - 2026-11-27

- Requires Python 3.11 or newer. The installer rejects older versions.
- Bash backtick checks for shell and monitor calls. Claude reuses its Bash shell, including Git Bash on Windows. Other POSIX shells dispatch to Bash by absolute path. Its startup check reads the user-installed handler or the native plugin's declaration.
- PowerShell checks for backticks in shell calls that contain recognized Git or GitHub CLI text-writing commands.
- Host-specific responses, per-user installation and removal, and a local doctor for registration and synthetic event checks.
- Temporary-home tests, a Windows console runner for code pages 949 and 65001, and an optional test timing multiplier.

See the README for live host measurements, scope and known limitations.
