#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ps_publish_guard.py - PowerShell 명령 실행 전 검사 훅 (Claude Code·Codex·Antigravity 공용).

PowerShell은 큰따옴표와 @"..."@ 안의 백틱을 이스케이프로 읽는다. `widget`의 백틱은 사라지고 `test`의 `t는 탭이 된다.
이 검사기는 그렇게 깨진 글이 gh·git이나 파일로 들어가는 명령을 막는다.

깨졌다는 증거(_damage)
  - 백틱이 사라지거나 제어 문자가 되는 자리: `x `b `한, 닫는 백틱 뒤의 공백·문장부호·줄바꿈
  - 코드 낱말로 시작하는 `n `t(`npm, `test), 글자가 이어지는 `r(`run), don`t 같은 아포스트로피
  - 닫는 백틱이 `n과 붙어 ``n이 된 자리
  - gh·git 인자 안의 `": Windows PowerShell 5.1이 네이티브 인자의 큰따옴표를 지운다
  - 닫는 따옴표 앞의 백틱 때문에 끝나지 않은 문자열
글이 나가는 자리(_structure, _Judge.run)
  - gh·git 명령. 하위 명령은 가리지 않고, 변수나 전체 경로로 부른 것도 본다
  - Set-Content·Add-Content·Out-File·Tee-Object·New-Item -Value·Export-Csv, > >>, WriteAllText·AppendAllText, StreamWriter
  - 간접 실행(iex, powershell -Command, [scriptblock]::Create)에 넘긴 문자열은 그 안을 코드로 한 번 더 읽는다
  그 문장과 파이프 앞쪽, 거기서 쓰는 변수에 값을 넣은 문장, 함수의 매개변수라면 그 함수를 부른 문장까지 따라간다.

막지 않는 것: `n `r`n `t `$ `` 처럼 뜻이 분명한 이스케이프, 작은따옴표·@'...'@·주석·--% 뒤의 백틱, 줄 끝의 줄 이음,
  $이름`_x처럼 변수 이름을 끊는 백틱, `# `& 처럼 결과가 같은 군더더기 이스케이프, 화면에만 나가는 깨진 글.
  끝까지 읽지 못한 명령(중첩 과다, MAX_LEN·TIME_BUDGET 초과)은 백틱과 gh·git·파일 쓰기가 있으면 막는다.

남는 틈
  - 보지 않는 곳: .ps1 파일 안의 명령, Bash 도구에서 띄운 PowerShell, -EncodedCommand, bash -c '...'에 작은따옴표로 넘긴 글,
    gh·git·파일이 아닌 곳으로 가는 글(Invoke-RestMethod, curl.exe, 다른 프로그램의 인자)
  - 놓치는 꼴: 닫는 백틱이 없고 낱말 목록에도 없는 `n…·`t…은 줄바꿈·탭으로 본다. `n이라는 표기 자체를 설명하는 글도 그렇다
  - 지나치게 막는 꼴: PowerShell 7에서는 멀쩡한 gh·git 인자의 `"와 `u{1F680}(어느 PowerShell이 돌지 알 수 없다),
    보내기 전에 바른 글로 덮어쓴 변수

