# 백틱 검사 훅

<a href="https://github.com/Technoetic/backtick-check-hook/releases/tag/v0.4.0"><img src="docs/art/release.svg" alt="릴리스 v0.4.0"></a>
<a href="#install-and-check"><img src="docs/art/python.svg" alt="Python 3.11 이상"></a>
<a href="LICENSE"><img src="docs/art/license.svg" alt="MIT 라이선스"></a>

[한국어 상세 안내](README.ko.md) · [English guide](README.en.md) · [보안과 신뢰](SECURITY.md) · [변경 기록](CHANGELOG.md)

코딩 에이전트가 셸로 릴리스 노트나 커밋 메시지를 쓰면 백틱 때문에 마크다운의 코드 이름이 사라질 수 있습니다. 이 훅은 Claude Code·Codex·Antigravity가 셸을 부르기 전에 명령을 읽어, Bash가 백틱을 **명령으로 실행**하거나 PowerShell이 백틱을 **이스케이프로 읽어** 깨진 글을 gh·git·파일로 보내는 자리를 막고 이유와 위치를 알려 줍니다.

> [!IMPORTANT]
> **Python 3.11 이상**이 필요합니다. Windows에서 Claude Code를 쓸 때는 **Git Bash**도 필요합니다. 훅은 내 사용자 권한으로 실행되므로 ZIP을 푼 폴더를 다른 사람이 고칠 수 있는 프로젝트 안에 두지 마세요. ([보안과 신뢰](SECURITY.md))

<!-- md-viz:start:example -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/example-dark.svg">
  <img src="docs/art/example.svg" width="640" alt="백틱 검사 훅이 실행 전에 막는 명령과 통과시키는 명령의 실제 예. Bash에서 큰따옴표 안의 백틱 명령 echo &quot;run `npm test` first&quot;는 1:11에서 차단되고 작은따옴표 명령은 통과합니다. PowerShell에서 파일에 쓰는 Set-Content note.md &quot;the `build` folder&quot;는 1:26, 1:32에서 `b가 백스페이스로 깨져 차단되고 화면에만 쓰는 Write-Host 명령은 통과합니다">
</picture>
<!-- md-viz:end:example -->

