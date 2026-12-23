"""PowerShell 검사기의 판정·안내문·프로토콜·시간 시험.

표에 쓰는 글자(모두 백틱으로 바뀐다)
  ¤  막는 근거로 집어야 하는 백틱. 하나라도 있으면 그 명령은 막혀야 한다
  ¬  근거로 집으면 안 되는 백틱. ¤ 없이 ¬만 있으면 그 명령은 통과해야 한다
  ¨  ``의 둘째 백틱(위치로 세지 않는다)
막았는지만 보면 엉뚱한 이유로 막힌 시험이 통과한다. 그래서 어느 백틱 때문에 막았는지까지 맞춘다.
"""
import collections
import io
import json
import os
import re
import subprocess
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from timing_limits import timing_limit  # noqa: E402

SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
SCRIPT = os.path.join(SCRIPTS, "ps_publish_guard.py")
DATA = os.path.join(HERE, "data", "powershell_cases.jsonl")
BT = "`"

sys.path.insert(0, SCRIPTS)
import ps_publish_guard as g  # noqa: E402


def text_of(marked):
    return re.sub("[¤¬¨]", BT, marked)


def marks_of(marked):
    return [m.start() for m in re.finditer("¤", marked)]


def _cases(table):
    return {name: text_of(marked) for name, marked in table.items()}


# 글 하나 안에서 무엇이 증거인가. Set-Content의 큰따옴표 글로 넣어 본다
EVIDENCE = (
    # 닫는 백틱 뒤: 공백, 문장부호, 한글, 줄바꿈, 글의 끝
    "use ¤x¤ now", "use ¤widget¤. Then", "값은 ¤x¤입니다", "use ¤x¤\nnext line", "see ¤x¤/¤y¤ here", "a ¤x¤-based one",
    "run ¬nuclear¤ now", "¬tabular¤ data", "¤값¤ 은",
    # 여는 백틱: 제어 문자가 되거나 사라지는 글자
    "¤abc123¤ now", "¤build¤ now", "¤foo¤ now", "¤verify¤ now", "¤env¤ now", "¤echo¤ now", "¤1.2.3¤ now", "¤0x1F¤ now", "a ¤.env¤ file",
    "the ¤-Force¤ flag", "¤/etc/hosts¤ file", "¤_private¤ name", "¤u{1F600} hi",
    # `r: 글자가 이어지면 코드 표기, 아니면 줄 되돌림
    "¤run¤ now", "we¤re here", "10%¬r20%", "a¬r¬nb", "¬r다음", "a¬r?¬nb",
    # `n·`t: 뜻이 분명한 이스케이프와 코드 낱말
    "a¬nb", "a¬tb", "- one¬n- two", "¬n¬n끝", "id¬tname¬tsize", "id¬ttext¬ttype", "name¬text¬tsize", "a¬none of these", "¬tasks left",
    "- ¤npm¬n- ¤test¬n", "¤name: x", "¤newValue¬n", "¤node_modules¬n", "¤type¬r¬n", "¬nnew line", "¬tag1¬n", "¤nullable¬n", "¤tsconfig.json¬n",
    # 아포스트로피 대신 쓴 백틱
    "don¤t stop", "it isn¤t¬n", "DON¤T, X", "main¬t$x", "Chain¬t$x", "certain¬t: 1", "in¬t: 1", "can¬tbox",
    "Ask Don¬n- next",
    # ``: 백틱 글자
    "use ¬¨x¬¨ now", "¬¨npm¬¨ and ¬¨test¬¨", "¬¨a¬¨ ¬¨n¬¨ now", "use ¬¨x¤¨n", "use ¬¨x¤¨n- y", "use ¬¨x¬¨next", "use ¬¨x¤¨r¬n", "¬nuclear_¤¨next",
    "¬¨¬¨¬¨n next", "¬¨¬¨¬¨bash¬nmake¬n¤¨¬¨nThat", "¬¨¬¨code¬¨¬¨ x", "¤npm test¤¨next", "¬nuclear test¤¨next", "¬nuclear test ¬¨next¬¨ x",
    "¤¨¤text¬n", "¤¨¤rust¬n", "¤¨¬nim¬n", "job:¬¨t¬$name¬¨n", "copy ¬¨\n  to ¬¨n", "a ¬¨ b ¬¨n",
    "¬¨a¬¨, ¬¨n¬¨ now", "use ¬¨x¤¨n and ¬¨y¤¨n", "¬nuse this:¬n¬¨next¬¨ b", "¬nuse the mark x¬¨.", "¬nuclear ¬$x test¤¨next",
    "¬¨¬¨¬¨¬¨n next", "¬¨¬¨¬¨bash¬nmake¬n¬¨¬¨¬¨¬nThat",
    # `$
    "costs ¬$5", "¬$HOME is", "use ¬$HOME¤ here", "set ¬$A¤, ¬$B¤, now",
    # 이스케이프뿐인 글은 일부러 쓴 구분자다
    "¬f", "¬a¬b", "¬0", "x¤f",
    # NUL 구분자, ANSI 색
    "a¬0 b", "¬e[31mred¬e[0m", "¬e]0;title",
    "이름¬0값", "see ¤x¤ [link]",
    # 변수 이름을 끊는 백틱
    "$name¬_x", "$major¬.$minor", "$a¬-$b", "$w¬x$h", "$v¬2", "$count¬개", "$a¬: b", "$a¬[0]", "$a¬(b)", "$env:NAME¬_x", "¬nTotal $count¬개", "¬nTotal $x¬.",
    "$name¤build", "$name¤a", "$name¤0a", "¬$name¤을 봅니다", "¬nano $x¤. End", "$count ¤개",
    "$name¤→ next",
    # 결과가 같은 군더더기 이스케이프
    "issue ¬#12", "a¬, b¬, c", "¬[x¬]", "¬(a¬) ¬[b¬]", "¬{¬(a¬)¬}", "¬@¬{ a = 1 ¬}", "50¬% off", "it¬'s", "¬- one¬n¬- two", "C:¬\\x",
    "¤@types¤, b", "¤(x¤, y", "¤#id¤ and ¤! y", "¬nano¤, vim", "¬nano¤) x", "¤<b¤> ¤, ¤#x",
    "¤@types¤ b", "pass ¤-Force now", "¬nsee ¬[x¬]", "¬nmail me¬@b.co",
)

# 큰따옴표로 감싼 인자를 gh·git에 넘길 때만 문제가 되는 `" (Windows PowerShell 5.1)
QUOTES = {
    "say ¤\"hi¤\" now": True,
    "{¤\"a¤\": 1}": True,
    "label ¤\"x¤\"": True,
    "¬\"whole argument¬\"": False,
    "¬\"": False,
    "\\¬\"hi\\¬\" now": False,
    "a¬n b": False,
    "¬\", ¬\"": False,
    ", ¬\"": False,
}

