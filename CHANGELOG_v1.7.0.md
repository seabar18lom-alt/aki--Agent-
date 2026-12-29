# aki-agent v1.7.0 변경 사항 (2026-12-29)

하연님이 2026-12-29 22:27 KST에 `aki-agent v1.7.0` 범위로 **「🗓️ 기억 · 리마인더 · 스케줄러 (추천)」**를 선택해 구현했습니다.
`v1.2.0` **보이스 전용 규칙은 그대로 유지**합니다 — 텍스트 대화창과 `대화창 열기` 버튼은 부활하지 않았습니다.
오픈울트론 원본 코드는 복사하지 않은 자체 클린 구현이며, 무거운 외부 패키지는 추가하지 않았습니다(표준 라이브러리 `sqlite3`만 사용).

## 1) 장기 기억 저장소 — `aki_agent/memory_store.py`

- 로컬 SQLite 한 파일(`data/aki_memory.db` 기본, `config.memory.db_path`로 변경, 테스트는 임시 경로 주입)에
  **사실(`fact`) · 선호(`preference`) · 메모(`note`)** 를 저장·검색·목록·삭제합니다:
  `MemoryStore.remember`, `search`, `list_recent`, `forget`(+`get`, `count`, `stats`).
- **민감정보 보호(실패 폐쇄)**: 비밀번호·API 키(`sk-`, `AIza`, `ghp_`, `xox`, `AKIA`, `ya29`, Bearer)·
  주민등록번호·카드번호·OTP·계좌번호·비밀키 블록 패턴이 감지되면 `SensitiveMemoryError`로 **저장을 거부**합니다.
  오류 메시지에 저장하려던 원문을 다시 싣지 않습니다.
- **한국어/영어 키워드 검색**: `LIKE`(이스케이프) 후보 조회 + 토큰 점수(구문 일치 4점·내용 토큰 2점·태그 1.5점·정확 일치 8점)로
  정렬합니다. 임베딩·torch는 쓰지 않습니다. 한국어 조사가 붙은 질의는 조사를 뗀 어간도 함께 찾습니다.
- **중복/상한**: 같은 정규화 내용은 새 행을 쌓지 않고 `updated_at`만 갱신(태그는 합침)합니다.
  `max_entries`(기본 500) 상한을 넘으면 가장 오래 갱신되지 않은 기억부터 정리합니다.
- **`format_memory_context(query, limit=3)`**: 질문과 관련된 기억을 최대 3개·기본 400자 이내로 잘라
  `[저장된 기억]` 시스템 문맥 문자열로 만듭니다. 관련 기억이 없으면 빈 문자열이라 프롬프트가 커지지 않습니다.
  `Brain._build_messages`가 대화 요약 다음에 이 문맥을 짧게 주입합니다.

## 2) 리마인더 · 스케줄러 — `aki_agent/reminder_scheduler.py`

- 로컬 SQLite(`data/aki_reminders.db` 기본)에 **1회성(`once`) · 매일(`daily`) · 매주(`weekly`)** 리마인더를
  저장하고 `add`, `list_pending`, `cancel`, `mark_fired`, `check_due`로 관리합니다.
- **시각 파싱 보조**(`parse_reminder_when`, `parse_when`):
  - 상대: `10분 뒤`, `1시간 30분 뒤`, `in 10 minutes`, `30 minutes later`
  - 절대: ISO(`2026-12-31 09:00`, `2026-12-31T09:00:00+09:00`), `오늘/내일/모레 + 시각`, `오전/오후/아침/밤`,
    `tomorrow 09:00`, `오늘 기준 시각만`(아직 안 지났을 때만)
  - 반복: `매일 07:00`, `매일 아침 7시`, `daily at 07:00`, `매주 월요일 09:00`, `every monday 09:00`
  - **과거 시각·모호한 표현(예: 날짜만, `매일`만, `내일`만)·잘못된 시각(25시, 오후 15시)은 `ReminderTimeError`로 명확히 거부**합니다.
- **백그라운드 데몬 폴러**: 기본 20초 주기(`config.reminders.poll_interval_sec`, 0.05~3600), `start()`/`stop()`이 안전하고
  `stop()`은 스레드를 `join`해 정리합니다. 도래한 리마인더는 `on_reminder_due(reminder)` 콜백으로 발화하며,
  콜백 예외 하나가 나도 폴러는 죽지 않습니다.
