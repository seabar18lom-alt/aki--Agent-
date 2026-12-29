# aki-agent v1.8.0 변경 사항 (2026-12-29)

하연님이 2026-12-29 22:45 KST에 `"Cmd랑 내 컴퓨터 파일 전체 다 뒤져볼수있지 이제?"` 질문 뒤 `"그래 난 그 기능이 필요해"`라고 요청해
**파일 검색·본문 읽기(`file.search` · `file.read`) + 안전한 CMD/PowerShell(`shell.read` · `shell.exec`)** 을 구현했습니다.
`v1.2.0` **보이스 전용 규칙은 그대로 유지**합니다 — 텍스트 대화창과 `대화창 열기` 버튼은 부활하지 않았습니다.
오픈울트론 원본 코드는 복사하지 않은 자체 클린 구현이며, 무거운 외부 패키지는 추가하지 않았습니다(표준 라이브러리만 사용).

## 1) 파일 검색·읽기 — `aki_agent/file_tools.py`

- **`file.search`** (`read_only`, 자동 허용): 허용 루트(`tools.file_roots`, 비어 있으면 사용자 홈 `Path.home()`) 안에서
  - 파일 이름 부분 일치(`query`), 확장자 필터(`ext`), 본문 키워드(`content`, 텍스트 파일만·1MB 이하만 검사), 하위 폴더(`path`)를
    재귀 검색합니다. 조건은 함께 주면 모두 만족(AND)하는 파일만 돌려줍니다.
  - **결과 상한**: 기본 50건(`file_max_results`, 최대 100건). **탐색 상한**: 기본 20,000파일·8초(`file_search_timeout_sec`, 최대 30초)
    — 전체 디스크가 멈추지 않도록 시간 초과/스캔 상한/결과 상한에 걸리면 `truncated: true`와 `stopped_reason`을 돌려주고 멈춥니다.
  - **무거운 폴더 자동 스킵**: `node_modules`, `.git`, `__pycache__`, `.venv`, `venv`, `site-packages`, `.cache`, `.npm`, `.gradle`,
    `.cargo`, `.rustup`, `.conda`, `AppData`, `$Recycle.Bin` 등. 심볼릭 링크 폴더/파일은 따라가지 않습니다.
  - 결과 항목: `path`(절대경로)·`rel`(루트 기준 상대경로)·`name`·`ext`·`size`, 본문 검색 시 `hits`(줄 번호·줄 앞 240자, 파일당 최대 3줄).
- **`file.read`** (`read_only`, 자동 허용): 허용 루트 안의 텍스트 파일을
  - `start_line`(1부터, 기본 1)부터 `max_lines`(기본 200줄, 최대 500줄)·`max_bytes`(기본 32KB, 최대 64KB) 상한 안에서 읽습니다.
    `text`·`encoding`·`start_line`·`end_line`·`lines_returned`·`bytes_returned`·`truncated`·`truncated_by`(`lines`/`bytes`)를 돌려줍니다.
  - **디코딩**: UTF-8(BOM `utf-8-sig` 포함) → CP949 순서로 엄격 시도, 둘 다 실패하면 명확한 안내와 함께 거부합니다. 줄바꿈(CRLF/CR)은 `\n`으로 정규화해 Windows·Linux에서 같은 텍스트를 돌려줍니다.
  - **바이너리 거부**: `.exe`·`.dll`·`.zip`·`.png`·`.mp3`·`.pdf`·`.xlsx` 등 바이너리 확장자와, 내용에 NUL 바이트가 있는 파일은 거부합니다.
- **보안 가드(전부 필수, 실패 폐쇄)**:
  - `..` 경로 조각은 즉시 차단하고, 모든 경로를 `resolve()`한 뒤 허용 루트 안(`root == path` 또는 `root in path.parents`)인지 확인합니다.
    절대경로·심볼릭 링크로 루트 밖을 가리키면 차단합니다.
  - **민감 파일 차단/숨김**: `.env`, `.env.*`, `id_rsa*`, `id_dsa*`, `id_ecdsa*`, `id_ed25519*`, `*.pem`, `*.pfx`, `*.p12`, `*.key`,
    `*.kdbx`, `*.keystore`, `*.jks`, `credentials*`, `token.json`, `client_secrets*`, `agent.json`, `persona.aki.json`,
    `voice_profile*.json`, `pending_actions.json`, `aki_memory.db*`, `aki_reminders.db*`, `*secret*`, `*password*`, `*passwd*`,
    `*api_key*`, `*apikey*`, `*access_key*`, `*private_key*` 등 — 읽기·본문 검색·검색 결과 목록 모두에서 차단/숨김.
  - **민감 폴더 차단**: `.ssh`, `.gnupg`, `.aws`, `.azure`, `.kube`, `.docker`, `secrets`.
  - 두 도구 모두 파일을 쓰거나 지우지 않는 순수 읽기 전용입니다.