BLOCK = {
    # 하위 명령은 가리지 않는다. 글이 인자로 들어가면 깨진 채로 전달된다
    "dq-notes": "gh release create v1 --notes \"use ¤widget¤ now\"",
    "pr-body": "gh pr create --title \"t\" --body \"see ¤x¤ now\"",
    "issue-comment-attached": "gh issue comment 5 -b\"see ¤x¤ now\"",
    "gh-api-field": "gh api repos/o/r/issues -f title=t -f body=\"use ¤x¤ now\"",
    "gh-api-field-attached": "gh api repos/o/r/issues -fbody=\"use ¤x¤ now\"",
    "gh-workflow-field": "gh workflow run build.yml -f notes=\"use ¤x¤ now\"",
    "gh-gist": "gh gist create -d \"use ¤x¤ now\" a.txt",
    "git-commit": "git commit -m \"fix: handle ¤mode¤ key\"",
    "git-commit-am": "git commit -am \"fix ¤x¤ now\"",
    "git-config": "git config alias.x \"use ¤x¤ now\"",
    "git-log-grep": "git log --grep=\"use ¤x¤ now\"",
    "git-path-with-space": "git -C \"D:\\my repo\" commit -m \"a ¤b¤ c\"",
    "git-options-before-subcommand": "git -c user.name=\"J D\" --git-dir D:/r/.git tag -a v1 -m \"v1 ¤tag¤ now\"",
    "bare-word": "git commit -mfix¤ed",
    "bare-word-after-string": "git commit -m \"a ¤b¤ c\" -m x¤run",
    "bare-hash-after-escaped-hash": "git commit -m ¬##1 -m \"use ¤x¤ now\"",
    "bare-code-word": "gh pr comment 1 -b ¤npm",
    "bare-run": "gh pr comment 1 -b x¤run",
    "bare-r-before-the-next-flag": "gh pr comment 1 -b ¤rm -R o/r",
    "smart-quotes": "gh release create v1 --notes “use ¤x¤ now”",
    "both-title-and-body": "gh pr create --title \"a ¤x¤ b\" --body \"c ¤y¤ d\"",
    # 부르는 법
    "full-path": "& \"C:\\Program Files\\GitHub CLI\\gh.exe\" release create v1 --notes \"x ¤y¤ z\"",
    "full-path-bare": "C:\\tools\\gh.exe pr comment 1 -b \"x ¤y¤ z\"",
    "call-name": "& gh pr comment 1 -b \"x ¤y¤ z\"",
    "call-quoted-name": "& 'git' commit -m \"x ¤y¤ z\"",
    "call-here-string": "& @'\ngit\n'@ commit -m \"x ¤y¤ z\"",
    "call-quoted-name-bracket-word": "& 'git' [x]#1 commit -m \"x ¤y¤ z\"",
    "call-double-quoted-name-bracket-word": "& \"git\" [x]#1 commit -m \"x ¤y¤ z\"",
    "call-variable-name": "$ghExe = $env:TOOL; & $ghExe pr comment 1 -b \"x ¤y¤ z\"",
    "call-variable-value": "$tool = 'C:/bin/git.exe'; & $tool commit -m \"x ¤y¤ z\"",
    "call-expression": "& (Get-Command gh).Source pr comment 1 -b \"x ¤y¤ z\"",
    "call-braced-variable": "& ${ghExe} pr comment 1 -b \"x ¤y¤ z\"",
    "call-variable-wrapper": "& $sudo git commit -m \"x ¤y¤ z\"",
    "call-here-string-bracket-word": "& @'\ngit\n'@ [x]#1 commit -m \"x ¤y¤ z\"",
    "two-damaged-texts": "git commit -m \"a ¤x¤ b\"; Add-Content a.md \"c ¬y¬ d\"",
    "wrapped": "sudo git commit -m \"x ¤y¤ z\"",
    "assignment": "$r=gh release create v1 --notes \"use ¤x¤ now\"",
    "in-if-block": "if ($false) { gh release create v1 --notes \"use ¤x¤ here\" }\n'after'",
    "in-if-condition": "if (git commit -m \"use ¤x¤ here\") { 1 }",
    "in-else": "if ($a) { 1 }\nelse { git commit -m \"use ¤x¤ here\" }",
    "in-try-catch": "try { 1 } catch { git commit -m \"use ¤x¤ here\" }",
    "in-loop": "foreach ($n in 1,2) {\n  gh issue comment $n --body \"Fixed in ¤v1¤ now\"\n}",
    "in-script-block-variable": "$job = { git commit -m \"use ¤x¤ here\" }",
    "in-subexpression": "Write-Output \"res: $(gh pr comment 1 -b \"use ¤x¤ here\")\"",
    "in-here-subexpression": "Write-Output @\"\n$(gh pr comment 1 -b \"use ¤x¤ here\")\n\"@",
    "in-hash-value": "$h = @{ id = gh pr comment 1 -b \"use ¤x¤ here\" }",
    "after-and-and": "git add -A && git commit -m \"use ¤x¤ here\"",
    "after-background": "git tag -l & gh pr comment 1 -b \"use ¤x¤ here\"",
    "after-flag-at-line-end": "git tag v1 -f\ngit commit -m \"use ¤x¤ here\"",
    "after-equals-at-line-end": "git tag -l --contains=\ngit commit -m \"use ¤x¤ here\"",
    "after-increment": "$i++\ngit commit -m \"use ¤x¤ here\"",
    "after-flag-in-parentheses": "$s = (git status -s)\ngit commit -m \"use ¤x¤ here\"",
    "after-harmless-call": "& $digits a; git commit -m \"use ¤x¤ here\"",
    "after-harmless-new-item": "New-Item d -ItemType Directory; git commit -m \"use ¤x¤ here\"",
    "after-harmless-iex": "iex 'git add ¬#x'; git commit -m \"use ¤x¤ here\"",
    "after-harmless-cmd": "cmd /c dir; git commit -m \"use ¤x¤ here\"",
    "after-harmless-git": "git add a; iex 'git commit -m \"use ¤x¤ here\"'",
    "after-subexpression": "$(Get-Date); git commit -m \"use ¤x¤ here\"",
    "after-block-comment": "<# note #> git commit -m \"use ¤x¤ here\"",
    "after-empty-comment": "<##> git commit -m \"use ¤x¤ here\"",
    "after-stop-parsing": "git status --%\ngit commit -m \"use ¤x¤ here\"",
    "continuation": "gh ¬\n  release ¬\r\n  create v1 --notes \"use ¤x¤ now\"",
    "continuation-before-a-quote": "git commit -m ¬\n\"use ¤x¤ now\"",
    "continuation-before-a-quote-crlf": "git commit -m ¬\r\n\"use ¤x¤ now\"",
    "backtick-glued-to-a-word": "git tag v1¬\n  -m \"use ¤x¤ now\"",
    "hash-after-a-glued-backtick": "echo a¬\n#c; git commit -m \"use ¤x¤ now\"",
    "continuation-before-a-comment": "git log -1 ¬\n# it's\ngit commit -m \"use ¤x¤ now\"",
    "after-cr-only-comment": "# done\rgit commit -m \"use ¤x¤ now\"",
    # here-string과 표준 입력
    "dq-here-string": "$n = @\"\nUse ¤widget¤.\n\"@\ngh release edit v1 --notes $n",
    "here-string-quote-inside": "$n = @\"\n5\" wide, use ¤x¤ now\n\"@\ngh release create v1 --notes $n",
    "here-string-quote-first": "$n = @\"\n\"a\", use ¤x¤ now\n\"@\ngh release create v1 --notes $n",
    "here-string-empty": "$n = @\"\n\"@\ngh release create v1 --notes \"$n use ¤x¤ now\"",
    "here-string-address-first": "git commit -m @\"\na@b.co use ¤x¤ now\n\"@",
    "here-string-space-after-header": "$n = @\" \n5\" wide, use ¤x¤ now\n\"@\ngh release create v1 --notes $n",
    "here-string-inside-here-string": "git commit -m @\"\n$(@\"\nit's ¬n\n\"@)\nuse ¤x¤ now\n\"@",
    "text-before-subexpression": "git commit -m \"a; b $(Get-Date) use ¤x¤ now\"",
    "cr-here-string": "$n = @\"\r5\" wide, use ¤x¤ now\r\"@\rgh release create v1 --notes $n",
    "crlf-here-string": "$n = @\"\r\nUse ¤x¤.\r\n\"@\r\ngh release create v1 --notes $n",
    "here-string-last-line": "git commit -m @\"\nuse ¤x¤\n\"@",
    "curly-here-string": "$n = @\"\nuse ¤x¤ now\n”@\ngh release create v1 --notes $n",
    "stdin": "\"fix ¤x¤ now\" | git commit -F -",
    "stdin-here-string": "@\"\nfix ¤x¤ now\n\"@ | git commit -F -",
    "stdin-variable": "$b = \"use ¤x¤ now\"\n$b | gh issue comment 5 --body-file -",
    "stdin-next-line": "\"use ¤x¤ now\"\n  | gh pr comment 1 -F -",
    "stdin-next-line-argument": "Get-Content notes.txt\n  | gh pr create --title t --body \"use ¤x¤ now\"",
    "stdin-and-variable": "$a = \"use ¤x¤ now\"; $b = \"see ¤y¤ now\"; $a | gh pr comment 1 -F - -t $b",
    "pipe-from-new-item": "New-Item a.md | gh pr comment 1 -b \"use ¤x¤ now\"",
    "stdin-trailing-pipe": "\"use ¤x¤ now\" |\n  gh pr comment 1 -F -",
    "stdin-two-steps": "\"use ¤x¤ now\" | Out-String | gh pr comment 1 -F -",
    # 파일
    "set-content": "Set-Content notes.md \"use ¤x¤ now\"",
    "set-content-pipe": "\"use ¤x¤ now\" | Set-Content notes.md; gh release create v1 -F notes.md",
    "set-content-second-segment": "$x | ForEach-Object { \"use ¤x¤ now\" } | Out-File a.md",
    "add-content-variable": "$b = \"use ¤x¤ now\"\nAdd-Content notes.md $b",
    "out-file": "$b = @\"\nUse ¤x¤ now\n\"@\n$b | Out-File -FilePath body.md -Encoding utf8",
    "tee": "\"use ¤x¤ now\" | Tee-Object a.md",
    "new-item-value": "New-Item a.md -Value \"use ¤x¤ now\"",
    "new-item-short-value": "ni a.md -v \"use ¤x¤ now\"",
    "alias-sc": "sc a.md \"use ¤x¤ now\"",
    "redirect": "\"use ¤x¤ now\" > a.md",
    "redirect-append": "echo \"use ¤x¤ now\" >> a.md",
    "redirect-one": "echo \"use ¤x¤ now\" 1> a.md",
    "redirect-all": "echo \"use ¤x¤ now\" *> a.md",
    "redirect-no-space": "Write-Output \"use ¤x¤ now\">a.md",
    "write-all-text": "[IO.File]::WriteAllText(\"a.md\", \"use ¤x¤ now\")",
    "write-all-lines": "$t = \"use ¤x¤ now\"; [System.IO.File]::WriteAllLines('a.md', $t)",
    "append-all-text": "[IO.File]::AppendAllText('a.md', \"use ¤x¤ now\")",
    "stream-writer": "$w = [IO.StreamWriter]::new('a.md')\n$w.WriteLine(\"use ¤x¤ now\")\n$w.Close()",
    "stream-writer-inline": "(New-Object IO.StreamWriter a.md).Write(\"use ¤x¤ now\")",
    "redirect-subexpression": "$(\"use ¤x¤ now\") > a.md",
    "redirect-after-subexpression": "\"$(Get-Date) use ¤x¤ now\" > a.md",
    "export-csv": "[pscustomobject]@{ a = \"use ¤x¤ now\" } | Export-Csv a.csv",
    # 변수를 따라간다
    "variable": "$n = \"use ¤x¤ here\"; gh release create v1 --notes $n",
    "variable-in-string": "$n = \"use ¤x¤ here\"; gh release create v1 --notes \"$n (#12)\"",
    "variable-equals": "$n = \"use ¤x¤ here\"; gh release create v1 --notes=$n",
    "variable-two-hops": "$a = \"use ¤x¤ here\"; $b = $a; $c = $b; gh release create v1 --notes $c",
    "variable-braced": "${n} = \"use ¤x¤ here\"; gh release create v1 --notes ${n}",
    "variable-scoped": "$script:n = \"use ¤x¤ here\"; gh release create v1 --notes $n",
    "variable-drive": "${variable:n} = \"use ¤x¤ here\"; gh release create v1 --notes $n",
    "variable-env": "$env:BODY = \"use ¤x¤ here\"; gh pr comment 5 --body $env:BODY",
    "variable-typed": "[string]$n = \"use ¤x¤ here\"; gh pr comment 5 --body $n",
    "variable-case": "$Body = \"use ¤x¤ here\"; gh pr comment 5 --body $body",
    "variable-append": "$b = \"## A¬n\"; $b += \"- ¤x¤ added¬n\"; gh pr comment 5 --body $b",
    "variable-list-add": "$l = @(); $l.Add(\"- ¤x¤ here\"); gh pr comment 5 --body ($l -join \"¬n\")",
    "variable-string-builder": "$sb = [Text.StringBuilder]::new()\n[void]$sb.AppendLine(\"- ¤x¤ here\")\ngh pr comment 5 --body $sb.ToString()",
    "variable-property": "$o = @{}; $o.body = \"use ¤x¤ here\"; gh pr comment 5 --body $o.body",
    "variable-next-line": "$n =\n  \"use ¤x¤ here\"\ngh release create v1 --notes $n",
    "variable-format": "$n = \"a {0}\" -f\n  \"use ¤x¤ here\"\ngh release create v1 --notes $n",
    "variable-format-comment": "$n = \"a {0}\" -f # fmt\n  \"use ¤x¤ here\"\ngh release create v1 --notes $n",
    "variable-comma": "$n = \"a\",\n  \"use ¤x¤ here\"\ngh release create v1 --notes $n",
    "variable-plus": "$n = $a+\n  \"use ¤x¤ here\"\ngh release create v1 --notes $n",
    "variable-number-plus": "$n = 1, 2 +\n  \"use ¤x¤ here\"\ngh release create v1 --notes $n",
    "variable-with-quotes": "$n = \"say ¬\"hi¬\" and ¤x¤ now\"; gh pr comment 1 -b $n",
    "variable-and-args": "$n = \"use ¤x¤ here\"; $o = \"see ¬y¬ here\"; & { gh pr comment 1 -b $n $args }",
    "variable-if": "$n = if ($a) { \"use ¤x¤ here\" } else { \"ok\" }; gh release create v1 --notes $n",
    "variable-else": "$n = if ($a) { \"ok\" }\nelse { \"use ¤x¤ here\" }\ngh release create v1 --notes $n",
    "variable-in-condition": "if ($n = \"use ¤x¤ here\") { gh release create v1 --notes $n }",
    "variable-call-block": "$n = & { \"use ¤x¤ here\" }; gh release create v1 --notes $n",
    "variable-foreach": "foreach ($n in @(\"use ¤x¤ here\")) { gh release create v1 --notes $n }",
    "variable-subexpression": "$($n = \"use ¤x¤ here\"; gh release create v1 --notes $n)",
    "variable-set-variable": "Set-Variable n \"use ¤x¤ here\"; gh release create v1 --notes $n",
    "variable-set-by-pipe": "\"use ¤x¤ here\" | Set-Variable n; gh release create v1 --notes $n",
    "variable-out-variable": "Get-Item a -OutVariable n; $m = \"use ¤x¤ here\"; gh release create v1 --notes $n",
    "variable-matches": "if (\"use ¤x¤ here\" -match \"(.*)\") { gh release create v1 --notes $Matches[1] }",
    "variable-splat": "$p = @{ notes = \"use ¤x¤ here\" }; gh release create v1 @p",
    "variable-splat-array": "$a = @('pr', 'comment', '5', '-b', \"use ¤x¤ here\")\ngh @a",
    "pipeline-item": "\"use ¤x¤ here\" | ForEach-Object { gh release create v1 --notes $_ }",
    "pipeline-item-two-hops": "\"use ¤x¤ here\" | ForEach-Object { $a = $PSItem; $b = $a; if ($b) { gh release create v1 --notes $b } }",
    "pipeline-item-variable": "$l = \"use ¤x¤ here\"; $l | ForEach-Object { gh release create v1 --notes $_ }",
    "switch-item": "switch (\"use ¤x¤ here\") { default { gh release create v1 --notes $_ } }",
    "function-parameter": "function Send($m) { gh release create v1 --notes $m }\nSend \"use ¤x¤ here\"",
    "function-param-block": "function Send { param($n, $m) gh issue comment $n -b $m }\nSend 5 \"use ¤x¤ here\"",
    "function-parameter-variable": "function Send($m) { gh release create v1 --notes $m }\n$t = \"use ¤x¤ here\"; Send $t",
    "function-args": "function Send { gh release create v1 --notes $args[0] }; Send \"use ¤x¤ here\"",
    "script-block-args": "& { $m = $args[0]; gh release create v1 --notes $m } \"use ¤x¤ here\"",
    "script-block-args-by-pipe": "& { $args[0] | gh pr comment 1 -F - } \"use ¤x¤ here\"",
    "script-block-param": "& { param($m) gh release create v1 --notes $m } \"use ¤x¤ here\"",
    # 간접 실행: 작은따옴표 안의 글도 코드로 실행된다
    "invoke-expression": "Invoke-Expression 'gh release create v1 --notes \"use ¤x¤ now\"'",
    "iex-pipe": "'gh pr comment 3 --body \"see ¤x¤ now\"' | iex",
    "iex-variable": "$c = 'gh release create v1 --notes \"use ¤x¤ now\"'; Invoke-Expression $c",
    "iex-here-string": "$c = @'\ngh release create v1 --notes \"use ¤x¤ now\"\n'@\nInvoke-Expression $c",
    "iex-nested": "iex 'iex ''gh release create v1 --notes \"use ¤x¤ now\"'''",
    "iex-at-the-limit": "iex 'iex ''iex ''''git commit -m \"a ¤b¤ c\"'''''''",
    "iex-doubled-quotes": "iex \"git commit -m \"\"use ¬¤x¬¤ now\"\"\"",
    "iex-double-quoted": "iex \"git commit -m 'use ¤x¤ now'\"",
    "powershell-command": "powershell -NoProfile -c 'git commit -m \"a ¤b¤ c\"'",
    "pwsh-command": "pwsh.exe -NoProfile -Command 'gh issue comment 5 --body \"see ¤x¤ now\"'",
    "powershell-double-quoted": "powershell -Command \"git commit -m 'use ¤x¤ now'\"",
    "powershell-writes-file": "powershell -Command \"Set-Content a.md 'use ¤x¤ now'\"",
    "powershell-path": "& \"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe\" -c 'git commit -m \"a ¤b¤ c\"'",
    "powershell-variable": "$ps = 'pwsh'; & $ps -c 'git commit -m \"a ¤b¤ c\"'",
    "script-block-create": "[scriptblock]::Create('gh release create v1 --notes \"use ¤x¤ now\"').Invoke()",
    "cmd": "cmd /c \"git commit -m \"\"fix ¤x¤ now\"\"\"",
    "bash": "bash -c \"git commit -m 'fix ¤x¤ now'\"",
    "start-process": "Start-Process gh -ArgumentList \"pr comment 1 -b 'use ¤x¤ now'\"",
    "start-process-powershell": "Start-Process powershell -ArgumentList '-c', 'git commit -m \"a ¤b¤ c\"'",
    "start-process-writes-file": "Start-Process $shell -ArgumentList \"-c Set-Content a.md 'use ¤x¤ now'\"",
    # 주석이 시작하는 자리(실제 토큰과 대조한 것)
    "comment-after-closing-quote": "Write-Output \"done\"# don't\ngh release create v1 --notes \"use ¤x¤ now\"",
    "hash-after-equals-is-text": "gh api repos/o/r/issues -f title=#42 -f body=\"use ¤x¤ now\"",
    "hash-after-string-inside-word": "gh api repos/o/r/issues -f body=\"see\"#42 -f title=\"a ¤x¤ now\"",
    "hash-inside-bare-word": "gh release create v1 --notes a#b¤x",
    "hash-after-bracket-inside-word": "gh api repos/o/r -f title=[x]#1 -f body=\"use ¤x¤ now\"",
    "bracket-word-in-argument": "gh issue create --label [x]#1 --body \"use ¤x¤ now\"",
    "hash-in-argument-variable": "echo $a#b; git commit -m \"use ¤x¤ now\"",
    "hash-after-comma-variable": "echo a,$b#c; git commit -m \"use ¤x¤ now\"",
    "hash-after-bracket-word-and-variable": "echo [x] $b#c; git commit -m \"use ¤x¤ now\"",
    "hash-after-subexpression-inside-word": "echo a$(1)#c; git commit -m \"use ¤x¤ now\"",
    "hash-after-subexpression-after-variable": "echo $a$(1)#c; git commit -m \"use ¤x¤ now\"",
    "hash-before-a-quote": "gh api x -f title=a#\"b ¤x¤ now\"",
    "hash-after-backtick-command": "¬Write-Output [x]#1; git commit -m \"use ¤x¤ now\"",
    "hash-after-called-subexpression": "& $($tool) [x]#1; git commit -m \"use ¤x¤ now\"",
    "hash-after-empty-block": "Invoke-Command {} [x]#1; git commit -m \"use ¤x¤ now\"",
    "comment-mark-after-variable": "echo $a<#c; git commit -m \"use ¤x¤ now\"",
    "at-quote-after-variable": "echo $a@\"\nb\"; git commit -m \"use ¤x¤ now\"",
    "comment-mark-inside-word": "gh api x -f a=b<#c -f body=\"use ¤x¤ now\"",
    "stop-parsing-mark-inside-word": "git commit -m a--% \"use ¤x¤ now\"",
    "stop-parsing-mark-before-letters": "git commit --%x -m \"use ¤x¤ now\"",
    "curly-single-here-closer": "$n = @'\nUse ¬x¬.\n’@\ngh release create v1 --notes \"use ¤y¤ now\"",
    "at-quote-inside-word": "gh api x -f a=@\"\nb\" -f c=\"use ¤x¤ now\"",
}