주석과 히어스트링을 읽는 법
  #과 <#은 토큰이 시작하는 자리에서만 주석을 연다. 명령 첫머리, 공백(NBSP·폼 피드·세로 탭 포함)과 줄바꿈 뒤,
  ; | { ( & , 뒤, ) } 뒤, 토큰을 시작한 문자열·히어스트링의 닫는 따옴표 바로 뒤("done"# 주석), $변수 첨자($a[0])나
  문장 첫머리 [형식]을 닫는 ] 뒤, 문장 첫머리 $변수의 뒤($v = $base# 주석)가 그 자리다. 따옴표 없는 낱말 안에서는 글자다:
  a#b, title=#42, body="x"#42(낱말 안 문자열의 뒤), a[1]#b, 인자 자리의 [abc]#c, a$(1)#c, a<#b.
  =는 낱말을 끊지 않는다. 한 줄 주석은 LF·CR 어느 쪽에서든 끝난다.
  @"·@'는 토큰 첫머리나 식 자리($x=@")에서만 히어스트링을 연다(인자 낱말 안의 x=@"는 보통 문자열이다).
  히어스트링은 줄 첫 칸의 따옴표+@로 닫히고 둥근 따옴표도 같은 종류로 친다: @"는 "“”„ 어느 것이든,
  @'는 '‘’‚‛ 어느 것이든 그 뒤에 @가 오면 닫힌다.

동작: bash_quote_guard.py와 같다. 표준 입력으로 훅 JSON을 받는다. 막을 때는 표준 오류에 이유를 쓰고
  --block-code로 준 코드(기본 2)로 끝난다. 그 밖의 모든 경우와 이 스크립트 자신의 오류는 0이다
  (검사기 고장이 작업을 막지 않게 한다). --adapter-check 모드는 내부 오류를 1로 알려 어댑터가 집계하게 한다.
  손으로 확인: python ps_publish_guard.py --raw < 명령.txt
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import namedtuple
import json
import re
import sys
import time

TOOL_NAMES = ("PowerShell",)
BT = "`"             # 백틱. 소스 곳곳에 백틱을 흩지 않으려고 이름을 붙였다
DQ = '"“”„'          # PowerShell은 둥근 큰따옴표도 큰따옴표로 읽는다
SQ = "'‘’‚‛"         # 둥근 작은따옴표도 마찬가지
MAX_LEN = 400_000    # 이보다 긴 명령은 읽지 않는다(글이 나가는 자리가 있으면 끝까지 못 읽은 것으로 보고 막는다)
TIME_BUDGET = 3.0    # 판정에 쓰는 CPU 시간(초). 넘기면 끝까지 못 읽은 것으로 본다
MAX_INDIRECT = 3     # 문자열 안을 코드로 다시 읽는 깊이(iex 'iex ''...''')
TOKEN_BREAK = " \t\r\n\f\v\u00a0;|{}()&,"   # 이 글자 뒤는 새 토큰의 첫머리다. =는 넣지 않는다(title=#42)
# 코드 자리의 상태: 토큰 첫머리 / 낱말 안 / 인자로 쓴 $변수 안 / 문장 첫머리의 $변수·[형식] 안
START, WORD, EXPR, HEAD = range(4)

# reason: damage·quotes·unterminated·incomplete, sink: 글이 나가는 자리(보여 줄 글), ticks: 근거가 된 백틱의 위치,
# sample: (쓴 글, 들어가는 글)의 앞뒤 조각, indirect: 간접 실행에 넘긴 문자열 안에서 찾았는지
Problem = namedtuple("Problem", "reason sink ticks sample indirect")


# ---- 1. 읽기: 문자열·주석·백틱의 자리 ---------------------------------------------------------------------

class _Read:
    """명령을 한 번 읽어 모은 자리."""
    __slots__ = ("spans", "strings", "literals", "bare", "unterminated")

    def __init__(self):
        self.spans = []           # 정렬·비겹침 (start, end, kind): 'dq' | 'sq' | 주석과 줄 이음은 'cm'
        self.strings = []         # 큰따옴표 글 하나마다 (본문 시작, 본문 끝, 그 안의 백틱들). $( ) 안은 뺀다
        self.literals = []        # 작은따옴표 글 (본문 시작, 본문 끝, ''를 풀어야 하는지)
        self.bare = []            # 따옴표 밖의 백틱
        self.unterminated = False

    def live(self):
        return sorted([p for _, _, ticks in self.strings for p in ticks] + self.bare)


_EOL = re.compile(r"[\r\n]")
_SQ_CHAR = re.compile("[" + SQ + "]")
_VERBATIM = re.compile("(?:[^\r\n|&" + DQ + "]|&(?!&)|[" + DQ + "][^\r\n" + DQ + "]*[" + DQ + "]?)*")
_HERE_CLOSE = {True: re.compile("[\r\n][" + DQ + "]@"), False: re.compile("[\r\n][" + SQ + "]@")}


def _sq_end(text, i):
    """작은따옴표 문자열(text[i]가 여는 따옴표)의 (본문 끝, 닫는 따옴표 다음 위치). ''는 따옴표 글자다."""
    n = len(text)
    m = _SQ_CHAR.search(text, i + 1)
    while m:
        j = m.start()
        if j + 1 < n and text[j + 1] in SQ:
            m = _SQ_CHAR.search(text, j + 2)
            continue
        return j, j + 1
    return n, n


def _here_body(text, i):
    """i가 @" 또는 @'의 @이면, 여는 표지 뒤에 공백만 있고 줄이 끝나는지 본다. 본문 시작 위치(아니면 -1).
    줄바꿈은 LF·CRLF·CR 모두 된다."""
    n = len(text)
    j = i + 2
    while j < n and text[j] in " \t":
        j += 1
    if text.startswith("\r\n", j):
        return j + 2
    if j < n and text[j] in "\r\n":
        return j + 1
    return -1


def _here_end(text, body, double):
    """here-string 본문의 끝을 찾는다. 닫는 표지(따옴표 + @)는 줄의 첫 칸에 오고, 따옴표는 같은 종류면
    곧은 것이든 둥근 것이든 된다. (본문 끝, 표지 다음)."""
    quotes = DQ if double else SQ
    if body + 1 < len(text) and text[body] in quotes and text[body + 1] == "@":
        return body, body + 2
    m = _HERE_CLOSE[double].search(text, body)
    if m is None:
        return len(text), len(text)
    return m.start(), m.end()


def _read_dq(text, body, opened, read, here_end=None):
    """큰따옴표 글을 읽고 그다음 위치를 돌려준다. opened는 여는 표지의 위치다. here_end가 있으면 @"..."@이고
    (본문 끝, 표지 다음)이다. $( ... ) 안은 코드라 그 안의 문자열도 같은 규칙으로 본다."""
    limit = len(text) if here_end is None else here_end[0]
    own = []
    slot = len(read.strings)
    read.strings.append(None)
    i, seg = body, opened
    while i < limit:
        c = text[i]
        if c == BT:
            own.append(i)
            i += 2
            continue
        if here_end is None and c in DQ:
            if i + 1 < limit and text[i + 1] in DQ:
                i += 2
                continue
            read.spans.append((seg, i + 1, "dq"))
            read.strings[slot] = (body, i, own)
            return i + 1
        if c == "$" and text.startswith("$(", i):
            if i > seg:
                read.spans.append((seg, i, "dq"))
            i = seg = _read_code(text, i + 2, read, stop_at_paren=True)
            continue
        i += 1
    after = limit if here_end is None else here_end[1]
    if seg < after:
        read.spans.append((seg, after, "dq"))
    if here_end is None or here_end[0] == here_end[1] or i > after:
        read.unterminated = True
    read.strings[slot] = (body, limit, own)
    return max(i, after)


def _read_code(text, i, read, stop_at_paren=False):
    """코드 자리를 읽는다. stop_at_paren이면 짝이 맞는 닫는 괄호 다음 위치에서 멈춘다($( ) 안).
    state는 #이 주석을 여는지 정한다: START와 HEAD에서만 연다. cmd_pos는 문장 첫머리인지다:
    거기서 [로 시작하는 토큰은 [형식](식)이고, 인자 자리의 [abc]는 따옴표 없는 낱말이다."""
    n = len(text)
    depth = 1
    state = START
    cmd_pos = True
    while i < n:
        c = text[i]
        if c == "#":
            if state in (START, HEAD):         # 줄 끝까지 주석
                m = _EOL.search(text, i)
                end = n if m is None else m.start()
                read.spans.append((i, end, "cm"))
                i = end
                continue
            i += 1                             # 낱말 안의 #은 글자다(a#b, title=#42)
            continue
        if c == "-" and state == START and text.startswith("--%", i) and text[i + 3:i + 4] in ("", " ", "\t", "\r", "\n"):
            end = _VERBATIM.match(text, i + 3).end()   # --% 뒤는 줄이나 파이프가 끝날 때까지 글자 그대로 넘어간다
            read.spans.append((i + 3, end, "sq"))
            i = end
            continue
        if c == "<" and state != WORD and text.startswith("<#", i):
            end = text.find("#>", i + 2)
            if end < 0:
                read.unterminated = True
                end = n
            else:
                end += 2
            read.spans.append((i, end, "cm"))
            i = end
            state = START
            continue
        if c == "@" and state != WORD and i + 1 < n and (text[i + 1] in DQ or text[i + 1] in SQ):
            body = _here_body(text, i)
            if body >= 0:
                double = text[i + 1] in DQ
                body_end, after = _here_end(text, body, double)
                if double:
                    i = _read_dq(text, body, i, read, (body_end, after))
                else:
                    read.literals.append((body, body_end, False))
                    read.spans.append((i, after, "sq"))
                    read.unterminated |= body_end == after
                    i = after
                state = START                  # 닫는 표지 바로 뒤의 #은 주석이다
                cmd_pos = False
                continue
        if c in SQ:                            # 낱말 안의 문자열이면 낱말이 이어지고, 토큰 첫머리면 문자열이
            body_end, after = _sq_end(text, i)  # 토큰이라 닫는 따옴표 뒤가 다시 첫머리다. 둘 다 state 그대로
            read.literals.append((i + 1, body_end, True))
            read.spans.append((i, after, "sq"))
            read.unterminated |= body_end == after
            i = after
            cmd_pos = False
            continue
        if c in DQ:
            i = _read_dq(text, i + 1, i, read)
            cmd_pos = False
            continue
        if c == BT:
            if text.startswith("\n", i + 1) or text.startswith("\r", i + 1):
                step = 3 if text.startswith("\r\n", i + 1) else 2   # 줄 이음
                read.spans.append((i, i + step, "cm"))
                i += step
                state = START
                continue
            read.bare.append(i)
            i += 2
            if state == START:
                state = WORD
            cmd_pos = False
            continue
        if c == "$" and text.startswith("$(", i):
            i = _read_code(text, i + 2, read, stop_at_paren=True)
            if state != WORD:                  # 낱말 안의 $( )는 낱말을 끊지 않는다(a$(1)#c의 #은 글자)
                state = START
            cmd_pos = False
            continue
        if stop_at_paren:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return i + 1
        if c in TOKEN_BREAK:
            state = START
            if c in "\r\n;|{(&":
                cmd_pos = True
            elif c in "),}":
                cmd_pos = False
        elif c == "]":
            if state != WORD:                  # $a[0]·[int]을 닫는 ]. 낱말 안(a[1]#b)에서는 글자다
                state = START
            cmd_pos = False
        elif state == START:
            if c == "[":                       # 문장 첫머리나 ) ] 바로 뒤의 [는 식이고, 인자 자리의 [abc]는 낱말이다
                state = HEAD if cmd_pos else EXPR if text[i - 1:i] in (")", "]") else WORD
            else:
                state = WORD if c != "$" else HEAD if cmd_pos else EXPR
            cmd_pos = c == "="                 # 홀로 선 =(대입) 뒤는 다시 문장 첫머리다
        i += 1
    if stop_at_paren:
        read.unterminated = True
    return n


_STR = "\x01"        # 코드 보기에서 문자열이 있던 자리


def _views(text, read):
    """길이가 같은 보기 두 벌. code는 문자열을 _STR로, 주석과 줄 이음을 빈칸으로 바꾼 것이다.
    names는 변수 이름을 찾는 글이다: 큰따옴표 글은 남기고 작은따옴표·주석과 이스케이프(`$)는 지운다."""
    code, names, pos = [], [], 0
    for start, end, kind in read.spans:
        for view in (code, names):
            view.append(text[pos:start])
        code.append((" " if kind == "cm" else _STR) * (end - start))
        names.append(text[start:end] if kind == "dq" else " " * (end - start))
        pos = end
    code.append(text[pos:])
    names.append(text[pos:])
    chars = list("".join(names))
    for p in read.live():
        chars[p:p + 2] = " " * len(chars[p:p + 2])
    return "".join(code).replace(BT, " "), "".join(chars)


# ---- 2. 글이 깨졌다는 증거 -------------------------------------------------------------------------------

# n·t로 시작하는 코드 낱말. `npm은 문법상 '줄바꿈 + pm'이지만 pm으로 시작하는 글은 없으니 코드 표기로 본다.
# 앞 글자를 떼도 낱말이나 명령이 되는 것(none→one, task→ask, table→able, trust→rust, tcp→cp)은 넣지 않는다.
_CODE_WORD = re.compile("(?:" + "|".join("""
    NaN name named namedtuple names namespace native navigate nested netsh netstat network new next nextjs nginx nil ninja nltk
    node nodejs nodes nohup nonlocal noop normal normalize note notes notification notifications notify npm npx nslookup nuget
    null nullable nullptr number numpy nuxt
    tabindex tag tags tail tailwind tar target tasklist taskkill tee temp template templates tensor tensorflow terraform test
    tests text textarea then thread threads throw throws time timeout timer timestamp timezone title tmp tmux toString toast
    todo toggle token tokens toml tool tools topic total touch tqdm transaction transform translate tree trim true truncate try
    tsc tsconfig tsx ttl tuple turbo type typeof types typescript typo
    """.split()) + ")(?![a-z0-9]|" + BT + "t)")        # 뒤에 `t가 오면 탭으로 나눈 표(`text`tsize)로 보고 뺀다
_CONTRACTION = re.compile(r"(?i)(?<![a-z])(?:do|does|did|is|are|was|were|has|have|had|ca|wo|could|should|would|must|need|might)n$")
_VAR_TAIL = re.compile(r"(?<!" + BT + r")\$(?:\w+:)?\w+$")      # "$name`_x", "$v`을": 백틱으로 변수 이름을 끊는 관용구
_ESCAPABLE = frozenset("()[]{}<>|&;,@#%=!*?^~:\\" + SQ)           # 필요 없는데도 이스케이프하곤 하는 기호. 결과는 같다
_CLOSING = frozenset(",;:!?)]}>*|" + SQ)                           # 코드 표기의 닫는 백틱 뒤에 올 만한 기호
_PAIRS = frozenset(("()", "[]", "{}", "<>"))
_LITERAL = re.compile("[0abefnrtv](?![A-Za-z]|" + BT * 2 + r")|\s|$")   # 여는 표지가 아닌 ``: 만들어 낼 스크립트의 `t나 줄 이음
_PLAIN = frozenset("cdghijklmopqswxyzABCDEFGHIJKLMNOPQRSTUVWXYZ123456789.-/")   # 백틱이 사라질 뿐 제어 문자가 되지 않는다
_SMALL = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def _ascii_word(ch):
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _ascii_letter(ch):
    return ch.isascii() and ch.isalpha()


def _damage(text, start, end, ticks):
    """큰따옴표 글 text[start:end] 하나에서 (깨졌다는 증거가 되는 백틱들, `" 의 백틱들)을 고른다.

    마크다운 코드 표기에는 닫는 백틱이 있고 그 뒤에는 공백·문장부호·한글이 온다. PowerShell은 그런 백틱을
    지운다. 그래서 닫는 쪽만 보아도 `npm test` 같은 표기를 줄바꿈 `n과 가를 수 있다."""
    hurt, loose, quotes = [], [], []
    if len(ticks) * 2 == end - start:      # "`f", "`0": 이스케이프뿐인 글은 일부러 쓴 구분자다
        return hurt, quotes
    opened = False                # 글자로 남는 ``가 코드 표기를 열었는지
    partner = ""                  # 앞의 이스케이프가 실은 여는 백틱일 수 있는지: `tasks면 "n", `$HOME이면 "$"
    escaped = -1                  # 바로 앞 이스케이프가 끝난 자리
    k = 0
    while k < len(ticks):
        p = ticks[k]
        k += 1
        c = text[p + 1] if p + 1 < end else ""
        nxt = text[p + 2] if p + 2 < end else ""
        glued = p != escaped and p > start and _ascii_word(text[p - 1])
        escaped = p + 2
        if c == BT:                                    # ``: 백틱 글자 하나. 잇단 것은 한 묶음이다
            run = 1
            while k < len(ticks) and ticks[k] == escaped and text[escaped + 1:escaped + 2] == BT:
                escaped, run, k = escaped + 2, run + 1, k + 1
            if run > 2:                                # 셋 이상은 ``` 울타리다
                continue
            after, then = text[escaped:escaped + 1] if escaped < end else "", text[escaped + 1:escaped + 2]
            if (opened or run == 2) and (after == "n" and not then.islower() or text.startswith("r" + BT + "n", escaped)):
                opened = False                         # ``code``n, ````n: 닫는 표지에 줄바꿈을 붙이려다 글자 n이 남았다
                hurt.append(p)
            elif opened:
                opened = False
            elif partner == "n" and glued and _ascii_word(after) or after == BT and then in ("n", "r", "t"):
                hurt.append(p)                         # `npm test``n: 닫는 백틱과 `n이 붙어 ``이 됐다. ```text도 같다
            else:
                opened = not _LITERAL.match(text, escaped, end)
        elif c == "$":
            partner = partner or "$"
        elif c and c in DQ:
            if text[p - 1:p] != "\\":                  # \`" 는 5.1에서 따옴표를 살리는 관용구다
                quotes.append(p)
        elif c in ("n", "t"):
            if nxt in _SMALL:
                partner = "n"
            if _CODE_WORD.match(text, p + 1, end) or (
                    c == "t" and not _ascii_word(nxt) and _CONTRACTION.search(text, max(start, p - 8), p)):   # don`t
                hurt.append(p)
        elif c == "r":
            if _ascii_letter(nxt):                     # 홀로 선 `r 뒤의 글자: `run`, we`re
                hurt.append(p)
        elif c == "0" and not _ascii_word(nxt) or c == "e" and nxt in ("[", "]"):   # NUL 구분자, ANSI 색
            pass
        elif c and (c in "_:[(" or c.isalpha() and not c.isascii() or c in _PLAIN and not partner) and (
                _VAR_TAIL.search(text, max(start, p - 80), p)):
            pass
        elif c and c in _ESCAPABLE or c == "-" and nxt == " ":       # "`- 항목"은 목록 표시를 이스케이프한 것이다
            loose.append((p, c, partner))
        else:                                          # 글자·한글·공백·줄바꿈·. - / 앞: 백틱이 사라지거나 제어 문자가 된다
            hurt.append(p)
    if loose:
        rest = []                 # 짝이 맞는 괄호를 뺀 나머지 기호. 한 가지뿐이면 군더더기 이스케이프로 본다
        for _, c, _ in loose:
            if rest and rest[-1] + c in _PAIRS:
                rest.pop()
            else:
                rest.append(c)
        if hurt or len(set(rest)) > 1 or rest and loose[0][2] and rest[0] in _CLOSING:
            hurt = sorted(hurt + [p for p, _, _ in loose])
    body = text[start:end]
    if quotes and (not any(ch.isalpha() for ch in body)          # "`"" 하나뿐인 문자열은 치환 대상 같은 부품이다
                   or len(quotes) == 2 and quotes == [start, end - 2]):   # "`"$path`"": 인자 전체를 감싼 따옴표는 제구실을 한다
        quotes = []
    return hurt, quotes


def _bare_damage(text, p):
    """따옴표 밖 인자의 백틱. 빈칸·기호·따옴표 앞의 백틱은 인자를 잇는 바른 표기다."""
    c, nxt = text[p + 1:p + 2], text[p + 2:p + 3]
    if c in ("n", "t"):
        return _CODE_WORD.match(text, p + 1) is not None
    if c == "r":
        return _ascii_letter(nxt)
    return c.isalnum() and c != "0"


# ---- 3. 문장 구조와 글이 나가는 자리 ------------------------------------------------------------------------

_TOKEN = re.compile(r"[^\S\r\n]+|[\r\n]|\$\{[^{}\r\n]*\}|[0-9*]?>&[0-9]|&&|\|\||[;|&(){}\[\],=]|" + _STR
                    + r"+|>+|[^\s;|&(){}\[\],=>" + _STR + "]+")
_CONTROL = frozenset(("if", "elseif", "else", "foreach", "for", "while", "do", "until", "switch", "try", "catch", "finally",
                      "trap", "function", "filter", "param", "begin", "process", "end", "class", "enum"))
_DEFINES = frozenset(("function", "filter"))
_REOPEN = frozenset(("else", "elseif", "catch", "finally", "until"))
_CONSOLE = frozenset(("write-host", "write-output", "write", "echo", "write-warning", "write-verbose", "write-debug",
                      "write-information", "write-error", "write-progress", "throw"))
_WRITERS = frozenset(("set-content", "add-content", "out-file", "tee-object", "export-csv", "export-clixml", "new-item",
                      "sc", "ac", "tee", "epcsv", "ni"))
_POWERSHELLS = frozenset(("iex", "invoke-expression", "powershell", "powershell.exe", "pwsh", "pwsh.exe"))
_RUNNERS = frozenset(("cmd", "cmd.exe", "bash", "bash.exe", "sh", "sh.exe", "wsl", "wsl.exe", "start-process", "saps", "start"))
_NATIVE = re.compile(r"(?i)(?:[^\s" + _STR + r"]*[\\/])?(?:gh|git)(?:\.exe|\.cmd)?")
_NATIVE_NAME = re.compile(r"(?:^|[^a-z])(?:gh|git)(?:$|[^a-z])|^(?:gh|git)(?:exe|cmd|path|cli|bin)$")   # & $gh, & $gitExe
_NATIVE_WORD = re.compile(r"(?i)(?<![\w.$-])(?:gh|git)(?:\.exe|\.cmd)?(?![\w.:/\\-])")
_POWERSHELL = re.compile(r"(?i)(?:[^\s]*[\\/])?(?:powershell|pwsh)(?:\.exe)?")
_POWERSHELL_WORD = re.compile(r"(?i)(?<![\w.$-])(?:powershell|pwsh)(?:\.exe)?(?![\w.:/\\-])")
_WRITER_WORD = re.compile(r"(?i)(?<![\w-])(?:(?:set|add)-content|out-file|tee-object|new-item)(?![\w-])|::(?:write|append)all")
_WRITE_CALL = re.compile(r"(?i)::\s*(?:write|append)all(?:text|lines)(?:async)?(?=\s*\()")
_STREAM = re.compile(r"(?i)streamwriter|createtext|appendtext")
_STREAM_CALL = re.compile(r"(?i)(?<=[\w)\]])\.write(?:line)?(?:async)?(?=\s*\()")
_REDIRECT = re.compile(r"(?i)(?<![0-9>=-])[1*]?>{1,2}(?![&>])[ \t]*(?!\$null\b|nul\b)(?=\S)")
_SCRIPTBLOCK = re.compile(r"(?i)\[\s*(?:system\.management\.automation\.)?scriptblock\s*\]\s*::\s*create(?=\s*\()"
                          r"|\.\s*invokescript(?=\s*\()")
_VALUE_FLAG = re.compile(r"(?i)(?<![\w-])-v(?:a(?:l(?:ue?)?)?)?(?![\w-])")

_SCOPE = r"(?:(?:global|local|script|private|using|workflow|variable):)?"
_VAR = re.compile(r"(?i)\$(?:\{" + _SCOPE + r"([^{}\r\n]{1,200})\}|" + _SCOPE + r"((?:env:)?[^\W\d]\w*))")
_SPLAT = re.compile(r"(?<![\w)\]}" + _STR + r"])@([^\W\d]\w*)")
_FILL = re.compile(r"(?i)\$" + _SCOPE + r"([^\W\d]\w*)(?:\.\w+)*\.(?:add|append|insert|push|enqueue|set)\w*")
_DYNAMIC = re.compile(r"(?i)(?<![\w.$-])(?:set-variable|sv|new-variable|nv)(?![\w.-])"
                      r"|(?<![\w-])-(?:outvariable|ov|pipelinevariable|pv|variable)(?![\w-])")
_ITEM = frozenset(("_", "psitem"))                      # 바깥 파이프라인에서 온다: $a | ForEach-Object { git add $_ }
_OUTSIDE = frozenset(("args", "input", "matches"))      # 어디서 온 값인지 문장만으로 알 수 없는 이름
_AMBIENT = frozenset(("true", "false", "null", "pwd", "home", "lastexitcode", "psscriptroot", "pscommandpath", "host", "pid",
                      "error", "profile", "psversiontable", "ofs"))


class _Stmt:
    """문장 하나. opened는 이 문장이 든 괄호의 자리, cuts는 같은 깊이의 | 자리, body는 제어문의 첫 { 자리,
    value는 대입문에서 = 다음 자리, name은 function이 정의하는 이름이다."""
    __slots__ = ("start", "end", "cuts", "body", "value", "parent", "opened", "head", "control", "name")

    def __init__(self, start, parent, opened, head):
        self.start, self.parent, self.opened, self.head = start, parent, opened, head
        self.end = self.body = self.value = self.name = None
        self.cuts = []
        self.control = head in _CONTROL

    def scope(self):
        """값을 넣는 문장으로 볼 범위. 제어문은 조건 부분만이다(본문은 따로 문장이다)."""
        return self.start, self.body if self.control and self.body is not None else self.end


def _goes_on(prev, command):
    """줄이 바뀌어도 문장이 이어지는지. 명령의 인자 자리에서는 줄 끝의 -f나 =도 그냥 인자다."""
    if prev in (",", "|"):
        return True
    if command or prev[-2:] in ("++", "--"):
        return False
    return prev[-1:] in tuple("=+-*/%!") or prev == ".." or re.fullmatch(r"-[A-Za-z]+", prev) is not None


def _structure(code):
    """코드 보기를 문장으로 나눈다. (문장들, 글이 나가는 자리들, 변수마다 값을 넣은 문장들, 명령마다 부른 문장들)을 돌려준다.
    자리는 (위치, 종류, 문장)이고 종류는 native·file·powershell·runner·call이다. call은 & "경로"·& $변수·& (식)이다."""
    stmts, sinks, fills, calls = [], [], {}, {}
    stack = []
    closer, mode, opened = "", "lines", -1      # 지금 괄호: 닫는 글자, 안을 읽는 법(lines·hash는 줄바꿈이 문장을 끝낸다), 여는 자리
    cur = last = None                           # 지금 문장, 바로 앞에서 끝난 문장
    prev, name, command, fresh = "", "", False, True   # 앞 토큰, 마디의 명령 이름, 명령인지 식인지, 마디의 첫 토큰을 기다리는지
    for m in _TOKEN.finditer(code):
        tok, pos = m.group(), m.start()
        c = tok[0]
        if c in "\r\n":
            if cur is not None and mode != "paren" and not _goes_on(prev, command):
                cur.end, last, cur = pos, cur, None
            continue
        if c.isspace():
            continue
        if tok in (";", "&&", "||") or tok == "&" and cur is not None and not fresh:   # 뒤에 붙은 &는 백그라운드 실행이다
            if cur is not None:
                cur.end, last, cur = pos, cur, None
            continue
        if tok in (")", "}"):
            if tok != closer:                                 # 짝이 맞지 않는 괄호는 지나친다
                continue
            if cur is not None:
                cur.end = pos
            closer, mode, opened, cur, last, name, command = stack.pop()
            prev, fresh = tok, False
            if tok == "}" and cur.control:
                cur.end, last, cur = m.end(), cur, None
            continue
        word = tok.lower()
        if cur is None:
            if last is not None and (tok == "|" or word in _REOPEN and not last.control):
                cur, fresh = last, False                      # 다음 줄의 |나 else는 앞 문장을 잇는다
            else:
                cur = _Stmt(pos, stack[-1][3] if stack else None, opened, word)
                stmts.append(cur)
                prev, fresh = "", True
        if tok == "|":
            cur.cuts.append(pos)
            prev, fresh = tok, True
            continue
        if not command and (tok == "=" or word == "in" and prev[:1] == "$"):   # 대입, foreach ($x in ...), @{ 이름 = 값 }
            if cur.value is None:
                cur.value = m.end()
            prev, fresh = tok, True
            continue
        called = fresh and prev in ("&", ".")
        if fresh and tok not in ("&", "."):
            command = called or not (c in "$([{@!+-" or c == _STR or c.isdigit() or mode == "hash" and cur.value is None)
            name = word if command else ""
            calls.setdefault(name, []).append(cur)
        elif cur.head in _DEFINES and cur.name is None:
            cur.name = word.rpartition(":")[2]
        if called and (c in "$(" or c == _STR):
            sinks.append((pos, "call", cur))
        elif command and name not in _CONSOLE and tok not in ("&", "."):
            passed = name == word or "-" not in name          # 이름으로 부른 명령이거나, sudo gh처럼 다른 프로그램이 부르는 명령
            kind = ("native" if passed and _NATIVE.fullmatch(tok) else "powershell" if passed and word in _POWERSHELLS
                    else "" if name != word else "file" if word in _WRITERS else "runner" if word in _RUNNERS else "")
            if kind:
                sinks.append((pos, kind, cur))
        filled = _FILL.fullmatch(tok)
        if filled:
            fills.setdefault(filled[1].lower(), []).append(cur)
        if tok in ("(", "{"):
            if tok == "{" and cur.control and cur.body is None:
                cur.body = pos
            stack.append((closer, mode, opened, cur, last, name, command))
            before = code[pos - 1:pos]
            closer, opened = ")" if tok == "(" else "}", pos
            mode = "paren" if tok == "(" and before not in ("$", "@") else "hash" if tok == "{" and before == "@" else "lines"
            cur = last = None
            continue
        fresh = fresh and tok in ("&", ".")
        prev = tok
    for stmt in [cur] + [frame[3] for frame in stack]:
        if stmt is not None and stmt.end is None:
            stmt.end = len(code)
    return stmts, sinks, fills, calls


# ---- 4. 판정 ------------------------------------------------------------------------------------------

_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "e": "\x1b"}