- **반복 리마인더**: 발화 뒤 **발화 시각 이후의 다음 회차**로 예약을 옮깁니다(PC가 꺼져 있던 동안 놓친 회차를 몰아 발화하지 않음).
  `once`는 발화 후 `done`으로 완료됩니다.
- **상태 스냅샷**: `status_snapshot()`은 **대기 건수·다음 예정 시각만** 돌려주고 리마인더 원문(`text`)은 넣지 않습니다.

## 3) 트레이 연동 — `TrayController`

- 리마인더 발화 시 `_on_reminder_due`가 ① **트레이 알림**(`reminder_notify_hook` → `bridge.notify`, 실 메인에서 연결)
  ② **선택적 TTS**(`config.reminders.speak` 기본 true + `voice.enabled`일 때, 폴러를 막지 않도록 별도 스레드)
  ③ **`AppearanceBridge` `talking`/`happy` 짧은 신호(3000ms)** 를 보냅니다.
- `TrayController.__init__`에 `memory_store`·`reminder_scheduler` 주입 인자를 추가했고, 설정(`memory`·`reminders`)으로
  지연 생성합니다(`memory_store_instance()`, `reminder_scheduler_instance()`). 트레이 시작 시
  `start_reminder_scheduler()`, 종료 시 `shutdown()`이 `stop_reminder_scheduler()`로 스레드를 정리합니다.
- `_default_brain`이 `MemoryStore`·`ReminderScheduler`를 도구 레지스트리와 `Brain`에 연결합니다.

## 4) 말로 쓰는 도구 6종 — `ToolRegistry` & `tool_loop` 자동 등록

| 도구 | 위험등급 | RiskPolicy | 설명 |
|---|---|---|---|
| `memory.save` | `local_write` | 자동 허용 | 사실·선호·메모 저장(민감정보는 저장 거부) |
| `memory.search` | `read_only` | 자동 허용 | 키워드 검색 |
| `memory.forget` | `high_risk` | **승인 필요**(`destructive`) | 기억 삭제 |
| `reminder.add` | `local_write` | 자동 허용 | `when` 자연어/ISO로 리마인더 예약 |
| `reminder.list` | `read_only` | 자동 허용 | 대기 중 리마인더 목록 |
| `reminder.cancel` | `high_risk` | **승인 필요**(`destructive`) | 리마인더 취소(삭제) |

- `memory.forget`·`reminder.cancel`은 삭제이므로 `RiskPolicy`가 자동 실행하지 않고 `approval_required`로 멈춰
  `ApprovalQueue`에 `tool_call` 승인 요청을 남깁니다(자동 실행 0건).
- `build_assistant_tool_registry(memory_store=..., reminder_scheduler=...)`가 `TrayController._default_brain`에서 자동으로
  이 도구들을 등록해 `Brain.chat` tool-call 루프에서 말로 바로 호출됩니다.
- `memory.save`에 민감정보가 들어오면 저장되지 않고 오류가 도구 결과로 LLM에 전달됩니다.

## 5) 원격 우체통 읽기 전용 `reminder.status` — `aki_agent/job_watcher.py`

- 화이트리스트 12번째 action `reminder.status` 추가(상태를 바꾸지 않는 읽기 전용 진단).
- 응답은 `available`·`enabled`·`running`·`pending_count`·`next_due_at`·`next_due_at_epoch`·`next_due_ko`만 담습니다.
  **리마인더 원문·민감 내용은 응답에 절대 포함하지 않습니다**(공급자 스냅샷에 원문이 섞여 와도 버림).
- 공급자 없음·예외·금지 페이로드는 기존 `wake.status`·`pilot.status`와 같은 방식으로 안전 처리됩니다.

## 6) 설정 · 버전 · 패키징 · 테스트 · 한계