ALLOW = {
    # 뜻이 분명한 이스케이프는 게시 명령에서도 통과한다
    "newline-in-commit": "git commit -m \"subject¬n¬n- one¬n- two\"",
    "simple-commit-subject-body": "git commit -m \"subject¬nbody\"",
    "newline-in-body": "gh pr create --title t --body \"## Summary¬n- one¬n- two\"",
    "newline-join": "gh pr comment 5 --body ((Get-Content a.md) -join \"¬n\")",
    "crlf-replace": "$c = (Get-Content a.txt -Raw) -replace \"¬r¬n\", \"¬n\"; Set-Content a.txt $c; git commit -m 'x'",
    "bare-newline": "gh issue comment 5 --body a¬nb",
    "escaped-backticks": "git commit -m \"handle ¬¨null¬¨\"",
    "escaped-dollar": "git commit -m \"expand ¬$HOME\"",
    "git-format-tab": "git log --format=\"%h ¬t %s\"",
    "bare-space": "git add C:\\my¬ files\\a.md",
    "bare-nul": "gh api x -f a=b¬0",
    "bare-quotes": "gh api graphql -f query=¬\"{a}¬\"",
    "bare-dollar": "$n = \"use ¬x¬ now\"; gh pr comment 1 -b ¬$n",
    "empty-here-string": "git commit -m \"a¬nb\" -m @\"\n\"@",
    "top-level-param": "param($m = 'a')\ngit commit -m \"a¬nb\"",
    # 백틱이 글자로 남는 자리
    "notes-file": "gh release create v1 --notes-file notes.md --title \"v1\"",
    "single-quotes": "gh release create v1 --notes 'use ¬widget¬ now'",
    "curly-single-quotes": "gh release create v1 --notes ‘use ¬x¬’",
    "doubled-single-quote": "git commit -m 'it''s ¬fine¬'",
    "sq-here-string": "$n = @'\nUse ¬widget¬.\n'@\ngh release edit v1 --notes $n",
    "comment-only": "# note: ¬x¬\ngh release create v1 --notes-file n.md",
    "block-comment": "<# ¬x¬ #>\ngit commit -F msg.txt",
    "stop-parsing": "git commit --% -m \"use ¬x¬ now\"",
    "stop-parsing-until-pipe": "git log --% \"a|b ¬x¬ c\" | more",
    "stop-parsing-variable": "$msg = \"use ¬x¬ now\"; git log --% $msg",
    # 줄 이음
    "line-continuation": "gh release create v1 ¬\n  --notes-file n.md",
    "line-continuation-crlf": "gh release create v1 ¬\r\n  --notes-file n.md",
    "line-end-after-a-glued-backtick-crlf": "git tag v1¬\r\n\"use ¬x¬ now\"",
    "line-continuation-cr": "gh release create v1 ¬\r  --notes-file n.md",
    # 깨진 글이 화면에만 나간다
    "not-publishing": "Write-Output \"a¬nb\"",
    "console-only": "Write-Host \"use ¬x¬ now\"; git commit -F msg.txt",
    "console-bare-string": "\"use ¬x¬ now\"\ngit commit -F msg.txt",
    "console-before-args": "Write-Output \"use ¬x¬ now\"; & { git commit -m $args[0] } 'a'",
    "console-mentions-gh": "Write-Output \"hint: gh release create v1 --notes use ¬x¬ now\"",
    "console-echo-gh": "echo git \"use ¬x¬ now\"",
    "console-dot-git": "echo . git \"use ¬x¬ now\"",
    "console-equals": "Write-Output result = git \"use ¬x¬ now\"",
    "console-word-after-paren": "Write-Output (Get-Date) git \"use ¬x¬ now\"",
    "console-string-before-args": "\"use ¬x¬ now\"; & { git commit -m $args[0] } 'a'",
    "console-after-background": "git fetch & Write-Output \"use ¬x¬ now\"",
    "console-after": "gh pr create --body-file draft.md; Write-Host \"¬x¬ done\"",
    "downstream-of-gh": "gh pr list | Select-String \"use ¬x¬ now\"",
    "downstream-block": "gh pr list | ForEach-Object { \"use ¬x¬ $_\" }",
    "stderr-redirect": "Write-Output \"use ¬x¬ now\" 2> err.txt",
    "merge-redirect": "Write-Output \"use ¬x¬ now\" 2>&1",
    "null-redirect": "Write-Output \"use ¬x¬ now\" > $null",
    "nul-redirect": "Write-Output \"use ¬x¬ now\" > nul",
    # 다른 문장·다른 변수의 글
    "unrelated-variable": "$o = \"use ¬x¬ now\"; $n = \"clean\"; gh release create v1 --notes $n",
    "unrelated-dynamic-variable": "Set-Variable z 1; $o = \"use ¬x¬ now\"; $n = 'ok'; gh pr comment 1 -b $n; gh pr comment 1 -b $env:A",
    "unrelated-condition": "if (!$t[0].StartsWith(\"2¬x¬ \")) { throw 'x' }; git commit -m 'note' -- $t",
    "unrelated-block-on-the-same-line": "if ($a) { \"use ¬x¬ now\" } git status",
    "unrelated-if-body": "'a' | ForEach-Object { if ($a) { \"use ¬x¬ now\" } else { gh pr comment 1 -b $_ } }",
    "unrelated-index": "$h[\"use ¬x¬ now\"]=git status",
    "unrelated-loop-body": "foreach ($n in $names) { Write-Host \"use ¬x¬ $n\" }; git add $n",
    "unrelated-block-item": "$files | ForEach-Object { Write-Host \"use ¬x¬ $_\"; git add $_ }",
    "unrelated-hash-key": "$h = @{ git = \"use ¬x¬ now\"; gh = 1 }; Write-Host $h.git",
    "unrelated-function": "function Send($m) { gh pr comment 1 -b $m }\nSend 'ok'\n$s = \"use ¬x¬ now\"; Write-Host $s",
    "unrelated-new-item": "New-Item \"use ¬x¬ now\" -ItemType Directory",
    "unrelated-function-variable": "function Send($m) { gh pr comment 1 -b $t }\nSend \"use ¬x¬ now\"",
    "unrelated-write-method": "$Host.UI.WriteLine(\"use ¬x¬ now\"); git status",
    "word-containing-gh": "ghost release \"use ¬x¬ now\"; high \"use ¬x¬ now\"",
    "lookup-only": "Get-Command git | Select-String \"use ¬x¬ now\"",
    "cmdlet-argument-git": "Select-String git \"use ¬x¬ now\"",
    "cmdlet-argument-powershell": "Get-Help powershell 'git commit -m \"a ¬b¬ c\"'",
    "argument-after-dot": "robocopy . 'git' \"use ¬x¬ now\"",
    "repo-folder-called-git": "& \"D:/git/tool.exe\" \"use ¬x¬ now\"",
    "variable-called-digit": "$digits = 'a'; & $digits \"use ¬x¬ now\"",
    "comparison": "if ($a -gt 1) { \"use ¬x¬ now\" }; git status",
    "increment-then-command": "$i++\n\"use ¬x¬ now\"\ngit status",
    "quotes-to-file": "Set-Content a.json \"{¬\"a¬\": 1}\"",
    "quotes-to-stdin": "\"{¬\"a¬\": 1}\" | gh api x --input -",
    "quotes-in-the-middle-of-a-pipeline": "Get-Content a | ForEach-Object { \"{¬\"a¬\": $_}\" } | gh api x --input -",
    "quotes-to-other-program": "node -e \"say(¬\"hi¬\")\"; git status",
    "quotes-to-start-process": "Start-Process git -ArgumentList \"commit -m ¬\"a b¬\"\"",
    # 간접 실행이라도 안쪽이 바르거나 글이 나가지 않는다
    "iex-inner-single-quotes": "iex 'gh release create v1 --notes ''use ¬x¬ now'''",
    "iex-inner-comment": "iex 'gh release create v1 --notes-file n.md # ¬x¬'",
    "iex-here-string-doubled-quote": "iex @'\ngh pr comment 1 -b 'it''s ¬x¬'\n'@",
    "powershell-without-gh": "powershell -c \"Write-Output 'use ¬x¬ now'\"; git status",
    "iex-not-publishing": "iex 'Write-Output \"use ¬x¬ now\"'",
    "iex-newline": "iex \"git add a¬ngit commit -m 'b'\"",
    "iex-beyond-the-limit": "iex 'iex ''iex ''''iex ''''''''git commit -m \"a ¬b¬ c\"'''''''''''''''",
    "bash-single-quoted": "bash -c 'git commit -m \"a ¬b¬ c\"'",
    "runner-without-gh": "cmd /c \"echo ¬x¬ now\"; git status",
    # 주석이 시작하는 자리
    "comment-after-closing-quote": "Write-Output \"done\"# it's ¬x¬\ngh release create v1 --notes-file n.md",
    "comment-after-paren": "gh release create v1 --notes-file (Join-Path D:/x n.md)# ¬x¬ it's",
    "comment-after-index": "gh release create v1 --notes-file $files[0]# ¬x¬ it's",
    "comment-after-paren-index": "gh release create v1 --notes-file (Get-Item n.md)[0]# ¬x¬ it's",
    "comment-after-variable-on-next-line": "echo 1\n$v = $base# it's ¬x¬\ngit commit -m 'a'",
    "comment-after-type-literal": "[void]# ¬x it's\ngh release create v1 --notes-file n.md",
    "comment-after-nbsp": "gh release create v1 --notes-file n.md\u00a0# ¬x¬ it's",
    "comment-after-first-variable": "$v = $base# it's ¬x¬\ngit commit -m 'a'",
    "comment-after-increment": "echo 1\n$i++# it's ¬x¬\ngit commit -m 'a'",
    "comment-after-block-comment": "echo $a <#c#># it's ¬x¬\ngit commit -m 'a'",
    "comment-after-member": "$v.Length# it's ¬x¬\ngit commit -m 'a'",
    "curly-double-here-closer": "$n = @\"\nplain\n”@\ngh release edit v1 --notes 'use ¬y¬' --title $n",
}