def _within(ticks, start, end):
    return ticks[bisect_left(ticks, start):bisect_left(ticks, end)]


def _value(text, start, end, ticks):
    """큰따옴표 글을 PowerShell이 푼 값과, 값의 글자마다 원래 위치. 변수와 $( )는 쓴 그대로 둔다."""
    chars, where, i, live = [], [], start, set(ticks)
    while i < end:
        if i in live and i + 1 < end:
            i += 1
            chars.append(_ESCAPES.get(text[i], text[i]))
        else:
            chars.append(text[i])
            if text[i] in DQ and text[i + 1:i + 2] in tuple(DQ):
                i += 1
        where.append(i)
        i += 1
    return "".join(chars), where


def _literal(text, start, end, doubled):
    """작은따옴표 글에서 ''를 '로 푼 값과 원래 위치."""
    chars, where, i = [], [], start
    while i < end:
        chars.append(text[i])
        where.append(i)
        i += 2 if doubled and text[i] in SQ and text[i + 1:i + 2] in tuple(SQ) else 1
    return "".join(chars), where


class _OutOfTime(Exception):
    pass


class _Judge:
    """명령 하나의 판정. 글이 나가는 자리마다 거기로 흘러드는 깨진 백틱을 찾는다."""

    def __init__(self, text, level, deadline):
        self.text, self.level, self.deadline = text, level, deadline
        self.read = read = _Read()
        _read_code(text, 0, read)
        self.hurt = [p for p in read.bare if _bare_damage(text, p)]
        self.quotes = []
        for start, end, ticks in read.strings:
            if ticks:
                hurt, quotes = _damage(text, start, end, ticks)
                self.hurt += hurt
                self.quotes += quotes
        self.hurt.sort()
        self.quotes.sort()
        self._everywhere = None

    def problem(self, pos, ticks, reason=None):
        """pos는 글이 나가는 자리다. 안내문에 쓸 '쓴 글 → 들어가는 글'도 여기서 만든다."""
        text = self.text
        ticks = _only(ticks, self.hurt) or ticks
        if reason is None:
            reason = "damage" if _only(ticks, self.hurt) else "quotes"
        shown = re.match(r"[^\r\n;|" + DQ + SQ + BT + "]{1,60}", text[pos:].lstrip(DQ + SQ))
        sample = None
        for start, end, own in self.read.strings:          # $( ) 안의 문자열은 바깥 것보다 뒤에 있어서 안쪽 것이 남는다
            if start <= ticks[0] < end:
                value, where = _value(text, start, end, own)
                left, right = max(start, ticks[0] - 20), min(end, ticks[0] + 40)
                sample = (text[left:right], value[bisect_left(where, left):bisect_left(where, right)])
        return Problem(reason, " ".join(shown.group().split()[:4]) if shown else "gh/git", ticks, sample, False)

    def names(self, start, end):
        found = {(m[1] or m[2]).strip().lower() for m in _VAR.finditer(self.view, start, end)}
        found.update(m[1].lower() for m in _SPLAT.finditer(self.code, start, end))
        return found - _AMBIENT

    def innermost(self, pos):
        """pos가 든 가장 안쪽 문장. 문장은 시작 순서로 늘어서 있고, 겹치면 한쪽이 다른 쪽을 품는다."""
        k = bisect_right(self.starts, pos) - 1
        stmt = self.stmts[k] if k >= 0 else None
        while stmt is not None and stmt.end <= pos:
            stmt = stmt.parent
        return stmt

    def reach(self, start, end, stmt, seen):
        """문장 stmt의 [start, end)에서 쓰는 변수에 값을 넣은 문장들을 거슬러 따라간다. seen은 이미 본 이름과 문장이다.
        (문장 범위들, 새로 만난 이름들)을 돌려준다."""
        met, ranges, todo = set(), [], [(start, end, stmt)]
        while todo:
            if time.process_time() > self.deadline:
                raise _OutOfTime
            start, end, stmt = todo.pop()
            for name in self.names(start, end):
                found = []
                if name in _ITEM:
                    inner = stmt
                    while inner is not None and inner.parent is not None:
                        found.append((inner.parent.start, inner.opened, inner.parent))
                        inner = inner.parent
                elif name not in seen:
                    seen.add(name)
                    met.add(name)
                    found = [filler.scope() + (filler,) for filler in self.fills.get(name, ())]
                for item in found:
                    if item not in seen:
                        seen.add(item)
                        ranges.append(item[:2])
                        todo.append(item)
        return ranges, met

    def everywhere(self):
        """흐름을 문장으로 따라갈 수 없을 때 보는 백틱. 화면에만 쓰는 문장의 것은 뺀다."""
        if self._everywhere is None:
            self._everywhere = []
            for p in self.hurt:
                stmt = self.innermost(p)
                if stmt is None or stmt.cuts or stmt.parent or not (stmt.head in _CONSOLE or stmt.head[:1] == _STR):
                    self._everywhere.append(p)
        return self._everywhere

    def callee(self, pos, stmt, end):
        """& 뒤의 문자열·변수·식이 가리키는 프로그램의 종류: native·powershell·''."""
        text = self.text
        if self.code[pos] == _STR:
            stop = next((s for s, e, _ in self.read.spans if s <= pos < e), pos)
            source = text[pos:min(end, pos + 300)]
            literal = re.match("[" + DQ + SQ + "]([^" + DQ + SQ + "\r\n]*)", source)
            path = literal[1].strip().replace(" ", "_") if literal and stop == pos else ""
            return "native" if _NATIVE.fullmatch(path) else "powershell" if _POWERSHELL.fullmatch(path) else ""
        if self.code[pos] == "(":
            k = bisect_right(self.starts, pos)          # 괄호 안의 첫 문장
            scopes = [self.stmts[k].scope()] if k < len(self.stmts) and self.stmts[k].start < end else []
        else:
            m = _VAR.match(self.code, pos)
            name = (m[1] or m[2]).lower() if m else ""
            if _NATIVE_NAME.search(name):
                return "native"
            scopes = [stmt.scope() for stmt in self.fills.get(name, ())]
        if any(_NATIVE_WORD.search(text, *scope) for scope in scopes):
            return "native"
        return "powershell" if any(_POWERSHELL_WORD.search(text, *scope) for scope in scopes) else ""

    def reread(self, ranges, pos):
        """간접 실행에 넘긴 문자열을 코드로 한 번 더 읽는다."""
        for start, end in ranges:
            for pool in (self.read.strings, self.read.literals):
                for k in range(bisect_left(pool, (start,)), len(pool)):
                    body, stop, extra = pool[k]
                    if body >= end:
                        break
                    if pool is self.read.strings:
                        own = _within(self.hurt, body, stop)
                        if own and (_NATIVE_WORD.search(self.text, body, stop) or _WRITER_WORD.search(self.text, body, stop)):
                            return self.problem(pos, own)
                        value, where = _value(self.text, body, stop, extra)
                    else:
                        value, where = _literal(self.text, body, stop, extra)
                    found = _find(value, self.level + 1, self.deadline)
                    if found:
                        ticks = [where[p] for p in found.ticks]
                        return found._replace(ticks=ticks, indirect=True)
        return None

    def run(self):
        text, read = self.text, self.read
        if read.unterminated:
            live = read.live()
            m = _NATIVE_WORD.search(text) or _WRITER_WORD.search(text)
            return self.problem(m.start(), self.hurt or live, "unterminated") if live and m else None
        self.code, self.view = _views(text, read)
        self.stmts, sinks, self.fills, called = _structure(self.code)
        self.starts = [stmt.start for stmt in self.stmts]
        for stmt in self.stmts:
            if stmt.value is not None:
                for name in self.names(stmt.start, stmt.value):
                    self.fills.setdefault(name, []).append(stmt)
        patterns = [(_WRITE_CALL, "file"), (_REDIRECT, "file"), (_SCRIPTBLOCK, "powershell")]
        if _STREAM.search(self.code):
            patterns.append((_STREAM_CALL, "file"))
        for pattern, kind in patterns:
            sinks += [(m.start(), kind, self.innermost(m.start())) for m in pattern.finditer(self.code)]
        params, passed = set(_OUTSIDE), set()
        for stmt in self.stmts:
            if stmt.head in _DEFINES or stmt.head == "param":         # 함수의 매개변수에는 그 함수를 부른 문장이 값을 넣는다
                owner = stmt if stmt.head in _DEFINES else stmt.parent
                for name in self.names(*stmt.scope()):
                    if owner is None or not owner.name:
                        params.add(name)
                    elif (owner.name, name) not in passed:
                        passed.add((owner.name, name))
                        self.fills.setdefault(name, []).extend(called.get(owner.name, ()))
        dynamic = _DYNAMIC.search(self.code) is not None
        plain, strict = set(), set()       # 앞선 자리에서 이미 지나온 이름과 문장(깨진 글만 본 것, `"까지 본 것)
        upstream = {}                      # 문장마다 파이프 앞쪽을 어디까지 보았는지
        for pos, kind, stmt in sorted((s for s in sinks if s[2] is not None), key=lambda s: s[0]):
            begin = stmt.value if stmt.value is not None and stmt.value <= pos else stmt.start
            k = bisect_right(stmt.cuts, pos)
            here = max(begin, stmt.cuts[k - 1]) if k else begin          # 자리가 든 마디의 첫머리
            end = stmt.cuts[k] if k < len(stmt.cuts) else stmt.end       # 그 마디의 끝. 파이프 앞쪽 글은 begin부터다
            if kind == "call":
                kind = self.callee(pos, stmt, end)
                if not kind:
                    continue
            if kind == "file" and stmt.head in ("new-item", "ni") and not _VALUE_FLAG.search(self.code, here, end):
                continue
            if kind == "runner" and _POWERSHELL_WORD.search(text, begin, end):
                kind = "powershell"
            if kind == "powershell":
                ranges, _ = self.reach(begin, end, stmt, set())
                found = self.reread([(begin, end)] + ranges, pos)
                if found:
                    return found
                continue
            if not self.hurt and not self.quotes:
                continue
            if kind == "runner" and not (_NATIVE_WORD.search(text, begin, end) or _WRITER_WORD.search(text, begin, end)):
                continue
            native = kind == "native"
            found = _within(self.hurt, begin, end) or native and _within(self.quotes, here, end)
            if found:
                return self.problem(pos, found)
            ranges, met = self.reach(here, end, stmt, strict if native else plain)
            pools = (self.hurt, self.quotes) if native else (self.hurt,)
            found = [p for scope in ranges for pool in pools for p in _within(pool, *scope)]
            if not found and here > begin:
                ranges, more = self.reach(upstream.get(stmt, begin), here, stmt, plain)
                upstream[stmt] = here
                met |= more
                found = [p for scope in ranges for p in _within(self.hurt, *scope)]
            if not found and (met & params or dynamic and any(n not in self.fills and n[:4] != "env:" for n in met)):
                found = self.everywhere()
            if found:
                return self.problem(pos, sorted(set(found)))
        return None


