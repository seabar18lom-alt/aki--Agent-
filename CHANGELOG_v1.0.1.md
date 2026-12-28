# aki-agent v1.0.1 변경 사항 (2026-12-28)

실전 Windows 테스트(`aki-test-005-youtube-ananta`)에서 발견된 멀티스텝 Skydive 에이전트 루프 버그 2건을 수정했습니다.
기존 단발 fast path("현재 화면 보여줘", "메모장 열어줘", 단순 채팅)와 사용자 `config/agent.json`은 100% 그대로 보존됩니다.

## 1) Skydive 상태 동기화 및 자동 재시도 (`aki_agent/agent_loop.py`)
- **루프 시작 및 포그라운드 창 변경 직후 fresh screenshot 자동 동기화**
  - 에이전트 루프 시작 시 및 `open_app` / `open_url` / `focus_window` 성공 직후 fresh screenshot 1회를 자동 촬영(`_sync_skydive_frame`)해 Skydive 서버의 `"previous screenshot"` 상태를 즉시 최신 창으로 갱신합니다.
- **`No previous screenshot` / `Foreground window changed` 1회 자동 복구**
  - 제어 단계(`act_and_verify`) 실행 결과에 `"No previous screenshot"` 또는 `"Foreground window changed"` 오류가 포함되면, 즉시 fresh screenshot 1회를 촬영한 뒤 같은 행동을 **최대 1회 자동 재시도**합니다(`trace`에 `retried_after_screenshot: true` 기록).
- **`results/` 과다 복사 방지**
  - 중간 상태 동기화용으로 자동 촬영한 스크린샷은 `results/`로 복사하지 않으며, **명시적 `screenshot` 단계** 또는 **안전 중단·오류·최종 종료 시점** 캡처만 `copy_screenshot_artifacts()`로 `remote_jobs_dir/results/`에 복사합니다.

## 2) 반복 루프 방지 · 웹 검색 직행 · 종료 시점 스크린샷 (`aki_agent/agent_loop.py`)
- **연속 동일 행동 반복 경고 강제 주입 (`detect_repeat_action_warning`)**
  - 동일한 `action + args`(예: 같은 검색어 `type` 반복)가 연속 2회 이상 발생하면 다음 플래너 프롬프트에 `[반복 경고]`를 강제 주입해 `"이미 입력함, Enter(hotkey)/클릭/open_url/screenshot 등 다음 행동을 선택하라"`고 안내합니다.
  - 이전 실행 로그(`[이전 실행 로그]`)에도 각 단계의 `args` 요약을 함께 표시해 로컬 Ollama(`qwen2.5:7b`) 등 경량 모델이 직전 입력 내용을 명확히 인지하도록 개선했습니다.
- **시스템 프롬프트 효율 힌트 보강 (`PLANNER_SYSTEM_PROMPT`)**
  - YouTube 등 웹 검색 목표라면 `open_url`로 `https://www.youtube.com/results?search_query=<검색어>`로 바로 이동할 수 있음을 명시했습니다.
  - `type` 입력 후에는 같은 텍스트를 반복하지 말고 `press_enter: true` 또는 다음 단계 `hotkey({"keys": ["ENTER"]})` 수행을 명시했습니다.
- **`max_steps` 도달 및 오류 종료 시 현재 화면 캡처 저장**
  - `max_steps_exceeded`, `abort`, `invalid_plan_json`, `brain_error` 종료 시에도 가능하면 현재 화면 스크린샷 1장을 촬영해 `results/`로 자동 복사합니다.

## 3) 버전 · 테스트
- `aki_agent/__init__.py` `__version__ = "1.0.1"`, `config/agent.example.json` `version: "1.0.1"`.
- 신규 회귀 테스트 `tests/test_v101_agent_loop_fixes.py` 추가:
  - 실전 `aki-test-005-youtube-ananta` 시나리오 재현(`Foreground window changed` / `No previous screenshot` 자동 복구 + `open_url`/`focus_window` 직후 프레임 동기화 + 중간 동기화 캡처 `results/` 미복사)
  - 연속 동일 `type` 2회 발생 시 `[반복 경고]` 프롬프트 강제 주입 및 `hotkey(ENTER)`→`screenshot`→`done` 전환 검증
  - `max_steps_exceeded` 및 오류(`invalid_plan_json`, `abort`) 종료 시 현재 화면 스크린샷 1장 저장·`results/` 복사 검증
  - 시스템 프롬프트 YouTube 검색 URL 직행 및 `Enter` 힌트 포함 검증
- 기존 전체 테스트 스위트 전원 통과 확인.
