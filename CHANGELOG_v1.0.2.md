# aki-agent v1.0.2 변경 사항 (2026-12-28)

실전 Windows 멀티 모니터 테스트(`aki-test-006-youtube-ananta-v101`)에서 포커스 창이 다른 모니터(예: `monitor 3`)에 있을 때 Skydive 조작이 `"on another monitor"`로 차단되던 문제를 수정했습니다.
기존 단발 fast path와 사용자 `config/agent.json`은 100% 그대로 보존됩니다.

## 1) 멀티 모니터 포커스 동기화 (`aki_agent/skydive.py`, `aki_agent/agent_loop.py`)
- **`focus.monitor` 자동 추적 (`extract_focus_monitor`, `SkydiveClient.focus_monitor`)**
  - Skydive `screenshot` 메타데이터, 도구 응답(`ToolResult`), JSON-RPC 오류 메시지의 `focus.monitor` 값을 자동으로 파싱·추적합니다(없으면 기본 `1`).
  - `_capture_focused_frame()` / `_sync_skydive_frame()`는 직전 `focus.monitor` 번호로 fresh screenshot을 촬영하며, 촬영 응답의 `focus.monitor`가 방금 촬영한 모니터와 다르면 즉시 해당 포커스 모니터로 1회 추가 동기화합니다.
- **`on another monitor` / `Focused window changed` 자동 재시도**
  - `is_stale_screenshot_error()`에 `"on another monitor"` 및 `"Focused window changed"` 문구를 추가했습니다.
  - 제어 단계(`act_and_verify`)에서 해당 오류가 발생하면 오류 JSON의 `focus.monitor`(예: `3`)로 즉시 fresh screenshot을 촬영한 뒤 같은 행동을 최대 1회 자동 재시도합니다.
- **최종·오류·명시적 스크린샷의 포커스 모니터 우선 촬영**
  - `max_steps_exceeded`, `abort`, `invalid_plan_json`, `brain_error`, 안전 중단(`needs_approval`) 및 모니터 미지정 `screenshot` 단계도 현재 포커스된 모니터(없으면 `monitor 1`)를 우선 촬영해 `results/`에 복사합니다.

## 2) `open_url` 안정화 (`aki_agent/agent_loop.py`)
- `open_url` 액션(및 URL 별칭 `open_app`)은 포커스 모니터나 한글 IME·`Win+R` 포커스 경합의 영향을 받지 않도록, `http://`·`https://` 스킴 및 호스트 검증 후 Python 표준 `webbrowser.open(url)`(Windows 기본 브라우저)로 즉시 엽니다.
- URL을 연 뒤 `1.5초`(`open_url_wait_sec`, 기본 `1.5`) 대기하고 `focus.monitor`로 fresh screenshot 1회를 촬영해 Skydive 상태를 동기화합니다.

## 3) 버전 · 테스트
- `aki_agent/__init__.py` `__version__ = "1.0.2"`, `config/agent.example.json` `version: "1.0.2"`.
- 신규 회귀 테스트 `tests/test_v102_multimonitor_openurl.py` 추가:
  - `focus.monitor=3` 및 `"Focused window changed or is on another monitor"` 실전 에러 재현 -> monitor 3 fresh screenshot 자동 동기화 및 1회 재시도 복구
  - 루프 시작 시 monitor 1 응답에 `focus.monitor=3`이 포함된 경우 자동 2-hop monitor 3 동기화
  - `max_steps_exceeded` / 오류 종료 시 포커스 모니터(`monitor=3`) 우선 캡처 및 `results/` 복사 검증
  - `open_url`의 `webbrowser.open` 직행(`Win+R` 미사용), `1.5s` 대기 후 `focus.monitor` fresh screenshot 동기화, 비-HTTP 스킴(`file://`, `javascript:`) 거부 검증
- 기존 352개 테스트 포함 전원 통과 확인.
