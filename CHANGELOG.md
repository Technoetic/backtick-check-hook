# Changelog

## 0.4.0 - 2026-12-23

**PowerShell**

- The checker judges what a command sends, not which command names appear in it. It blocks text that a backtick damages when the text goes to gh, git or a file, and follows variables, pipes, function parameters and nested code backwards. Clear escapes such as `` `n `` pass in every command.
- Writing damaged text to a file with `Set-Content`, `Out-File`, `>` and similar is now blocked. That was the usual way around the old rule, and the file was as damaged as the argument.
- 386 synthetic commands by an author who did not know the rules are part of the tests. Real PowerShell 5.1 and 7 syntax trees check how the text is read.

**Bash**

- Scripts passed to `bash -c`, `sh -c`, `eval` and `ssh` are read as the receiving shell reads them, up to three levels.
- Text after a here-document that never reaches its delimiter is read as commands.
- Reading stops after 3 seconds, and the decision uses what was found until then.
- Doubled backslashes are halved only on Windows, where the launcher of Git Bash does it.

**Claude Code**

- A call without a backtick no longer starts Python. The hook is as fast as in 0.2.0 again, with the counters on.

**Installer**

- Registers a Python that lasts: the base interpreter instead of a virtual environment, with a warning for conda environments. Codex and Antigravity announce a missing Python when a conversation starts.
- `doctor` prints a result, a reason and a fix. `--json` gives the old machine-readable form. `report` shows the installed version and one of six states.
- `uninstall` removes registrations that were edited, and those left after the installation directory was deleted. A settings file that is a link stays a link. Error messages name the file, line and column, never the content.
- Every hook has a limit of 30 seconds. On a busy PC the old 15 seconds could end the check before it decided.

**Tools and tests**

- `tools/check_upgrade.py`, `tools/live_check.py` and `tools/benchmark.py --baseline`. `tools/verify_session.py` prints a request to paste.
- CI adds macOS and updates from 0.2.0 and 0.3.0.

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
