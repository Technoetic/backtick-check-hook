#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check Bash commands for backticks subject to command substitution.

Read a hook event from stdin or pass --raw for a command string. The default
policy checks backticks. --strict also checks dollar-parenthesis substitution
mixed into text. Scripts passed to another shell (bash -c, eval, ssh) are read
once more the way that shell reads them. On Windows the scanner also checks a
variant with folded backslashes and models Git Bash carriage-return handling.
A bounded recursive scan reports the violations found within its budget.

--self-test runs the installed plugin's declared Bash and Monitor hooks against
synthetic inputs. The test inputs are sent to the hook, never to a command shell
for evaluation. Success is exit 10; diagnostics are printed on failure.
"""
from __future__ import annotations

import bisect
import json
import re
import sys
import time
from collections import namedtuple
from itertools import accumulate

RULE_BACKTICK = "backtick"
RULE_DOLLAR_PAREN = "dollar-paren-in-text"
AS_WRITTEN = "as-written"
FOLDED = "backslash-folded"
MAX_DEPTH = 150            # 중첩이 이보다 깊으면 거기서 읽기를 그만둔다
TIME_BUDGET = 3.0          # 읽는 데 쓰는 시간(초). 넘기면 거기서 그만둔다
MAX_NESTED = 3             # 다른 셸에 넘기는 스크립트를 몇 겹까지 따라 읽는가
TOOL_NAMES = ("Bash", "Monitor")   # 이 도구들의 tool_input.command를 본다
GUARD_FILE = "bash_quote_guard.py"
SELF_TEST_OK = 10          # 자가 점검이 정상일 때의 종료 코드. 0은 "점검이 돌지 않았다"로 읽는다
SELF_TEST_FAILED = 3
STRIP_CR = sys.platform == "win32"
FOLDS_BACKSLASHES = sys.platform == "win32"   # 접힘은 Windows 실행 경로의 성질이다. 다른 곳에서는 원문만 본다
_HEREDOC_END = " \t\n;|&<>()"
_WORD_END = " \t\n;|&()<>"
_PARAM_OPS = "#%^,~:-=?+/"
_COMMAND_STARTERS = ("then", "do", "else", "elif", "!", "time", "-p", "if", "while", "until", "{", "}", "fi", "done")   # -p: time -p

# 다른 셸에 넘기는 스크립트를 찾는 데 쓰는 것들
IN_SCRIPT = "inside the script passed to "
_SHELLS = ("bash", "sh", "ash", "dash", "zsh", "ksh")
_PRINTERS = ("echo", "printf", "grep", "egrep", "fgrep", "rg")   # 인자를 글로만 쓴다: echo bash -c '...'
_RUNNERS = ("sudo", "doas", "env", "timeout", "nohup", "nice", "stdbuf", "setsid", "command", "exec", "xargs", "sshpass", "wsl")
_CONTAINERS = ("docker", "docker-compose", "podman", "kubectl", "lxc")   # exec·run 뒤의 셸에 표준 입력을 넘긴다
_SWITCHES = frozenset("--rm --init --interactive --stdin --tty --detach --privileged --read-only --publish-all --quiet --no-deps --build"
                      " --no-healthcheck --service-ports --no-tty --no-TTY --remove-orphans --use-aliases --quiet-pull --quiet-build"
                      " --replace --no-hosts --disable-content-trust --oom-kill-disable".split())      # 값을 받지 않는 옵션
_TAKES_VALUE = re.compile("-[itdPTq]*[^-itdPTq]")                # -u root, -itu root. -it는 받지 않고 -uroot는 붙여 썼다
_ACCOUNTS = ("useradd", "usermod", "adduser")                    # -s /bin/bash -c '설명': 스크립트가 아니다
_STDIN = ("/dev/stdin", "/proc/self/fd/0")
_SSH_VALUE_OPTIONS = "BbcDEeFIiJLlmOoPpQRSWw"
_LIST = re.compile(r'"?\$\{\w+\[[@*]\]\}"?')                     # "${SSH_OPTS[@]}"
_USER_AT_HOST = re.compile(r"[^\s@]+@[^\s@]+")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*(\[[^]]*\])?\+?=")
_NAME = re.compile(r"[A-Za-z_]\w*", re.ASCII)
_FUNCTION_NAME = re.compile(r"[ \t]*[^ \t\n;|&()<>]*")
# $(cat <<'E' ... E): 값이 히어독 본문 그대로인 치환. 셋째 묶음이 본문이다
_CAT = re.compile(r"\$\(\s*cat\s*<<-?\s*(['\"])([^'\"\n]+)\1[ \t]*\n((?:(?!\t*\2\n).*\n)*+)\t*\2\s*\)")
_LINE = re.compile(r"\t*([^\n]*\n?)")
_SINGLE = re.compile(r"'([^']*)'?")
_PLAIN = re.compile(r"[^\\'\"$`<>]+")
_PLAIN_IN_DOUBLE = re.compile(r"[^\\\"$`]+")
_ANSI_PIECE = re.compile(r"[^\\]+|\\(?:x[0-9A-Fa-f]{1,2}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|[0-7]{1,3}|c.|.)?", re.DOTALL)
_ANSI_ESCAPES = dict(zip("abeEfnrtv\\'\"?", "\a\b\x1b\x1b\f\n\r\t\v\\'\"?"))

Violation = namedtuple("Violation", "rule index line col where variant near")


class _GiveUp(Exception):
    """너무 깊거나 시간이 다 됐다. 여기서 읽기를 그만둔다."""


def fold_backslashes(command: str) -> str:
    """일부 Windows 실행 경로에서 관찰한 역슬래시 접힘을 적용한다: 연속한 역슬래시 k개 -> 올림(k/2)개.
    큰따옴표 바로 앞의 역슬래시는 그대로다(실행 경로가 그 자리만 미리 두 배로 늘려 넘긴다)."""
    if "\\\\" not in command:
        return command
    out = []
    i, n = 0, len(command)
    while i < n:
        j = command.find("\\", i)
        if j < 0:
            out.append(command[i:])
            break
        out.append(command[i:j])
        k = j
        while k < n and command[k] == "\\":
            k += 1
        run = k - j
        if k < n and command[k] == '"':
            out.append("\\" * run)
        else:
            out.append("\\" * ((run + 1) // 2))
        i = k
    return "".join(out)


def _drop_continuations(text: str):
    """역슬래시-줄바꿈을 뺀다. 줄 끝의 역슬래시가 홀수 개일 때만 줄 잇기다.
    (뺀 글, 뺀 자리 목록)을 돌려준다. 자리는 뺀 글에서의 위치이고, 그 자리마다 두 글자가 빠졌다."""
    if "\\\n" not in text:
        return text, []
    out, cuts = [], []
    i = length = 0
    while True:
        j = text.find("\\\n", i)
        if j < 0:
            out.append(text[i:])
            break
        k = j
        while k > i and text[k - 1] == "\\":
            k -= 1
        if (j - k + 1) % 2 == 1:
            out.append(text[i:j])
            length += j - i
            cuts.append(length)
        else:
            out.append(text[i:j + 2])
            length += j + 2 - i
        i = j + 2
    return "".join(out), cuts


def as_bash_reads(text: str) -> str:
    """Git Bash는 읽는 글에서 CR 문자를 모두 버린다(따옴표 안에서도). Windows에서는 똑같이 뺀다."""
    return text.replace("\r", "") if STRIP_CR else text


def _line_end(text: str, i: int) -> int:
    """i가 든 줄이 끝나는 자리: 줄바꿈이 있는 자리나 글의 끝."""
    end = text.find("\n", i)
    return len(text) if end < 0 else end


class _Scanner:
    """Bash가 읽는 순서대로 따옴표 상태를 따라가며 '실행되는 명령 치환'을 찾는다."""

    def __init__(self, text: str, pid_paren_nests: bool = False, deadline=None, depth: int = 0):
        self.s = text
        self.n = len(text)
        self.i = 0
        self.depth = depth
        self.deadline = deadline
        self.found: list = []     # 위반: (규칙, 위치, 자리 설명)
        self.active: list = []    # Bash가 실행하는 모든 명령 치환: (종류, 위치). 허용되는 것도 포함
        self.pending: list = []   # 본문을 기다리는 히어독: [구분자, 탭 제거, 따옴표 여부]. 셸이 읽을 본문이면 뒤에 그 이름이 붙는다
        self.not_arith: set = set()   # "$((" 나 "((" 로 시작하지만 산술이 아니라고 이미 판정한 자리
        self.level = 0            # 다른 셸에 넘긴 스크립트를 따라 들어온 겹 수
        self.stdin = None         # 이 글을 읽는 셸이 물려받은 표준 입력. 목록이면, 그것을 스크립트로 읽는 셸의 이름을 적는다
        self.ends: dict = {}      # 확장(달러, 백틱, 프로세스 치환)의 시작 -> 끝. 낱말의 값을 계산할 때 건너뛴다
        self.memo: dict = {}      # 따로 떼어 읽은 글 -> 그 글을 읽은 결과. 안쪽 읽기들이 함께 쓴다
        # 끝맺지 않은 히어독 뒤의 글은 자리마다 한 번만 읽는다. tails: 이미 읽은 자리.
        # todo·passed: 그 글을 읽는 쪽이 새로 만난 자리와, 글로 읽으며 지나간 자리(None이면 그 읽기가 아니다)
        self.tails: dict = {}
        self.todo = None
        self.passed: list = []
        self.comsub_depth = 0     # 지금 자리를 감싼 $( 와 <( 의 수(히어독을 "구분자)" 로 끝내는 옛 규칙에 쓴다)
        # "$$(" 를 읽는 두 방식. Bash는 "$$"를 프로세스 번호로 바꾸고 괄호는 글자로 두지만(거짓),
        # 따옴표와 괄호의 짝을 맞출 때는 둘째 달러와 괄호를 치환처럼 읽는다(참). 두 방식을 모두 돌려 합친다.
        self.pid_paren_nests = pid_paren_nests

    # ---- 공통 -------------------------------------------------------------
    def _flag(self, rule: str, index: int, where: str) -> None:
        self.found.append((rule, index, where))

    def _check_clock(self) -> None:
        if self.deadline is not None and time.perf_counter() > self.deadline:
            raise _GiveUp("time")

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise _GiveUp("depth")
        self._check_clock()

    def _leave(self) -> None:
        self.depth -= 1

    def _snapshot(self, subs):
        return (len(self.found), len(self.active), len(subs) if subs is not None else 0, list(self.pending),
                len(self.tails), len(self.todo or ()))

    def _restore(self, state, subs) -> None:
        del self.found[state[0]:]
        del self.active[state[1]:]
        if subs is not None:
            del subs[state[2]:]
        self.pending = state[3]
        while len(self.tails) > state[4]:
            self.tails.popitem()
        if self.todo:
            del self.todo[state[5]:]

    # ---- 따옴표와 글 -------------------------------------------------------
    def _single(self) -> None:
        """i는 여는 작은따옴표. 닫는 작은따옴표 다음으로 옮긴다(안에서는 아무것도 확장되지 않는다)."""
        j = self.s.find("'", self.i + 1)
        self.i = self.n if j < 0 else j + 1

    def _single_as_text(self, where: str) -> None:
        """i는 여는 작은따옴표. 짝은 맞추되 안쪽을 확장되는 글로 읽는다
        (산술식, 첨자, 큰따옴표 안 ${v:-'...'}: 여기서 작은따옴표는 글자일 뿐이다)."""
        j = self.s.find("'", self.i + 1)
        end = self.n if j < 0 else j
        self._text_string(self.s[self.i + 1:end], self.i + 1, where)
        self.i = self.n if j < 0 else j + 1

    def _ansi(self) -> None:
        """i는 $'...'의 달러 기호. 역슬래시 이스케이프를 따라 닫는 작은따옴표 다음으로 옮긴다."""
        s, n = self.s, self.n
        i = self.i + 2
        while i < n:
            c = s[i]
            if c == "\\":
                i += 2
            elif c == "'":
                i += 1
                break
            else:
                i += 1
        self.i = min(i, n)

    def _backtick(self, where: str) -> None:
        """i는 여는 백틱. 규칙 A로 적고 닫는 백틱 다음으로 옮긴다.
        Bash는 따옴표와 상관없이 이스케이프 안 된 다음 백틱을 짝으로 본다. 짝이 없으면 끝까지다."""
        self._flag(RULE_BACKTICK, self.i, where)
        self.active.append(("backtick", self.i))
        s, n = self.s, self.n
        a = self.i
        j = a + 1
        while j < n and s[j] != "`":
            j += 2 if s[j] == "\\" else 1
        self.i = self.ends[a] = min(j + 1, n)

    def _text(self, where: str) -> None:
        """확장되는 글을 끝까지 읽는다(따옴표 없는 히어독 본문, 산술식·첨자 안 작은따옴표의 안쪽).
        여기서는 따옴표가 글자일 뿐이다. 백틱과 "$("는 실행된다."""
        self._enter()
        s, n = self.s, self.n
        subs: list = []
        while self.i < n:
            c = s[self.i]
            if c == "\\":
                self.i += 2
            elif c == "`":
                self._backtick(where)
            elif c == "$":
                a = self.i
                self._dollar(subs, in_dq=True)
                self.ends[a] = self.i
                if self.todo is not None:
                    self.passed.append(self.i)
            else:
                self.i += 1
        for a in subs:
            self._flag(RULE_DOLLAR_PAREN, a, where)
        self._leave()

    def _text_string(self, text: str, base: int, where: str, cuts=(), shell=()) -> None:
        """글 하나를 확장되는 글로 따로 읽어 결과를 합친다. 위치는 base를 더해 적는다.
        cuts는 이 글에서 두 글자(역슬래시-줄바꿈)가 빠진 자리들이다: 원문 위치로 되돌리는 데 쓴다.
        shell이 있으면 확장된 값을 그 셸이 스크립트로 읽는다."""
        def back(index):
            return base + index + 2 * bisect.bisect_right(cuts, index)
        if text:
            sub = self._read_text(text, where, back)
            if shell:
                value, at, origin = sub._value([(0, sub.n)], heredoc=True)
                self._script((value, at, [back(index) for index in origin]), shell[0])

    def _read_text(self, text: str, where: str, back, tail: bool = False):
        """text를 새 읽기로 읽고 결과를 합친다. back은 text의 위치를 이 글의 위치로 바꾼다. 읽은 읽기를 돌려준다.
        같은 글은 다시 읽지 않고, 결과에 겹치는 것을 남기지 않는다(겹친 히어독에서 둘 다 두 배씩 늘어난다)."""
        key = (text, where, tail, self.level)
        sub = self.memo.get(key)
        if sub is None:
            sub = _Scanner(text, self.pid_paren_nests, self.deadline, self.depth)
            sub.level, sub.memo = self.level, self.memo
            sub.todo = [] if tail else None
            try:
                sub._text(where)
                self.memo[key] = sub
            finally:
                sub.found = list(dict.fromkeys(sub.found))
                sub.active = list(dict.fromkeys(sub.active))
                self._take(sub, back)
        else:
            self._check_clock()
            self._take(sub, back)
        return sub

    def _take(self, sub, back) -> None:
        self.found += [(rule, back(index), where) for rule, index, where in sub.found]
        self.active += [(kind, back(index)) for kind, index in sub.active]

    def _double(self) -> None:
        """i는 여는 큰따옴표. 안의 백틱은 A, 글과 섞인 "$("는 B로 적는다."""
        self._enter()
        s, n = self.s, self.n
        self.i += 1
        start = self.i
        subs: list = []      # 이 문자열에 속한 "$("의 위치(${...}·$((...)) 안쪽 포함)
        pieces: list = []    # 맨 위 층에 있는 달러 확장들의 (시작, 끝)
        end = -1
        while self.i < n:
            c = s[self.i]
            if c == "\\":
                self.i += 2            # 이스케이프되지 않는 글자(\a)도 여기서는 뜻이 없어 함께 지난다
            elif c == '"':
                end = self.i
                self.i += 1
                break
            elif c == "`":
                self._backtick("double-quoted text")
            elif c == "$":
                a = self.i
                self._dollar(subs, in_dq=True)
                self.ends[a] = self.i
                pieces.append((a, self.i))
            else:
                self.i += 1
        if pieces != [(start, end)]:       # 치환 하나가 문자열 전체면 글과 섞인 것이 아니다
            for a in subs:
                self._flag(RULE_DOLLAR_PAREN, a, "double-quoted text")
        self._leave()

    def _comsub(self) -> None:
        """i는 "$(" 나 "<(" 다음. 닫는 ")" 다음으로 옮긴다. 히어독 대기 목록은 치환마다 따로 둔다."""
        outer, self.pending = self.pending, []
        self.comsub_depth += 1
        self._code("cmdsub")
        self.comsub_depth -= 1
        if self.pending:
            # 본문을 만나기 전에 ")"로 닫혔다(Bash도 경고하는 잘못된 꼴). Bash는 이 줄의 나머지를 바깥 문맥으로
            # 읽고 다음 줄부터를 본문으로 읽는데, 그 이음매를 여기서 정확히 따라갈 수 없다.
            # 놓치지 않는 쪽으로: 이 뒤의 이스케이프 안 된 백틱은 모두 실행되는 것으로 본다.
            if self.todo is None:
                self._tail()
            else:
                self.todo.append(self.i)
        self.pending = outer

    def _tail(self) -> None:
        """i부터 끝까지를 확장되는 글로 따로 읽는다. 읽다가 끝맺지 않은 히어독을 또 만나면 그 자리도 읽는다.
        글로 읽는 결과는 시작한 자리에만 달렸으므로, 읽었거나 글로 지나간 자리에서 다시 읽을 필요가 없다
        (다시 읽으면 히어독이 이어질 때마다 읽는 양이 두 배가 된다)."""
        todo = [self.i]
        while todo:
            base = todo.pop()
            if base in self.tails:
                continue
            self.tails[base] = None
            sub = self._read_text(self.s[base:], "after an unterminated here-document",
                                  lambda index: base + index, tail=True)
            for index in sub.passed:
                self.tails.setdefault(base + index)
            todo += [base + index for index in sub.todo]

    def _dollar(self, subs, in_dq: bool) -> None:
        """i는 달러 기호. $(...), $((...)), $[...], ${...}, $'...', $"..."를 처리한다.
        subs가 목록이면(큰따옴표에 속한 자리) 명령 치환의 위치를 거기에 적는다."""
        s, n = self.s, self.n
        a = self.i
        nxt = s[a + 1:a + 2]
        if nxt == "(":
            if s.startswith("((", a + 1) and (a, in_dq) not in self.not_arith:
                state = self._snapshot(subs)
                self.i = a + 3
                if self._arith(subs, ")"):
                    return
                self._restore(state, subs)   # "$(("로 시작하지만 산술이 아니다: 명령 치환으로 다시 읽는다
                self.not_arith.add((a, in_dq))
            self.active.append(("cmdsub", a))
            if subs is not None:
                subs.append(a)
            self.i = a + 2
            self._comsub()
        elif nxt == "{":
            if s.startswith((" ", "\t", "\n", "|"), a + 2):
                self.active.append(("funsub", a))    # Bash 5.3의 ${ 명령; }: 안쪽은 셸 코드다
                if subs is not None:
                    subs.append(a)
                self.i = a + 3
                self._code("brace")
            else:
                self.i = a + 2
                self._param(subs, in_dq)
        elif nxt == "[":
            self.i = a + 2
            self._arith(subs, "]")                   # 옛 산술 표기 $[...]
        elif nxt == "'" and not in_dq:
            self._ansi()
        elif nxt == "$" and self.pid_paren_nests and s.startswith("(", a + 2):
            self.i = a + 3       # "$$(": 실행되지 않으므로 active에는 적지 않고, 짝만 치환처럼 맞춘다
            self._comsub()
        elif nxt and nxt in "$!?#*@-0123456789":
            self.i = a + 2       # $$, $?, $1 같은 특수 매개변수: "$$(" 의 "(" 는 치환의 시작이 아니다
        else:
            self.i = a + 1       # $"..."도 여기다: 큰따옴표는 부른 쪽이 읽는다

    def _param(self, subs, in_dq: bool) -> None:
        """i는 "${" 다음. 짝이 맞는 "}" 다음으로 옮긴다.
        작은따옴표가 하는 일은 자리에 따라 다르다. ${v#'x'}·${v//'x'/}의 무늬에서는 진짜 따옴표다.
        ${v:-'x'}에서는 큰따옴표 밖이면 진짜 따옴표, 큰따옴표 안이면 짝만 맞추는 글자다(안의 백틱은 실행된다).
        ${v:'x'}의 위치 계산과 ${m['x']}의 첨자에서는 글자로 본다(산술로 계산될 때 안의 백틱이 실행된다)."""
        self._enter()
        s, n = self.s, self.n
        state = "name"       # name -> op -> word 또는 offset, name -> pattern
        brackets = 0
        first = True
        if s.startswith("#", self.i) and _NAME.match(s, self.i + 1):
            self.i += 1      # ${#이름[첨자]}의 #은 연산자가 아니라 길이다
        while self.i < n:
            c = s[self.i]
            if state == "name":
                if brackets == 0 and not first and c in "%#/^,":
                    state = "pattern"
                elif brackets == 0 and c in _PARAM_OPS:
                    state, op = "op", c
                elif c == "[":
                    brackets += 1
                elif c == "]" and brackets:
                    brackets -= 1
            elif state == "op":
                if c in _PARAM_OPS:
                    op += c
                else:
                    state = "offset" if set(op) == {":"} else "word"
            first = False
            if c == "\\":
                self.i += 2
            elif c == "}":
                self.i += 1
                break
            elif c == "`":
                self._backtick("parameter expansion")
            elif c == '"':
                self._double()
            elif c == "'":
                if state == "offset" or brackets or (state == "word" and in_dq):
                    self._single_as_text("parameter expansion")
                else:
                    self._single()
            elif c == "$":
                self._dollar(subs, in_dq or state == "offset" or brackets > 0)
            else:
                self.i += 1
        self._leave()

    def _arith(self, subs, close: str) -> bool:
        """산술식을 읽는다. close가 ")"이면 i는 "$((" 또는 "((" 다음이고, "))"로 붙어 닫힐 때만 True
        (아니면 False: 부른 쪽이 되돌려 다시 읽는다). close가 "]"이면 i는 "$[" 다음이고 짝이 맞는 "]"까지다.
        산술식은 큰따옴표 글처럼 확장된다: 작은따옴표와 $'...'는 짝만 맞추는 글자이고 안의 백틱은 실행된다."""
        self._enter()
        s, n = self.s, self.n
        open_ch = "(" if close == ")" else "["
        depth = 2 if close == ")" else 1
        ok = False
        while self.i < n:
            c = s[self.i]
            if c == "\\":
                self.i += 2
            elif c == open_ch:
                depth += 1
                self.i += 1
            elif c == close:
                depth -= 1
                self.i += 1
                if close == "]":
                    if depth == 0:
                        ok = True
                        break
                elif depth == 1:
                    if self.i < n and s[self.i] == ")":
                        self.i += 1
                        ok = True
                    break
            elif c == "`":
                self._backtick("arithmetic expansion")
            elif c == '"':
                self._double()
            elif c == "'":
                self._single_as_text("arithmetic expansion")
            elif c == "$":
                self._dollar(subs, True)
            else:
                self.i += 1
        self._leave()
        return ok

    # ---- 히어독 -----------------------------------------------------------
    def _heredoc_word(self, j: int):
        """j는 구분자 낱말의 시작. (구분자, 따옴표 여부, 낱말 끝 위치)를 돌려준다."""
        s, n = self.s, self.n
        out: list = []
        quoted = False
        while j < n:
            c = s[j]
            if c in _HEREDOC_END:
                break
            if s.startswith("\\\n", j):
                j += 2                     # 줄 잇기는 구분자에 들어가지 않는다
            elif s.startswith(("$'", '$"'), j):
                j += 1                     # <<$'EOF', <<$"EOF": 달러는 구분자에 들어가지 않는다
            elif c == "\\":
                quoted = True
                out.append(s[j + 1:j + 2])
                j += 2
            elif c == "'":
                quoted = True
                piece = _SINGLE.match(s, j)
                out.append(piece[1])
                j = piece.end()
            elif c == '"':
                quoted = True
                k = j + 1
                while k < n and s[k] != '"':
                    if s[k] == "\\" and s[k + 1:k + 2] in ("$", "`", '"', "\\"):
                        k += 1
                    out.append(s[k])
                    k += 1
                j = k + 1
            else:
                out.append(c)
                j += 1
        return "".join(out), quoted, min(j, n)

    def _heredoc_bodies(self) -> None:
        """기다리던 히어독 본문을 i부터 차례로 읽고, 다시 셸 코드가 시작되는 자리로 옮긴다."""
        s, n = self.s, self.n
        waiting, self.pending = self.pending, []
        for delim, strip_tabs, quoted, *shell in waiting:
            body_start = pos = self.i
            body_end = resume = n
            while pos < n:
                line_start = pos
                pieces = []                # (원문 위치, 글): 역슬래시-줄바꿈으로 이어진 조각들
                while True:                # 따옴표 없는 히어독에서 역슬래시-줄바꿈은 다음 줄과 한 줄이다
                    eol = _line_end(s, pos)
                    piece, start = s[pos:eol], pos
                    pos = min(eol + 1, n)
                    if not quoted and (len(piece) - len(piece.rstrip("\\"))) % 2 == 1:
                        pieces.append((start, piece[:-1]))
                        continue
                    pieces.append((start, piece))
                    break
                line = "".join(text for _start, text in pieces)
                probe = line.lstrip("\t") if strip_tabs else line
                if probe == delim:
                    body_end, resume = line_start, pos
                    break
                if self.comsub_depth and probe.startswith(delim) and ")" in probe[len(delim):]:
                    # $( 나 <( 안에서는 "구분자"로 시작하고 뒤에 ")"가 있는 줄도 히어독을 끝낸다(Bash의 옛 규칙).
                    # 구분자 바로 뒤부터 다시 셸 코드다.
                    body_end = line_start
                    offset = (len(line) - len(probe)) + len(delim)
                    for start, text in pieces:
                        if offset <= len(text):
                            resume = start + offset
                            break
                        offset -= len(text)
                    break
            if not quoted:
                # Bash는 본문을 읽으면서 역슬래시-줄바꿈을 먼저 뺀다. 그 글을 확장한다.
                body, cuts = _drop_continuations(s[body_start:body_end])
                self._text_string(body, body_start, "unquoted here-document", cuts, shell)
            elif shell:
                lines = [(body_start, body_end)]
                if strip_tabs:             # <<-: 줄마다 앞의 탭을 뺀 글을 읽는다
                    lines = [line.span(1) for line in _LINE.finditer(s, body_start, body_end)]
                at = [0, *accumulate(b - a for a, b in lines)]
                self._script(("".join(s[a:b] for a, b in lines), at, [a for a, _b in lines]), shell[0])
            self.i = resume

    # ---- 셸 코드 ----------------------------------------------------------
    def _code(self, mode: str) -> None:
        """따옴표 밖의 셸 코드를 읽는다. mode: top(끝까지), cmdsub·paren(")"에서 끝), brace("}" 낱말에서 끝)."""
        self._enter()
        s, n = self.s, self.n
        case_depth = 0       # 열려 있는 case ... esac의 수
        await_in = 0         # case를 읽었고 in을 기다리는 수
        cond = False         # [[ ... ]] 안인가: 그 안의 ( ) | < > 는 낱말의 일부다
        cond_parens = 0      # [[ ... ]] 안에서 열려 있는 괄호의 수. 밖에서는 0이다
        ws = True            # 지금 자리가 낱말이 시작되는 자리인가(주석 판정)
        cmd = True           # 다음 낱말이 명령 자리인가(예약어 case·esac·[[ 판정)
        words: list = []     # 지금 명령의 낱말들: (시작, 끝). 리다이렉션 대상은 넣지 않는다
        start = -1           # 읽고 있는 낱말의 시작. 낱말 밖이면 -1
        target = False       # 다음 낱말이 리다이렉션 대상인가. "<<<"이면 그 낱말이 표준 입력의 글이다
        stdin = self.stdin   # 지금 명령의 표준 입력: 히어독(pending의 항목), <<< 글의 (시작, 끝), 물려받은 것, 모르면 None
        while self.i < n:
            c = s[self.i]
            if start < 0:
                if c not in _WORD_END and not (c == "#" and ws) and not s.startswith("\\\n", self.i):
                    start = self.i
            elif c in _WORD_END and c != "(":
                if c in "<>" and s[start:self.i].isdigit():
                    pass                 # 2>파일: 숫자는 파일 번호다
                elif target:
                    if target == "<<<":
                        stdin = (start, self.i)
                    target = False
                else:
                    words.append((start, self.i))
                start = -1
            if words and (c in "\n;)" or c in "|&" and not self._in_redirection()):
                self._command(words, stdin)
                if c != "|" or s.startswith("||", self.i):
                    stdin = self.stdin
                elif s[words[0][0]:words[-1][1]] != "cat":
                    stdin = None         # 앞 명령의 출력을 받는다. cat <<'E' | bash는 히어독을 그대로 받는다
                words = []
            if c == "\\":
                if not s.startswith("\\\n", self.i):      # 줄 잇기면 낱말 상태는 그대로다
                    ws = cmd = False
                self.i += 2
                continue
            if c == "\n":
                self.i += 1
                ws = cmd = True
                if self.pending:
                    self._heredoc_bodies()
                continue
            if c == " " or c == "\t":
                self.i += 1
                ws = cond_parens == 0        # [[ x =~ (a #) ]]: 괄호 안의 빈칸은 낱말의 일부다
                continue
            if c == "'":
                self._single()
                ws = cmd = False
                continue
            if c == '"':
                self._double()
                ws = cmd = False
                continue
            if c == "`":
                self._backtick("unquoted shell code")
                ws = cmd = False
                continue
            if c == "$":
                a = self.i
                self._dollar(None, in_dq=False)
                self.ends[a] = self.i
                ws = cmd = False
                continue
            if c == "#" and ws:
                self.i = _line_end(s, self.i)
                continue
            if cond:
                cmd = ws and s.startswith("]]", self.i) and (self.i + 2 >= n or s[self.i + 2] in _WORD_END)
                if cmd:
                    cond = False
                elif c == "(":
                    cond_parens += 1
                elif c == ")" and cond_parens:
                    cond_parens -= 1
                self.i += 1
                ws = False
                continue
            if c == "(":
                a = self.i
                if ws and s.startswith("((", a) and (a, None) not in self.not_arith:
                    state = self._snapshot(None)
                    self.i = a + 2
                    if self._arith(None, ")"):
                        ws = cmd = True          # if ((i)) then: 복합 명령 뒤의 예약어는 ; 없이도 예약어다
                        continue
                    self._restore(state, None)   # "(("로 시작하지만 산술이 아니다: 겹친 하위 셸
                    self.not_arith.add((a, None))
                self.i = a + 1
                if a > 0 and s[a - 1] in "<>":
                    self._comsub()               # <( ) 와 >( ): 낱말의 일부다
                    self.ends[a - 1] = self.i
                    start, target = a - 1, False
                    ws = cmd = False
                elif ws:
                    self._code("paren")          # 하위 셸, "이름 ()", case 무늬의 ( ): 뒤는 새 명령이다
                    ws = cmd = True
                    words = []
                else:
                    empty = s.startswith(")", a + 1)
                    self._code("paren")          # 이름=( ) 배열, 함수 정의의 ( ): 낱말에 붙은 괄호
                    ws, cmd = False, empty
                    if empty:
                        words, start = [], -1    # 함수 정의: 본문은 새 명령이다
                continue
            if c == ")":
                self.i += 1
                if mode in ("cmdsub", "paren") and case_depth == 0:
                    self._leave()
                    return
                ws, cmd = True, case_depth > 0   # case 무늬를 닫는 괄호 뒤는 명령 자리다
                continue
            if c == "}" and ws and mode == "brace":
                self._command(words, stdin)
                self.i += 1
                self._leave()
                return
            if s.startswith("<<", self.i):
                if s.startswith("<<<", self.i):
                    self.i += 3
                    ws, target = True, "<<<"
                    continue
                j = self.i + 2
                strip_tabs = j < n and s[j] == "-"
                if strip_tabs:
                    j += 1
                while j < n and (s[j] in " \t" or s.startswith("\\\n", j)):
                    j += 2 if s[j] == "\\" else 1
                delim, quoted, j_end = self._heredoc_word(j)
                if delim or quoted:
                    self.pending.append([delim, strip_tabs, quoted])
                    if not s[self.i - 1:self.i].isdigit():      # 3<<E는 표준 입력이 아니다
                        stdin = self.pending[-1]
                    self.i = j_end
                else:
                    self.i += 2
                ws = True
                continue
            if c in ";|&":
                self.i += 1
                ws = cmd = True
                continue
            if c in "<>":
                self.i += 1
                ws = target = True
                stdin = None if c == "<" else stdin
                continue
            if ws:
                j = self.i
                while j < n and s[j] not in _WORD_END:
                    j += 1
                word = s[self.i:j]
                if cmd and word in _COMMAND_STARTERS:
                    self.i = j               # 이 낱말들 뒤는 여전히 명령 자리다. ws도 그대로다: if((i))
                    words, start = [], -1
                    continue
                if cmd and word == "function":
                    self.i = _FUNCTION_NAME.match(s, j).end()
                    ws, start = False, -1    # 이름까지 지나면 새 명령이다
                    continue
                if cmd and case_depth and word == "esac":
                    case_depth -= 1
                    self.i = j
                    ws = False               # cmd는 그대로다: 복합 명령 뒤의 예약어는 ; 없이도 예약어다
                    continue
                if cmd and word == "case":
                    await_in += 1
                elif await_in and word == "in":
                    await_in -= 1
                    case_depth += 1
                elif cmd and word == "[[":
                    cond, cond_parens = True, 0
                elif "[" in word:
                    k = self.i
                    while s[k].isalnum() or s[k] == "_":
                        k += 1
                    if self.i < k and s[k] == "[" and not s[self.i].isdigit():
                        # 이름[첨자]=값: 첨자는 산술식이다(그 안의 "<<"는 히어독이 아니고, 작은따옴표는 막아 주지 않는다)
                        state = self._snapshot(None)
                        self.i = k + 1
                        if self._arith(None, "]") and (s.startswith("=", self.i) or s.startswith("+=", self.i)):
                            ws = cmd = False
                            continue
                        self._restore(state, None)
                        self.i = start
                cmd = False
            self.i += 1
            ws = False
        if start >= 0 and target == "<<<":
            stdin = (start, n)
        elif start >= 0 and not target:
            words.append((start, n))
        self._command(words, stdin)
        self._leave()

    def _in_redirection(self) -> bool:
        """i의 & 나 | 가 명령을 가르지 않고 리다이렉션에 속하는가: 2>&1, &>파일, >|파일."""
        return self.s[self.i - 1:self.i] in ("<", ">") or self.s.startswith("&>", self.i)

    # ---- 다른 셸에 넘기는 스크립트 ----------------------------------------
    def _command(self, words, stdin) -> None:
        """단순 명령 하나의 낱말들에서 bash -c, eval, ssh를 찾아, 넘기는 스크립트를 그 셸이 읽는 대로 한 번 더 읽는다.
        그 셸이 스크립트를 표준 입력에서 읽으면 stdin을 읽는다."""
        if not words or self.level >= MAX_NESTED:
            return
        raw = self.s[words[0][0]:words[-1][1]]
        if (stdin is None and "`" not in raw and "$'" not in raw) or not any(name in raw for name in ("sh", "eval", _STDIN[0])):
            return
        self._check_clock()
        texts = [self._value([word])[0] for word in words]
        names = [re.split(r"[/\\]", text.removeprefix("--entrypoint="))[-1].removesuffix(".exe") for text in texts]
        k, n = 0, len(words)
        while k < n and _ASSIGNMENT.match(texts[k]):
            k += 1
        if k == n or names[k] in _PRINTERS:
            return
        first = k
        while first < n - 1 and texts[first] in ("command", "builtin"):
            first += 1
        if texts[first] == "eval":
            self._script(self._value(words[first + 1:]), "eval", stdin)
            return
        if texts[first] in ("source", ".") and texts[first + 1:first + 2] and texts[first + 1] in _STDIN:
            self._stdin_script(stdin, "source")
            return
        entry = n                                              # docker run --entrypoint의 값이 든 낱말. 없으면 n
        if "--entrypoint" in raw:
            entry = next((i + (texts[i] == "--entrypoint") for i in range(n) if texts[i].startswith("--entrypoint")), n)
            if entry < n and not names[entry]:                 # --entrypoint "": 이미지에 적힌 것을 없앤다
                entry = n
        for k in range(k, n):
            if names[k] in _ACCOUNTS:
                return
            if names[k] in _SHELLS and "=" not in texts[k].removeprefix("--entrypoint="):
                self._check_clock()                            # --entrypoint sh [옵션] 이미지 -c '...': 셸의 인자는 이미지 뒤에 온다
                j = _script_word(texts, _past_options(texts, k + 1) + 1 if k == entry else k + 1)
                if 0 <= j < n:
                    self._script(self._value(words[j:j + 1]), names[k] + " -c", stdin)
                    return
                if j < 0 and (k == entry or entry == n and _reads_stdin(texts, names, first, k)):
                    self._stdin_script(stdin, names[k])
                    return
            elif names[k] == "ssh" and (k == first or names[first] in _RUNNERS):
                host = self._ssh_host(words, texts, k + 1)     # ssh [옵션] 호스트 [옵션] 명령
                j = _skip_ssh_options(texts, host + 1)
                if j < n:
                    self._script(self._value(words[j:]), "ssh", stdin)
                elif host < n:                                 # 명령이 없으면 원격 셸이 표준 입력을 읽는다
                    self._stdin_script(stdin, "ssh")
                return

    def _ssh_host(self, words, texts, k: int) -> int:
        """ssh의 옵션을 지나 호스트가 든 자리. 옵션을 담은 변수도 지난다: ssh $SSH_OPTS user@host, ssh "${SSH_OPTS[@]}" host."""
        host = k = _skip_ssh_options(texts, k)
        while k < len(words):
            array = _LIST.fullmatch(self.s[words[k][0]:words[k][1]])
            if not array and (self.s[words[k][0]] != "$" or "@" in texts[k]):
                break
            k = _skip_ssh_options(texts, k + 1)
            if k < len(words) and (array or _USER_AT_HOST.fullmatch(texts[k])):   # ssh $HOST 'mail a@b'의 글은 호스트가 아니다
                host = k
        return host

    def _stdin_script(self, stdin, name: str) -> None:
        """name이 표준 입력을 스크립트로 읽는다. <<< 글은 바로 읽고, 히어독과 물려받은 입력에는 이름만 적어 둔다."""
        if isinstance(stdin, tuple):
            self._script(self._value([stdin]), name)
        elif stdin is not None:
            stdin.append(name)

    def _script(self, value, name: str, stdin=None) -> None:
        """value(_value의 결과)를 name이 읽는 스크립트로 읽는다. stdin은 그 셸의 표준 입력이다."""
        text, at, origin = value
        sub = _Scanner(text, self.pid_paren_nests, self.deadline, self.depth)
        sub.level = self.level + 1
        sub.stdin = []
        sub.run()
        if sub.stdin:
            self._stdin_script(stdin, sub.stdin[0])

        def back(index):
            k = bisect.bisect_right(at, index) - 1
            return origin[k] + index - at[k]
        self.found += [(rule, back(index), where if where.startswith(IN_SCRIPT) else IN_SCRIPT + name)
                       for rule, index, where in sub.found if rule == RULE_BACKTICK]
        self.active += [(kind, back(index)) for kind, index in sub.active]

    def _value(self, spans, heredoc: bool = False):
        """낱말들을 바깥 셸이 넘기는 값으로 바꿔 빈칸으로 잇는다. 확장되는 자리는 뜻 없는 글자 "."로 둔다.
        heredoc이면 낱말이 아니라 따옴표 없는 히어독의 본문이다: 큰따옴표가 글자라는 것만 큰따옴표 안과 다르다.
        (값, 조각이 값에서 시작하는 자리들, 그 조각의 원문 자리들)을 돌려준다."""
        s = self.s
        out: list = []
        at: list = []
        origin: list = []
        size = 0

        def put(text, i):
            nonlocal size
            out.append(text)
            at.append(size)
            origin.append(i)
            size += len(text)

        for number, (i, end) in enumerate(spans):
            if number:
                put(" ", i)
            double = heredoc
            while i < end:
                c = s[i]
                if c == "\\":
                    nxt = s[i + 1:i + 2]
                    if nxt == "\n":
                        i += 2
                    elif not double or nxt in "$`\\" or nxt == '"' and not heredoc:
                        put(nxt, i + 1)
                        i += 2
                    else:
                        put(c, i)
                        i += 1
                elif c == '"' and not heredoc:
                    double = not double
                    i += 1
                elif c == "'" and not double:
                    piece = _SINGLE.match(s, i, end)
                    put(piece[1], i + 1)
                    i = piece.end()
                elif c == "$" and not double and s[i + 1:i + 2] == '"':
                    i += 1
                elif c == "$" and not double and s[i + 1:i + 2] == "'":
                    j = self.ends.get(i, end)
                    for piece in _ANSI_PIECE.finditer(s, i + 2, j - 1):
                        put(_ansi_text(piece.group()), piece.start())
                    i = j
                elif i in self.ends:
                    j = self.ends[i]
                    if c == "$" and j == i + 1:          # $이름 또는 홀로 선 달러 기호
                        name = _NAME.match(s, j, end)
                        put("." if name else c, i)
                        i = name.end() if name else j
                    else:
                        cat = double and _CAT.fullmatch(s, i, j)
                        put(*(cat[3], cat.start(3)) if cat else (".", i))
                        i = j
                else:
                    plain = (_PLAIN_IN_DOUBLE if double else _PLAIN).match(s, i, end)
                    j = plain.end() if plain else i + 1
                    put(s[i:j], i)
                    i = j
        return "".join(out), at, origin

    def run(self) -> None:
        try:
            self._code("top")
        except (_GiveUp, RecursionError):
            pass                       # 여기까지 찾은 것은 남긴다


def _ansi_text(piece: str) -> str:
    """$'...' 안의 한 조각(이스케이프 하나 또는 보통 글)의 값."""
    if piece[0] != "\\" or len(piece) == 1:
        return piece
    kind = piece[1]
    if kind in "xuU" and len(piece) > 2:
        code = int(piece[2:], 16)
        return chr(code) if code < 0x110000 else "."
    if kind in "01234567":
        return chr(int(piece[1:], 8) & 255)
    if len(piece) > 2:
        return "."                       # \cX: 제어 문자
    return _ANSI_ESCAPES.get(kind, piece)


def _reads_stdin(texts, names, first: int, k: int) -> bool:
    """k번째 낱말의 셸이 이 명령의 표준 입력을 읽는 자리에 있는가: bash, sudo -u app bash, docker exec -i app bash.
    인자로 적힌 이름(tee /etc/bash, gh --label bash)은 셸이 아니다."""
    for i in range(first, k):
        if names[i] in _CONTAINERS or names[i] in ("chroot", "arch-chroot"):
            if names[i] in _CONTAINERS:                    # docker exec [옵션] 컨테이너 [옵션] [--] 명령
                i = next((j for j in range(i + 1, k) if texts[j] in ("exec", "run")), k)
            image = _past_options(texts, i + 1)
            command = _past_options(texts, image + 1)
            return k == image or command <= k and _reads_stdin(texts, names, command, k)     # docker run -i bash: bash 이미지다
        if not (names[i] in _RUNNERS and names[i] != "xargs" or texts[i][:1] == "-" or texts[i][:1].isdigit()
                or _ASSIGNMENT.match(texts[i]) or i > first and texts[i - 1][:1] == "-"):
            return False
    return True


def _past_options(texts, k: int) -> int:
    """docker·kubectl·chroot의 옵션과 그 값을 지난 자리."""
    while k < len(texts) and len(texts[k]) > 1 and texts[k][0] == "-":
        text = texts[k]
        k += 1
        if text == "--":
            break
        if text.startswith("--"):
            k += "=" not in text and text not in _SWITCHES
        else:
            k += _TAKES_VALUE.fullmatch(text) is not None
    return k


def _script_word(texts, k: int) -> int:
    """셸 이름 다음(k)부터 옵션을 읽어 -c가 실행할 스크립트 낱말의 번호를 돌려준다. -c가 없으면 낱말 수를 돌려주고,
    그 가운데 표준 입력에서 스크립트를 읽는 꼴(-s이거나 파일 이름이 없거나 /dev/stdin이다)이면 -1을 돌려준다."""
    runs_text = from_stdin = False
    while k < len(texts) and texts[k][:1] in ("-", "+"):
        text = texts[k]
        k += 1
        if text in ("-", "--"):
            break
        if text.startswith("--"):
            k += text in ("--rcfile", "--init-file")
        else:
            if text[0] == "-" and "n" in text:         # 문법만 본다
                return len(texts)
            runs_text = runs_text or text[0] == "-" and "c" in text
            from_stdin = from_stdin or text[0] == "-" and "s" in text
            k += text.count("o") + text.count("O")     # -o pipefail, -euo pipefail: 이름을 하나씩 더 받는다
    if runs_text:
        return k
    return -1 if from_stdin or k >= len(texts) or texts[k] in _STDIN else len(texts)


def _skip_ssh_options(texts, k: int) -> int:
    while k < len(texts) and len(texts[k]) > 1 and texts[k][0] == "-":
        text = texts[k]
        k += 1
        value = next((i for i, ch in enumerate(text) if ch in _SSH_VALUE_OPTIONS), -1)
        k += value == len(text) - 1                    # -p 22는 두 낱말, -p22는 한 낱말
    return k


def _by_index(item):
    return item[1], item


def scan(text: str, pid_paren_nests: bool = False, deadline=None):
    """한 가지 표기를 한 가지 방식으로 읽어 (위반 목록, 실행되는 치환 목록)을 위치 순서로 돌려준다.
    위반: (규칙, 위치, 자리 설명). 치환: (종류, 위치). 역슬래시 접기와 CR 빼기는 하지 않는다.
    너무 깊거나 오래 걸려 그만둔 경우에도 그때까지 찾은 것을 돌려준다."""
    sc = _Scanner(text, pid_paren_nests, deadline)
    sc.run()
    return sorted(set(sc.found), key=_by_index), sorted(set(sc.active), key=_by_index)


def read_both_ways(text: str, deadline=None):
    """scan()과 같되, 글에 "$$("가 있으면 그것을 읽는 두 방식의 결과를 합친다."""
    found, active = scan(text, False, deadline)
    if "$$(" in text:
        found2, active2 = scan(text, True, deadline)
        found = sorted(set(found) | set(found2), key=_by_index)
        active = sorted(set(active) | set(active2), key=_by_index)
    return found, active


def _excerpt(text: str, index: int, width: int = 34) -> str:
    a, b = max(0, index - width), min(len(text), index + width)
    near = re.sub(r"[\x00-\x1f\x7f]", " ", text[a:b])
    return ("..." if a > 0 else "") + near + ("..." if b < len(text) else "")


def find_violations(command: str, strict: bool = False) -> list:
    """명령에서 위반을 찾아 위치 순서로 돌려준다. 찾지 못하면 빈 목록(통과)이다.
    원문에 위반이 있으면 그것을, 없으면 역슬래시가 접힌 표기의 위반을 돌려준다(Windows에서만).
    거기서는 두 표기를 모두 읽어야 한다: 짧은 명령은 접혀서, 긴 명령은 원문 그대로 Bash에 도착한다.
    strict가 거짓이면 규칙 A(백틱)만 본다."""
    if "`" not in command and not (strict and re.search(r"\$[({]", command)):
        return []
    deadline = time.perf_counter() + TIME_BUDGET
    variants = [(AS_WRITTEN, as_bash_reads(command))]
    if FOLDS_BACKSLASHES:
        folded = as_bash_reads(fold_backslashes(command))
        if folded != variants[0][1]:
            variants.append((FOLDED, folded))
    for variant, text in variants:
        found, _active = read_both_ways(text, deadline)
        if not strict:
            found = [f for f in found if f[0] == RULE_BACKTICK]
        if found:
            line_starts = [0]
            pos = text.find("\n")
            while pos >= 0:
                line_starts.append(pos + 1)
                pos = text.find("\n", pos + 1)
            out = []
            for rule, index, where in found:
                line = bisect.bisect_right(line_starts, index)
                col = index - line_starts[line - 1] + 1
                out.append(Violation(rule, index, line, col, where, variant, _excerpt(text, index)))
            return out
    return []


def format_message(violations: list) -> str:
    lines = ["[bash-quote-guard] BLOCKED [backtick-check-hook] before running."]
    for v in violations[:4]:
        what = ("backtick command substitution" if v.rule == RULE_BACKTICK
                else "dollar-parenthesis substitution mixed into text")
        lines.append(f"- line {v.line}, col {v.col} ({v.where}): {what}")
        lines.append(f"    near: {v.near}")
    if len(violations) > 4:
        lines.append(f"- and {len(violations) - 4} more")
    folded = violations[0].variant == FOLDED
    nested = any(v.where.startswith(IN_SCRIPT) for v in violations)
    if folded:
        lines.append("The Windows launcher may fold backslashes in short commands. "
                     "Here the text as you typed it is clean; the positions refer to the folded form.")
    if nested:                # 겉의 따옴표를 바꾸거나 스크립트째 히어독으로 옮겨도 받는 셸이 백틱을 실행한다
        lines += [
            "The outer quotes only deliver the script. The shell that receives it runs the backticks.",
            "Inside that script put literal backticks in single quotes or one backslash before each. "
            "Or write only the text to a file with a file-writing tool and let the script read that file.",
            "The same script passed to bash or ssh through <<'EOF' still runs its backticks.",
        ]
    elif folded:              # 여기서는 역슬래시나 작은따옴표를 더해도 다음 셸이 다시 읽는다
        lines.append("Write the literal text to a file with a file-writing tool and pass that file, "
                     "or pass the text through a here-document with a quoted delimiter (<<'EOF').")
    else:
        lines += [
            "Write literal text or code to a file with a file-writing tool. "
            "For short text use single quotes or a here-document with a quoted delimiter (<<'EOF').",
            "In double quotes put exactly ONE backslash before a literal backtick. Run PowerShell code in PowerShell.",
        ]
    lines.append("For an intended Bash command substitution use $(...).")
    if any(v.rule == RULE_DOLLAR_PAREN for v in violations):
        lines.append("In strict mode separate substitutions from literal text, for example by assigning the output first.")
    lines.append("[한국어] 실행 전에 막았습니다. " + (
        "bash·eval·ssh에 넘긴 스크립트 안의 백틱은 그것을 받은 셸이 명령으로 실행합니다." if nested else
        "실행 과정에서 역슬래시가 줄어들면 Bash가 이 위치의 백틱을 명령으로 실행합니다." if folded else
        "Bash가 이 위치의 글을 명령으로 치환할 수 있습니다."))
    lines.append("그 스크립트 안에서 백틱을 작은따옴표에 넣거나 앞에 역슬래시를 하나 붙이고, 명령 치환이 필요하면 $( )를 쓰세요. "
                 "글만 파일 쓰기 도구로 파일에 써서 보내고 스크립트에서 그 파일을 읽어도 됩니다. "
                 "같은 스크립트를 <<'EOF'로 bash나 ssh에 넘겨도 백틱은 실행됩니다." if nested else
                 "글·코드는 파일 쓰기 도구로 파일에 쓰고 그 파일을 넘기거나, 따옴표 붙인 히어독(<<'EOF')으로 넘기세요." if folded else
                 "글·코드는 파일 쓰기 도구로 파일에 직접 쓰세요. 짧은 글은 작은따옴표나 따옴표 붙인 히어독(<<'EOF')에 넣으세요.")
    return "\n".join(lines) + "\n"


def _block_code(argv) -> int:
    for arg in argv:
        if arg.startswith("--block-code="):
            try:
                code = int(arg.split("=", 1)[1])
            except ValueError:
                continue
            if 1 <= code <= 255:
                return code
    return 2


def _self_test_shell():
    """Use the documented host shell for the outer declaration."""
    import os
    from pathlib import Path
    if os.name != "nt":
        return "/bin/sh" if os.access("/bin/sh", os.X_OK) else None
    sysroot = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    cwd = Path.cwd().resolve()
    if override := os.environ.get("CLAUDE_CODE_GIT_BASH_PATH"):
        cands = [Path(override)]
    else:
        cands = [Path(root) / "Git/bin/bash.exe" for key in ("ProgramW6432", "ProgramFiles")
                 if (root := os.environ.get(key))]
        for directory in os.get_exec_path():
            path = Path(directory)
            if not path.resolve().is_relative_to(cwd):
                cands.append(path / "bash.exe")
                if (path / "git.exe").is_file():
                    cands.append(path.parent / "bin/bash.exe")
    for cand in cands:
        if not cand.is_absolute() or not cand.is_file():
            continue
        path = cand.resolve()
        if (sysroot and path.is_relative_to(Path(sysroot).resolve())) or "windowsapps" in (part.lower() for part in path.parts):
            continue
        git_root = path.parent.parent
        if git_root.name.lower() == "usr":
            git_root = git_root.parent
        if path.name.lower() == "bash.exe" and path.parent.name.lower() == "bin" and (git_root / "cmd/git.exe").is_file():
            return str(path)
    return None


def _matcher_covers(matcher: str, tool: str):
    """Claude Code가 훅의 matcher를 읽는 규칙을 따른다.
    비었거나 "*"이면 모든 도구. 글자·숫자·밑줄·"|"로만 되어 있으면 이름 목록. 그 밖에는 정규식이고 도구 이름의
    어디든 맞으면 된다. 정규식이 틀렸으면 그 훅은 아예 돌지 않는다(None을 돌려준다)."""
    if matcher in ("", "*"):
        return True
    if re.fullmatch(r"[A-Za-z0-9_|]+", matcher):
        return tool in matcher.split("|")
    try:
        return re.search(matcher, tool) is not None
    except re.error:
        return None


SELF_TEST_BUDGET = 12.0  # Leave the SessionStart hook time for startup, cleanup and the report.
SELF_TEST_WORKERS = 2


def _self_test_probes():
    """Run inside the parent's job/process group. Read the request before starting any children."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import subprocess
    shell, probes = json.load(sys.stdin.buffer)

    def run(probe):
        hook, tool, command = probe
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}}
        try:
            return subprocess.run([shell, "-c", hook], input=json.dumps(event).encode("utf-8"),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        except (OSError, ValueError) as exc:
            return type(exc).__name__

    with ThreadPoolExecutor(max_workers=SELF_TEST_WORKERS) as pool:
        indices = {pool.submit(run, probe): i for i, probe in enumerate(probes)}
        for future in as_completed(indices):
            print(json.dumps([indices[future], future.result()]), flush=True)


def _windows_probe_job(pid):
    """Attach the waiting worker before its first probe. Closing the job also kills orphaned descendants."""
    import ctypes
    from ctypes import wintypes as w

    class BasicLimits(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", w.DWORD),
                    ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
                    ("active_limit", w.DWORD), ("affinity", ctypes.c_size_t),
                    ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
                    ("memory_limits_and_peaks", ctypes.c_size_t * 4)]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.restype = api.OpenProcess.restype = w.HANDLE
    job = w.HANDLE(api.CreateJobObjectW(None, None))
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not api.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        process = w.HANDLE(api.OpenProcess(0x0101, False, pid))  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not api.AssignProcessToJobObject(job, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            api.CloseHandle(process)
    except BaseException:
        api.CloseHandle(job)
        raise

    def member_ids(deadline):
        capacity = 16
        while time.monotonic() < deadline:
            class ProcessList(ctypes.Structure):
                _fields_ = [("assigned", w.DWORD), ("count", w.DWORD), ("ids", ctypes.c_size_t * capacity)]

            members = ProcessList()
            if api.QueryInformationJobObject(job, 3, ctypes.byref(members), ctypes.sizeof(members), None):
                if members.count == members.assigned:
                    return members.ids[:members.count]
            elif ctypes.get_last_error() != 234:  # ERROR_MORE_DATA
                raise ctypes.WinError(ctypes.get_last_error())
            capacity = max(2 * capacity, members.assigned)
        raise TimeoutError("the self-test job could not be enumerated")

    def stop_tree():
        handles = []
        try:
            deadline = time.monotonic() + 2
            # Close admission before the snapshot: no member can launch another probe during teardown.
            limits.basic.flags |= 0x0008  # JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            limits.basic.active_limit = 0
            if not api.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            for pid in member_ids(deadline):
                if time.monotonic() >= deadline:
                    raise TimeoutError("the self-test process snapshot took too long")
                handle = w.HANDLE(api.OpenProcess(0x101000, False, pid))  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
                if not handle:
                    if ctypes.get_last_error() == 87:  # The process already exited.
                        continue
                    raise ctypes.WinError(ctypes.get_last_error())
                handles.append(handle)
                member = w.BOOL()
                if not api.IsProcessInJob(handle, job, ctypes.byref(member)):
                    raise ctypes.WinError(ctypes.get_last_error())
                if not member:  # The original PID exited before OpenProcess and was reused.
                    api.CloseHandle(handles.pop())
            if not api.TerminateJobObject(job, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            # A zero job active count can precede both process exit and file-lock release.
            for handle in handles:
                remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                wait = api.WaitForSingleObject(handle, remaining_ms)
                if wait == 258:  # WAIT_TIMEOUT
                    raise TimeoutError("a self-test process did not terminate")
                if wait != 0:
                    raise ctypes.WinError(ctypes.get_last_error())
        finally:
            for handle in handles:
                api.CloseHandle(handle)
            api.CloseHandle(job)

    return stop_tree


def _run_self_test_probes(bash, probes, env, budget):
    import os
    import signal
    import subprocess

    deadline = time.monotonic() + budget
    request = json.dumps([os.fsdecode(bash), probes]).encode("utf-8")
    worker = [sys.executable, "-I", "-S", "-X", "utf8", "-B", __file__, "--self-test-probes"]
    with subprocess.Popen(worker, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=os.name != "nt") as proc:
        stop_job = None
        try:
            if os.name == "nt":
                stop_job = _windows_probe_job(proc.pid)
            output, _ = proc.communicate(request, timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            output = None
        finally:
            if stop_job:
                stop_job()
            elif proc.returncode is None:
                if os.name == "nt":  # Job setup failed before the worker was given its input.
                    proc.kill()
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        if output is None:
            output, _ = proc.communicate(timeout=2)
            unfinished = None  # Timeout; keep results already flushed by completed probes.
        else:
            unfinished = "worker exit %s" % proc.returncode
    results = [unfinished] * len(probes)
    for record in output.split(b"\n")[:-1]:
        index, result = json.loads(record)
        results[index] = result
    return results


def self_test(settings_paths=None, bash=None, env=None, budget: float = SELF_TEST_BUDGET, installed=False) -> list:
    """설정에 걸린 이 검사기의 훅 명령을 실제로 돌려 본다. 문제를 적은 문장 목록을 돌려준다(빈 목록이면 정상).
    "note: "로 시작하는 문장은 알림이다: 그 문제가 있어도 두 도구는 동작하는 훅으로 덮여 있다.
    "unfinished: "로 시작하는 문장은 점검이 제시간에 끝나지 않았다는 뜻일 뿐, 훅이 고장 났다는 뜻이 아니다.
    플러그인은 자체 선언, 사용자 설치본은 실제 등록과 설치 영수증을 대조한다."""
    import os
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    owned_commands = None
    if settings_paths is None:
        receipt = root / "state.json"
        if installed or receipt.is_file():
            try:
                state = json.loads(receipt.read_bytes())
                if state["host"] != "claude" or state["format"] != 1:
                    raise ValueError()
                owned_commands = {handler["command"] for group in state["entries"]["PreToolUse"]
                                  for handler in group["hooks"]}
            except (OSError, KeyError, TypeError, ValueError):
                return ["cannot identify the installed Bash hook from its receipt"]
            settings_paths = [str(root.parent / "settings.json")]
        else:
            settings_paths = [str(root / "hooks" / "hooks.json")]
    env = dict(os.environ if env is None else env)
    env["BACKTICK_CHECK_SYNTHETIC"] = "1"
    env["CLAUDE_PLUGIN_ROOT"] = root.as_posix()
    unreadable, entries, seen = [], [], set()
    for path in settings_paths:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        except Exception:
            unreadable.append("settings file is not valid JSON, so none of its hooks run: %s" % path)
            continue
        found = ((data.get("hooks") or {}).get("PreToolUse") or []) if isinstance(data, dict) else []
        for entry in found if isinstance(found, list) else []:
            if not isinstance(entry, dict):
                continue
            for hook in entry.get("hooks") or []:
                command = hook.get("command") if isinstance(hook, dict) else None
                if owned_commands is not None and (not isinstance(command, str) or command not in owned_commands):
                    continue
                if isinstance(command, str) and GUARD_FILE in command and hook.get("type") == "command":
                    key = (str(entry.get("matcher") or ""), command, bool(hook.get("async")))
                    if key not in seen:        # 같은 항목이 두 설정에 있으면 Claude Code도 한 번만 돌린다
                        seen.add(key)
                        entries.append({"path": path, "matcher": key[0], "hook": hook, "problems": [],
                                        "slow": []})
    if not entries:
        return unreadable + ["no PreToolUse hook runs %s (looked in: %s)" % (GUARD_FILE, ", ".join(settings_paths))]
    bash = bash or _self_test_shell()
    if not bash:
        return unreadable + ["the host shell was not found (Git Bash on Windows, /bin/sh on POSIX)"]

    live = 'echo "self-test ' + "`" + "true" + "`" + ' text"'          # 훅에 글로만 넘긴다. 실행하지 않는다
    dead = "echo 'self-test " + "`" + "not run" + "`" + " text'"
    cases, probes = [], []
    for entry in entries:
        covers = {tool: _matcher_covers(entry["matcher"], tool) for tool in TOOL_NAMES}
        entry["covers"] = [tool for tool in TOOL_NAMES if covers[tool]]
        if None in covers.values():
            entry["problems"].append('the matcher "%s" in %s is not a valid pattern, so that hook never runs'
                                     % (entry["matcher"], entry["path"]))
        if entry["hook"].get("async"):
            entry["problems"].append("the hook in %s is marked async, so it cannot block a command" % entry["path"])
        first = entry["covers"][0] if entry["covers"] else TOOL_NAMES[0]
        tries = [(tool, live, 2) for tool in entry["covers"]] + [(first, dead, 0), (first, "echo plain text", 0)]
        for tool, command, want in tries:
            cases.append((entry, tool, want))
            probes.append((entry["hook"]["command"], tool, command))
    try:
        results = _run_self_test_probes(bash, probes, env, budget)
    except (OSError, ValueError) as exc:
        results = [type(exc).__name__] * len(probes)
    for (entry, tool, want), got in zip(cases, results):
        where = "the hook in %s" % entry["path"]
        if isinstance(got, str):
            entry["problems"].append("%s could not be run (%s)" % (where, got))
            continue
        if got is None:
            entry["slow"].append("%s did not finish within %g seconds" % (where, budget))
            continue
        if got == want:
            continue
        if want == 2:
            entry["problems"].append("%s did not block a command with a live backtick (tool %s: exit %s)"
                                     % (where, tool, got))
        elif got == 2:
            entry["problems"].append("%s blocked a harmless command (tool %s)" % (where, tool))
        else:
            entry["problems"].append("%s ended with exit %s on a harmless command (tool %s, expected 0)"
                                     % (where, got, tool))

    def without(*kinds):   # 이런 문제가 없는 훅으로는 덮이지 않는 도구들
        healthy = [entry for entry in entries if not any(entry[kind] for kind in kinds)]
        return [tool for tool in TOOL_NAMES if not any(tool in entry["covers"] for entry in healthy)]
    uncovered = without("problems", "slow")
    if uncovered and not unreadable and not any(entry["problems"] for entry in entries) and not without("problems"):
        problems, prefix = [], "unfinished: "   # 시간이 모자랐을 뿐이다
    else:
        problems = ["no working hook covers the %s tool" % tool for tool in uncovered]
        prefix = "" if uncovered else "note: "  # 두 도구가 모두 덮여 있으면 나머지는 알림이다
    problems += [prefix + text for text in unreadable]
    for entry in entries:
        for text in dict.fromkeys(entry["problems"] + entry["slow"]):
            problems.append(prefix + text)
    commands = {entry["hook"]["command"] for entry in entries}
    if len(commands) > 1:
        problems.append("note: %d different guard commands are wired, so the check runs more than once per call"
                        % len(commands))
    return problems


def powershell_check() -> list:
    """PowerShell 검사기를 이 프로세스에서 불러, 막을 글을 막는지 본다. 등록된 훅은 돌리지 않는다: 프로세스를 하나 더 띄우면
    느린 PC에서 대화가 그만큼 늦게 열린다."""
    from importlib import util
    from pathlib import Path
    path = Path(__file__).resolve().with_name("ps_publish_guard.py")
    try:
        spec = util.spec_from_file_location("ps_publish_guard", path)
        guard = util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        if guard.find_problem('gh pr create --body "run ' + "`" + "npm test" + "`" + '"'):
            return []
    except Exception:
        pass
    return ["note: PowerShell commands are not checked, because %s is missing or damaged" % path]


def format_self_test(problems: list) -> str:
    details = ["- " + re.sub("^(?:note|unfinished): ", "", problem) for problem in problems]
    if any(problem.startswith("unfinished: ") for problem in problems):
        return "\n".join([
            "[bash-quote-guard] NOTICE: the check of the Bash backtick guard did not finish in time. [backtick-check-hook]",
            *details,
            "The computer may be slow right now, and the hook may still work. A new session checks again. If you used install.py,",
            "you can also run install.py doctor --host claude in the folder where you unpacked the package.",
            "[한국어] Bash 백틱 검사 훅의 점검이 제시간에 끝나지 않았습니다. PC가 느려서일 수 있고, 훅은 동작하고 있을 수 있습니다.",
            "  새 대화를 열면 다시 점검합니다. install.py로 설치했다면 패키지를 푼 폴더에서 install.py doctor --host claude 로도",
            "  확인할 수 있습니다. 이 내용을 사용자에게 알리세요."]) + "\n"
    notes_only = all(problem.startswith("note: ") for problem in problems)
    if notes_only:
        lines = ["[bash-quote-guard] NOTICE: the Bash backtick guard works in this session, but its setup has a problem."]
    else:
        lines = ["[bash-quote-guard] WARNING: the Bash backtick guard is NOT fully protecting this session."]
    lines[0] += " [backtick-check-hook]"
    lines += details
    if not notes_only:
        lines += ["Until this is fixed, do not put text that contains backticks inside double quotes or unquoted",
                  "here-documents: write it to a file with a file-writing tool."]
    lines.append("See 'Install and update' and 'Probe your host' in README.en.md.")
    if notes_only:
        lines.append("[한국어] Bash 백틱 검사 훅은 동작하지만 설정에 위 문제가 있습니다. 이 내용을 사용자에게 알리세요.")
    else:
        lines += ["[한국어] Bash 백틱 검사 훅이 이 세션을 다 막아 주지 못합니다. 고쳐질 때까지 백틱이 든 글·코드는",
                  "  파일 쓰기 도구로 파일에 쓰고, 이 경고를 사용자에게 알리세요."]
    lines.append("  설치와 자가 점검 방법은 README.ko.md에 있습니다.")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--self-test-probes"]:
        _self_test_probes()
        return 0
    if "--self-test" in argv:
        try:
            problems = self_test(installed="--installed" in argv) + powershell_check()
        except Exception as exc:
            problems = ["the self-test itself failed: %s" % exc.__class__.__name__]
        if not problems:
            return SELF_TEST_OK
        try:
            sys.stdout.buffer.write(format_self_test(problems).encode("utf-8", "backslashreplace"))
            sys.stdout.flush()
        except Exception:
            pass
        return SELF_TEST_FAILED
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
        if not isinstance(command, str):
            return 0
        violations = find_violations(command, strict="--strict" in argv)
        if not violations:
            return 0
        message = format_message(violations)
    except Exception:   # 검사기 고장이 작업을 막지 않게 한다
        return 1 if "--adapter-check" in argv else 0
    try:
        sys.stderr.buffer.write(message.encode("utf-8", "backslashreplace"))
        sys.stderr.flush()
    except Exception:
        try:   # 이유 없이 막히는 일이 없게, 글자를 못 쓰면 고정 문장이라도 남긴다
            sys.stderr.buffer.write(b"[bash-quote-guard] BLOCKED [backtick-check-hook]: a live backtick in the command. "
                                    b"Write the text to a file or use single quotes.\n")
            sys.stderr.flush()
        except Exception:
            pass
    return _block_code(argv)


if __name__ == "__main__":
    sys.exit(main())
