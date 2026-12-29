# aki-agent v1.10.0 변경 사항 (2026-12-29)

하연님이 2026-12-29 23:22 KST에 **`aki-agent v1.10.0` (트레이 승인 UI + 원격 승인/거부 + 승인 후 실행 연결)** 개발을 승인했습니다.
v1.9.0 실기기에서 `shell.exec`이 `approval_required`로 멈추며 남긴 **승인 번호(`0f0d454c42`)** 를 실제로 **승인/거부하고 실행까지 이어 가는 UI와 원격 경로**를 구현했습니다.
`v1.2.0` **보이스 전용 규칙은 그대로 유지**합니다 — 승인 확인 창은 **버튼 전용 다이얼로그**이며 텍스트 입력칸·대화창이 아닙니다.
오픈울트론 원본 코드는 복사하지 않았고, **무거운 패키지를 추가하지 않았습니다**(표준 라이브러리만).

## 1) 승인 대기 통합 실행기 — `aki_agent/approval_runner.py` (신규)

- **`ApprovalRunner(approval_queue, *, memory_store, reminder_scheduler, shell_executor, browser_controller, pilot_engine, extra_handlers, config, base_dir)`**
  - `ApprovalQueue`(`pending_actions.json`)에 쌓인 대기 항목을 **승인 후 실제 핸들러로 실행**하는 통합 디스패처입니다.
  - 지원 kind(`resolve_action_kind`가 `tool_call`이면 실제 도구 이름을 꺼냄):
    - `shell.exec` → `ShellExecutor.execute_approved()`(재앙급 재검사 후 `run_exec`)
    - `browser.click` / `browser.type` → `BrowserController.execute_approved()`(민감 필드 재검사 후 실행)
    - `memory.forget` → `MemoryStore.forget(memory_id, query=...)`
    - `reminder.cancel` → `ReminderScheduler.cancel(reminder_id)`
    - `pilot_action` → `PilotEngine.execute_approved(action_id)`(기존 Pilot 안전 가드 유지)
    - `extra_handlers`로 주입한 레거시 action_type(선택)
  - `list_pending()` — 대기 항목 요약(`action_id`·`kind`/`kind_label`·`summary`·`detail`·`reason`·`risk_level`·`created_at`). 민감 패턴은 `redact_sensitive_text()`로 가리고, `browser.type` 입력값 원문은 **목록·결과 어디에도 남기지 않습니다**(`입력 텍스트 N자(내용 숨김)`).
  - `decide(action_id, decision)` — `approve`/`reject` 화이트리스트. `reject`는 상태를 `rejected`로 기록하고 **실행 호출 0건**, `approve`는 사전 검사 → `queue.approve` → 실행 → `executed` 기록까지 한 번에 처리합니다.
  - `execute_pending_action(action_id)`(모듈 함수 + 메서드) — 이미 `approved`인 항목을 실행 직전 **2차 재검사** 후 디스패치합니다.
- **재앙급 명령·민감 필드 이중 재검증(승인으로 우회 불가)**
  - `shell.exec`: `detect_catastrophic()`(`format`·`diskpart`·`bcdedit`·`del /s`·`rmdir /s`·`Remove-Item -Recurse -Force`·`reg delete`·`cipher /w`·`shutdown`·`mkfs`·`dd of=/dev` 등)와 `ShellExecutor.validate_exec_command()`를 **승인 전 1차 + 실행 직전 2차(+ `run_exec` 내부 3차)** 로 거칩니다. 차단되면 항목을 `rejected`(`execution_result.blocked=true`, `error_code="catastrophic_command"` 등)로 확정하고 실행 0건입니다.
  - `browser.type`: `sensitive_match()` 정적 검사(selector·label·placeholder·name·autocomplete 등)를 승인 전에, 실행 시 `BrowserController.execute_approved`가 민감 필드·실제 DOM 속성(`inspect_field`)까지 다시 검사합니다. 비밀번호·PIN·CVC·카드·OTP·주민번호·계좌번호·시크릿 필드는 **원격 승인으로라도 무조건 차단**됩니다.