UNTERMINATED = {
    "closing-quote-escaped": "gh pr create --title t --body \"see ¬x¬\"",
    "one-backtick": "git commit -m \"use ¬x¬\"",
    "backtick-at-the-very-end": "git commit -m \"use ¬x¬",
    "here-string": "git commit -m @\"\nuse ¬x",
    "subexpression": "gh pr create --body $(\"¬x\"",
    "single-quote-after": "git commit -m \"a ¬n b\" 'x",
    "block-comment": "git commit -m \"a ¬n b\" <# x",
    "here-string-at-the-end": "git commit -m \"a ¬n b\" -m @\"\n",
    "here-string-one-quote": "git commit -m \"a ¬n b\" -m @\"\n\"",
    "single-here-string": "git commit -m \"a ¬n b\" -m @'\nx",
    "file": "Set-Content a.md \"see ¬x¬\"",
}


def _deep(levels):
    """'"$(' 를 levels번 겹친 PowerShell 식. 가장 안쪽 큰따옴표에 백틱이 있다."""
    return "Write-Output " + "\"$(" * levels + "\"a" + BT + "x\"" + ")\"" * levels


class DecisionTests(unittest.TestCase):
    def check(self, marked, command=None):
        """표의 표시와 판정이 맞는지. 막았다면 근거로 집은 백틱까지 같아야 한다."""
        problem = g.find_problem(text_of(marked if command is None else command))
        want = marks_of(marked if command is None else command)
        self.assertEqual(problem.ticks if problem else [], want, marked)
        if problem:
            self.assertEqual(problem.reason, "damage", marked)

    def test_evidence_inside_one_string(self):
        for body in EVIDENCE:
            with self.subTest(body=body):
                self.check(body, "Set-Content x.md \"" + body + "\"")
                if "\n" in body:
                    self.check(body, "Set-Content x.md @\"\n" + body + "\n\"@")

    def test_double_quotes_only_matter_as_gh_and_git_arguments(self):
        for body, lost in QUOTES.items():
            for before, after, counts in (("git commit -m \"", "\"", True), ("$m = \"", "\"; gh pr comment 1 -b $m", True),
                                          ("Set-Content a.md \"", "\"", False), ("\"", "\" | gh pr comment 1 -F -", False),
                                          ("$m = \"", "\"; $m | gh pr comment 1 -F -", False)):
                with self.subTest(body=body, before=before, after=after):
                    problem = g.find_problem(text_of(before + body + after))
                    self.assertEqual(problem is not None, lost and counts)
                    if problem:
                        self.assertEqual((problem.reason, problem.ticks), ("quotes", marks_of(before + body + after)))

    def test_double_quotes_of_an_inner_command_are_told_from_the_outer_ones(self):
        command = "Write-Output \"the ¬\"result¬\": $(gh pr comment 1 -b \"say ¤\"hi¤\" now\") ¬\"done¬\" ok\""
        problem = g.find_problem(text_of(command))
        self.assertEqual((problem.reason, problem.ticks), ("quotes", marks_of(command)))

    def test_a_command_cut_anywhere_never_breaks_the_checker(self):
        """잘린 명령은 PowerShell도 읽지 못하니 판정은 무엇이든 된다. 오류로 끝나 검사 없이 지나가는 일만 없으면 된다."""
        lead = "Write-Output \"a" + BT + "nb\"\n"
        for table in (BLOCK, ALLOW, UNTERMINATED):
            for name, command in _cases(table).items():
                for cut in range(len(command)):
                    try:
                        g.find_problem(lead + command[:cut])
                        g.find_problem(command[cut:])
                    except Exception as error:
                        self.fail("%s, %d번째 글자에서 자르면 %r" % (name, cut, error))

    def test_damaged_text_that_leaves_is_blocked_for_the_marked_backticks(self):
        for name, marked in BLOCK.items():
            with self.subTest(case=name):
                self.assertIn("¤", marked)
                self.check(marked)

    def test_clear_escapes_and_console_text_pass(self):
        for name, marked in ALLOW.items():
            with self.subTest(case=name):
                self.assertNotIn("¤", marked)
                self.check(marked)

    def test_text_that_never_closes_is_blocked_only_near_gh_git_or_a_file(self):
        for name, marked in UNTERMINATED.items():
            with self.subTest(case=name):
                self.assertEqual(g.find_problem(text_of(marked)).reason, "unterminated")
        for marked in ("Write-Host \"see ¬x¬\"", "git commit -m \"see", "git commit -m 'use ¬x¬", "ghost \"see ¬x¬\""):
            with self.subTest(command=marked):
                self.assertIsNone(g.find_problem(text_of(marked)))

    def test_indirect_positions_map_back_to_the_original(self):
        for name in ("invoke-expression", "iex-nested", "iex-here-string", "script-block-create"):
            with self.subTest(case=name):
                self.assertTrue(g.find_problem(_cases(BLOCK)[name]).indirect)
        for name in ("dq-notes", "iex-double-quoted"):
            with self.subTest(case=name):
                self.assertFalse(g.find_problem(_cases(BLOCK)[name]).indirect)

    def test_first_place_is_reported(self):
        for command, sink in ((BLOCK["dq-notes"], "gh release create v1"), (BLOCK["redirect"], "> a.md"),
                              (BLOCK["full-path"], "C:\\Program Files\\GitHub CLI\\gh.exe"), (BLOCK["set-content"], "Set-Content notes.md"),
                              ("git add a; Set-Content a.md \"b ¤x¤ c\"; git commit -m \"d ¬y¬ e\"", "Set-Content a.md")):
            with self.subTest(command=command):
                self.assertEqual(g.find_problem(text_of(command)).sink, sink)