- 버전: `aki_agent/__init__.py` `__version__ = "1.7.0"`, `config/agent.example.json` `version: "1.7.0"`.
- 새 설정 섹션(기본 켜짐, 기존 `agent.json`은 병합 로드로 호환):
  - `memory`: `enabled: true`, `db_path: "data/aki_memory.db"`, `max_entries: 500`, `max_content_chars: 500`, `context_limit: 3`
  - `reminders`: `enabled: true`, `db_path: "data/aki_reminders.db"`, `poll_interval_sec: 20`, `max_pending: 100`, `speak: true`
  - `config.validate_config`가 `enabled`·`max_entries`·`context_limit`·`poll_interval_sec`·`max_pending`·`speak`의
    타입·범위를 검증합니다.
- `AkiAgent.spec` hiddenimports에 `aki_agent.memory_store`, `aki_agent.reminder_scheduler` 추가.
  `requirements.txt` 변경 없음(무거운 패키지 추가 없음). `.gitignore`에 런타임 DB `data/` 추가.
- 수정/추가 파일:
  - 신규: `aki_agent/memory_store.py`, `aki_agent/reminder_scheduler.py`, `CHANGELOG_v1.7.0.md`, `tests/test_v170_memory_reminders.py`
  - 수정: `aki_agent/tool_loop.py`, `aki_agent/brain.py`, `aki_agent/tray_app.py`, `aki_agent/job_watcher.py`, `aki_agent/config.py`,
    `aki_agent/__init__.py`, `config/agent.example.json`, `AkiAgent.spec`, `README.md`, `.gitignore`, 기존 버전 계약 테스트들(1.7.0으로 갱신)
- 신규 테스트 `tests/test_v170_memory_reminders.py`:
  기억 저장·검색·목록·삭제·중복·상한·재시작 영속성, 민감정보(비밀번호/API 키/주민번호/카드번호/OTP/계좌번호) 저장 거부,
  `format_memory_context` 관련성 정렬·길이 제한, 리마인더 `once`/`daily`/`weekly` 생성·취소·완료·도래 발화(주입 시계)·
  과거/모호/잘못된 시각 거부, 반복 회차 이동·놓친 회차 몰아 발화 없음, 스케줄러 스레드 정상 정지·재시작·콜백 예외 복구,
  `tool_loop`에서 LLM이 `memory.save`·`memory.search`·`reminder.add`·`reminder.list`를 호출하고 한국어 답을 내는 종단 테스트,
  삭제 도구 승인 대기(자동 실행 0건), `TrayController` 배선·발화 알림/TTS/`AppearanceBridge` 신호,
  원격 우체통 `reminder.status` 원문 비노출, `v1.2.0` 보이스 전용 회귀 없음.
- **임시/한계 공개**:
  1. 실제 Ollama 모델(`qwen2.5:7b` 등)이 "기억해 줘"·"10분 뒤 알려줘" 같은 말에서 도구를 스스로 고르는 품질과
     Windows 실기기에서의 트레이 알림·TTS·`AppearanceBridge` 파일 브리지 동작은 자동 테스트(Linux·모의 클라이언트·주입 시계)로
     검증할 수 없어 실기기 확인이 필요합니다. 모델이 tool-call을 지원하지 않으면 기존 일반 채팅으로 조용히 폴백합니다.
  2. 시각 파서는 흔한 한국어/영어 표현만 다룹니다. 음력·"다음 주 화요일"·"매월 1일"·시간대 지정이 아닌 서머타임 등은
     해석하지 않고 `ReminderTimeError`로 거부합니다(추측하지 않음).
  3. 장기 기억은 SQLite 단일 파일 평문 저장입니다(로컬 사용자 폴더 기준). 민감정보 패턴은 정규식 기반이라
     패턴에 없는 형태의 비밀은 걸러지지 않을 수 있습니다.
  4. `memory.forget`·`reminder.cancel` 승인 후 실행은 기존 v1.6.0 `ApprovalQueue`(`pending_actions.json`) 수준이며,
     트레이에 별도 승인 버튼 UI는 추가하지 않았습니다.
  5. 리마인더는 PC/트레이 앱이 켜져 있을 때만 발화합니다(앱이 꺼져 있던 동안 지난 `once` 알림은 다음 시작 뒤 첫 폴링에서 한 번 발화하고,
     반복 알림은 놓친 회차를 건너뛰고 다음 회차부터 발화합니다).
