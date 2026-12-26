# aki-agent v0.6.0 변경 사항

## 주요 추가 기능

### 1. Google Drive 동기화 폴더 원격 작업 워처 (`aki_agent/job_watcher.py`)
- `config/agent.json`의 `remote_jobs.remote_jobs_dir` 경로 안 `inbox/*.json`을 폴링합니다(**기본 비활성**: `remote_jobs.enabled: false`, `remote_jobs_dir: ""`).
- **화이트리스트 6종 action만 1회 실행**:
  1. `system.status` — 에이전트·보이스·허용 별칭 상태 조회
  2. `system.shutdown` — **`require_confirm: true` 필수** (미지정·`false` 시 실행 거부)
  3. `agent.say` — 아키 음성 합성·재생
  4. `app.launch` — 설정의 `allowed_apps`에 사전 등록된 별칭만 실행 (셸/스크립트 실행기 `cmd.exe`, `powershell.exe` 등 차단)
  5. `git.pull_and_build` — 설정의 `allowed_repos`에 사전 등록된 로컬 Git 저장소만 `git pull --ff-only` 및 사전 정의된 빌드 명령 실행
  6. `skydive.task` — 로컬 루프백(`http://127.0.0.1:8766`) 경유만 허용 (외부 호스트 차단)
- **절대 거부 정책**: 임의 `cmd`/`powershell`/`exec` 실행, 결제/송금, 영구 삭제/포맷, 비밀번호·API 키·토큰 열람 요청은 즉시 거부하여 `failed/`로 이동합니다.
- **중복 실행 방지 및 감사 기록**: `processed_ids.json`으로 `request_id` 1회 실행을 보장하며, 완료/실패 결과를 각각 `done/` 또는 `failed/` JSON 파일로 원자 기록합니다. 잘못된 JSON 파일도 `failed/`로 안전하게 이동합니다.

### 2. 폰용 경량 PWA 리모컨 (`aki_agent/remote_api.py` + `web/`)
- 추가 외부 패키지 없이 Python 표준 라이브러리(`ThreadingHTTPServer`)로 동작하는 경량 HTTP 서버와 모바일 최적화 PWA(`web/index.html`, `app.js`, `styles.css`, `manifest.webmanifest`, `sw.js`, `icon.svg`)를 추가했습니다.
- **엄격한 네트워크 바인딩**: 기본값은 `127.0.0.1`이며, 설정으로 Tailscale IP(`100.64.0.0/10` 또는 `fd7a:115c:a1e0::/48`)만 추가 허용합니다. **`0.0.0.0`, `::`, 일반 LAN/공인 IP는 설정 검증 및 서버 기동 단계에서 모두 거부합니다.**
- **공유 토큰 헤더 인증 필수**: 모든 `/api/*` 요청은 `X-Aki-Token` 또는 `Authorization: Bearer <token>` 헤더가 필요하며, 토큰 누락·불일치·미설정 시 `401 Unauthorized`를 반환합니다. 토큰은 설정 파일이 아닌 환경 변수(`AKI_REMOTE_TOKEN`)로만 주입합니다.
- **엔드포인트**:
  - `GET /api/status` — 에이전트·보이스·원격 워처 상태 조회
  - `POST /api/chat` & `GET /api/audio/<filename>` — 아키 대화 및 생성된 음성 파일 인증 스트리밍 재생
  - `POST /api/remote/action` — `JobWatcher`와 동일한 화이트리스트/중복 방지 엔진으로 허용 원격 버튼 실행
  - `GET /api/jobs` — 최근 `done/`·`failed/` 작업 실행 로그 조회

### 3. CLI / 트레이 / 패키징 연동
- CLI 서브커맨드 추가: `aki-agent remote-api`, `aki-agent watch-jobs [--once]`
- `TrayController`가 `remote_jobs.enabled` / `remote_api.enabled`가 켜진 경우 시작 시 자동 연동하고 종료 시 안전하게 정리합니다.
- `AkiAgent.spec`에 `web/` 정적 PWA 리소스와 `aki_agent.job_watcher`, `aki_agent.remote_api`를 포함했습니다.

## 실기기 미확인 항목 (솔직 공지)
- Windows 11 실기기에서의 Google Drive 데스크톱 동기화 폴더 충돌 동작, Tailscale 가상 NIC 바인딩, iOS/Android 브라우저에서의 홈 화면 추가(PWA 설치) 및 백그라운드 오디오 재생은 클라우드 CI 환경에서 직접 테스트하지 못했습니다.
- 본 릴리스는 자동화 단위 테스트(화이트리스트 차단, 중복 ID 차단, 잘못된 JSON, 토큰 401, `0.0.0.0` 거부, 전체 기존 테스트) 및 GitHub Actions Windows PyInstaller `.exe` 빌드로 검증했습니다.