class IndependentCaseTests(unittest.TestCase):
    """검사기의 규칙을 모르는 작성자가 만든 문제. label은 작성자의 판단이다. known이 있으면 판정이 label과 다른 까닭이다."""

    def test_verdicts_match_the_labels_except_for_the_listed_ones(self):
        with open(DATA, encoding="utf-8") as stream:
            cases = [json.loads(line) for line in stream]
        count = collections.Counter(case["label"] for case in cases)
        self.assertEqual(count, {"damaged": 173, "clean": 194, "ambiguous": 19})
        self.assertEqual(sum("known" in case for case in cases), 5)
        for case in cases:
            if case["label"] == "ambiguous":
                continue
            with self.subTest(case=case["id"]):
                blocked = g.find_problem(case["command"]) is not None
                self.assertEqual(blocked, (case["label"] == "damaged") != ("known" in case), case["command"])


class MessageTests(unittest.TestCase):
    def message(self, marked):
        command = text_of(marked)
        return g.format_message(command, g.find_problem(command))

    def test_names_the_place_the_change_and_the_fix(self):
        message = self.message("echo 1\r\ngit add -A\rgh pr create --title t --body \"Run ¤npm test¤ now\"")
        for part in ("[backtick-check-hook] [ps-publish-guard] Blocked: ", "글이 나가는 곳: gh pr create --title\n",
                     "백틱 위치(줄:칸): 3:36, 3:45\n", "쓴 글: Run `npm test` now\n", "들어가는 글: Run ⏎pm test now\n",
                     "--body-file", "--notes-file", "git commit -F", "작은따옴표", "file-writing tool"):
            with self.subTest(part=part):
                self.assertIn(part, message)
        self.assertNotIn("5.1", message)
        self.assertNotIn("iex", message)

    def test_control_characters_are_shown_as_symbols(self):
        self.assertIn("들어가는 글: ␇bc and ⇥est and ␍un and x now\n", self.message(
            "git commit -m \"¤abc¤ and ¤test¤ and ¤run¤ and ¤x¤ now\"").replace("␀", ""))

    def test_long_text_is_cut_around_the_first_backtick(self):
        message = self.message("git commit -m \"" + "a" * 500 + " ¤x¤ " + "b" * 500 + "\"")
        self.assertLess(len(message), 1500)
        self.assertIn("쓴 글: " + "a" * 19 + " `x` " + "b" * 36 + "\n", message)
        self.assertIn("들어가는 글: " + "a" * 19 + " x " + "b" * 36 + "\n", message)

    def test_at_most_five_positions_are_listed(self):
        for count, tail in ((5, "\n"), (6, " (외 1곳)\n"), (9, " (외 4곳)\n")):
            with self.subTest(count=count):
                self.assertIn("백틱 위치(줄:칸): 1:16, 1:19, 1:22, 1:25, 1:28" + tail, self.message("git commit -m \"" + "¤x " * count + "\""))

    def test_doubled_quotes_are_shown_as_one(self):
        message = self.message("git commit -m \"say \"\"hi\"\" use ¤x¤ now\"")
        self.assertIn("쓴 글: say \"\"hi\"\" use `x` now\n  들어가는 글: say \"hi\" use x now\n", message)

    def test_reason_for_lost_double_quotes(self):
        message = self.message("git commit -m \"say ¤\"hi¤\" now\"")
        self.assertIn("5.1", message)
        self.assertNotIn("들어가는 글: ", message)

    def test_reason_for_text_that_never_closes(self):
        self.assertIn("닫히지 않은 채", self.message(UNTERMINATED["closing-quote-escaped"]))

    def test_reason_for_indirect_code(self):
        self.assertIn("[scriptblock]::Create에 넘긴", self.message(BLOCK["invoke-expression"]))

    def test_bare_word_has_no_excerpt(self):
        self.assertNotIn("쓴 글", self.message(BLOCK["bare-word"]))


