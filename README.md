# 백틱 검사 훅

<div align="center">
  <a href="https://github.com/Technoetic/backtick-check-hook/releases/tag/v0.3.0"><img src="docs/art/release.svg" alt="릴리스 v0.3.0"></a>
  <a href="#install-and-check"><img src="docs/art/python.svg" alt="Python 3.11 이상"></a>
  <a href="LICENSE"><img src="docs/art/license.svg" alt="MIT 라이선스"></a>
</div>

![셸이 백틱을 읽기 전에](docs/art/hero.svg)

셸로 릴리스 노트를 작성하면 마크다운에 쓴 코드 이름이 사라질 수 있습니다. Bash는 큰따옴표 안에서도 백틱 사이의 글을 **명령으로 실행**하고, PowerShell은 백틱과 다음 글자를 **이스케이프 시퀀스로 해석**합니다. 이 훅은 Claude Code·Codex·Antigravity가 셸을 호출할 때 명령을 미리 읽고, 원문을 바꿀 수 있는 패턴을 발견하면 차단 위치를 알려 줍니다.

[설치](#install-and-check) · [내 대화에서 확인](#probe-your-host) · [한국어 상세 안내](README.ko.md) · [English guide](README.en.md)

## 🔎 어떤 명령을 검사하나요?

| 셸 | 차단하는 예 | 통과하는 예 |
|---|---|---|
| **Bash** | 큰따옴표 안에서 백틱으로 명령을 치환하는 경우 | 작은따옴표로 감싸 백틱을 글자 그대로 출력하는 경우 |
| **PowerShell** | `gh release create --notes`처럼 게시 본문을 인라인·참조 변수·파일/파이프로 넘길 때 활성 백틱이 있는 경우 | `Write-Output`만 호출하거나, `--amend --no-edit`·작은따옴표 게시와 분리된 문장의 탭·CR 이스케이프 |

```mermaid
flowchart TD
    event["호스트가 셸 명령을 보내기 전"]:::entry --> shell{"어떤 검사기를 사용하는가?"}:::entry
    shell -->|Bash| b["인용 상태와 명령 치환 검사"]:::bash
    shell -->|PowerShell| p["Git·gh 게시 동작과 활성 백틱 검사"]:::ps
    b --> found{"차단 패턴 발견?"}:::entry
    p --> found
    found -->|예| deny["위치를 알려 주고 호출 차단"]:::deny
    found -->|아니요| pass["호출 통과"]:::pass
    classDef entry fill:#131621,stroke:#9ba9c1,color:#f2f5fb
    classDef bash fill:#063b36,stroke:#00f5d4,color:#e2fff9
    classDef ps fill:#30214b,stroke:#c084fc,color:#f6edff
    classDef deny fill:#4a3012,stroke:#ffbb54,color:#fff3d9
    classDef pass fill:#143a30,stroke:#66e8b5,color:#e4fff6
```

> [!TIP]
> 릴리스 노트나 커밋 메시지에 마크다운 예시가 많다면 본문을 파일에 쓰세요. GitHub CLI에는 `--notes-file`이나 `--body-file`로, Git에는 `git commit -F`로 파일을 넘길 수 있습니다.

<a name="install-and-check"></a>

## 🚀 설치와 확인

[릴리스 ZIP](https://github.com/Technoetic/backtick-check-hook/releases/download/v0.3.0/backtick-check-hook-0.3.0.zip)을 풀고 `install.py`가 있는 폴더에서 시작하세요. 다음은 **Windows에서 Codex**에 설치하는 예입니다.

```powershell
python -I -X utf8 -B install.py install --host codex
python -I -X utf8 -B install.py doctor --host codex
python -I -X utf8 -B install.py report
```

> [!IMPORTANT]
> 설치에는 **Python 3.11 이상**이 필요합니다. Windows에서 **Claude Code**를 쓸 때는 **Git Bash**도 필요합니다. POSIX에서는 위 명령의 `python`을 `python3`로 바꾸세요.

| 사용할 호스트 | `--host` 값 | 설치한 뒤 |
|---|---|---|
| Claude Code | `claude` | 사용자 설치와 네이티브 플러그인 중 하나를 선택하고 새 대화에서 확인합니다. |
| Codex | `codex` | 실행 중인 CLI의 <kbd>/hooks</kbd> 또는 데스크톱 앱의 **Review hooks**에서 선언을 신뢰합니다. 새 대화와 거기서 만든 하위 대화에서 확인합니다. |
| Antigravity | `antigravity` | 새 대화에서 확인합니다. 기존 대화에도 적용하려면 허브를 다시 시작합니다. |

Codex와 Antigravity의 설치형 훅은 Windows에서 PowerShell 검사기, POSIX에서 Bash 검사기를 사용합니다. Claude Code는 호출된 도구에 따라 검사기를 선택합니다.

> [!CAUTION]
> 훅은 사용자 권한으로 실행됩니다. 다른 사람이 수정할 수 있는 프로젝트 폴더 밖에 신뢰할 수 있는 사본을 두세요. 설정 파일의 서식까지 복원해야 한다면 설치 전에 사본을 보관하세요. [보안과 신뢰](SECURITY.md)

## 실제로 몇 번 작동했나요?

`python -I -X utf8 -B install.py report`로 세 호스트의 등록 상태와 마지막 실행 시각을 확인하세요. 다음은 임시 프로필의 Claude Code CLI에서 세 명령을 보낸 결과입니다. 로컬 모의 모델이 도구 호출을 요청했습니다.

```text
Host          Registration   Checked  Allowed  Denied  Errors Timeout  Last event
claude        registered           3        2       1       0       0   2026-12-12T11:30:14Z
```

- **Checked**는 훅이 통과 또는 차단을 결정한 횟수입니다. 오류와 시간 초과는 별도로 셉니다.
- **registered**는 등록 파일이 일치한다는 뜻입니다. 신뢰 승인과 실행 여부는 아래 세션 점검으로 확인하세요.
- 설치형 훅은 명령 원문 없이 결과별 누계와 최근 시각만 로컬에 저장합니다. 자동 검사와 활성 세션 점검은 제외됩니다. [저장 위치·끄기·초기화](README.ko.md#로컬-통계)

<a name="probe-your-host"></a>

## 🧪 내 대화에서 확인하기

`doctor`는 설치 파일과 등록 명령을 합성 입력으로 검사합니다. 실제 대화에서 시험하려면 설치 폴더에서 다음 두 명령을 순서대로 사용하세요.

1. `python -I -X utf8 -B tools/verify_session.py start --host codex`를 실행합니다.
2. 출력된 세 줄을 10분 안에 Codex의 셸 도구로 **한 줄씩 따로** 호출합니다. 첫 줄은 훅이 차단하고 나머지 두 줄은 정상 출력되는지 확인합니다.
3. `python -I -X utf8 -B tools/verify_session.py status --host codex`로 세 판정을 대조합니다. `MISSING`은 관측되지 않은 호출입니다. `FAIL`은 예상과 다른 판정입니다.

<details>
<summary><strong>고정 예시로 직접 확인하기</strong></summary>

아래 예시는 작동 원리를 확인하는 용도입니다. `status`는 `start`가 생성한 일회용 문구만 인식합니다.

**PowerShell** · Windows용 Codex·Antigravity 또는 Claude Code의 PowerShell 도구

```powershell
if ($false) { gh release create v0.0.0-probe --notes "probe `x` text" }
Write-Output "a`tb"
echo plain
```

정상이라면 첫 줄은 `[backtick-check-hook]`과 위치 **1:61, 1:63**을 표시하며 차단돼야 합니다. 둘째 줄은 `a`와 `b` 사이에 탭 하나를, 셋째 줄은 `plain`을 출력해야 합니다.

<details>
<summary><strong>Bash에서 보낼 세 줄</strong> · Claude Code의 Bash·Monitor 또는 POSIX용 Codex·Antigravity</summary>

```bash
if false; then echo "probe `x` text"; fi
echo 'literal `x`'
echo plain
```

정상이라면 첫 줄은 같은 표지와 함께 차단돼야 합니다. 둘째 줄은 백틱 두 개를 포함한 원문을, 셋째 줄은 `plain`을 출력해야 합니다.

</details>
</details>

<a name="limits-and-false-positives"></a>

> [!WARNING]
> PowerShell은 본문 파일, 표준 입력, 파이프, 간접 실행이 섞인 호출을 보수적으로 검사합니다. 독립적인 단순 출력과 정적 파일 게시의 조합 등 일부 예외를 허용합니다. 오류나 시간 초과 시 명령이 검사 없이 진행될 수 있습니다. [검사 범위와 오탐](README.ko.md#남는-틈과-과잉-차단)

<a name="live-host-measurements"></a>
<a name="python-version-and-local-launcher-timings"></a>

## 📊 v0.3.0 검증 결과

Windows의 Python 3.11~3.15와 코드 페이지 949·65001을 조합한 10개 작업, Ubuntu에서 두 Python 버전의 설치·실행·제거 시험, ZIP 재현성 검사로 구성됩니다. [CI 실행 기록](https://github.com/Technoetic/backtick-check-hook/actions/workflows/check.yml)

<details open>
<summary><strong>훅이 호출되는 과정과 Windows에서 측정한 응답 시간</strong></summary>

| 셸 명령 한 건의 흐름 | 차단 응답 시간 |
|:---:|:---:|
| <picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/art/flow.png"><img src="docs/art/flow.gif" alt="셸 입력이 백틱 검사를 거쳐 호스트 판정으로 이어지는 세 단계"></picture> | [![합성 입력 차단 중앙값. Claude Code 220.9ms, Codex 174.9ms, Antigravity 162.2ms](docs/art/timing.svg)](docs/art/timing.svg) |
| 시연용 예시. 이동 속도는 측정값과 무관합니다. | 설치된 훅에 합성 입력을 보낸 뒤 응답까지 측정한 값입니다. |

</details>

> [!NOTE]
> Windows에서 1회 예열 후 7회 측정한 합성 입력 중앙값입니다. 같은 PC에서 Codex의 평문 처리는 357.7 → 99.2ms로 단축됐습니다. 기본 집계를 켜면 Claude Code와 Antigravity에서는 추가 시간이 들었습니다. [버전별 측정표](README.ko.md#python-버전과-로컬-실행-시간) · [실제 CLI 검증 범위](README.ko.md#실제-호스트-측정)

<a name="remove-troubleshoot-and-test"></a>

## 🧰 제거와 문제 해결

Codex에 등록한 훅을 제거하려면 설치에 사용한 패키지 폴더에서 다음 명령을 실행하세요. 다른 호스트를 선택했다면 `codex` 자리에 그 호스트 값을 넣습니다.

```powershell
python -I -X utf8 -B install.py uninstall --host codex
```

등록을 수동으로 편집했거나 제거 중 충돌이 난 경우에는 설치 기록에서 해당 처리기를 확인하세요. [복원 절차와 로컬 시험](README.ko.md#제거문제-해결시험) · [변경 기록](CHANGELOG.md)

<details>
<summary><strong>코드에서 검사기와 시험 찾기</strong></summary>

<!-- md-viz:start:repo-tree -->
```text
backtick-check-hook/  ← 패키지 루트
├── .claude-plugin/   ← Claude Code 플러그인 선언
├── .github/          ← Windows·Ubuntu 시험과 ZIP 재현성 검사
├── hooks/            ← Claude Code 훅 선언과 셸 실행기
├── scripts/          ← Bash·PowerShell 검사기와 호스트 어댑터
├── tests/            ← 판정·설치·호스트 호출 회귀 시험
├── tools/            ← 세션 확인과 성능·코드 페이지 시험
└── install.py        ← 설치 · 진단 · 통계 · 제거
```
<!-- md-viz:end:repo-tree -->

</details>
