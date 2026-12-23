"""Bash 검사기가 글을 읽는 규칙을 한 자리씩 지키는 시험. Bash는 띄우지 않는다.

표의 ¤는 Bash가 실행하므로 막아야 하는 백틱이고, 그냥 백틱은 하나도 걸리면 안 된다. ¢는 --strict에서만 막는 달러 기호다.
막았는지만 보면 엉뚱한 자리를 보고 막아도 통과한다. 그래서 어느 백틱을 어떤 자리로 읽었는지까지 맞춘다.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from timing_limits import timing_limit

# 다른 시험 파일의 표를 빌린다. 그 파일은 불러올 때 Bash를 띄워 판을 묻는다. 여기서는 Bash가 필요 없으므로 띄우지 못하게 하고 따로 불러온다.
SPEC = importlib.util.spec_from_file_location("bash_tables", Path(__file__).with_name("test_bash_quote_guard.py"))
tables = importlib.util.module_from_spec(SPEC)
with mock.patch.object(subprocess, "run", side_effect=OSError):
    SPEC.loader.exec_module(tables)
A, B, g, _bash_payload, _review_cases = tables.A, tables.B, tables.g, tables._bash_payload, tables._review_cases
BASH_CASES = tables.REVIEW_CASES + tables.NESTED_CASES + tables.CURATED

# 줄 "=== 이름 | 자리" 다음부터 다음 "===" 앞까지가 글이다. 자리는 안내문에 나오는 말이고, dead는 걸리는 것이 없다는 뜻이다.
CASES_TEXT = r"""
=== empty single quotes | unquoted shell code
echo '' ¤date` ''
=== empty ANSI-C string | unquoted shell code
echo $'' ¤date` ''
=== ANSI-C string that ends in an escape | unquoted shell code
echo $'\n' ¤date` ''
=== backtick right after an ANSI-C string | unquoted shell code
echo $'ab'¤date` 'b'
=== escaped quote inside an ANSI-C string | dead
echo $'it\'s `ls`'
=== empty pair of backticks | unquoted shell code
echo ¤` '`ls`'
=== single quotes right after a closing backtick | unquoted shell code
echo ¤date`'`ls`'
=== hash right after a closing backtick | unquoted shell code
echo ¤date`#b ¤date`
=== hash right after empty single quotes | unquoted shell code
echo ''#b ¤date`
=== hash right after a variable | unquoted shell code
echo $w#b ¤date`
=== hash right after a braced variable | unquoted shell code
echo ${w}#b ¤date`
=== hash right after a process substitution at the start | unquoted shell code
<(:)#b ¤date`
=== hash after an escaped blank at the start of a word | unquoted shell code
echo \ #b ¤date`
=== backtick on a continued line | unquoted shell code
echo a \
¤date`
=== backtick right after a special parameter | unquoted shell code
echo $?¤date`
=== backtick right after an opening paren | unquoted shell code
(¤date`)
=== backtick right after a function substitution opens | unquoted shell code
echo ${ ¤date`; }
=== input from a file is not a here-document | unquoted shell code
cat </dev/null
echo ¤date`
=== command after a group | unquoted shell code
{ :; }; echo ¤date`
=== double quotes in a bracket that is not a subscript | double-quoted text
echo x["¤date`"]
=== case right after an arithmetic condition without a semicolon | double-quoted text
echo "$(if ((1)) then case b in b) echo "it's ¤date`";; esac fi)"
=== case right after a test without a semicolon | double-quoted text
echo "$(if [[ a ]] then case b in b) echo "it's ¤date`";; esac fi)"
=== case right after a group without a semicolon | double-quoted text
echo "$(if { :; } then case b in b) echo "it's ¤date`";; esac fi)"
=== case right after a finished loop without a semicolon | double-quoted text
echo "$(if while :; do break; done then case b in b) echo "it's ¤date`";; esac fi)"
=== case right after a finished condition without a semicolon | double-quoted text
echo "$(if if :; then :; fi then case b in b) echo "it's ¤date`";; esac fi)"
=== case in a loop that counts | dead
echo "$(for ((i=0;i<1;i++)) do case a in a) echo '`ls`';; esac; done)"
=== two cases that end without a semicolon | double-quoted text
echo "$(case a in a) case b in b) :;; esac esac; case c in c) echo "it's ¤date`";; esac)"
=== words of a finished test are not part of the next command | inside the script passed to ssh
if [[ a ]] then ssh host 'echo ¤date`'; fi
=== brackets that close without a blank stay in the test | dead
[[ a =~ b]] || c ]] # `date`
=== arithmetic right after a keyword | arithmetic expansion
if(( '¤date`' )); then :; fi
=== shift right after a keyword | dead
if((i<<1)); then
echo '`ls`'
fi
=== subscript in the length of an element | parameter expansion
echo ${#w['¤date`']} ${#w[1]}
=== length of a special parameter is not a name | unquoted shell code
echo ${#} ${#?} ${#:-'`ls`'} ¤date`
=== backslash in a double-quoted delimiter | unquoted shell code
cat <<"E\aF"
`ls`
E\aF
echo ¤date`
=== escaped characters in a double-quoted delimiter | unquoted shell code
cat <<"E\$\`\"\\F"
`ls`
E$`"\F
echo ¤date`
=== empty delimiter closed by a parenthesis | unquoted shell code
x=$(cat <<''
(¤date`)

)
=== double quotes after a subshell inside a substitution | double-quoted text
echo "$( (:); echo "it's ¤date`")"
=== locale string | double-quoted text
echo $"¤date`" '`ls`'
=== process id and paren, read both ways | unquoted shell code, double-quoted text
echo "$$(¤date`)"
=== positional parameter and paren next to a process id and paren | dead
echo "$$(a) $1(" '`ls`'
=== process id without a paren next to a process id and paren | dead
case "$$(a) $$" in *) echo '`ls`';; esac
=== comment on the next line | dead
echo a
# `ls`
=== comment after a tab | dead
echo a<TAB># `ls`
=== comment after a subshell | dead
(:)# `ls`
=== arithmetic expansion | arithmetic expansion
echo $((¤date`))
=== arithmetic command | arithmetic expansion
((¤date`))
=== old-style arithmetic | arithmetic expansion
echo $[¤date`]
=== backtick right after a quoted number in arithmetic | arithmetic expansion
echo $(( '1'¤date` ))
=== single quotes in arithmetic hide nothing | arithmetic expansion
echo $(( '¤date`' ))
=== single quotes after nested parens in arithmetic | arithmetic expansion
echo $(( (1) + '¤date`' ))
=== backtick inside nested parens in arithmetic | arithmetic expansion
echo $(( (¤date`) ))
=== single quotes after a subscript in old-style arithmetic | arithmetic expansion
echo $[ a[0] + '¤date`' ]
=== escaped letter in arithmetic | arithmetic expansion
echo $(( \a¤date` ))
=== backtick at the start of an assignment subscript | arithmetic expansion
a[¤date`]=1
=== assignment to a name with an underscore | arithmetic expansion
a_b['¤date`']=1
=== addition to an array element | arithmetic expansion
a['¤date`']+=1
=== empty single quotes in arithmetic | dead
echo $(( '' + 1 )) '`ls`' '))'
=== comment after an arithmetic command | dead
((1))# `ls`
=== double paren that is a substitution, after another substitution | dead
echo $(:) $((x '`ls`') )
=== double paren that is two subshells | dead
((x '`ls`') )
=== double paren inside an extended pattern | dead
shopt -s extglob
echo !(('`ls`'|b))
=== here-document after two subshells | dead
((x) ); cat <<'E'
`ls`
E
=== substitution at the end of a subshell | dead
(echo $(echo '`ls`'))
=== subshell at the end of a substitution | dead
echo $( (echo '`ls`'))
=== single quotes in a bracket that is not a subscript | dead
echo x['`ls`']
=== a name cannot start with a digit | dead
echo 3['`ls`']=1
=== bracket that closes no subscript | dead
echo x.'`ls`']=[
=== key in the list of an associative array | dead
declare -A m=(['`ls`']=1)
=== division in a subscript | parameter expansion
echo ${w[4/'¤date`']}
=== subtraction in a subscript | parameter expansion
echo ${w[1-'¤date`']}
=== subscript of a length in double quotes | parameter expansion
echo "${#w['¤date`']}"
=== dollar and single quotes in an offset | parameter expansion
echo ${w:$'¤date`'}
=== dollar and single quotes in a subscript | parameter expansion
echo ${w[$'¤date`']}
=== dollar and single quotes in a double-quoted default | parameter expansion
echo "${u:-$'¤date`'}"
=== escaped letter in a default | parameter expansion
echo "${u:-\a¤date`}"
=== bracket expression in a pattern | dead
echo "${w#['`ls`']}"
=== default of an array element | dead
echo ${u[1]-'`ls`'}
=== ANSI-C string in an unquoted default | dead
echo ${u:-$'it\'s `ls`'}
=== brace at the end of a word inside a function substitution | dead
echo "${ echo a}'`ls`'; }"
=== dollar and single quotes in a here-document | unquoted here-document
cat <<E
$'a ¤date`'
E
=== backtick before a line continuation | unquoted here-document
cat <<E
¤date` ab\
cd
E
=== line that ends in two backslashes, then a line continuation | unquoted here-document
cat <<E
row one\\
¤date`\
¤date`
E
=== line that ends in two backslashes | unquoted here-document
cat <<E
a\\
¤date`
E
=== line that ends in four backslashes | unquoted here-document
cat <<E
\\\\
¤date`
E
=== three backslashes join the delimiter line to the body | unquoted here-document
cat <<E
x\\\
E
'¤date`'
E
=== two here-documents with the same text | unquoted here-document
cat <<E
¤date`
E
cat <<E
¤date`
E
=== delimiter on two lines | unquoted here-document
cat <<E\
OF
¤date`
EOF
echo '`ls`'
=== delimiter on the next line | unquoted here-document
cat << \
E
'¤date`'
E
=== delimiter after a blank on the next line | unquoted here-document
cat <<\
 E
'¤date`'
E
=== delimiter with a dollar sign | unquoted here-document
cat <<$E
¤date`
$E
echo '`ls`'
=== substitution made by a line continuation | dead
cat <<E
$\
(echo '`ls`')
E
=== the same after a letter | dead
cat <<E
a$\
(echo '`ls`')
E
=== the same after another line continuation | dead
cat <<E
\
$\
(echo '`ls`')
E
=== delimiter line made by a line continuation | dead
cat <<EOF
EO\
F
echo '`ls`'
=== last body line that ends in four backslashes | dead
cat <<E
x\\\\
E
echo '`ls`'
=== one-letter escaped delimiter | dead
cat <<\E
`ls`
E
=== ANSI-C delimiter | dead
cat <<$'E'
`ls`
E
=== escaped delimiter | unquoted shell code
cat <<\EOF
`ls`
EOF
echo ¤date`
=== double-quoted delimiter | unquoted shell code
cat <<"EOF"
`ls`
EOF
echo ¤date`
=== delimiter that is half single-quoted | unquoted shell code
cat <<E'OF'
`ls`
EOF
echo ¤date`
=== delimiter that is half double-quoted | unquoted shell code
cat <<"E"F
`ls`
EF
echo ¤date`
=== delimiter with an escaped quote | unquoted shell code
cat <<"E\"F"
`ls`
E"F
echo ¤date`
=== empty delimiter | unquoted shell code
cat <<''
`ls`

echo ¤date`
=== quoted here-document whose last line ends in a backslash | unquoted shell code
cat <<'E'
abc\
E
echo ¤date`
=== delimiter again after the here-document | unquoted shell code
cat <<'E'
x
E
echo ¤date`
E
=== body line that starts with the delimiter inside a substitution | dead
git commit -m "$(cat <<'EOF'
EOFs and `ls`
EOF
)"
=== paren on the line after a continued delimiter | dead
x="$(cat <<E
a
E\
)" '`ls`'
=== paren after a delimiter on two lines | dead
x="$(cat <<EOF
a
E\
OF)" '`ls`'
=== two substitutions that end on the delimiter line | unquoted shell code
x=$(cat <<'E'
a
E)
echo ¤date`
y=$(cat <<'E'
b
E)
=== body that starts after its substitution has closed | after an unterminated here-document
echo $(( $(cat <<E) ) )
'¤date`'
E
=== the same inside another such body | after an unterminated here-document
x=$(cat <<E)
# $(echo $(cat <<F)
'¤date`'
F
) $((:) )
E
=== body inside a here-document that starts after its substitution has closed | after an unterminated here-document
cat <<E
$(echo $(cat <<F)
'¤date`'
F
)
E
=== delimiter and paren outside a substitution | dead
x=$(:)
cat <<'E'
E) `ls`
E
=== substitution after the here-document operator | dead
cat <<'E' "$(echo 1)"
`ls`
E
=== condition with a character class before a hash | unquoted shell code
[[ $w =~ [[:space:]] || $w =~ (#|x) ]]; echo ¤date`
=== condition with a word that starts with two brackets | unquoted shell code
[[ a == ]]* || a =~ (#|x) ]]; echo ¤date`
=== here-document after a condition | dead
[[ a ]] && cat <<'E'
`ls`
E
=== here-document right after a condition | dead
[[ a ]];cat <<'E'
`ls`
E
=== here-document after a condition with a group | dead
[[ a =~ (a) ]] && cat <<'E'
`ls`
E
=== comment after a condition | dead
[[ a ]] && echo b # `ls`
=== comment on the line after a condition | dead
[[ a ]]
# `ls`
=== two brackets as an argument | dead
echo [[ ; cat <<'E'
`ls`
E
=== for loop inside a substitution | dead
echo "$(for f in a; do :; done)" '`ls`'
=== for loop inside a case arm | dead
echo "$(case a in a) for x in b; do :; done;; esac)" '`ls`'
=== case right after a case pattern | dead
echo "$(case a in a) case b in b) :;; esac;; c) echo '`ls`';; esac)"
=== case with a quoted pattern | dead
echo "$(case $w in "abc") echo '`ls`';; esac)"
=== case and in as plain words | dead
echo "$(case case in a) echo in;; esac)" '`ls`'
=== function whose body is a case | dead
echo "$(f() case a in a) echo '`ls`';; esac; f)"
=== comment after a case pattern | dead
case a in a)# `ls`
:;; esac
=== name that ends like a shell | unquoted shell code
sh=¤date`
=== option from a substitution | unquoted shell code
bash -¤date`
=== continued line before -c | inside the script passed to bash -c
bash \
  -c 'echo ¤date`'
=== redirection right after the script | inside the script passed to bash -c
bash -c 'echo ¤date`'>/dev/null
=== script in two pieces on two lines | inside the script passed to bash -c
bash -c 'echo'\
' ¤date`'
=== empty quotes inside the script | inside the script passed to bash -c
bash -c 'echo '''' ¤date`'
=== escaped single quote inside a double-quoted script | inside the script passed to bash -c
bash -c "echo \'\¤date\`"
=== escaped double quote inside a double-quoted script | inside the script passed to bash -c
bash -c "echo '\"' \¤date\`"
=== hash right after a substitution in the script | inside the script passed to bash -c
bash -c "$(echo a)# \¤date\`"
=== single quotes right after a substitution in the script | inside the script passed to bash -c
bash -c "$(echo a)'x\' \¤date\`"
=== script that starts with a substitution holding a quote | inside the script passed to bash -c
bash -c $(: "'")' ¤date`'
=== script that starts with a default holding a quote | inside the script passed to bash -c
bash -c ${w:-\'}' ¤date`'
=== script that starts with an extended pattern | inside the script passed to bash -c
shopt -s extglob
bash -O extglob -c @(a|b)' ¤date`'
=== process substitution holding a quote | inside the script passed to ssh
ssh host cat <(: "'") '¤date`'
=== empty argument before the remote command | inside the script passed to ssh
ssh host '' '¤date`'
=== locale string as the script | inside the script passed to bash -c
bash -c $"echo \'\¤date\`"
=== script that starts with a minus | inside the script passed to bash -c
bash -c -- '-¤date`'
=== shell name before the shell | inside the script passed to sh -c
docker exec bash sh -c 'echo ¤date`'
=== argument right after the script | dead
bash -c 'echo "$0"' '`ls`'
=== file name after -c | dead
bash -c >'a `ls`'
=== comment made of pieces | dead
bash -c ''#"\`ls\`"
=== single quotes made of escapes | dead
bash -c echo\ \'\`ls\`\'
=== escapes on the second line of a script | dead
bash -c 'echo'\
' \`ls\`'
=== dollar sign and single quotes from two pieces | dead
bash -c "echo $""'a\' \`ls\`'"
=== ANSI-C string that ends in a quote | dead
bash -c $'echo \''"\`ls\`'"
=== comment in an ANSI-C string | dead
bash -c $'# `ls`'
=== escapes in single quotes after one letter | dead
bash -c x' \140ls\140 # `'
=== blank after the last word of eval | dead
echo '`ls`'; eval x '\`'<TAB>
=== eval after a process substitution is only an argument | dead
<(:) eval '`ls`'
=== option value that ends in a shell path | dead
git -c core.pager=/bin/bash -c 'user.name=a `ls`' log
=== comment after the here-document operator | inside the script passed to bash
bash <<'E' # run it
echo ¤date`
E
=== command after a here-string | inside the script passed to bash
bash <<< 'echo ¤date`' && echo ok
=== shell after the command that takes the here-document | dead
cat <<'E'; bash
`ls`
E
=== shell that runs only when the reader fails | dead
cat <<'E' || bash
`ls`
E
=== option after -s | inside the script passed to bash
bash -s -e one two <<'E'
echo ¤date`
E
=== option that a plus sign turns off | inside the script passed to bash -c
bash +n -c 'echo ¤date`'
=== option in a locale string | inside the script passed to bash -c
bash $"-c" 'echo ¤date`'
=== escaped backticks in double quotes in a here-document | inside the script passed to bash
bash <<E
echo "\¤date\`"
E
=== escaped double quotes around single quotes in a here-document | dead
bash <<E
echo \"'\`ls\`'\"
E
=== shell name to look for in a file | dead
grep -n bash -c '`ls`' a.md
=== shell name to look for in the input | dead
grep bash - <<'E'
`ls`
E
=== time limit with a unit before the shell | inside the script passed to bash
timeout 5m bash <<'E'
echo ¤date`
E
=== script from an unquoted substitution | dead
bash -c $(cat <<'E'
echo `ls`
E
)
=== last command before a closing brace without a semicolon | inside the script passed to eval
echo ${ eval 'echo ¤date`' }
=== case word with a quoted blank | unquoted shell code
case a'b c' in x) echo ¤date` ;; esac
=== function as an argument before a quoted blank | unquoted shell code
echo function 'a b' ¤date`
=== closing paren that opens nowhere | unquoted shell code
echo a) ¤date`
=== closing paren that opens nowhere in a condition | dead
[[ a == ) ]] # `ls`
=== quoted text for a set number of arguments | parameter expansion
echo "${#:+'¤date`'}"
=== caret in a subscript before a default | dead
echo ${a[1^2]-'`ls`'}
=== minus in a subscript before a default | dead
echo ${a[i-1]-'`ls`'}
"""

# --strict가 적는 달러 기호
STRICT_TEXT = r"""
=== substitution in text | double-quoted text
echo "a ¢(date) b"
=== function substitution in text | double-quoted text
echo "a ¢{ date; }" '`ls` $(ls)'
=== function substitution alone in text | double-quoted text
echo "a ¢{ date; }"
=== substitution in a here-document | unquoted here-document
cat <<E
¢(date) $((1))
E
=== substitution in arithmetic in text | double-quoted text
echo "a $((1+¢(date)))"
=== substitution in a default in text | double-quoted text
echo "a ${u:-¢(date)}"
=== text next to a variable | double-quoted text
echo "$w¢(date)"
=== whole string | dead
echo "$(date)" "${u:-$(date)}" "$(( $(date) ))" "${ date; }"
"""


def _marked(cases_text):
    """(이름, 글, 걸려야 하는 자리들)을 낸다. 자리는 (위치, 안내문에 나오는 말)이다."""
    for name, marked, wheres in _review_cases(cases_text):
        places = [(m.start(), where) for m in re.finditer("[¤¢]", marked) for where in wheres.split(", ")]
        yield name, marked.replace("¤", "`").replace("¢", "$"), sorted(places)


CASES = list(_marked(CASES_TEXT))
STRICT = list(_marked(STRICT_TEXT))


@mock.patch.object(g, "FOLDS_BACKSLASHES", False)
class ReadingTests(unittest.TestCase):
    def test_every_live_backtick_is_reported_where_it_is_and_no_other(self):
        for name, text, places in CASES:
            with self.subTest(name=name):
                self.assertEqual(sorted((v.index, v.where) for v in g.find_violations(text)), places, text)

    def test_two_readings_of_one_backtick_come_in_a_fixed_order(self):
        found = [(v.index, v.where) for v in g.find_violations('echo "$$(`date`)"')]
        self.assertEqual(len(found), 2)
        self.assertEqual(found, sorted(found))

    def test_strict_mode_adds_only_the_substitutions_in_text(self):
        for rule, cases in ((A, CASES), (B, STRICT)):
            for name, text, places in cases:
                with self.subTest(name=name):
                    self.assertEqual(sorted((v.index, v.where) for v in g.find_violations(text, strict=True) if v.rule == rule), places, text)

    def test_cases_checked_against_bash_need_no_bash_for_the_verdict(self):
        """다른 표의 판정은 Bash가 있는 PC에서만 대조한다. 여기서는 그 표에 적힌 기대와 견준다."""
        for name, text, kind in BASH_CASES:
            if "`" in text:
                with self.subTest(name=name):
                    live = kind if isinstance(kind, bool) else not kind.startswith("dead")
                    self.assertEqual(bool(g.find_violations(text)), live, text)

    def test_a_command_cut_anywhere_never_breaks_the_checker(self):
        """잘린 명령은 Bash도 실행하지 못하니 판정은 무엇이든 된다. 오류로 끝나 검사 없이 지나가는 일만 없으면 된다."""
        for name, text, _expected in CASES + STRICT + BASH_CASES:
            for cut in range(len(text)):
                try:
                    g.read_both_ways(text[:cut])
                    g.read_both_ways(text[cut:])
                except Exception as error:
                    self.fail("%s, %d번째 글자에서 자르면 %r" % (name, cut, error))

    def test_depth_is_counted_and_given_back(self):
        """150겹까지 읽는다. 나란히 놓인 것은 아무리 많아도 깊이로 세지 않는다."""
        for unit in ('"$w" ', "${w} ", "$((1)) ", "$[1] ", "$(:) ", "(:); ", "((1)); ", "a[1]=2; ", "${ :; } ", "<(:) ", "\ncat <<E\n$w\nE\n"):
            for levels, read in ((149, True), (150, False)):
                with self.subTest(unit=unit, levels=levels):
                    text = unit * 200 + "\n" + "( " * levels + "`date`" + " )" * levels
                    self.assertEqual(bool(g.find_violations(text)), read)
        for levels, read in ((148, True), (149, False)):      # 히어독의 본문도 한 겹이다
            self.assertEqual(bool(g.find_violations("cat <<E\n" + "$( " * levels + "`date`" + " )" * levels + "\nE")), read)

    def test_a_here_document_in_a_script_keeps_the_count_of_shells(self):
        command = "cat <<E\n$(bash -c 'echo `date`')\nE"
        for level in (2, 3, 4):
            command = "bash -c " + shlex.quote(command)
            with self.subTest(level=level):
                self.assertEqual(bool(g.find_violations(command)), level <= 3)

    def test_nested_double_parens_are_not_read_twice_at_every_level(self):
        command = "(( $( " * 30 + "x" + " ) ) )" * 30 + '; echo "`date`"'
        started = time.perf_counter()
        self.assertEqual([v.index for v in g.find_violations(command)], [command.index("`")])
        self.assertLess(time.perf_counter() - started, timing_limit(1.0))

    def test_scan_also_lists_the_substitutions_that_are_allowed(self):
        for text, active in (("echo $(a) `b`", [("cmdsub", 5), ("backtick", 10)]),
                             ("echo $(a) $((b) )", [("cmdsub", 5), ("cmdsub", 10)]),
                             ("echo ${ a; }", [("funsub", 5)]),
                             ("cat <<E\n$(a)\nE", [("cmdsub", 8)]),
                             ("bash -c 'echo $(a) `b`'", [("cmdsub", 14), ("backtick", 19)]),
                             ('echo "$$(a) $(b)"', [("cmdsub", 12)])):
            with self.subTest(text=text):
                self.assertEqual(g.read_both_ways(text)[1], active)
        text = 'echo "$$(x "it\'s) `y`")"'                       # 두 방식 가운데 하나에서만 보인다
        self.assertEqual((g.scan(text), g.read_both_ways(text)[1]), (([], []), [("backtick", text.index("`"))]))

    def test_escapes_of_an_ansi_c_string(self):
        for piece, value in (("ab", "ab"), ("\\n", "\n"), ("\\'", "'"), ("\\q", "\\q"), ("\\", "\\"), ("\\x60", "`"), ("\\x7", "\a"), ("\\x", "\\x"),
                             ("\\u60", "`"), ("\\U00000060", "`"), ("\\U00110000", "."), ("\\140", "`"), ("\\540", "`"), ("\\7", "\a"),
                             ("\\cA", "."), ("\\c", "\\c")):
            with self.subTest(piece=piece):
                self.assertEqual(g._ansi_text(piece), value)
        command = "echo '`ls`'; bash -c $'echo \\140date\\140'"      # 겉에는 없는 백틱이 받는 셸에서 생긴다
        self.assertEqual([v.index for v in g.find_violations(command)], [command.index("\\140")])

    def test_words_that_look_like_a_shell_but_run_nothing(self):
        for text in ("sh=`date`", "sh=`date` command", "bash -`date`"):      # 셸 이름을 찾다가 낱말이 모자란다
            with self.subTest(text=text):
                self.assertEqual([v.where for v in g.find_violations(text)], ["unquoted shell code"])

    def test_a_command_that_only_uses_its_words_as_text_runs_no_script(self):
        for name in g._PRINTERS:
            with self.subTest(name=name):
                self.assertEqual(g.find_violations(name + " bash -c '`ls`'"), [])

    def test_line_column_and_excerpt(self):
        for text, line, col, near in (("\n\n`x`", 3, 1, "  `x`"),
                                      ("a" * 34 + " `x`", 1, 36, "..." + "a" * 33 + " `x`"),
                                      ("\n" + "a" * 50 + " `" + "b" * 50, 2, 52, "..." + "a" * 33 + " `" + "b" * 33 + "...")):
            with self.subTest(text=text):
                found, = g.find_violations(text)
                self.assertEqual((found.line, found.col, found.near), (line, col, near))

    def test_message_names_four_places_and_counts_the_rest(self):
        for count, tail in ((4, ""), (5, "- and 1 more\n"), (9, "- and 5 more\n")):
            with self.subTest(count=count):
                text = g.format_message(g.find_violations("echo" + " `x`" * count))
                self.assertEqual(re.findall("line 1, col ([0-9]+)", text), ["6", "10", "14", "18"])
                self.assertEqual("".join(re.findall("- and .*\n", text)), tail)

    def test_message_says_what_was_found_and_what_to_use(self):
        text = g.format_message(g.find_violations("echo `x`"))
        for part in ("- line 1, col 6 (unquoted shell code): backtick command substitution\n    near: echo `x`\n", "use $(...).", "파일 쓰기 도구로"):
            self.assertIn(part, text)
        self.assertIn("(double-quoted text): dollar-parenthesis substitution", g.format_message(g.find_violations('echo "a $(x)"', strict=True)))
        self.assertIn("The shell that receives it runs the backticks.", g.format_message(g.find_violations("bash -c 'echo `x`'")))

    def test_a_run_of_backslashes_at_the_start_folds_too(self):
        self.assertEqual(g.fold_backslashes("\\\\\\x \\\\y"), "\\\\x \\y")


def _main(payload, *args):
    """main을 이 프로세스 안에서 돌린다. (종료 코드, 돌아온 때까지 표준 출력과 표준 오류로 나간 글)"""
    out, err = io.BytesIO(), io.BytesIO()
    with mock.patch.object(g.sys, "stdin", mock.Mock(buffer=io.BytesIO(payload))), \
            mock.patch.object(g.sys, "stdout", io.TextIOWrapper(io.BufferedWriter(out))), \
            mock.patch.object(g.sys, "stderr", io.TextIOWrapper(io.BufferedWriter(err))):
        code = g.main(list(args))
        return code, out.getvalue().decode("utf-8"), err.getvalue().decode("utf-8")


class MainTests(unittest.TestCase):
    """입력 읽기와 종료 코드. 프로세스를 띄우지 않는다."""

    def test_blocked_command_returns_the_block_code_and_explains(self):
        command = 'echo "한글 `date`"'
        payload = json.dumps(_bash_payload(command)).encode()
        for data, args in ((payload, ()), (b"\xef\xbb\xbf" + payload, ()), (payload.replace(b'"Bash"', b'"Monitor"'), ()),
                           (command.encode(), ("--raw",)), (command.encode(), ("--raw", "--adapter-check"))):
            with self.subTest(data=data, args=args):
                self.assertEqual(_main(data, *args), (2, "", g.format_message(g.find_violations(command))))
                self.assertEqual(_main(data, "--block-code=42", *args)[0], 42)

    def test_clean_command_and_unusable_input_pass(self):
        command = "echo `date`"
        for data in (json.dumps(_bash_payload("echo '`date`'")).encode(), json.dumps({**_bash_payload(command), "tool_name": "Write"}).encode(),
                     json.dumps({"tool_input": {"command": command}}).encode(), json.dumps({"tool_name": "Bash"}).encode(),
                     json.dumps({"tool_name": "Bash", "tool_input": [command]}).encode(), json.dumps(_bash_payload("")).encode(),
                     json.dumps(_bash_payload([command])).encode(), json.dumps([command]).encode(), b"5", b"", b"{not json `x`"):
            with self.subTest(data=data):
                self.assertEqual(_main(data, "--block-code=42"), (0, "", ""))
        for args in (("--raw",), ("--raw", "--adapter-check")):
            self.assertEqual(_main(b"", *args), (0, "", ""))
        # 어댑터에는 읽지 못한 입력과 깨끗한 명령을 다르게 알린다
        for data, code in ((b"{not json", 1), (json.dumps(_bash_payload(5)).encode(), 0), (b"[]", 0), (b"5", 0)):
            self.assertEqual(_main(data, "--adapter-check")[0], code)

    def test_strict_mode_is_off_unless_asked_for(self):
        self.assertEqual(_main(b'echo "a $(date)"', "--raw")[0], 0)
        self.assertEqual(_main(b'echo "a $(date)"', "--raw", "--strict")[0], 2)

    def test_options_come_from_the_command_line_by_default(self):
        with mock.patch.object(g.sys, "argv", ["bash_quote_guard.py", "--raw", "--block-code=9"]), \
                mock.patch.object(g.sys, "stdin", mock.Mock(buffer=io.BytesIO(b"echo `date`"))), mock.patch.object(g.sys, "stderr"):
            self.assertEqual(g.main(), 9)

    def test_block_code_is_2_unless_a_valid_one_is_given(self):
        for args, code in (((), 2), (("--block-code=7",), 7), (("--block-code=1",), 1), (("--block-code=255",), 255),
                           (("--block-code=0",), 2), (("--block-code=256",), 2), (("--block-code=x",), 2), (("--block-code=1=2",), 2),
                           (("--block-code=x", "--block-code=9"), 9), (("--raw", "--block-code=8", "--block-code=9"), 8)):
            with self.subTest(args=args):
                self.assertEqual(g._block_code(list(args)), code)

    def test_a_broken_error_stream_still_blocks(self):
        for failures, last in ((1, b"BLOCKED"), (2, b"")):
            with self.subTest(failures=failures), mock.patch.object(g.sys, "stdin") as stdin, mock.patch.object(g.sys, "stderr") as stderr:
                stdin.buffer.read.return_value = b"echo `date`"
                stderr.buffer.write.side_effect = [OSError("closed")] * failures + [None]
                self.assertEqual(g.main(["--raw", "--block-code=42"]), 42)
                self.assertEqual(stderr.buffer.write.call_count, 2)
                self.assertIn(last, stderr.buffer.write.call_args[0][0])
                self.assertEqual(stderr.flush.called, failures == 1)

    def test_self_test_result_becomes_the_exit_code(self):
        for args, installed in ((("--self-test",), False), (("--self-test", "--installed"), True)):
            for problems, code in (([], 10), (["it is broken"], 3)):
                with self.subTest(args=args, problems=problems), mock.patch.object(g, "self_test", return_value=problems) as check:
                    self.assertEqual(_main(b"", *args), (code, g.format_self_test(problems) if problems else "", ""))
                    check.assert_called_once_with(installed=installed)
        with mock.patch.object(g, "self_test", side_effect=KeyError("x")):
            self.assertEqual(_main(b"", "--self-test"), (3, g.format_self_test(["the self-test itself failed: KeyError"]), ""))
            with mock.patch.object(g.sys, "stdout") as stdout:
                stdout.buffer.write.side_effect = OSError("closed")
                self.assertEqual(g.main(["--self-test"]), 3)

    def test_start_check_tries_the_powershell_checker_too(self):
        with tempfile.TemporaryDirectory(prefix="bash-self-test-") as tmp:
            checker = Path(tmp).resolve() / "ps_publish_guard.py"
            note = "note: PowerShell commands are not checked, because %s is missing or damaged" % checker
            real = Path(g.__file__).with_name(checker.name).read_text(encoding="utf-8")
            with mock.patch.object(g, "__file__", str(checker.with_name("bash_quote_guard.py"))), mock.patch.object(g, "self_test", return_value=[]):
                for text, problems in ((None, [note]), ("def find_problem(", [note]), ("def find_problem(text):\n    return None", [note]), (real, [])):
                    with self.subTest(text=text and text[:40]):
                        if text is not None:
                            checker.write_text(text, encoding="utf-8")
                        self.assertEqual(g.powershell_check(), problems)
                        self.assertEqual(_main(b"", "--self-test"), (3, g.format_self_test(problems), "") if problems else (10, "", ""))

    def test_probe_worker_reports_each_result_on_its_own_line(self):
        probes = [["guard one", "Bash", "echo a"], ["guard two", "Monitor", "echo b"], ["guard three", "Bash", "echo c"]]
        ran = []

        def run(argv, input, **_kwargs):
            ran.append((argv, json.loads(input)))
            if argv[2] == "guard three":
                raise OSError("no shell")
            return subprocess.CompletedProcess(argv, len(argv[2]))

        with mock.patch.object(subprocess, "run", run):
            code, out, _err = _main(json.dumps(["/the/shell", probes]).encode(), "--self-test-probes")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(json.loads(line) for line in out.splitlines()), [[0, 9], [1, 9], [2, "OSError"]])
        self.assertEqual(sorted(argv for argv, _event in ran), sorted(["/the/shell", "-c", hook] for hook, _tool, _command in probes))
        self.assertEqual({(event["tool_name"], event["tool_input"]["command"]) for _argv, event in ran},
                         {(tool, command) for _hook, tool, command in probes})
        self.assertEqual({event["hook_event_name"] for _argv, event in ran}, {"PreToolUse"})


HOOK = "run bash_quote_guard.py"


def _entry(matcher="Bash|Monitor", command=HOOK, **more):
    return {"matcher": matcher, "hooks": [{"type": "command", "command": command, **more}]}


class SelfTestReportTests(unittest.TestCase):
    """자가 점검이 찾은 훅과 돌려 본 결과로 무엇을 보고하는가. 훅을 실제로 돌리지는 않는다."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="bash-self-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return str(path)

    def settings(self, name, *entries):
        return self.write(name, {"hooks": {"PreToolUse": list(entries)}})

    def check(self, results, *paths, **kwargs):
        """(보고, 돌리라고 넘긴 것)을 낸다. results는 돌려 본 결과로 치는 값이다."""
        with mock.patch.object(g, "_run_self_test_probes", **({"side_effect": results} if isinstance(results, Exception) else {"return_value": results})) as probes:
            problems = g.self_test(list(paths) or None, **{"bash": "the shell", "env": {"KEEP": "1"}, "budget": 12, **kwargs})
        return problems, probes.call_args and probes.call_args[0]

    def test_probes_ask_for_one_block_per_tool_and_two_passes(self):
        path = self.settings("s.json", _entry())
        problems, (shell, probes, env, budget) = self.check([2, 2, 0, 0], path)
        self.assertEqual((problems, shell, budget), ([], "the shell", 12))
        self.assertEqual([(hook, tool, bool(g.find_violations(command))) for hook, tool, command in probes],
                         [(HOOK, "Bash", True), (HOOK, "Monitor", True), (HOOK, "Bash", False), (HOOK, "Bash", False)])
        self.assertEqual(["`" in command for _hook, _tool, command in probes], [True, True, True, False])
        self.assertEqual(env, {"KEEP": "1", "BACKTICK_CHECK_SYNTHETIC": "1", "CLAUDE_PLUGIN_ROOT": Path(g.__file__).resolve().parents[1].as_posix()})
        with mock.patch.dict(os.environ, {"ONLY_HERE": "1"}):
            self.assertEqual(self.check([2, 2, 0, 0], path, env=None)[1][2]["ONLY_HERE"], "1")

    def test_what_each_result_means(self):
        path = self.settings("s.json", _entry())
        lost = ["no working hook covers the Bash tool", "no working hook covers the Monitor tool"]
        hook = "the hook in %s " % path
        for results, problems in (
                ([0, 2, 0, 0], lost + [hook + "did not block a command with a live backtick (tool Bash: exit 0)"]),
                ([2, 1, 0, 0], lost + [hook + "did not block a command with a live backtick (tool Monitor: exit 1)"]),
                ([2, 2, 2, 0], lost + [hook + "blocked a harmless command (tool Bash)"]),
                ([2, 2, 0, 3], lost + [hook + "ended with exit 3 on a harmless command (tool Bash, expected 0)"]),
                (["worker exit 1"] * 4, lost + [hook + "could not be run (worker exit 1)"]),
                (OSError("x"), lost + [hook + "could not be run (OSError)"]),
                ([2, None, 0, 0], ["unfinished: " + hook + "did not finish within 12 seconds"]),
                ([None, 1, None, 0], lost + [hook + "did not block a command with a live backtick (tool Monitor: exit 1)",
                                             hook + "did not finish within 12 seconds"]),
                (["TimeoutError", 2, 2, 0], lost + [hook + "could not be run (TimeoutError)", hook + "blocked a harmless command (tool Bash)"])):
            with self.subTest(results=results):
                self.assertEqual(self.check(results, path)[0], problems)

    def test_matcher_decides_which_tools_are_covered(self):
        for matcher, bash, monitor in (("", True, True), ("*", True, True), ("Bash", True, False), ("Bash|Monitor", True, True), ("Bas", False, False),
                                       ("Monitor", False, True), ("B.sh", True, False), ("^(Bash|Monitor)$", True, True), ("o.*", False, True), ("[", None, None)):
            with self.subTest(matcher=matcher):
                self.assertEqual((g._matcher_covers(matcher, "Bash"), g._matcher_covers(matcher, "Monitor")), (bash, monitor))
        path = self.settings("s.json", _entry("Monitor"))
        problems, call = self.check([2, 0, 0], path)
        self.assertEqual((problems, [tool for _hook, tool, _command in call[1]]), (["no working hook covers the Bash tool"], ["Monitor"] * 3))
        path = self.settings("s.json", _entry("["))
        problems, call = self.check([0, 0], path)
        self.assertEqual(problems[2:], ['the matcher "[" in %s is not a valid pattern, so that hook never runs' % path])
        self.assertEqual([tool for _hook, tool, _command in call[1]], ["Bash"] * 2)

    def test_a_second_hook_can_cover_for_a_broken_one(self):
        path = self.settings("s.json", _entry(**{"async": True}), _entry())
        self.assertEqual(self.check([2, 2, 0, 0] * 2, path)[0], ["note: the hook in %s is marked async, so it cannot block a command" % path])
        # 멈춘 훅 옆에 고장 난 훅이 있으면 시간만 모자란 것이 아니다
        self.assertEqual(self.check([2, 2, 0, 0, None, None, None, None], path)[0],
                         ["no working hook covers the Bash tool", "no working hook covers the Monitor tool",
                          "the hook in %s is marked async, so it cannot block a command" % path, "the hook in %s did not finish within 12 seconds" % path])
        path = self.settings("s.json", _entry(), _entry("Bash"))
        self.assertEqual(self.check([2, 2, 0, 0, None, None, None], path)[0], ["note: the hook in %s did not finish within 12 seconds" % path])
        path = self.settings("s.json", _entry("Bash"), _entry("Monitor"))
        self.assertEqual(self.check([2, 0, 0, None, None, None], path)[0], ["unfinished: the hook in %s did not finish within 12 seconds" % path])

    def test_unreadable_settings_file(self):
        bad, good = self.write("bad.json", "{ not json"), self.settings("good.json", _entry())
        broken = "settings file is not valid JSON, so none of its hooks run: " + bad
        self.assertEqual(self.check(None, bad), ([broken, "no PreToolUse hook runs bash_quote_guard.py (looked in: %s)" % bad], None))
        self.assertEqual(self.check([2, 2, 0, 0], bad, good)[0], ["note: " + broken])
        self.assertEqual(self.check([None] * 4, bad, good)[0], ["no working hook covers the Bash tool", "no working hook covers the Monitor tool",
                                                                broken, "the hook in %s did not finish within 12 seconds" % good])

    def test_settings_without_this_hook(self):
        missing = str(self.root / "missing.json")
        for data in ([], {}, {"hooks": None}, {"hooks": {"PreToolUse": None}}, {"hooks": {"PreToolUse": {"hooks": []}}},
                     {"hooks": {"PreToolUse": ["x", {"matcher": "Bash"}, {"hooks": None}, {"hooks": ["x", {"type": "command"}]}]}},
                     {"hooks": {"PreToolUse": [_entry(command="another.py"), _entry(command=5), _entry(type="prompt")]}}):
            with self.subTest(data=data):
                path = self.write("s.json", data)
                self.assertEqual(self.check(None, missing, path), (["no PreToolUse hook runs bash_quote_guard.py (looked in: %s, %s)" % (missing, path)], None))
        path = self.settings("s.json", "x", {"hooks": ["x", *_entry()["hooks"]]})      # matcher가 없으면 모든 도구에 걸린다
        self.assertEqual(self.check([2, 2, 0, 0], missing, path)[0], [])

    def test_same_hook_twice_is_run_once_and_different_ones_are_a_note(self):
        first, second = self.settings("one.json", _entry()), self.settings("two.json", _entry(), _entry())
        problems, call = self.check([2, 2, 0, 0], first, second)
        self.assertEqual((problems, len(call[1])), ([], 4))
        second = self.settings("two.json", _entry(command=HOOK + " "))
        self.assertEqual(self.check([2, 2, 0, 0] * 2, first, second)[0],
                         ["note: 2 different guard commands are wired, so the check runs more than once per call"])

    def test_shell_that_runs_the_hooks(self):
        path = self.settings("s.json", _entry())
        with mock.patch.object(g, "_self_test_shell", return_value="found shell"):
            self.assertEqual(self.check([2, 2, 0, 0], path, bash=None)[1][0], "found shell")
        with mock.patch.object(g, "_self_test_shell", return_value=None):
            self.assertEqual(self.check(None, path, bash=None), (["the host shell was not found (Git Bash on Windows, /bin/sh on POSIX)"], None))

    def test_installed_copy_checks_only_its_own_registration(self):
        package = self.root / "package"
        with mock.patch.object(g, "__file__", str(package / "scripts/bash_quote_guard.py")):
            self.write("package/hooks/hooks.json", {"hooks": {"PreToolUse": [_entry(command="plugin bash_quote_guard.py")]}})
            unknown = ["cannot identify the installed Bash hook from its receipt"]
            self.assertEqual(self.check([2, 2, 0, 0])[1][1][0][0], "plugin bash_quote_guard.py")
            self.assertEqual(self.check(None, installed=True), (unknown, None))
            foreign = _entry(command="foreign bash_quote_guard.py")
            self.settings("settings.json", foreign, _entry(command=["x"]), {**foreign, "hooks": foreign["hooks"] + _entry()["hooks"]})
            receipt = {"host": "claude", "format": 1, "entries": {"PreToolUse": [_entry()]}}
            for data, known in ((receipt, True), ({**receipt, "host": "codex"}, False), ({**receipt, "format": 2}, False), ({"host": "claude"}, False), ("{", False)):
                for installed in (True, False):
                    with self.subTest(data=data, installed=installed):
                        self.write("package/state.json", data)
                        problems, call = self.check([2, 2, 0, 0], installed=installed)
                        self.assertEqual(problems, [] if known else unknown)
                        self.assertEqual(call and {hook for hook, _tool, _command in call[1]}, {HOOK} if known else None)

    def test_report_for_each_kind_of_problem(self):
        broken, note, slow = (g.format_self_test(problems) for problems in (["it is broken", "note: twice"], ["note: twice"], ["unfinished: too slow"]))
        for text, first, line, last in ((broken, "WARNING: the Bash backtick guard is NOT", "- it is broken\n- twice\nUntil this is fixed", "README.ko.md에 있습니다.\n"),
                                        (note, "NOTICE: the Bash backtick guard works", "\n- twice\nSee '", "README.ko.md에 있습니다.\n"),
                                        (slow, "NOTICE: the check of the Bash backtick guard did not finish", "\n- too slow\nThe computer may be slow", "사용자에게 알리세요.\n")):
            with self.subTest(first=first):
                self.assertTrue(text.startswith("[bash-quote-guard] " + first), text)
                self.assertIn(" [backtick-check-hook]\n", text)
                self.assertIn(line, text)
                self.assertIn("사용자에게 알리세요", text)
                self.assertTrue(text.endswith(last), text)
        self.assertNotIn("Until this is fixed", note)
        self.assertIn("\n- too slow\n- twice\nThe computer", g.format_self_test(["unfinished: too slow", "note: twice"]))


class SelfTestShellTests(unittest.TestCase):
    def shell(self, **environ):
        with mock.patch.dict(os.environ, {key: str(value) for key, value in environ.items()}, clear=True):
            return g._self_test_shell()

    @unittest.skipIf(os.name == "nt", "POSIX shell")
    def test_posix_shell(self):
        self.assertEqual(self.shell(PATH=""), "/bin/sh")
        with mock.patch.object(os, "access", return_value=False):
            self.assertIsNone(self.shell(PATH=""))

    @unittest.skipUnless(os.name == "nt", "Windows shell discovery")
    def test_git_bash_is_found_and_other_programs_named_bash_are_not(self):
        with tempfile.TemporaryDirectory(prefix="bash-shell-") as tmp:
            root = Path(tmp).resolve()
            for name in ("P/Git/bin/bash.exe", "P/Git/usr/bin/bash.exe", "P/Git/cmd/git.exe", "Q/Git/bin/bash.exe", "Q/Git/bin/sh.exe", "Q/Git/cmd/git.exe",
                         "NoGit/bin/bash.exe", "Windows/bin/bash.exe", "Windows/cmd/git.exe", "WindowsApps/bin/bash.exe", "WindowsApps/cmd/git.exe",
                         "Git/tool/bash.exe", "Git/cmd/git.exe", "work/readme.txt"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).touch()
            good, usr, other = (str(root / name) for name in ("P/Git/bin/bash.exe", "P/Git/usr/bin/bash.exe", "Q/Git/bin/bash.exe"))
            system = {"SystemRoot": root / "Windows", "PATH": ""}
            for name, environ, found in (
                    ("nothing", {}, None),
                    ("Program Files", {"ProgramFiles": root / "P"}, good),
                    ("64-bit Program Files first", {"ProgramFiles": root / "P", "ProgramW6432": root / "Q"}, other),
                    ("chosen by the user", {"CLAUDE_CODE_GIT_BASH_PATH": other, "ProgramFiles": root / "P"}, other),
                    ("chosen file is missing", {"CLAUDE_CODE_GIT_BASH_PATH": root / "Git/bin/bash.exe", "ProgramFiles": root / "P"}, None),
                    ("chosen path is relative", {"CLAUDE_CODE_GIT_BASH_PATH": "../P/Git/bin/bash.exe"}, None),
                    ("Windows folder is unknown", {"SystemRoot": "", "ProgramFiles": root / "P"}, good),
                    ("chosen file is not bash", {"CLAUDE_CODE_GIT_BASH_PATH": root / "Q/Git/bin/sh.exe"}, None),
                    ("bash is not in a bin folder", {"CLAUDE_CODE_GIT_BASH_PATH": root / "Git/tool/bash.exe"}, None),
                    ("next to git on PATH", {"PATH": root / "P/Git/cmd"}, good),
                    ("bash itself on PATH", {"PATH": root / "P/Git/usr/bin"}, usr),
                    ("no git beside it", {"PATH": root / "NoGit/bin"}, None),
                    ("Windows folder", {"PATH": root / "Windows/bin"}, None),
                    ("Windows folder under its other name", {"PATH": root / "Windows/bin", "SystemRoot": "", "WINDIR": root / "Windows"}, None),
                    ("app aliases", {"PATH": root / "WindowsApps/bin"}, None),
                    ("app aliases before a good one", {"PATH": "%s;%s" % (root / "WindowsApps/bin", root / "P/Git/usr/bin")}, usr),
                    ("relative folder on PATH", {"PATH": "P/Git/usr/bin"}, None)):
                with self.subTest(name=name), contextlib.chdir(root / "work"):
                    self.assertEqual(self.shell(**{**system, **environ}), found)
            with contextlib.chdir(root):      # 작업 폴더 안의 프로그램은 쓰지 않는다
                self.assertIsNone(self.shell(**{**system, "PATH": root / "P/Git/usr/bin"}))
                self.assertIsNone(self.shell(**{**system, "PATH": "P/Git/usr/bin"}))


if __name__ == "__main__":
    unittest.main()