- **중복 실행 방지**: `pending`이 아닌 항목(`executed`/`rejected`/`failed`/`approved`)의 승인·거부는 `error_code="already_processed"`(또는 `not_pending`)로 안전하게 거부합니다. `ApprovalRunner` 내부 잠금으로 동시 승인 요청을 직렬화합니다.
- **`ApprovalQueue` 확장 (`aki_agent/approval.py`)**: `block(action_id, code, message)`(안전 차단을 `rejected`로 확정 기록) · `mark_failed(action_id, message, code)`(준비 단계 실패를 `failed`로 확정 기록).
- 결과 dict는 `ok`·`action_id`·`kind`·`decision`·`status`·`executed`·`blocked`·`error_code`·`error`·`summary`·`detail`·`reason`·`result`·`result_text`를 돌려주며, 모든 문자열은 민감 패턴 마스킹 + 길이 상한(`MAX_RESULT_STR_CHARS=1200` 등)이 적용됩니다.

## 2) 트레이 승인 대기 메뉴 & 다크 카드 다이얼로그 — `aki_agent/tray_app.py`

- 트레이 메뉴에 **`⏳ 승인 대기 (N건)`** 항목 추가 — 메뉴를 열 때마다(`aboutToShow` → `_refresh_status_views`) 대기 건수가 자동 반영됩니다(`TrayController.pending_approval_count()`, `approval_menu_label()`).
- 클릭하면 **`create_approval_dialog(controller)`** 다크 카드 다이얼로그(모달)가 열립니다:
  - 항목마다 카드 1장: **종류 · 승인 번호**, **요약**, **실행 대상**(명령/선택자), **위험 사유**, **생성 시각**.
  - 카드 하단 버튼 2개: **`✅ 승인 및 실행`** / **`❌ 거부`** — **텍스트 입력칸·대화창 없음**(v1.2.0 보이스 전용 규칙 유지).
  - 결정은 워커 스레드(`controller.decide_approval(action_id, decision, source="tray")`)에서 실행되고 Qt Signal로 GUI 스레드에 돌아와 상단 배너(`✅ 승인 및 실행 완료` / `❌ 거부됨` / `⛔ 차단됨` / `⚠️ 처리하지 못했어요`)와 카드 목록을 갱신합니다.
  - 대기 항목이 없으면 `승인 대기 중인 항목이 없어요.` 안내를 보여 줍니다.
- **`TrayController` 추가 메서드**: `approval_runner_instance()`(지연 생성), `pending_approval_count()`, `list_pending_approvals()`, `approval_menu_label()`, `decide_approval()`, `_notify_approval_outcome()`.
- 실행 결과는 **트레이 알림**(`approval_notify_hook` → `bridge.notify` → `tray.showMessage`)과 **짧은 `AppearanceBridge` 상태**(성공 `talking`/`happy` 2500ms, 차단·실패 `idle`/`sad` 2500ms)로 표시합니다.
- `start_remote_services()`가 `JobWatcher`에 `approval_list_provider=self.list_pending_approvals`, `approval_decider=self.decide_approval`을 연결합니다(원격 승인도 같은 트레이 알림·외형 신호를 냅니다).

## 3) 원격 우체통 승인 액션 — `aki_agent/job_watcher.py` (`ALLOWED_ACTIONS` 12 → 14개)

- **`approval.list`** (읽기 전용): `{action, available, count, items:[{action_id, kind, kind_label, summary, detail, reason, risk_level, created_at}], timestamp}`.
  - 요약·대상·사유는 `redact_sensitive_text()`로 민감값 마스킹 후 300자 상한, 최대 50건. 상태를 바꾸지 않습니다.
- **`approval.decide`**: 페이로드 `{"action_id": "...", "decision": "approve" | "reject"}`만 허용(그 외 필드는 `invalid_approval_payload`로 거부).
  - `action_id` 필수·형식 검사(`^[A-Za-z0-9._-]{1,64}$`)·존재 확인, `decision` 화이트리스트(`approve`/`reject`).
  - `reject` → 즉시 `rejected`(실행 0건). `approve` → `ApprovalRunner.decide()`로 실제 실행 후 결과 요약 반환.
  - 응답은 `_sanitize_approval_outcome()`이 허용 필드만 추리며 문자열 상한(`_APPROVAL_RESULT_MAX_CHARS=1200`, 목록 20개)과 민감 패턴 마스킹을 다시 적용합니다.
  - 실패·차단·이미 처리된 항목은 각각 `error_code`(`catastrophic_command`·`sensitive_field`·`already_processed`·`not_found`·`invalid_decision` 등)와 함께 작업 기록이 `failed/`로 남습니다.
- 기존 금지 페이로드/URL 가드(`_FORBIDDEN_RULES`, `_validate_job_security`, `_BLOCKED_EXECUTABLES`, `agent.update` URL 검증 등)는 그대로 유지했고, `approval.decide`에는 허용 필드 제한만 추가했습니다.