[설치와 확인](#install-and-check) · [검사 규칙](#어떤-명령을-검사하나요) · [내 대화에서 확인](#probe-your-host) · [작동 통계](#실제로-몇-번-작동했나요) · [검증·응답 시간](#live-host-measurements) · [제거·문제 해결](#remove-troubleshoot-and-test)

<a name="install-and-check"></a>

## 설치와 확인

1. [릴리스 ZIP](https://github.com/Technoetic/backtick-check-hook/releases/download/v0.4.0/backtick-check-hook-0.4.0.zip)을 풀고 `install.py`가 있는 폴더로 이동합니다.
2. 아래 명령으로 설치하고 진단합니다(Windows의 Codex 예). `python`이 없으면 `py -3`, Linux·macOS에서는 `python3`으로 바꾸고 `--host` 값은 아래 표에서 고릅니다.

```powershell
python -I -X utf8 -B install.py install --host codex
python -I -X utf8 -B install.py doctor --host codex
```

3. `doctor`가 아래처럼 `OK`를 출력하면 정상입니다(느린 PC에서는 1분쯤 걸릴 수 있으며, 그 밑의 `Next steps`는 고장이 아니라 남은 할 일입니다).

```text
codex: OK. The installed hook passed its test commands (version 0.4.0, Python 3.12.10).
```

4. Codex에서는 CLI의 <kbd>/hooks</kbd>나 데스크톱 앱의 **Settings → Hooks**에서 이 패키지의 훅 두 개를 신뢰한 뒤 새 대화를 엽니다. 신뢰하기 전에는 Codex가 훅을 말없이 건너뜁니다.

| 호스트 | `--host` 값 | 검사 규칙 | 설치한 뒤 |
|---|---|---|---|
| Claude Code | `claude` | Bash 도구는 Bash, PowerShell 도구는 PowerShell | 새 대화를 엽니다. |
| Codex | `codex` | Windows는 PowerShell, Linux·macOS는 Bash | 훅 두 개를 신뢰하고 새 대화를 엽니다. |
| Antigravity | `antigravity` | Codex와 같음 | 새 대화를 엽니다. 열려 있던 대화에도 적용하려면 허브를 다시 시작합니다. |

- **폴더 유지:** 훅은 따로 복사된 파일로 돌지만 `doctor`·`report`·`uninstall`은 ZIP을 푼 폴더에서 실행합니다. 지웠다면 릴리스 ZIP을 다시 받으세요.
- **업데이트:** 새 ZIP을 풀고 같은 `install` 명령을 실행하면 그 자리에서 바뀌며 실행 횟수 집계는 남습니다. v0.3.0 이하에서 올라온 Codex에서는 훅을 다시 신뢰해야 합니다.

| 원하는 작업 | 사용할 명령·이동 |
|---|---|
| 호스트에 설치·업데이트 | `python -I -X utf8 -B install.py install --host <호스트>` ([설치와 확인](#install-and-check)) |
| 설치 상태·시험 입력 진단 | `python -I -X utf8 -B install.py doctor --host <호스트>` ([설치와 확인](#install-and-check)) |
| 실제 대화에서 훅 작동 확인 | `python -I -X utf8 -B tools/verify_session.py start --host <호스트>` ([내 대화에서 확인](#probe-your-host)) |
| 호스트별 허용·차단 통계 보기 | `python -I -X utf8 -B install.py report` ([작동 통계](#실제로-몇-번-작동했나요)) |
| 훅 제거 | `python -I -X utf8 -B install.py uninstall --host <호스트>` ([제거와 문제 해결](#remove-troubleshoot-and-test)) |

## 어떤 명령을 검사하나요?

<!-- examples:table -->
| 셸 | 막는 예 | 통과하는 예 | 검사하지 않는 예 |
|---|---|---|---|
| **Bash** | `` echo "run `npm test` first" ``<br>`` now=`date` ``<br>`` ssh host 'echo `date`' `` | `` echo 'run `npm test` first' ``<br>`` echo "run \`npm test\` first" ``<br>`` now=$(date) `` | `` bash release.sh ``처럼 파일 안에 든 명령<br>파이프로 `bash`에 넘긴 `printf`의 출력<br>`$변수`나 `$( )`가 바꾼 글 |
| **PowerShell** | `` gh pr create --title t --body "run `npm test` first" ``<br>`` Set-Content note.md "the `build` folder" `` | `` gh pr create --title t --body "one`n`n- two" ``<br>`` gh pr create --title t --body 'run `npm test` first' ``<br>`` Write-Host "the `build` folder" `` | `` .\release.ps1 ``처럼 파일 안에 든 명령<br>`` Invoke-RestMethod $url -Method Post -Body "run `npm test` first" `` |

- **Bash:** 백틱이 명령을 실행하는 자리면 모두 막습니다. 일부러 쓴 명령 치환은 `` `date` `` 대신 `$(date)`로 쓰세요.
- **PowerShell:** 백틱 때문에 실제로 깨진 글이 gh·git이나 파일로 들어갈 때 막습니다. 줄바꿈 `` `n ``처럼 뜻이 분명한 이스케이프와 화면에만 나오는 글은 통과합니다.
- **Windows의 Codex와 Antigravity:** 모든 명령을 PowerShell 규칙으로 읽으므로 위 표의 Bash 예를 막지 못합니다. [호스트마다 쓰는 규칙](#install-and-check)
- **코드 이름이 많은 글 처리:** 에이전트에게 **파일 쓰기 도구로 파일에 직접 쓰라고** 하세요. 셸에서 `Set-Content`나 here-string으로 파일을 만들면 같은 문제가 되풀이됩니다. 파일은 `gh --notes-file`·`--body-file`이나 `git commit -F`로 넘깁니다.

```mermaid
flowchart TD
    event["호스트가 셸 명령을 실행하기 전"] --> tick{"명령에 백틱이 있나?"}
    tick -->|없음| fast["검사기를 띄우지 않고 즉시 통과"]
    tick -->|있음| shell{"어느 셸의 규칙으로 읽나?"}
    shell -->|Bash| b["백틱이 명령을 실행하는 자리인가?"]
    shell -->|PowerShell| p["깨진 글이 gh·git·파일로 가는가?"]
    b -->|예| deny["이유와 위치를 알려 주고 막음"]
    p -->|예| deny
    b -->|아니요| pass["그대로 실행"]
    p -->|아니요| pass
```

<!-- md-viz:start:architecture -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/architecture-dark.svg">
  <img src="docs/art/architecture.svg" width="640" alt="세 호스트의 셸 호출이 두 검사기로 모입니다. 백틱 없으면 어댑터에서 즉시 통과 · 검사 10초 / 훅 30초 제한. Claude Code, Codex, Antigravity → python.sh, hook_runtime.py → bash_quote_guard.py, ps_publish_guard.py">
</picture>
<!-- md-viz:end:architecture -->

<a name="probe-your-host"></a>

## 내 대화에서 확인하기

`doctor`는 설치된 훅에 시험 입력을 넣어 봅니다. 실제 대화에서도 도는지는 다음 순서로 확인하세요.

1. `python -I -X utf8 -B tools/verify_session.py start --host codex`를 실행합니다.
2. 점선 아래에 나온 요청문과 세 줄을 10분 안에 **통째로 대화창에 붙여 넣습니다.** 직접 연 터미널에서 실행하면 훅을 거치지 않습니다.
3. 첫 줄은 `[backtick-check-hook]` 문구와 함께 막히고 나머지 두 줄은 실행되어야 합니다. `python -I -X utf8 -B tools/verify_session.py status --host codex`에 `PASS`가 세 번 나오면 통과입니다. `MISSING`은 훅이 보지 못한 호출입니다.
4. 통과한 결과를 남기려면 `python -I -X utf8 -B install.py record-probe --host codex --host-version 버전`을 실행합니다. `버전`에는 지금 쓰는 Codex의 버전 번호를 넣습니다.

## 실제로 몇 번 작동했나요?

`report`는 설치된 버전, 등록 상태, 판정 횟수를 보여 줍니다.

```console
$ python -I -X utf8 -B install.py report
Host        Version  Registration   Checked Allowed  Denied  Errors Timeout  Last event
claude      0.4.0    registered          18      17       1       0       0  2026-12-23T03:01:19Z
codex       0.4.0    registered           6       5       1       0       0  2026-12-23T03:01:40Z
antigravity -        not-installed        0       0       0       0       0  -
```

- **Checked**는 통과와 차단을 더한 수입니다. 오류와 시간 초과는 따로 셉니다. 위의 확인용 세 줄은 세지 않습니다.
- **registered**는 설정과 설치 파일이 설치할 때 그대로라는 뜻입니다. 호스트가 훅을 실제로 부르는지는 위의 세 줄로 확인하세요.
- 명령 원문은 저장하지 않습니다. 결과별 횟수와 마지막 시각만 이 PC에 남습니다. [저장 위치·끄기·초기화](README.ko.md#로컬-통계)

<a name="limits-and-false-positives"></a>

> [!WARNING]
> 이 훅은 실수를 줄이는 도구입니다. 위 표의 '검사하지 않는 예' 말고도 놓치는 표기가 있고, 훅이 오류나 시간 초과로 끝나면 명령은 검사 없이 실행됩니다. [검사 범위와 한계](README.ko.md#무엇을-검사하고-무엇을-놓치나)

<a name="live-host-measurements"></a>
<a name="python-version-and-local-launcher-timings"></a>

## v0.4.0 검증 결과

| 운영체제 | 자동 시험 | 실제 호스트 |
|---|---|---|
| Windows | Python 3.11~3.15 × 코드 페이지 949·65001, PowerShell 5.1·7, Git Bash | Claude Code와 Codex CLI가 막힌 명령을 실행하지 않음을 확인 |
| Ubuntu | Python 3.11·3.15 | 확인하지 않음 |
| macOS | Python 3.11·3.15, 기본 Bash 3.2 | 확인하지 않음 |

v0.2.0과 v0.3.0에서 업데이트하고, 되돌리고, 제거하는 과정도 Windows와 Ubuntu에서 시험합니다. [CI 실행 기록](https://github.com/Technoetic/backtick-check-hook/actions/workflows/check.yml) · [확인한 호스트 버전](README.ko.md#실제-호스트에서-확인한-것)

셸 명령은 대부분 백틱이 없습니다. Claude Code에서 그런 명령을 판정하는 데 v0.3.0은 131.4 ms, v0.4.0은 40.5 ms가 걸렸습니다. [버전별 측정표](README.ko.md#응답-시간)

<!-- md-viz:start:timing -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/timing-dark.svg">
  <img src="docs/art/timing.svg" width="640" alt="백틱 없는 명령은 41~86 ms에 통과합니다. 밀리초(ms), 짧을수록 빠름 · GitHub windows-latest 15회 중앙값. Claude Code: 백틱 없는 명령 40.5 ms, 막은 명령 191.3 ms; Codex: 백틱 없는 명령 85.0 ms, 막은 명령 146.7 ms; Antigravity: 백틱 없는 명령 85.9 ms, 막은 명령 170.6 ms">
</picture>
<!-- md-viz:end:timing -->

<details>
<summary>v0.3.0과 v0.4.0 응답 시간 비교 전체 수치 (ms)</summary>

| 명령 | 호스트 | v0.3.0 (ms) | v0.4.0 (ms) |
|---|---|--:|--:|
| 백틱 없음 | Claude Code | 131.4 | 40.5 |
| 백틱 없음 | Codex | 86.9 | 85.0 |
| 백틱 없음 | Antigravity | 86.2 | 85.9 |
| 막힘 | Claude Code | 184.3 | 191.3 |
| 막힘 | Codex | 149.9 | 146.7 |
| 막힘 | Antigravity | 165.9 | 170.6 |

GitHub의 Windows 실행기(`windows-latest`)에서 1회 예열 뒤 15회씩 번갈아 잰 중앙값입니다.

</details>

<a name="remove-troubleshoot-and-test"></a>

## 제거와 문제 해결

```powershell
python -I -X utf8 -B install.py uninstall --host codex
```

- **Claude Code의 셸 호출이 모두 막히면** 설정에 등록된 훅 명령이 깨진 것입니다. 직접 연 터미널에서 `install` 명령을 다시 실행하고 새 대화를 여세요.
- **`settings.json`의 JSON이 깨지면** 반대로 훅이 돌지 않아 명령이 검사 없이 실행됩니다. `doctor`가 알려 주는 줄을 편집기로 고치고 새 대화를 여세요.
- 나머지 문제는 `doctor`가 이유와 고치는 명령을 알려 줍니다. [제거한 뒤 남는 파일과 문제 해결](README.ko.md#제거와-문제-해결) · [변경 기록](CHANGELOG.md)

<!-- md-viz:start:repo-tree -->
<details><summary>코드에서 검사기와 시험 찾기</summary>

```text
backtick-check-hook/
├── .claude-plugin/  ← Claude Code 플러그인 선언
│   └── plugin.json
├── .github/         ← Windows·Ubuntu·macOS CI, 업그레이드·ZIP 재현성 검사
│   └── workflows/
├── docs/            ← README 시각화 자산 (라이트·다크 SVG)
│   └── art/
├── hooks/           ← Claude Code 훅 선언과 셸 빠른 통과 실행기
│   ├── hooks.json
│   └── python.sh
├── scripts/         ← Bash·PowerShell 검사기, 호스트 어댑터, 로컬 통계
│   ├── activity.py
│   ├── antigravity_backtick_guard.py
│   ├── bash_quote_guard.py
│   ├── codex_ps_publish_hook.ps1
│   ├── hook_runtime.py
│   ├── ps_publish_guard.py
│   ├── session_check.ps1
│   └── session_probe.py
├── tests/           ← 판정·설치·호스트 호출·실제 셸 대조 회귀 시험
│   ├── data/
│   ├── isolated_home.py
│   ├── test_activity.py
│   ├── test_antigravity_backtick_guard.py
│   ├── test_bash_quote_guard.py
│   ├── test_bash_reader_cases.py
│   ├── test_codex_hook_shells.py
│   ├── test_codex_ps_publish_hook.py
│   ├── test_fast_path.py
│   ├── test_install_minimum.py
│   ├── test_installed_hooks.py
│   ├── test_installed_selftest.py
│   ├── test_installer_messages.py
│   ├── test_installer_safety.py
│   ├── test_posix_runtime.py
│   ├── test_powershell_engines.py
│   ├── test_ps_publish_guard.py
│   ├── test_readme_examples.py
│   ├── test_tools.py
│   ├── test_verify_session.py
│   └── timing_limits.py
├── tools/           ← 세션 확인, 업그레이드·응답 시간·실제 CLI 시험
│   ├── benchmark.py
│   ├── check_upgrade.py
│   ├── live_check.py
│   ├── test_windows.py
│   └── verify_session.py
├── .gitattributes
├── .gitignore
├── CHANGELOG.md     ← 버전별 변경 기록
├── install.py       ← 설치 · 진단(doctor) · 통계(report) · 제거
├── LICENSE
├── README.en.md     ← 영문 상세 안내
├── README.ko.md     ← 한국어 상세 안내
├── README.md        ← 한국어 첫 화면
└── SECURITY.md      ← 보안 모델·신뢰 경계·로컬 파일 보관
```

</details>
<!-- md-viz:end:repo-tree -->