## 2) 안전한 CMD / PowerShell — `aki_agent/shell_tool.py`

- **`shell.read`** (`read_only`, 자동 허용): **화이트리스트 조회 전용 명령만** 실행합니다.
  - 허용: `ls`, `dir`, `Get-ChildItem`/`gci`, `Get-Process`, `Get-Service`, `Get-Content`/`gc`(경로는 허용 루트 안·민감 파일 아님 검증),
    `cat`·`type`(같은 경로 검증), `pwd`, `hostname`, `ipconfig`, `ifconfig`, `systeminfo`, `whoami`, `tasklist`, `nvidia-smi`,
    `echo`, `ollama list|ps`, `python|python3|py --version`, `git status|log|diff|show|rev-parse|describe|branch`(조회 옵션만)·`remote -v`.
  - **인젝션 차단**: `;`, `&`, `&&`, `||`, `|`, `>`, `<`, `` ` ``, `$`, `$( )`, `( )`, `{ }`, `^`, 줄바꿈·제어문자, `%VAR%`·`!VAR!` 환경변수 확장을
    구문 검사 단계에서 즉시 거부합니다. `..` 인자, 화이트리스트 밖 명령, 허용되지 않은 옵션(`git branch -D`, `git --output`, `python -c` 등)도 거부합니다.
  - 경로 인자는 허용 루트 안의 절대경로로 바꿔 실행하고, Windows PowerShell cmdlet은 `powershell.exe -NoProfile -NonInteractive`로,
    일반 조회 명령은 `cmd.exe /d /s /c`로, POSIX에서는 셸을 거치지 않고 argv 직접 실행합니다.
- **`shell.exec`** (`high_risk`, `requires_approval=True`): 일반 CMD/PowerShell 명령은 **`RiskPolicy` + `ApprovalQueue` 승인 게이트 필수**입니다.
  - `ToolRegistry.invoke()`는 자동 실행하지 않고 `approval_required`와 함께 `ApprovalQueue`(`pending_actions.json`)에 `tool_call` 대기 항목을 만들고,
    `format_tool_approval_ko`가 **승인 번호를 포함한 한국어 안내**를 돌려줍니다(자동 실행 0건).
  - 승인 후에는 `ShellExecutor.execute_approved(approval_queue, action_id)`(또는 `execute_approved_shell`)로만 실행하며, `ApprovalQueue.execute_approved`가
    상태를 `approved` → `executed`로 기록합니다. 승인 항목이 `shell.exec`가 아니면 거부합니다.
  - **재앙급 명령 최후 안전선**(승인으로도 거부): `format`, `diskpart`, `bcdedit`, `del /s`·`erase /s`, `rd /s`·`rmdir /s`,
    `Remove-Item -Recurse -Force`, `rm -rf /`(루트 대상), `reg delete`, `cipher /w`, `shutdown`·`restart-computer`·`stop-computer`,
    `mkfs*`·`fdisk`·`parted`, `dd of=/dev/...`, `vssadmin`/`wbadmin delete`. 승인 후 실행 직전에도 다시 검사합니다.
- **공통 안전장치**: 타임아웃 기본 15초(`tools.shell_timeout_sec`, 1~60초 클램프), 출력 상한 16KB(최대 32KB, 초과 시 `truncated: true`와 `…(출력 생략)`),
  Windows `CREATE_NO_WINDOW` 실행, 표준입력 `DEVNULL`.
  **환경변수 시크릿 제거**: 자식 프로세스에 넘기기 전에 이름에 `KEY`·`TOKEN`·`SECRET`·`PASSWORD`·`PASSWD`·`CREDENTIAL`·`AUTH`·`COOKIE`·`SESSION`·`PRIVATE`가 들어간
  변수와, 값이 `sk-`·`ghp_`·`AIza`·`xox*-`·`AKIA`·`ya29.`·`Bearer `·`-----BEGIN`로 시작하는 변수를 제거합니다(`scrubbed_env()`).

## 3) `ToolRegistry` / `tool_loop` / `TrayController` 배선

- `register_file_tools(registry, file_tools)` · `register_shell_tools(registry, executor)`를 추가하고,
  `build_assistant_tool_registry`가 `file.search`·`file.read`·`shell.read`·`shell.exec`를 자동 등록합니다.
  `TrayController._default_brain`은 기존처럼 `build_assistant_tool_registry`를 호출하므로 추가 배선 없이 말로 바로 호출됩니다.
- `tools.disabled`에 도구 이름을 넣으면 기존처럼 비활성화됩니다.

## 4) 설정 · 버전 · 패키징 · 테스트 · 한계

- 버전: `aki_agent/__init__.py` `__version__ = "1.8.0"`, `config/agent.example.json` `version: "1.8.0"`.
- 새 설정 키(기존 `agent.json`은 병합 로드로 호환):
  - `tools.file_roots`: 기본 `[]` → 사용자 홈(`Path.home()`). 예: `["C:/Users/이름/Documents", "D:/"]` (상대경로는 앱 폴더 기준, 드라이브 지정 가능)
  - `tools.shell_enabled`: 기본 `true` — `false`면 `shell.read`·`shell.exec`를 등록하지 않음(`shell.exec`은 이 값과 무관하게 항상 승인 게이트)
  - `tools.shell_timeout_sec`: 기본 `15` (1~60)
  - 선택: `tools.file_max_results`(50), `tools.file_search_timeout_sec`(8), `tools.file_search_max_files`(20000), `tools.file_read_max_lines`(200), `tools.file_read_max_bytes`(32768), `tools.shell_max_output_chars`(16384)
  - `config.validate_config`가 `shell_enabled`(bool)·`shell_timeout_sec`(1~60)·`file_roots`(비어 있지 않은 문자열 배열)를 검증합니다.
- `AkiAgent.spec` hiddenimports에 `aki_agent.file_tools`, `aki_agent.shell_tool` 추가. `requirements.txt` 변경 없음(무거운 패키지 없음).
- 수정/추가 파일:
  - 신규: `aki_agent/file_tools.py`, `aki_agent/shell_tool.py`, `CHANGELOG_v1.8.0.md`, `tests/test_v180_file_shell_tools.py`
  - 수정: `aki_agent/tool_loop.py`, `aki_agent/config.py`, `aki_agent/__init__.py`, `config/agent.example.json`, `AkiAgent.spec`, `README.md`, 기존 버전 계약 테스트들(1.8.0으로 갱신)
- 신규 테스트 `tests/test_v180_file_shell_tools.py`:
  파일 이름/확장자/본문 검색·무거운 폴더 스킵·결과/시간 상한, `..`·심볼릭 링크 탈출 차단, 민감 파일 차단/숨김, `file.read` UTF-8/CP949/줄·바이트 상한/바이너리 거부,
  `shell.read` 허용 명령 실행·화이트리스트 밖/체이닝/파이프/리다이렉션/`$()`/`%VAR%` 차단·경로 인자 루트 검증,
  `shell.exec` 승인 대기(자동 실행 0건)·`ApprovalQueue` 승인 후 `execute_approved` 실행·재앙급 명령 승인 후에도 차단·타임아웃·출력 절단·시크릿 환경변수 제거,
  `tool_loop` 종단(`file.search`→`file.read`→한국어 답변, `shell.exec`→승인 대기 안내), `TrayController._default_brain` 배선, `v1.2.0` 보이스 전용 회귀 없음.
- **임시/한계 공개**:
  1. 실제 Ollama 모델(`qwen2.5:7b` 등)이 "내 문서에서 ~ 찾아줘" 같은 말에서 `file.search`/`file.read`/`shell.exec`를 스스로 고르는 품질과
     Windows 실기기에서의 `cmd.exe`/`powershell.exe` 실행·한글 인코딩(CP949) 동작은 자동 테스트(Linux·모의 클라이언트)로 검증할 수 없어 실기기 확인이 필요합니다.
  2. `shell.exec` 승인 후 실행은 기존 v1.6.0 `ApprovalQueue`(`pending_actions.json`) 수준이며, 트레이에 별도 승인 버튼 UI는 추가하지 않았습니다(승인은 `execute_approved` 호출 경로).
  3. `file.search` 본문 검색은 1MB 이하 텍스트 파일만 검사하고, 압축·문서 파일(`.pdf`·`.docx`·`.xlsx`·`.hwpx` 등) 내용은 검색하지 않습니다.
     기본 루트가 사용자 홈 전체라도 `AppData`·`node_modules`·`.git`·`.venv` 등 무거운 폴더와 민감 폴더는 건너뜁니다.
  4. 민감 파일 패턴은 이름 기반(fnmatch)이라 이름이 평범한 비밀 파일(예: `memo.txt`에 적어 둔 비밀번호)은 걸러지지 않습니다.
  5. `shell.read` 화이트리스트는 조회 명령만 허용하므로, 허용 목록에 없는 프로그램(예: `ffmpeg`, `curl`)은 `shell.exec` 승인 경로로만 실행할 수 있습니다.