def _only(ticks, pool):
    keep = set(pool)
    return [p for p in ticks if p in keep]


def _find(command, level, deadline):
    if BT not in command or level > MAX_INDIRECT:
        return None
    if len(command) <= MAX_LEN:
        try:
            return _Judge(command, level, deadline).run()
        except (RecursionError, _OutOfTime):           # "$( 를 아주 깊게 겹친 글, 자리와 변수가 지나치게 많은 글
            pass
    m = _NATIVE_WORD.search(command) or _WRITER_WORD.search(command)
    return Problem("incomplete", " ".join(command[m.start():m.start() + 60].split()[:4]), [], None, False) if m else None


def find_problem(command):
    """막아야 하면 Problem을, 아니면 None을 돌려준다."""
    return _find(command, 0, time.process_time() + TIME_BUDGET)


# ---- 5. 안내문과 실행 -----------------------------------------------------------------------------------

_WHY = {
    "damage": ("PowerShell reads backticks inside double quotes as escapes, so damaged text would reach gh, git or a file.",
               "큰따옴표 안의 백틱은 PowerShell의 이스케이프다. 이대로 실행하면 깨진 글이 gh·git이나 파일로 들어간다."),
    "quotes": ("Windows PowerShell 5.1 drops double quotes inside arguments passed to gh and git.",
               "Windows PowerShell 5.1은 gh·git에 넘기는 인자 안의 큰따옴표(`\")를 지운다. 글이 달라지거나 인자가 쪼개진다."),
    "unterminated": ("a string or bracket in this PowerShell command is never closed; a backtick may have escaped the closing quote.",
                     "문자열이나 괄호가 닫히지 않은 채 끝난다. 닫는 따옴표 바로 앞의 백틱은 그 따옴표를 글자로 바꾼다."),
    "incomplete": ("this PowerShell command has backticks and is too long or too deeply nested to check.",
                   "백틱이 있는데 너무 길거나 너무 깊게 겹쳐서 끝까지 검사하지 못했다."),
}


