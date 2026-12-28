# aki-agent v0.9.0 변경 사항 (2026-12-28)

하연님이 승인한 순서대로 **원격 자유 명령 연결**을 구현했습니다. 기존 화이트리스트 6종 액션은 그대로 유지하면서, Google Drive 우체통(`04_원격-작업-요청`)으로 `담당: 아키` 자유 요청을 받아 **로컬 Ollama(`qwen2.5:7b`)** 중심의 하이브리드 두뇌와 Skydive PC 제어로 처리하고 결과를 돌려줍니다. Gemini API가 503/일일 쿼터 초과(429)로 실패해도 자동으로 로컬 Ollama로 폴백합니다.

## 1) 원격 자유 작업 `agent.task` (`aki_agent/remote_task.py` + `aki_agent/job_watcher.py`)
- **JSON 자유 작업**: `inbox/*.json`에 아래 어느 형식이든 올리면 1회 처리합니다.
  - `{"request_id": "req-...", "action": "agent.task", "payload": {"prompt": "...", "title": "..."}}`
  - `action` 없이 최상위 또는 `params`/`payload`에 `prompt`만 있어도 `agent.task`로 인식합니다.
  - 기존 `README-작업요청-규격.md` 예시의 `params` 키도 `payload`와 동일하게 호환합니다(기존 6종 액션 포함).
- **Markdown 우체통**: `inbox/*.md` 상단 헤더(또는 `---` frontmatter)에 `담당: 아키` 또는 `target: aki`(예: `@aki`, `아키(메타 뮤즈)`)가 있으면 가져갑니다.
  - `담당: 제미나이` 등 다른 담당 파일과 담당 표기가 없는 파일(README 등)은 **건드리지 않고 inbox에 그대로 둡니다**.
  - `request_id`가 있으면 그대로 사용하고, 없으면 파일 내용 해시로 결정적 ID(`md-<16자리 내용해시>`)를 만들어 재시작·파일 복제·재동기화에도 중복 실행을 막습니다.
  - 처리한 `.md` 원본은 `done/` 또는 `failed/`에 `*_request.md`로 이동 보관하고, inbox에서는 치웁니다.
- **두뇌 경로**: 기존 `brain.py` 하이브리드 라우팅을 그대로 탑니다.
  - 평소 요청 → 로컬 Ollama(`qwen2.5:7b`) 우선.
  - 복합 요청 → Gemini API(OpenAI 호환) 시도 → **HTTP 503 · 429(쿼터 초과) · 타임아웃 · 연결 실패 시 로그 경고 후 로컬 Ollama로 자동 폴백**(`used_fallback=true`, `routing_reason=api_failed_local_fallback:*`).
  - API 키가 없거나, 일일 비용 상한 초과거나, 민감 정보 패턴이 감지되면 외부 API를 쓰지 않고 로컬에서 처리합니다.
- **Skydive PC 제어**: `brain.py`가 PC/UI 조작 의도(스크린샷·창 목록·열기·검색·입력·클릭)를 감지하면 기존 `skydive.py`(`SkydiveBridge`)로 넘기고, 실제 동작·승인 대기 내역을 `tool_calls`에 기록합니다.
- **구조화 결과**: `done/` 또는 `failed/`의 기존 작업 기록 JSON과 함께, `remote_jobs_dir/results/`에 아래를 원자 기록합니다.
  - `<request_id>_<시각>.json`: `status`(`ok`/`failed`), `started_at`/`finished_at`, `brain`(`ollama`/`gemini_fallback`/`skydive`), `provider`, `model`, `used_fallback`, `escalated`, `routing_reason`, `tool_calls`, `needs_approval`/`approval_action_id`, `response`, `stdout`, `error_code`, `error`, `prompt`(가림 처리).
  - `<request_id>_<시각>.md`: 사람이 바로 읽는 결과 요약(상태·처리 뇌·도구 호출·응답·요청 원문).
- **중복 실행 방지**: 기존 `processed_ids.json`에 JSON·Markdown 모두 `request_id`를 영속 기록해 재시작·재투입 시 `duplicate_request_id`로 `failed/` 처리합니다.