class LimitTests(unittest.TestCase):
    def test_too_deep_to_read_blocks_only_near_gh_git_or_a_file(self):
        problem = g.find_problem("gh release create v1 --notes-file n.md\n" + _deep(600))
        self.assertEqual((problem.reason, problem.sink, problem.ticks), ("incomplete", "gh release create v1", []))
        self.assertIn("끝까지 검사하지 못했다", g.format_message("", problem))
        self.assertNotIn("iex", g.format_message("", problem))
        self.assertIsNone(g.find_problem(_deep(600)))
        self.assertEqual(g.find_problem("Set-Content " + "a" * 100 + "\n" + _deep(600)).sink, "Set-Content " + "a" * 48)

    def test_length_limit(self):
        body = "git commit -m \"a" + BT + "nb\" # "
        self.assertIsNone(g.find_problem(body + "x" * (g.MAX_LEN - len(body))))
        self.assertEqual(g.find_problem(body + "x" * (g.MAX_LEN - len(body) + 1)).reason, "incomplete")

    def test_time_limit(self):
        command = text_of("$a = 'b'; git commit -m $a; Write-Host \"¬x¬ y\"")
        self.assertIsNone(g.find_problem(command))
        with mock.patch.object(g, "TIME_BUDGET", -1):
            self.assertEqual(g.find_problem(command).reason, "incomplete")


