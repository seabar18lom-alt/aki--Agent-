# aki-agent v1.12.0 — Obscura v0.3.0 초경량 브라우저 백엔드 (읽기 전용 CLI 어댑터)

## 핵심 변경

### 1) Obscura v0.3.0 드라이버 — `aki_agent/obscura_driver.py` (신규, 표준 라이브러리만)
- **`ObscuraBrowserDriver`**: `Obscura`(https://github.com/h4ckf0r0day/obscura, **Apache-2.0**, 무료 오픈소스)의 `v0.3.0` 공식 CLI를 서브프로세스로 실행하는 읽기 전용 브라우저 백엔드입니다.
- **실제 v0.3.0 CLI 계약만 사용**(추측 플래그 없음):
  - `obscura --version` → `obscura 0.3.0`
  - `obscura fetch <URL> --dump html --quiet --timeout <초>`: `browser.open`에서 DOM HTML을 받아 제목·본문·링크를 추출합니다(본문은 8000자, 링크는 50개 상한).
  - `obscura fetch <URL> --eval "<document.querySelector JS>" --quiet --timeout <초>`: `browser.extract(selector=...)`에서 CSS 선택자 요소의 텍스트를 읽습니다. v0.3.0에서 `--eval` 단독 출력은 평가값만 나온다는 점을 실제 확인했습니다(`--selector`는 요소를 기다리는 용도로만 동작하므로 선택자 텍스트 추출에는 사용하지 않음).
  - `obscura fetch <URL> --screenshot <FILE> --quiet --timeout <초>`: `browser.screenshot`에서 PNG를 저장합니다. 실제 Windows/Linux 배포판의 기본 렌더 빌드에서 동작을 확인했습니다.
  - 이 외에 `obscura serve --port 9222`(CDP WebSocket 서버)가 존재하지만, v1.12.0은 아직 CDP 세션을 연결하지 않습니다.
- **드라이버 자동 선택 순서**: `config.tools.browser_backend`(`auto` / `obscura` / `playwright` / `stdlib`)
  - `auto`(기본): `ObscuraBrowserDriver` → `PlaywrightBrowserDriver` → `StdlibReadOnlyDriver`.
  - `obscura`: 명시 선택. 바이너리가 없으면 자동으로 다른 백엔드로 바꾸지 않고 `browser.open`에서 설치 안내를 돌려줍니다(`browser.status`로 원인 확인 가능).
  - `playwright`: 기존 Playwright 어댑터.
  - `stdlib`: 표준 라이브러리 읽기 전용 폴백.
- **`find_obscura_binary()` 탐지 순서**: `config.tools.obscura_path` → `base_dir/tools/obscura/obscura.exe` → `PATH`의 `obscura`(비-Windows는 `tools/obscura/obscura`도 보조 확인).
- **`browser.status` 읽기 전용 액션 추가**: 현재 활성 백엔드(`obscura`/`playwright`/`stdlib`), 설정값, Obscura 바이너리 경로·버전 탐지 여부·기대 버전(`0.3.0`) 일치 여부를 반환합니다. CLI `aki-agent browser status`로도 같은 JSON을 확인할 수 있습니다.
- **`click` / `type`**: 기존 `high_risk` + 승인 게이트(`ApprovalQueue`·`RiskPolicy`) + `browser.type` 민감 필드 차단을 **그대로** 통과합니다. Obscura CLI 읽기 전용 모드에서는 실제 상호작용을 수행하지 않고 명확한 한국어 안내(`status="obscura_interaction_unsupported"`)를 반환합니다. 자동 클릭·입력 0건.

### 2) 보안·서브프로세스 안전
- **SSRF 1차 차단**: `ObscuraBrowserDriver.open()`은 Obscura 프로세스를 실행하기 전에 `UrlGuard.validate()`로 스킴(`http`/`https`만)·`localhost`·`127.0.0.1`·`169.254.169.254`·사설 IP·위험 DNS 결과를 차단합니다. 차단 시 **Obscura 프로세스 실행 0건**입니다.
- **실행 안전**: `shell=False` 리스트 인자만 사용, Windows `CREATE_NO_WINDOW`, 타임아웃 강제(CLI `--timeout`보다 5초 여유 있게 서브프로세스 종료), `scrubbed_env()` 기반 환경변수 세척.
- **사설망·프록시 우회 차단**: 자식 프로세스 환경에서 `OBSCURA_ALLOW_PRIVATE_NETWORK`, 모든 `OBSCURA_*`(프록시·CDP 토큰·저장소 등), `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`/`NO_PROXY`를 제거하고 `--allow-private-network` 플래그를 절대 넘기지 않습니다.
- **출력 상한**: stdout 원문 16KB, 본문 8000자, 링크 50개. 비정상 종료(exit≠0)·타임아웃·실행 파일 누락은 크래시 없이 한국어 오류로 반환합니다.
- **스크린샷 경로 탈출 차단**: 드라이버 자체가 `outputs/browser/` 바로 아래 `.png`만 허용합니다(`..`, 하위 폴더, 절대 외부 경로 차단).
- **73MB Obscura 바이너리는 `aki-agent.zip`·`AkiAgent.exe`에 미번들(번들하지 않음)입니다.** `AkiAgent.spec`에는 새 파이썬 모듈만 hidden import로 추가했고, `.gitignore`에 `tools/obscura/`를 추가했습니다.

### 3) 수동 설치 헬퍼 — `aki_agent/obscura_installer.py` + `scripts/install_obscura.py` + CLI `install-obscura`
- **자동 실행 없음**: 사용자가 직접 `run.bat install-obscura`(CLI `aki-agent install-obscura`) 또는 `python scripts/install_obscura.py`를 실행할 때만 공식 GitHub `h4ckf0r0day/obscura` `v0.3.0`에서 아래 파일을 내려받습니다.
  - `obscura-x86_64-windows.zip` (`73,233,076 bytes`, SHA-256 `953de759aef7839876a03423cd905d64ad79a334be28bce4bc1cec642acea579`)
  - `SHA256SUMS` (`2,172 bytes`)
- **SHA-256 검증 통과 시에만** `tools/obscura/`에 압축 해제합니다. `SHA256SUMS`의 해시·v0.3.0 공식 고정 해시·실제 다운로드 파일 해시가 일치하지 않으면 **압축 해제 0건**으로 실패 폐쇄합니다.
- **Zip Slip·심볼릭 링크·zip bomb 방지**: `..`·절대 경로·드라이브 경로·심볼릭 링크·암호화 항목·과도한 팽창(300MB/200개 상한)을 차단하고, 필수 `obscura.exe`가 없으면 설치하지 않습니다.
- 실제 v0.3.0 Windows zip 구성(확인): `obscura.exe`, `obscura-worker.exe`, `vcruntime140.dll`, `vcruntime140_1.dll` (총 4개, 약 154.6MB 압축 해제).

### 4) 설정·문서·버전
- `config/agent.example.json` `tools`: `browser_backend: "auto"`, `obscura_path: ""` 추가, 버전 `1.12.0`.
- `aki_agent/config.py`: `tools.browser_backend` 값 검증(`auto/obscura/playwright/stdlib`), `tools.obscura_path` 문자열 검증.
- `aki_agent/__init__.py`: `__version__ = "1.12.0"`.
- `CHANGELOG_v1.12.0.md`, `README.md` 업데이트(**Obscura 원작자 `h4ckf0r0day/obscura` · Apache License 2.0 출처 고지** 포함).
- `tests/test_v1120_obscura_driver.py` 신규 + 기존 버전 계약 테스트 `1.12.0` 갱신.

## 사용 방법
```powershell
# 1) 원할 때만 수동 설치(자동 다운로드 없음) — 공식 v0.3.0 zip + SHA256SUMS SHA-256 검증
run.bat install-obscura
# 또는
python scripts/install_obscura.py

# 2) 탐지 상태 확인
run.bat browser status

# 3) (선택) 특정 경로 지정
run.bat install-obscura --dest C:\aki-agent\tools\obscura
```

위 명령은 내부적으로 `aki-agent install-obscura` / `aki-agent browser status` CLI 서브커맨드와 같습니다.

`tools.browser_backend`를 `"auto"`로 두면 `tools/obscura/obscura.exe`가 있을 때 자동으로 Obscura를 먼저 씁니다. 없으면 기존 Playwright → 표준 라이브러리 폴백 순서로 동작합니다.

## 한계 (솔직히)
- Obscura CLI는 **읽기 전용** 어댑터입니다. `browser.click`·`browser.type`은 승인 게이트를 거친 뒤에도 CLI만으로는 세션을 유지할 수 없어 미지원 안내를 반환합니다. 상호작용이 필요하면 `browser_backend="playwright"` 또는 추후 Obscura CDP(`serve`) 연동이 필요합니다.
- Obscura CLI는 HTTP 상태 코드·최종 리다이렉트 URL을 별도로 출력하지 않아 `browser.open` 결과의 `status`는 `null`이고 `redirects`는 빈 목록입니다. 요청 URL은 `UrlGuard`로 사전 차단하고, Obscura 자체도 기본 SSRF 가드(사설 IP 차단)를 켜므로 이중 방어합니다.
- `browser.screenshot`의 `full_page=true`는 Obscura v0.3.0 CLI에 전체 페이지 캡처 플래그가 없어 뷰포트만 저장하고 `note`로 알립니다. `-no-render` 빌드를 설치하면 `--screenshot`이 실패합니다(공식 기본 렌더 빌드를 설치하세요).
- Linux/Windows 공식 v0.3.0 바이너리로 실제 `--version`, `fetch --dump html/text/links`, `--eval`, `--screenshot`, 사설 IP 차단을 확인했지만, Windows 11 실기기에서 `AkiAgent.exe` + `tools/obscura/obscura.exe` 조합과 `install-obscura` 대용량 다운로드는 실기기 확인이 필요합니다.
- v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 버튼은 부활시키지 않았습니다. 무거운 pip 패키지 추가 없음.

## 출처·라이선스
- **Obscura** — `h4ckf0r0day/obscura` (https://github.com/h4ckf0r0day/obscura), **Apache License 2.0**.
- 이 저장소는 Obscura 바이너리를 재배포·번들하지 않으며, 사용자가 공식 GitHub 릴리스에서 직접 내려받아 SHA-256 검증 후 별도로 설치합니다.
