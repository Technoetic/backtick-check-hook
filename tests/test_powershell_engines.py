"""검사기가 읽은 자리를 실제 PowerShell 5.1·7의 구문 트리와 맞추고, PowerShell 7에서 Codex 어댑터를 돌린다.

명령은 해석만 하고 실행하지 않는다. 문자열의 자리와 값, 주석의 자리, gh·git 명령의 자리, 대입문의 범위를 비교한다.
"""
import json
import os
import re
import shutil
import subprocess
import unittest

from isolated_home import MARKER
from test_codex_ps_publish_hook import INSTALLED, PROBE, payload
from test_ps_publish_guard import ALLOW, BLOCK, DATA, EVIDENCE, UNTERMINATED, _cases, g, text_of


PARSER = r"""
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$reader = New-Object System.IO.StreamReader([Console]::OpenStandardInput(), $utf8)
$texts = ConvertFrom-Json $reader.ReadToEnd()
$language = 'System.Management.Automation.Language.'
$command = ($language + 'CommandAst') -as [type]
$assignment = ($language + 'AssignmentStatementAst') -as [type]
$expandable = ($language + 'StringExpandableToken') -as [type]
$trees = foreach ($text in $texts) {
    $tokens = $null; $errors = $null
    $tree = [System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$tokens, [ref]$errors)
    $commands = foreach ($x in $tree.FindAll({ param($n) $n -is $command }, $true)) {
        @{ name = [string]$x.GetCommandName(); start = $x.CommandElements[0].Extent.StartOffset }
    }
    $assignments = foreach ($x in $tree.FindAll({ param($n) $n -is $assignment }, $true)) {
        @{ start = $x.Extent.StartOffset; value = $x.Right.Extent.StartOffset; end = $x.Extent.EndOffset }
    }
    $found = New-Object System.Collections.ArrayList
    $stack = New-Object System.Collections.Stack
    foreach ($x in $tokens) { $stack.Push($x) }
    while ($stack.Count) {
        $x = $stack.Pop()
        if ([string]$x.Kind -match '^(Comment|(Here)?String(Literal|Expandable))$') {
            [void]$found.Add(@{ kind = [string]$x.Kind; start = $x.Extent.StartOffset; end = $x.Extent.EndOffset; value = [string]$x.Value })
        }
        if ($x -is $expandable -and $x.NestedTokens) { foreach ($y in $x.NestedTokens) { $stack.Push($y) } }
    }
    @{ errors = $errors.Count; commands = @($commands); assignments = @($assignments); tokens = @($found) }
}
$bytes = $utf8.GetBytes((ConvertTo-Json @{ major = $PSVersionTable.PSVersion.Major; trees = @($trees) } -Depth 6 -Compress))
$out = [Console]::OpenStandardOutput(); $out.Write($bytes, 0, $bytes.Length); $out.Flush()
"""


def _texts():
    """이름마다 명령. 시험 표와 독립 문제를 모두 쓴다."""
    found = {}
    for table in (BLOCK, ALLOW, UNTERMINATED):
        found.update(_cases(table))
    found.update({"evidence-%d" % i: "Set-Content x.md \"" + text_of(body) + "\"" for i, body in enumerate(EVIDENCE)})
    with open(DATA, encoding="utf-8") as stream:
        found.update({case["id"]: case["command"] for case in map(json.loads, stream)})
    return found