def _line_col(text, pos):
    """줄:칸. 줄바꿈은 CRLF·LF·CR 어느 것이든 하나로 센다."""
    breaks = list(re.finditer(r"\r\n|\r|\n", text[:pos]))
    return len(breaks) + 1, pos - (breaks[-1].end() if breaks else 0) + 1


def _visible(text):
    """한 줄로 보이게 한다: 줄바꿈은 ⏎, 탭은 ⇥, 그 밖의 제어 문자는 ␇ 같은 그림 글자."""
    text = text.replace("\r\n", "\n").replace("\n", "⏎").replace("\t", "⇥")
    return re.sub("[\x00-\x1f]", lambda m: chr(0x2400 + ord(m[0])), text)


def format_message(command, problem):
    english, korean = _WHY[problem.reason]
    lines = ["[backtick-check-hook] [ps-publish-guard] Blocked: " + english, "  막음: " + korean, "  글이 나가는 곳: " + problem.sink]
    if problem.ticks:
        where = ", ".join("%d:%d" % _line_col(command, p) for p in problem.ticks[:5])
        more = len(problem.ticks) - 5
        lines.append("  백틱 위치(줄:칸): " + where + (" (외 %d곳)" % more if more > 0 else ""))
    if problem.sample and problem.reason == "damage":
        lines += ["  쓴 글: " + _visible(problem.sample[0]), "  들어가는 글: " + _visible(problem.sample[1])]
    if problem.indirect:
        lines.append("  iex·powershell -Command·[scriptblock]::Create에 넘긴 문자열도 코드로 읽었다.")
    lines += [
        "  Fix: save the text with your file-writing tool, not through this shell, then pass the path"
        " (gh --body-file or --notes-file, git commit -F).",
        "  고치는 법: 글을 파일 쓰기 도구로 파일에 쓰고 경로만 넘긴다. gh는 --body-file·--notes-file,"
        " git commit·tag·merge는 -F, gh api는 -F body=@파일이다.",
        "  큰따옴표가 들어 있지 않은 글이면 작은따옴표 '...'나 @'...'@로 감싸도 된다. 거기서는 백틱이 그대로 남는다.",
        "  `n `r`n `t `$ `` 처럼 뜻이 분명한 이스케이프는 막지 않는다.",
    ]
    return "\n".join(lines) + "\n"