class SpeedTests(unittest.TestCase):
    def test_long_and_odd_commands_stay_linear(self):
        x = "Write-Host \"" + BT + "x y\""
        for name, text in {
            "sinks in one pipeline": "$a = 'x' " + "|sc b" * 20000 + "\n" + x,
            "sinks that share a variable": "$a='1';" + "gh x $a;" * 12000 + x,
            "sinks that use the pipeline item": "gh x $_;" * 12000 + x,
            "nested parentheses": "(" * 50000 + "git" + ")" * 50000 + ";" + x,
            "nested blocks": "&{" * 30000 + "git $_" + "}" * 30000 + ";" + x,
            "a variable that feeds itself": "$a=$a+$b;" * 11000 + "git x $a;" + x,
            "a chain of variables": "".join("$v%d=$v%d;" % (i + 1, i) for i in range(7000)) + "git x $v7000;" + x,
            "one function called often": "function f($p){gh x $p};" + "f $a;" * 20000 + x,
            "one function defined often": "function f($p){gh x $p};f 1;" * 3500 + x,
            "unclosed braces": "git x " + "${" * 50000 + " \"" + BT + "n\"",
            "unclosed brace text": "git x '" + "${a" * 33000 + "' \"" + BT + "n\"",
            "line continuations": "gh" + (" " + BT + "\r\n") * 30000 + "x \"" + BT + "n\"",
            "escapes": "git commit -m \"" + (BT + "n") * 50000 + "\"",
            "one long word": "git commit -m \"$" + "a" * 100000 + BT + "n\"",
            "redirects": "$a>b;" * 20000 + x,
            "strings read again": "powershell -c " + ("'a " + BT + "n b' ") * 9000,
        }.items():
            with self.subTest(shape=name):
                start = time.process_time()
                problem = g.find_problem(text)
                self.assertLess(time.process_time() - start, timing_limit(1.5))
                self.assertNotEqual(problem and problem.reason, "incomplete")
                if problem:
                    self.assertLess(len(g.format_message(text, problem)), 2500)