## 4) 버전 · 문서 · 패키징 · 테스트 · 한계

- 버전: `aki_agent/__init__.py` `__version__ = "1.10.0"`, `config/agent.example.json` `version: "1.10.0"`.
- `AkiAgent.spec` hiddenimports에 `aki_agent.approval_runner` 추가. `requirements.txt` 변경 없음(표준 라이브러리만).
- 수정/추가 파일:
  - 신규: `aki_agent/approval_runner.py`, `CHANGELOG_v1.10.0.md`, `tests/test_v1100_approval_ui_remote.py`
  - 수정: `aki_agent/approval.py`(`block`·`mark_failed`), `aki_agent/job_watcher.py`, `aki_agent/tray_app.py`,
    `aki_agent/__init__.py`, `config/agent.example.json`, `AkiAgent.spec`, `README.md`, 기존 버전 계약 테스트들(1.10.0으로 갱신)
- 신규 테스트 `tests/test_v1100_approval_ui_remote.py`:
  1. 버전/문서/예시 설정/스펙 계약(1.10.0) + `v1.2.0` 보이스 전용 회귀 없음 + 새 의존성 없음
  2. `approval.list` — 빈 큐 정상, 대기 항목 ID·종류·요약·사유·생성 시각, 민감값 마스킹, 상태 변경 없음
  3. `approval.decide` `reject` — 상태 `rejected` · 실행 0건 · 재거부 차단
  4. `approval.decide` `approve` — `shell.exec` · `memory.forget` · `reminder.cancel` · `browser.click` · `browser.type` 정상 실행 + 결과 반환 + 중복 재실행 차단
  5. 재앙급 명령(`format` · `del /s` · `Remove-Item -Recurse -Force`)·민감 필드(`type=password`, `autocomplete=cc-number` 등) → 승인·원격 승인·`execute_pending_action` 모두에서 차단(실행 0건)
  6. `approval.decide` 보안 가드 — action_id 누락/형식 오류/미존재, decision 화이트리스트 밖 값, 추가 필드 주입, 결과 마스킹·상한
  7. `ApprovalRunner` 단위 — `pilot_action` 디스패치·`extra_handlers`·잘못된 상태·결과 문자열 상한
  8. 트레이 — `⏳ 승인 대기 (N건)` 메뉴 문구·건수, `TrayController` 승인/거부 컨트롤러(알림 훅·외형 신호), PySide6 오프스크린 다이얼로그의 카드·버튼(`✅ 승인 및 실행`/`❌ 거부`)·실제 클릭 결정
- **임시/한계 공개**:
  1. 트레이 다이얼로그의 승인 실행은 워커 스레드에서 동기 실행됩니다. `shell.exec`이 최대 60초 걸리면 그동안 카드 버튼이 비활성화되고 상단 배너에 `승인 및 실행 중…`이 표시되지만, 다이얼로그는 응답 없는 상태가 됩니다(별도 취소 버튼 없음).
  2. `approval.decide`는 원격 우체통(`remote_jobs.enabled=true`)과 트레이 `approval_decider` 연결이 모두 있어야 동작합니다. 연결이 없으면 `approval_unavailable`로 실패합니다.
  3. `pilot_action` 실행은 기존 `PilotEngine` 안전 가드(긴급 정지·민감 필드·드라이버 연결 상태)에 그대로 의존하므로, Skydive 미연결 환경에서는 승인해도 실행되지 않고 실패로 기록됩니다.
  4. 레거시 action_type(`youtube_upload`·`cmd_execute`·`file_delete`·`file_overwrite`·`skydive_control`·`youtube_reply_comment`)은 기본 실행기에서 `unsupported_kind`로 차단됩니다. 기존 CLI(`run.bat approvals …`) 경로는 그대로이며, 필요하면 `ApprovalRunner(extra_handlers=...)`로 연결할 수 있습니다.
  5. `approval.list`의 `detail`에는 마스킹된 명령/선택자만 나오고 `browser.type` 입력 원문은 나오지 않습니다. 민감 패턴 정규식에 걸리지 않는 일반 텍스트(예: 검색어)는 `memory.forget`의 `query`에 표시될 수 있습니다.
  6. 실제 Windows 트레이(트레이 아이콘·알림 풍선)와 실기기 스킬 `shell.exec` 승인 흐름은 자동 테스트(Linux 오프스크린·모의 객체)로 검증할 수 없어 실기기 확인이 필요합니다.
