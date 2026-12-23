# Backtick Check Hook 상세 안내

코딩 에이전트가 셸로 글을 보낼 때, 백틱 때문에 뜻밖의 명령이 실행되거나 글이 깨지는 일을 막는 훅이다. Claude Code·Codex·Antigravity가 셸 명령을 실행하기 직전에 그 명령을 읽는다. 명령을 실행하거나 고치지 않고, 막거나 통과시키기만 한다.

[첫 화면](README.md) · [English](README.en.md) · [보안과 신뢰](SECURITY.md) · [변경 기록](CHANGELOG.md)

- [무엇을 검사하고 무엇을 놓치나](#무엇을-검사하고-무엇을-놓치나)
- [설치·업데이트](#설치와-업데이트) · [호스트별 동작](#호스트별-동작) · [진단과 통계](#진단) · [대화에서 확인](#대화에서-확인하기)
- [응답 시간](#응답-시간) · [제거와 문제 해결](#제거와-문제-해결) · [시험](#시험)

## 무엇을 검사하고 무엇을 놓치나

아래 두 묶음의 예는 시험이 실제 판정과 대조한다.

### Bash

<!-- examples:bash -->
```bash
# 막는다
echo "run `npm test` first"
now=`date`
bash -c 'echo `date`'
ssh host 'echo `date`'

# 통과시킨다
echo 'run `npm test` first'
echo "run \`npm test\` first"
now=$(date)

# 검사하지 않는다
bash release.sh
printf '%s' 'echo `date`' | bash
```

- **막는 것.** Bash가 실행하는 백틱은 모두 막는다. 따옴표 밖, 큰따옴표 안, 구분자를 따옴표로 감싸지 않은 히어독이 그 자리다. `bash -c`·`sh -c`·`eval`·`ssh`에 넘긴 스크립트는 그것을 받는 셸이 읽는 대로 세 겹까지 다시 읽는다.
- **통과시키는 것.** 작은따옴표, `$'...'`, 주석, 구분자를 따옴표로 감싼 히어독 안의 백틱과 역슬래시 하나를 붙인 백틱은 글자로 남는다. 일부러 쓰는 명령 치환은 `$(...)`로 쓴다. 이 표기는 막지 않는다.
- **놓치는 것.** `bash`에 파이프로 넘긴 글, 스크립트 파일 안의 명령, `su -c`·`trap`·`$SHELL -c`에 넘긴 글, 변수에 담았다가 나중에 실행하는 글은 보지 않는다. `$변수`나 `$(...)`가 글을 조용히 바꾸는 일도 막지 않는다. 검사기를 직접 실행할 때 쓰는 `--strict`는 글과 섞인 `$(...)`까지 찾지만, 설치되는 훅에서는 쓸 수 없다.
- **지나치게 막는 것.** Windows의 Claude Code는 짧은 명령에서 연속한 역슬래시를 절반으로 줄일 때가 있다. 검사기는 원문과 줄어든 글을 모두 읽으므로 원문만 보면 안전한 명령이 막힐 수 있다. 끝맺지 않은 히어독 뒤의 글도 실행되는 것으로 본다.
- **상한.** 150겹을 넘게 겹치거나 읽는 데 3초가 넘으면 그때까지 찾은 것만으로 판정한다.

### PowerShell

<!-- examples:powershell -->
```powershell
# 막는다
gh pr create --title t --body "run `npm test` first"
$n = "see `config`."; gh release create v1 --notes $n
Set-Content note.md "the `build` folder"
git commit -m "say `"hi`" now"

# 통과시킨다
gh pr create --title t --body 'run `npm test` first'
git commit -m "subject`n`n- one`n- two"
Write-Host "the `build` folder"

# 검사하지 않는다
.\release.ps1
Invoke-RestMethod $url -Method Post -Body "run `npm test` first"
```

- **막는 것.** 깨진 글이 밖으로 나가는 명령이다. 두 조건이 모두 맞아야 한다.
  - **글이 깨졌다.** 백틱이 사라지거나 제어 문자가 되는 자리가 있다. `` `build` ``의 `` `b ``는 백스페이스가 되고, 닫는 백틱은 뒤의 공백·문장부호·한글과 함께 사라진다. `` `npm ``·`` `test ``처럼 코드 낱말로 시작하면 `` `n ``·`` `t ``도 깨진 것으로 본다.
  - **그 글이 나간다.** gh·git 명령, `Set-Content`·`Add-Content`·`Out-File`·`Tee-Object`·`New-Item -Value`·`Export-Csv`, `>`·`>>`, `[IO.File]::WriteAllText` 같은 파일 쓰기가 나가는 자리다. 변수, 파이프, 함수의 매개변수를 거슬러 따라간다. `iex`·`powershell -Command`·`[scriptblock]::Create`에 넘긴 문자열은 코드로 한 번 더 읽는다.
- **통과시키는 것.** 뜻이 분명한 이스케이프(`` `n `` `` `r`n `` `` `t `` `` `$ `` ` `` `)는 gh·git 명령에서도 통과한다. 작은따옴표와 `@'...'@`, 주석, `--%` 뒤의 백틱은 글자로 남으므로 통과한다. 변수 이름을 끊는 `` "$name`_x" ``와 줄 끝의 줄 이음도 통과한다. 깨진 글이 화면에만 나오면 막지 않는다.
- **놓치는 것.** `.ps1` 파일 안의 명령, Bash 도구에서 띄운 PowerShell, `-EncodedCommand`, 작은따옴표로 넘긴 `bash -c '...'`는 보지 않는다. `Invoke-RestMethod`·`curl.exe`처럼 gh·git·파일이 아닌 곳으로 보내는 글도 보지 않는다. 닫는 백틱이 없고 아는 코드 낱말도 아닌 `` `n… ``·`` `t… ``는 줄바꿈과 탭으로 본다.
- **지나치게 막는 것.** gh·git 인자 안의 `` `" ``는 Windows PowerShell 5.1에서 큰따옴표가 사라져서 막는다. PowerShell 7에서는 멀쩡하지만 훅은 어느 쪽이 실행할지 알 수 없다. 7에서만 되는 `` `u{1F680} ``도 막는다. 보내기 전에 바른 글로 덮어쓴 변수에 깨진 글이 한 번이라도 들어갔으면 막는다.
- **상한.** 400,000자를 넘거나 너무 깊게 겹치거나 3초 안에 다 읽지 못하면, 백틱과 gh·git·파일 쓰기가 함께 있을 때 막는다. 닫히지 않은 문자열도 그렇다.

### 막혔을 때

막힌 글을 **파일 쓰기 도구로** 파일에 쓰고 경로를 넘긴다. `gh`는 `--body-file`·`--notes-file`, `git commit`은 `-F`, `gh api`는 `-F body=@파일`이다. 짧은 글은 작은따옴표로 감싸면 된다. `Set-Content`나 `@"..."@`로 파일을 만들면 그 글도 같은 이유로 깨지고, 같은 이유로 막힌다.

## 설치와 업데이트

**Python 3.11 이상**이 필요하다. 더 낮은 버전은 시험하지 않으므로 설치기가 거부한다. 패키지 최상위 폴더에서 호스트를 지정해 실행한다.

~~~powershell
python -I -X utf8 -B install.py install --host codex
python -I -X utf8 -B install.py doctor --host codex
~~~

`--host` 값은 `claude`, `codex`, `antigravity` 중 하나다. Windows의 Python 런처를 쓰면 `python`을 `py -3`으로, Linux와 macOS에서는 `python3`로 바꾼다.

- **설치기가 하는 일.** 필요한 파일을 사용자 설정 옆 `backtick-check-hook` 폴더에 복사하고, 지금 실행 중인 Python의 경로로 훅을 등록한다. 다른 설정은 그대로 둔다. 설정 파일이 링크면 링크를 남기고 대상을 고친다.
- **Python을 옮기거나 지우면 검사가 꺼진다.** 가상 환경에서 설치하면 그 바탕이 되는 Python을 등록한다. Codex와 Antigravity는 새 대화를 시작할 때 등록된 Python이 없으면 알려 주고, Claude Code는 시작할 때마다 훅을 시험한다.
- **업데이트.** 새 패키지에서 같은 `install` 명령을 실행한다. 먼저 제거할 필요가 없고 집계도 남는다. 훅 선언이 바뀌면 Codex에서 다시 신뢰해야 한다. v0.3.0 이하에서 올라오면 판정 훅과 시작 알림, 두 개를 신뢰한다.
- **되돌리기.** 옛 버전으로 돌아갈 때는 `uninstall`을 먼저 실행한다. v0.3.0 이하의 설치기는 v0.4.0의 Antigravity 설치 기록을 읽지 못한다.
- **설정 사본.** 설치기는 설정을 바꾸다 실패하면 원래대로 되돌린다. 사본을 따로 만들지는 않는다. 설정에 든 비밀값이 다른 파일로 퍼지지 않게 하려는 것이다. JSON을 다시 쓰면서 들여쓰기가 바뀔 수 있으니 서식까지 지키려면 미리 복사해 둔다.

## 호스트별 동작

모든 설치형 훅의 제한 시간은 30초이고, 그 안에서 검사기는 10초를 넘기면 포기한다.

**Claude Code** — Bash·Monitor 도구에는 Bash 검사기를, PowerShell 도구에는 PowerShell 검사기를 쓴다.

- Windows에서는 Git Bash가 있어야 한다. 없으면 설치기가 거부한다. Linux와 macOS에서는 `/bin/sh`와 `/bin/bash`를 쓴다.
- 대화를 시작·재개·정리할 때 등록된 훅에 시험 입력을 넣어 보고, 문제가 있으면 대화에 알린다. 하위 에이전트에게는 이 알림이 보이지 않는다.
- 네이티브 플러그인으로도 쓸 수 있다. `claude --plugin-dir` 뒤에 패키지의 절대 경로를 준다. 그 대화에만 적용되고 통계와 세션 확인은 되지 않는다. 플러그인은 `PATH`에서 작업 폴더 밖의 Python을 찾는다. 설치기와 플러그인 중 하나만 쓴다.
- 스킬 본문에 박힌 셸 명령은 검사하지 않는다. Claude Code는 그 명령을 이 훅이 쓰는 PreToolUse가 아니라 PreSkillShellCommand로 알린다. [Claude Code 훅 참조](https://code.claude.com/docs/en/hooks)

**Codex** — 셸 도구 호출을 검사한다. Windows에서는 PowerShell 검사기, Linux와 macOS에서는 Bash 검사기를 쓴다.

- 선언을 신뢰해야 돈다. CLI는 `/hooks`, 데스크톱 앱은 **Settings → Hooks**에서 한다. 다른 창에서 신뢰했다면 Codex를 다시 시작한다.
- Codex는 어느 셸로 실행할지를 훅에 알려 주지 않는다. Windows에서 `cmd`나 Bash로 보낼 명령도 PowerShell 규칙으로 읽으므로 판정이 맞지 않을 수 있다. 그런 명령의 글은 파일로 넘긴다.
- 이미 떠 있는 프로세스에 글을 넣는 `write_stdin`은 훅을 거치지 않는다. [Codex 훅 적용 범위](https://developers.openai.com/codex/hooks/)

**Antigravity** — `run_command`와 `manage_task`의 입력 전달을 검사한다. 검사기는 Codex와 같은 기준으로 고른다.

- 이 호스트는 따옴표로 감싼 경로를 쓰지 못한다. Windows에서 사용자 폴더나 Python 경로에 공백·한글이 있으면 8.3 짧은 이름을 쓰고, 그것도 없으면 설치를 거부한다.
- 이미 열린 대화에 적용하려면 허브를 다시 시작한다.

어느 호스트든 훅이 없거나, 신뢰되지 않았거나, 오류·시간 초과로 끝나면 명령은 검사 없이 실행된다. 검사기가 고장 나도 작업이 막히지 않게 한 것이다.

## 진단

`doctor`는 등록 상태와 설치 파일을 확인하고, 등록된 명령에 시험 입력을 넣어 본다. 첫 줄이 결과이고, 문제가 있으면 `Reason`과 `Fix`가 이어진다. 종료 값은 정상이면 0, 아니면 1이다. 도구에서 읽을 때는 `--json`을 붙인다.

`Next steps`는 문제가 아니라 남은 확인이다. 대화에서 세 줄을 확인한 뒤 `record-probe --host HOST --host-version 버전`을 실행하면 그 확인을 기록한다. 훅 파일, 선언, 호스트 버전 중 하나라도 바뀌면 기록은 `stale`이 된다.

## 로컬 통계

```powershell
python -I -X utf8 -B install.py report
python -I -X utf8 -B install.py report --host codex --json
python -I -X utf8 -B install.py reset-stats --host codex
```

| 표시 | 의미 |
|---|---|
| Checked | 통과와 차단을 더한 수. 백틱이 없는 명령도 센다. |
| Denied | 막은 횟수. 실제 사고를 막은 횟수와는 다르다. |
| Errors / Timeout | 검사기의 오류 / 10초 초과. 호스트가 훅을 부르지 않았거나 중간에 끝낸 일은 알 수 없다. |
| registered | 설정과 설치 파일이 기록과 맞는다. |
| changed | 설정이나 설치 파일이 설치 뒤에 바뀌었다. |
| missing-python | 등록된 Python이 없어 검사가 꺼져 있다. |
| other-version | 설치된 버전이 지금 실행한 패키지와 다르다. |
| check-doctor | 상태를 읽지 못했다. `doctor`가 이유를 알려 준다. |

집계는 호스트 설정 옆 `.backtick-check-hook.HOST.sqlite3`에 있다. Claude Code에서 백틱 없이 통과한 호출은 `.backtick-check-hook.claude.plain`에 한 번에 1바이트씩 더해 센다. 두 파일 모두 명령, 경로, 대화 정보를 담지 않는다. 자동 점검과 세션 확인용 세 줄은 세지 않는다.

끄려면 호스트를 시작하기 전에 환경 변수 `BACKTICK_CHECK_NO_STATS=1`을 설정한다. 집계에 실패해도 판정은 바뀌지 않는다. [보관과 삭제](SECURITY.md#local-diagnostics)

## 대화에서 확인하기

`python -I -X utf8 -B tools/verify_session.py start --host codex`를 실행하면 요청문과 명령 세 줄이 나온다. 10분 안에 점선 아래를 통째로 대화창에 붙여 넣는다. Claude Code의 PowerShell 도구를 확인하려면 `start`에 `--shell powershell`을 더한다.

`status`에서 세 줄이 모두 `PASS`인지 본다. `MISSING`은 훅이 보지 못한 호출이고 `FAIL`은 기대와 다른 판정이다. 표식은 `clear`로 지운다. 이 확인은 Codex의 신뢰 승인을 대신하지 않는다.

원리만 보려면 아래 세 줄을 셸 도구로 한 줄씩 보낸다. 첫 줄은 `[backtick-check-hook]` 문구와 위치 `1:61, 1:63`이 나오며 막히고, 나머지는 실행되어야 한다.

~~~powershell
if ($false) { gh release create v0.0.0-probe --notes "probe `x` text" }
Write-Output "a`tb"
echo plain
~~~

Bash 도구에서는 이 세 줄을 쓴다.

~~~bash
if false; then echo "probe `x` text"; fi
echo 'literal `x`'
echo plain
~~~

### 실제 호스트에서 확인한 것

| 호스트 | 버전 | 방법 | 결과 |
|---|---|---|---|
| Claude Code | 2.1.355 | `tools/live_check.py --host claude`, Windows | Bash와 PowerShell 도구에서 막을 명령은 실행되지 않고 통과할 명령은 실행됨 |
| Codex CLI | 0.180.0-alpha.5 | `tools/live_check.py --host codex`, Windows. 셸 도구를 직접 부르는 모델(`gpt-5.4`)과 코드로 부르는 모델(`gpt-6.2-sol`)로 한 번씩 | 두 방식 모두 막을 명령은 실행되지 않고 통과할 명령은 실행됨 |
| Antigravity | 1.6.2 | `agy plugin validate --strict`, Windows | 등록 형식에 오류와 경고가 없음. 실제 대화에서는 확인하지 않음 |
| Codex 앱 | | | 확인하지 않음 |

`tools/live_check.py`는 설치된 CLI를 임시 프로필에서 실행하고, 이 PC에서 도는 모의 모델이 도구 호출을 보내게 한다. 막힌 명령은 실행되지 않고 통과한 명령은 실행되는지 표식 파일로 확인한다. Linux와 macOS에서는 호스트를 실제로 돌려 보지 않았다.

## 응답 시간

| 명령 | 호스트 | v0.3.0 | v0.4.0 |
|---|---|---:|---:|
| 백틱 없음 | Claude Code | 100.5 | 31.7 |
| | Codex | 65.4 | 65.7 |
| | Antigravity | 67.7 | 68.5 |
| 막힘 | Claude Code | 142.9 | 146.8 |
| | Codex | 117.9 | 113.1 |
| | Antigravity | 119.0 | 113.3 |

GitHub의 `windows-latest`에서 같은 작업 안에 옛 버전과 새 버전을 번갈아 실행하고, 1회 예열 뒤 15회의 중앙값(ms)을 적었다. 임시 홈에 설치한 훅 명령을 그대로 부르고 답까지 확인한 시간이다. [측정한 CI 기록](https://github.com/Technoetic/backtick-check-hook/actions/runs/51233992074)

- Claude Code의 셸 호출은 대부분 백틱이 없다. v0.3.0은 집계 때문에 그때마다 Python을 띄웠다. v0.4.0은 셸 안에서 백틱 유무를 보고 끝내므로 통계를 켜 두어도 v0.2.0과 비슷하다(같은 기록의 다른 작업에서 7회씩 번갈아 잰 중앙값 v0.2.0 28.4, v0.4.0 28.7).
- 내 PC에서는 `python -I -X utf8 -B tools/benchmark.py`로 잰다. `--baseline`에 옛 버전의 폴더를 주면 두 버전을 번갈아 잰다.

## 제거와 문제 해결

`python -I -X utf8 -B install.py uninstall --host HOST`는 등록한 훅과 설치한 파일을 지운다. 손으로 고친 등록도 이 패키지의 폴더를 가리키면 찾아서 지우고, 다른 훅은 건드리지 않는다.

- **남는 파일.** 집계 파일(`.backtick-check-hook.HOST.sqlite3`, `.backtick-check-hook.claude.plain`)은 다시 설치할 때를 위해 남긴다. 필요 없으면 호스트를 끝내고 지운다. 세션 확인 표식(`.backtick-check-hook.HOST.probe`)은 `verify_session.py clear`로 지운다.
- **설치 폴더의 파일이 바뀌었다고 나올 때.** 설치기는 고친 파일을 덮어쓰지 않는다. 안내에 나온 폴더에서 필요한 것을 옮기고 폴더를 지운 뒤 다시 설치한다.
- **`An install lock exists`가 나올 때.** 다른 설치가 돌고 있지 않은지 확인하고 안내에 나온 잠금 파일을 지운다.
- **셸 호출이 모두 막힐 때.** Claude Code는 훅이 종료 값 2로 끝나면 막는다. 훅 명령의 문법이 깨져도 2가 나올 수 있다. 텍스트 편집기로 등록을 고치거나 지우고 새 대화를 연다.

## 시험

Windows에서는 `$env:BACKTICK_TIMING_SCALE = '3'`을 설정하고 `python -B tools/test_windows.py 65001`과 `python -B tools/test_windows.py 949`를 실행한다. 각각 새 콘솔과 임시 홈에서 돈다. Linux와 macOS에서는 `python3 -I -X utf8 -B -m unittest discover -s tests`를 쓴다. Git Bash나 PowerShell 7이 없으면 해당 시험은 건너뛴다. `BACKTICK_TIMING_SCALE`은 시험의 시간 기준에만 곱한다.

- Bash 검사기는 같은 글을 실제 Bash에 넣어 실행되는 백틱을 대조한다. PowerShell 검사기는 실제 PowerShell 5.1·7의 구문 트리와 문자열·명령·대입의 자리를 대조한다.
- `tests/data/powershell_cases.jsonl`은 검사 규칙을 모르는 작성자가 만든 합성 명령 386개다. 판정이 작성자의 답과 다른 5개에는 이유를 적어 두었다.
- `tools/check_upgrade.py`는 옛 버전에서 올리고, 되돌리고, 제거하는 과정을 시험한다. `tools/live_check.py`는 설치된 Claude Code나 Codex CLI로 확인한다.