class SyntaxTreeTests(unittest.TestCase):
    def differences(self, text, tree, major):
        """실제 해석과 다르게 읽은 것들."""
        read = g._Read()
        g._read_code(text, 0, read)
        code, _ = g._views(text, read)
        stmts, sinks, *_ = g._structure(code)
        wrong = []
        strings = {start: (end, ticks) for start, end, ticks in read.strings}
        literals = {start: end for start, end, _ in read.literals}
        comments = {(start, end) for start, end, kind in read.spans if kind == "cm" and text[start] != "`"}
        seen = set()
        for token in tree["tokens"]:
            kind, start, end = token["kind"], token["start"], token["end"]
            if kind == "Comment":
                seen.add((start, end))
                continue
            here = kind.startswith("Here")
            body = g._HERE_OPEN.match(text, start).end() if here else start + 1
            if kind.endswith("Literal"):
                stop = literals.get(body)
                value = None if stop is None else g._literal(text, body, stop, not here)[0]
            else:
                stop, ticks = strings.get(body, (None, None))
                value = None if stop is None else g._value(text, body, stop, ticks)[0]
            if here and value is not None:
                value = value[:-1] if value[-1:] == "\r" else value
            differs_by_version = "`e" if major == 5 else "`u{"
            if value != token["value"] and not (value is not None and differs_by_version in text[start:end]):
                wrong.append((kind, text[start:end][:80], value, token["value"]))
        if comments != seen:
            wrong.append(("comments", sorted(comments), sorted(seen)))
        starts = {command["start"] for command in tree["commands"]}
        real = {c["start"] for c in tree["commands"] if re.fullmatch(r"(?i)(.*[\\/])?(gh|git)(\.exe|\.cmd)?", c["name"])}
        mine = {pos for pos, kind, _ in sinks if kind == "native" or kind == "call" and pos in real}
        # sudo git ...의 git은 구문으로는 인자지만 명령으로 본다
        if real - mine or {pos for pos in mine - starts if not re.search(r"\w\s+$", code[:pos])}:
            wrong.append(("commands", sorted(real), sorted(mine)))
        for item in tree["assignments"]:
            if not any(s.value is not None and s.start <= item["start"] <= s.start + 8 and s.value <= item["value"]
                       and s.end >= item["end"] and not code[item["end"]:s.end].strip() for s in stmts):
                wrong.append(("assignment", text[item["start"]:item["end"]][:80]))
        return wrong

    def check_engine(self, exe, major, unreadable=()):
        texts = _texts()
        proc = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", PARSER],
                              input=json.dumps(list(texts.values())).encode(), capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(result["major"], major)
        self.assertEqual(len(result["trees"]), len(texts))
        broken = set()
        for (name, text), tree in zip(texts.items(), result["trees"]):
            if tree["errors"]:                 # 이 판이 해석하지 못하는 글에는 맞춰 볼 구문 트리가 없다
                broken.add(name)
                continue
            with self.subTest(case=name):
                self.assertEqual(self.differences(text, tree, major), [], text)
        never_closed = {name for name in texts if name.startswith("unterminated-")} | set(UNTERMINATED)
        # 히어스트링의 마지막 글자가 백틱이면 줄바꿈이 이스케이프되어 "@가 닫는 표지로 읽히지 않는다
        never_closed |= {"here-string-last-line", "here-string-last-line-variable"}
        if major == 7:                         # 7은 `u 뒤에 {가 없으면 오류로 본다: `user`
            unreadable = {name for name, text in texts.items() if self.has_open_unicode_escape(text)}
        self.assertEqual(broken, never_closed.union(unreadable))

    def has_open_unicode_escape(self, text):
        read = g._Read()
        g._read_code(text, 0, read)
        return any(text[p + 1:p + 2] == "u" and text[p + 2:p + 3] != "{" for p in read.live())

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
    def test_windows_powershell(self):
        self.check_engine("powershell.exe", 5, {"after-and-and", "after-background", "console-after-background",
                                                "stdin-next-line", "stdin-next-line-argument"})

    def test_powershell_seven(self):
        exe = os.environ.get("BACKTICK_TEST_PWSH") or shutil.which("pwsh")
        if not exe:
            self.skipTest("PowerShell 7 executable not installed")
        self.check_engine(exe, 7)


@unittest.skipUnless(os.name == "nt", "validates the Windows PowerShell adapter")
class AdapterTests(unittest.TestCase):
    def test_powershell_seven_runs_codex_adapter(self):
        exe = os.environ.get("BACKTICK_TEST_PWSH") or shutil.which("pwsh")
        if not exe:
            self.skipTest("PowerShell 7 executable not installed")
        for text, denied in [(PROBE, True), ('Write-Output "a`tb"', False), ("echo plain", False)]:
            with self.subTest(command=text):
                proc = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                       "-File", *INSTALLED], input=payload(text), capture_output=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                if denied:
                    result = json.loads(proc.stdout)["hookSpecificOutput"]
                    self.assertEqual(result["permissionDecision"], "deny")
                    self.assertIn(MARKER, result["permissionDecisionReason"])
                    self.assertIn("1:61, 1:63", result["permissionDecisionReason"])
                else:
                    self.assertEqual(proc.stdout, b"")


if __name__ == "__main__":
    unittest.main()
