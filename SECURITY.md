# Security and trust

This package helps text survive a shell. It is not a security boundary. A command runs unchecked when the hook is missing, untrusted, fails or times out, and a script file is never read. Access control, command approval, sandboxing and release authorization belong to the host and to you.

## Before you install

- Install from a source tree that you have reviewed, with an interpreter you trust.
- Keep the installed scripts, the host settings and a plugin directory outside repositories that other people can change.
- Codex records trust for the hook declaration, not for the scripts it starts. After an update, review the scripts too.

## What the hook reads and keeps

- The checkers get the event on standard input. They use the Python standard library only, never run the command, never open the network and never store the command text. Bash passes a very long event through a temporary file that it deletes at once.
- The host receives the reason for a block. The reason can contain the command name and a short excerpt, and the host may keep it in its own transcript.
- The registered Python commands ignore `PYTHON*` variables and the working directory. The plugin looks for Python on `PATH` and skips the workspace and the Microsoft Store aliases. If the only Python is inside the workspace, the check is off and the start notice says so.

## What the installer changes

- It writes the host settings file and one directory, `backtick-check-hook`, beside it. The record `state.json` in that directory lists the SHA-256 of each installed file. `doctor` and `report` compare them. This finds an accidental change. Someone who can write to the directory can change the record as well.
- It keeps no copy of your settings, because settings can hold secrets and a copy would spread them. If a change fails, the previous file and directory are put back.
- Codex and Antigravity get a second hook for the start of a conversation. It looks whether the registered Python and the scripts of the check still exist and prints a notice if not. It reads nothing else.

## Local diagnostics

The installed hooks count results in `.backtick-check-hook.HOST.sqlite3` beside the host settings, with the time of the latest event per result. For Claude Code, a call without a backtick adds one byte to `.backtick-check-hook.claude.plain`. Neither file holds command text, arguments, project names, session IDs or user IDs. Other users who can read the profile can see the counts and times.

- Counting is best effort. The host may stop a hook, Python may fail to start, or the file may be busy. A zero does not prove that the hook ran.
- A Claude Code event without a backtick counts as allowed without being parsed, so a malformed event counts too.
- `BACKTICK_CHECK_NO_STATS=1` in the environment of the host turns counting off. `install.py reset-stats --host HOST` clears the totals of one host.
- `uninstall` keeps both files. Close the host before you delete them.
- SQLite needs a local file system with working locks.

A session check saves a random number, the shell and the start time in `.backtick-check-hook.HOST.probe` and creates empty files for the results. It accepts results for ten minutes. `tools/verify_session.py clear --host HOST` removes them. Anyone who can write to the profile can fake these files, so look at the output of the host yourself. The tool never grants trust and never records a confirmation on its own.

## Report a problem

Use the **Issues** tab of this repository for anything that can be public. For a sensitive report use **Security → Report a vulnerability** if the repository offers it. If it does not, open an issue that asks for a private contact and leave the details out.

Include the host version, the shell, the operating system and what you expected and saw. Use synthetic commands without credentials or private content.