## 2) 안전 가드 유지·강화
- 기존 6종 액션과 `agent.task` 모두에 임의 셸(`cmd`, `powershell`, `pwsh`, `bash`, `exec`, `eval` 등 — `cmd로`, `powershell에서` 같은 한국어 조사 결합도 차단), 결제·송금·이체·환불, 영구/파일/폴더 삭제·포맷·휴지통 비우기, 비밀번호·토큰·API 키·민감 파일(`.env`, `token.json`, `client_secrets*.json`, `agent.json`, `persona.aki.json`, `*.key`, `*.pem`, `id_rsa` 등) 열람 요청을 **한국어 사유와 함께 `failed/`로 즉시 거부**합니다.
- Skydive 민감 키워드(결제·송금·비밀번호·로그인·삭제·구매·주문 등)는 direct 모드에서도 기존 `approval.py` 승인 큐(`skydive_control`)로 보내 실행하지 않고, 결과에 `needs_approval=true`와 승인 ID를 남깁니다.
- 파일 내용을 외부 API로 자동 전송하지 않으며(`file_access.never_send_to_external_api`), 결과 JSON·Markdown·기록 어디에도 API 키·Bearer 토큰·비밀번호·주민/카드번호 모양은 `[REDACTED]`로 가려 기록합니다.
- `remote_jobs.enabled` 기본값은 계속 `false`이며, `remote_jobs_dir`를 지정하고 켜기 전에는 아무것도 폴링하지 않습니다.

## 3) 설정·트레이·진행률
- `config/agent.example.json`: 버전 `0.9.0`, `remote_jobs`에 `allow_markdown_mailbox: true`, `max_prompt_chars: 8000` 기본값 추가(기존 키 유지).
- `config.py`의 `update_remote_jobs_config()` + CLI `remote-jobs --enable --dir "<경로>"` 명령 추가 — `config/agent.json`의 `remote_jobs`만 바꾸고 `voice.gpt_sovits.*`, `file_access.*`, `skydive.*`, `progress.*` 등 기존 사용자 키는 보존합니다. `agent.json`이 없으면 예시를 기초로 새로 만듭니다.
- 트레이 앱(`tray_app.py`)·CLI(`watch-jobs`, `remote-api`)이 `RemoteTaskRunner`(Brain + Skydive 브리지)를 JobWatcher에 연결합니다.
- 원격 작업을 실행하는 동안 기존 `progress.py` 추적기로 트레이 툴팁·미니 카드에 `원격 작업: <제목>` / `단계 2/3 — 아키가 처리 중`을 표시하고 완료/실패를 3초 보여 줍니다. 퍼센트는 지어내지 않습니다.
- `AkiAgent.spec` hiddenimports에 `aki_agent.remote_task` 추가.

## 4) 테스트 · 비개발자 디렉터 검증 요약

- 전체 스위트: `python -m unittest discover -s tests` → **301개 수집, 297개 통과 · 4개 건너뜀**(건너뜀은 이 리눅스 빌드 환경의 Qt 시스템 라이브러리 부재 때문이며 Windows CI에서는 PySide6 설치 후 실행). 신규 `tests/test_v090_remote_freeform.py` 22개 통과 포함.
- 신규 테스트가 확인하는 항목:
  - (a) 기존 6종 화이트리스트 액션 회귀(모의 실행기로 전부 `done`, `params` 호환 포함)
  - (b) `agent.task` JSON 자유 작업 → 모의 로컬 Ollama(`qwen2.5:7b`) 실행, 결과 `.md`/`.json` 생성
  - (c) `inbox/*.md` `담당: 아키`·`target: aki` 가져가기, `담당: 제미나이`·담당 없는 파일 무시
  - (d) Gemini API 503·429(쿼터) 실패 → 로컬 Ollama 자동 폴백, API 성공 시 `gemini_fallback` 라벨
  - (e) 위험·민감 요청 `failed/` 거부, Skydive 민감 키워드 승인 큐 보존, 비밀값 비노출
  - (f) 재시작 후 동일 JSON·Markdown 재투입 중복 차단(내용 해시 ID 포함)
  - (g) `progress.py` busy→done/failed 전이, 결과 파일 필수 필드, Ollama 실패 시 정확한 오류 기록
  - 설정 보존·`remote-jobs` CLI·패키징 메타데이터