def _block_code(argv):
    for arg in argv:
        if arg.startswith("--block-code="):
            try:
                code = int(arg.split("=", 1)[1])
            except ValueError:
                continue
            if 1 <= code <= 255:
                return code
    return 2


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", "replace")
        if "--raw" in argv:
            command = raw
        else:
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("tool_name") not in TOOL_NAMES:
                return 0
            tool_input = data.get("tool_input")
            command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str) or not command:
            return 0
        problem = find_problem(command)
        if not problem:
            return 0
        message = format_message(command, problem)
    except Exception:   # 어댑터만 오류를 집계하고 작업은 계속한다.
        return 1 if "--adapter-check" in argv else 0
    try:
        sys.stderr.buffer.write(message.encode("utf-8", "backslashreplace"))
        sys.stderr.flush()
    except Exception:
        try:
            sys.stderr.buffer.write(b"[backtick-check-hook] [ps-publish-guard] BLOCKED: a backtick inside double quotes "
                                    b"would damage the text this PowerShell command sends to gh, git or a file. Save the "
                                    b"text with a file-writing tool and pass it with --notes-file / --body-file / -F.\n")
            sys.stderr.flush()
        except Exception:
            pass
    return _block_code(argv)


if __name__ == "__main__":
    sys.exit(main())