class TimingLimitTests(unittest.TestCase):
    def test_scale_is_one_by_default_and_accepts_positive_factors(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(timing_limit(0.5), 0.5)
            os.environ["BACKTICK_TIMING_SCALE"] = "3"
            self.assertEqual(timing_limit(2.0), 6.0)
            os.environ["BACKTICK_TIMING_SCALE"] = "10"
            self.assertEqual(timing_limit(2.0), 20.0)

    def test_invalid_scale_does_not_disable_time_checks(self):
        for value in ("", "bad", "nan", "inf", "-1", "0", "10.01", "1e9", "1e308"):
            with self.subTest(value=value), mock.patch.dict(os.environ, BACKTICK_TIMING_SCALE=value):
                with self.assertRaisesRegex(ValueError, "finite positive"):
                    timing_limit(1.0)


def _main(payload, *args):
    """main을 이 프로세스 안에서 돌린다. (종료 코드, 표준 오류에 쓴 글)"""
    stderr = io.BytesIO()
    with mock.patch.object(g.sys, "stdin", mock.Mock(buffer=io.BytesIO(payload))), \
            mock.patch.object(g.sys, "stderr", mock.Mock(buffer=stderr)):
        return g.main(list(args)), stderr.getvalue().decode("utf-8")


def _run(payload, *args):
    return subprocess.run([sys.executable, "-I", "-X", "utf8", "-B", SCRIPT, *args],
                          input=payload, capture_output=True, timeout=30)


def _payload(tool, command):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}}).encode("utf-8")


class MainTests(unittest.TestCase):
    """입력 읽기와 종료 코드. 프로세스를 띄우지 않는다."""

    def test_blocked_command_returns_the_block_code_and_explains(self):
        command = _cases(BLOCK)["dq-notes"]
        for payload, args in ((_payload("PowerShell", command), ()), (b"\xef\xbb\xbf" + _payload("PowerShell", command), ()),
                              (command.encode(), ("--raw",)), (command.encode(), ("--raw", "--adapter-check"))):
            with self.subTest(args=args):
                self.assertEqual(_main(payload, *args), (2, g.format_message(command, g.find_problem(command))))
                self.assertEqual(_main(payload, "--block-code=42", *args)[0], 42)

    def test_clean_command_passes_silently(self):
        command = _cases(ALLOW)["newline-in-commit"]
        for payload, args in ((_payload("PowerShell", command), ()), (command.encode(), ("--raw",)),
                              (command.encode(), ("--raw", "--adapter-check", "--block-code=42"))):
            with self.subTest(args=args):
                self.assertEqual(_main(payload, *args), (0, ""))

    def test_block_code_is_2_unless_a_valid_one_is_given(self):
        for args, code in (((), 2), (("--block-code=7",), 7), (("--block-code=1",), 1), (("--block-code=255",), 255),
                           (("--block-code=0",), 2), (("--block-code=256",), 2), (("--block-code=x",), 2),
                           (("--block-code=x", "--block-code=9"), 9), (("--raw", "--block-code=8", "--block-code=9"), 8)):
            with self.subTest(args=args):
                self.assertEqual(g._block_code(list(args)), code)

    def test_other_tools_and_bad_input_pass(self):
        command = _cases(BLOCK)["dq-notes"]
        for payload in (_payload("Bash", command), b"{not json", b"", b"[]", b"5", json.dumps({"tool_name": "PowerShell"}).encode(),
                        json.dumps({"tool_name": "PowerShell", "tool_input": [command]}).encode(), _payload("PowerShell", ""),
                        _payload("PowerShell", 5), json.dumps({"tool_input": {"command": command}}).encode()):
            with self.subTest(payload=payload[:40]):
                self.assertEqual(_main(payload, "--block-code=42"), (0, ""))
        self.assertEqual(_main(b"", "--raw", "--adapter-check"), (0, ""))
        self.assertEqual(_main(b"{not json", "--adapter-check")[0], 1)

    def test_only_adapter_requests_distinguish_internal_errors_from_allow(self):
        with mock.patch.object(g.sys, "stdin") as stdin, \
                mock.patch.object(g, "find_problem", side_effect=ValueError("test failure")):
            stdin.buffer.read.return_value = b"git status"
            self.assertEqual(g.main(["--raw"]), 0)
            self.assertEqual(g.main(["--raw", "--adapter-check", "--block-code=42"]), 1)

    def test_a_broken_error_stream_still_blocks(self):
        written = []
        for failures in (1, 2):
            with self.subTest(failures=failures), mock.patch.object(g.sys, "stdin") as stdin, mock.patch.object(g.sys, "stderr") as stderr:
                stdin.buffer.read.return_value = _cases(BLOCK)["pr-body"].encode()
                stderr.buffer.write.side_effect = [OSError("closed")] * failures + [None]
                self.assertEqual(g.main(["--raw", "--block-code=42"]), 42)
                written.append(stderr.buffer.write.call_args_list[-1][0][0])
        self.assertIn(b"BLOCKED", written[0])

    def test_text_that_is_not_utf8_is_still_checked(self):
        self.assertEqual(_main("git commit -m \"값은 `x`입니다\"".encode("cp949"), "--raw", "--block-code=42")[0], 42)


class EntryPointTests(unittest.TestCase):
    """실제 프로세스의 종료 코드와 출력."""

    def test_blocked_command_exits_with_the_block_code(self):
        proc = _run(_payload("PowerShell", _cases(BLOCK)["dq-notes"]), "--block-code=42")
        self.assertEqual(proc.returncode, 42, proc.stderr.decode("utf-8", "replace"))
        self.assertIn("[backtick-check-hook]", proc.stderr.decode("utf-8", "replace"))

    def test_clean_command_passes_silently(self):
        proc = _run(_payload("PowerShell", _cases(ALLOW)["notes-file"]), "--block-code=42")
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))

    def test_adapter_flags(self):
        flags = ("--raw", "--adapter-check", "--block-code=42")
        self.assertEqual(_run(_cases(BLOCK)["pr-body"].encode("utf-8"), *flags).returncode, 42)
        self.assertEqual(_run(_cases(ALLOW)["simple-commit-subject-body"].encode("utf-8"), *flags).returncode, 0)

    def test_too_deep_command_blocks_in_the_hook_process(self):
        proc = _run(_payload("PowerShell", "gh release create v1 --notes-file n.md\n" + _deep(600)), "--block-code=42")
        self.assertEqual(proc.returncode, 42, proc.stderr.decode("utf-8", "replace"))
        self.assertIn("끝까지 검사하지 못했다", proc.stderr.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