### 정상 흐름 5단계
1. `remote-jobs --enable --dir "G:\내 드라이브\AI-공용-작업실\04_원격-작업-요청"` (또는 config 키 직접 설정) 후 아키 트레이 앱 재시작.
2. Drive `inbox/`에 `{"request_id":"...","action":"agent.task","payload":{"prompt":"..."}}` 또는 상단에 `담당: 아키`가 적힌 `.md`를 올림.
3. JobWatcher가 5초 주기로 감지 → 보안 검사 통과 → `processed_ids.json`에 선점 기록 → 진행률 카드 `단계 2/3 — 아키가 처리 중`.
4. 두뇌가 로컬 Ollama(또는 복합 요청 시 Gemini API→실패 시 로컬 폴백)로 응답하고, PC 조작 의도면 Skydive 브리지로 실행/승인 요청.
5. `done/` 기록 + `results/<id>_<시각>.md`·`.json`이 Drive로 동기화되어 폰·다른 AI가 결과를 확인.

### 예외 흐름 5가지
1. **Gemini 503/429 쿼터 초과** → 로컬 Ollama로 자동 폴백(결과에 `brain=ollama`, `used_fallback=true`).
2. **로컬 Ollama 꺼짐/모델 없음** → `failed/`와 `results/`에 정확한 한국어 오류(예: `로컬 Ollama 서버... 연결할 수 없어요`) 기록, 진행률 `실패`.
3. **결제·삭제·셸·비밀번호/민감 파일 요청** → 두뇌 호출 없이 `failed/`로 거부, `results/*.md`에 사유 기록.
4. **Skydive 민감 조작(로그인·구매 등)** → 실행하지 않고 `pending_actions.json` 승인 큐에 넣고 `needs_approval=true`·승인 ID 반환.
5. **같은 `request_id`/같은 내용 재투입(재시작 포함)** → `duplicate_request_id`로 차단하고 원본 응답은 덮어쓰지 않음.

## 알려진 한계 · 실기 확인 필요 (모의 테스트로만 검증한 부분)
- 실제 Windows PC에서 **실제 Ollama `qwen2.5:7b` + 실제 Skydive v0.2.3**의 종단 간 실행(실제 마우스·키보드·화면)은 이 리눅스 빌드 환경에서 확인할 수 없어 모의 HTTP/가짜 Ollama 응답과 가짜 Skydive 클라이언트로 검증했습니다. 첫 실기 확인: 앱 실행 후 `inbox/`에 "안녕 아키, 오늘 뭐 할까?" `agent.task` 1건 → `results/` 응답 확인 → "화면 보여줘"로 Skydive 경로 확인.
- **Google Drive 데스크톱 동기화 지연**: 드라이브 클라이언트가 파일을 로컬 폴더에 내려주기까지 수초~수십초 걸릴 수 있고, 동기화 중 임시 파일이 보일 수 있습니다. 앱은 `.json`/`.md`만 읽고 처리 후 원본을 이동/삭제하므로, 동기화 충돌로 같은 파일이 다시 내려오면 `processed_ids.json`의 중복 차단으로 재실행되지 않습니다.
- 자유 작업의 "PC 조작"은 현재 `skydive.py`가 문장 패턴으로 알아듣는 동작(스크린샷·창 목록·열기·검색·입력·클릭)으로 한정됩니다. 그 외 자유 문장은 LLM의 텍스트 응답만 생성하며, LLM이 임의로 도구를 선택해 실행하지는 않습니다.
- Markdown 헤더 파서는 문서 상단(또는 `---` frontmatter)의 `담당`/`target`/`request_id`/`title` 표기를 읽습니다. 본문 중간에 적힌 담당 표기는 해석하지 않습니다.
- 결과의 `stdout`/`response`는 두뇌·도구가 돌려준 텍스트이며, 임의의 셸 명령 실행 출력을 수집하는 기능은 없습니다(셸 실행은 보안 정책상 거부).
