# aki-agent v1.11.0 변경 사항 (2026-12-29)

하연님이 2026-12-29 23:35 KST에 오픈울트론 시계 위 미니 위젯 사진을 보내며 **`"그래 그거야"`**, **`"그리고 부르면 제일 위에 뜨게하는 것도 넣자 게임이든 뭐든 젤 위에뜨기"`**라고 확정했습니다.
**작업표시줄 시계 바로 위 투명 미니 위젯**과 **부르면 게임·전체창 위 최상단으로 뜨는 오버레이**를 구현했습니다.
`v1.2.0` **보이스 전용 규칙은 그대로 유지**합니다 — 미니 위젯·팝업 어디에도 텍스트 입력칸·대화창이 없습니다.
오픈울트론 원본 코드는 복사하지 않았고, **무거운 패키지를 추가하지 않았습니다**(표준 라이브러리 + 기존 PySide6/ctypes만).

## 1) 작업표시줄 시계 위 투명 미니 위젯 — `aki_agent/mini_widget.py` (신규)

- **창 스타일**: `Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool` + `WA_TranslucentBackground`, 작업표시줄에 아이콘을 만들지 않는 `Tool` 창. `WA_ShowWithoutActivating`으로 포커스를 훔치지 않습니다.
- **기본 위치 — 시계 바로 위**: 주 모니터 `availableGeometry`(작업표시줄 제외 영역)의 우하단 모서리에서 안쪽으로 `DEFAULT_MARGIN(10px)` 띄운 자리(`compute_default_position`). 즉 작업표시줄 오른쪽 시계 바로 위에 붙습니다.
  - **드래그 이동 + 위치 기억**: 드래그로 옮기면 `position_changed` → `config.hud.widget_x/widget_y`에 저장하고, 다음 시작 때 `resolve_widget_position`이 화면 안으로 클램프해 복원합니다(해상도가 바뀌어 화면 밖이면 안쪽으로 당김).
- **표시 내용**:
  - `v0.4` 투명 아키 캐릭터 슬롯을 예약한 자리에 **미니 오브/링 플레이스홀더**(`_MiniOrb`, 60×60): `AppearanceBridge`를 구독해 `idle`(숨쉬는 링·시안) / `talking`(RMS·합성 맥동 리플·주황) / `working`(회전 원호·보라) 상태 색과 **감정 오버레이 색**(neutral·happy·sad·angry·surprised·embarrassed), **RMS 레벨(0~1)** 에 실시간 반응합니다.
  - 작은 이름 라벨 **`AKI`** + **현재 상태 표시 점**(`●`, 상태 색과 동일) + 툴팁(`AKI · 대기 · 중립` + 조작/한계 안내).
- **클릭 동작**:
  - **좌클릭**(드래그 아님) → `HudWindow` 열기/토글 (`on_click` → `_on_toggle_hud`).
  - **우클릭 메뉴** (`build_context_menu`): **`📊 HUD 상태창`** · **`⏳ 승인 대기 (N건)`** (대기 건수 실시간 표시) · **`📌 항상 위 유지`**(체크) · **`🖱️ 클릭 투과`**(체크) · **`🙈 위젯 숨기기`**.
- **클릭 투과 옵션 (`click_through`, 기본 `false`)**: 켜면 Qt `Qt.WindowTransparentForInput` + Windows `WS_EX_TRANSPARENT`(+`WS_EX_LAYERED`·`WS_EX_NOACTIVATE`, `SetWindowLongPtrW(GWL_EXSTYLE)`)로 게임 중 마우스 클릭이 위젯을 그대로 통과합니다. 끄면 `WS_EX_TRANSPARENT`를 제거해 다시 클릭됩니다.
- **진입점**: `create_mini_widget(bridge=..., config=..., on_click=..., on_open_approvals=..., pending_approvals=..., on_toggle_always_on_top=..., on_toggle_click_through=..., on_hide=..., on_position_changed=...)`. PySide6는 이 함수 안에서만 지연 import 합니다.

## 2) 부르면 최상단으로 뜨기 — `aki_agent/topmost.py` (신규 공용 헬퍼)

- **`raise_on_top()`** — 호출어 감지·팝업 표시·발화 시작 시 실행:
  - Qt: `Qt.WindowStaysOnTopHint`를 보장하고 `raise_()`만 호출(`activateWindow()` 미호출 — 포커스 비탈취).
  - Windows: `SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)`로 **게임 키보드 입력(포커스)을 빼앗지 않으면서** 최상단 Z-오더로 끌어올립니다.
- **주기적 최상단 재고정(기본 ON)**: `config.hud.topmost_refresh_ms`(기본 `1000ms`, 100~10000 클램프)마다 위젯·호출 팝업이 떠 있는 동안에만 `apply_win32_topmost(hwnd)`를 가볍게 재적용합니다. **닫히면(`hideEvent`/`hide_popup`) 타이머를 정지**합니다.
- **기존 호출 팝업(`wake_popup.py`) 연계**: `WakePopup.raise_on_top()`·`set_always_on_top()`·`set_topmost_refresh_ms()`·`is_topmost_refresh_active()` 추가. `show_popup()`이 `raise_on_top()`을 부르고, 트레이의 `wake_state` 핸들러(`_on_wake_popup_state`)가 상태 변경(듣는 중 / 생각하는 중 / 말하는 중 = 발화 시작)마다 다시 최상단으로 올립니다.
- **정직한 한계(README·설정·툴팁에 명시)**: 창모드·테두리 없는 전체창모드(borderless fullscreen) 위에는 항상 최상단으로 뜨지만, **구형 독점 전체화면(exclusive fullscreen) 게임은 Windows OS/DirectX 제약으로 가려질 수 있습니다.** (`FULLSCREEN_LIMIT_NOTE_KO`)
- **안전 폴백**: 비Windows(Linux 등)·HWND 없음·ctypes 실패는 예외 없이 `False` 반환. `apply_win32_topmost`·`set_win32_click_through`는 `ctypes_module`/`platform_name` 주입으로 모의 테스트가 가능합니다.

## 3) 설정 · 트레이 연동 (`config.py`, `tray_app.py`, `config/agent.example.json`)

- **`config.hud` 신규 섹션**:
  - `mini_widget_enabled`(기본 `true`), `always_on_top`(기본 `true`), `click_through`(기본 `false`), `widget_x`/`widget_y`(선택 저장, 기본 `null`), `topmost_refresh_ms`(기본 `1000`, 100~10000).
  - `AgentConfig.hud` 프로퍼티, `validate_config()`에서 bool/숫자 범위/정수 좌표 검증.
  - `update_hud_config(base_dir, ...)` — `config/agent.json`의 `hud` 섹션만 안전하게 병합 저장(다른 사용자 키 보존, `agent.json`이 없으면 예시 설정 기반으로 생성).
- **`HudConfig`/`load_hud_config`**: 잘못된 값·프로토타입 키도 안전한 기본값으로 정규화.
- **트레이 메뉴 (`aki_agent/tray_app.py`)**:
  - **`🧸 미니 위젯 표시`** 체크 토글 추가 — 켜면 미니 위젯을 띄우고 `mini_widget_enabled=true` 저장, 끄면 숨기고 `false` 저장. 시작 시 기본 `true`면 자동으로 표시합니다.
  - **`always_on_top` 연동**: 위젯 우클릭 `항상 위 유지`를 바꾸면 `controller.update_hud_settings(always_on_top=...)`로 저장되고 위젯 `WindowStaysOnTopHint`·최상단 재고정 타이머가 즉시 따라갑니다. 같은 값이 호출 팝업(`wake_popup.set_always_on_top`)에도 동기화되고 시작 시 `config.hud.always_on_top`·`topmost_refresh_ms`가 팝업에 적용됩니다. `click_through`·드래그 위치(`widget_x/y`)·`위젯 숨기기`도 같은 경로로 저장됩니다.
  - `TrayController.hud_settings()` / `update_hud_settings(**changes)` 추가.
  - 외형 신호: `bridge.appearance_state` → `_apply_appearance_to_mini`(GUI 스레드 안전), 종료 시 `_quit()`에서 위젯 `dispose()`.

## 4) 버전 · 문서 · 패키징 · 테스트 · 한계

- 버전: `aki_agent/__init__.py` `__version__ = "1.11.0"`, `config/agent.example.json` `version: "1.11.0"`.
- `AkiAgent.spec` hiddenimports에 `aki_agent.topmost`, `aki_agent.mini_widget` 추가. `requirements.txt` 변경 없음.
- 수정/추가 파일:
  - 신규: `aki_agent/topmost.py`, `aki_agent/mini_widget.py`, `CHANGELOG_v1.11.0.md`, `tests/test_v1110_mini_widget_topmost.py`
  - 수정: `aki_agent/wake_popup.py`, `aki_agent/tray_app.py`, `aki_agent/config.py`, `aki_agent/__init__.py`,
    `config/agent.example.json`, `AkiAgent.spec`, `README.md`, 기존 버전 계약 테스트들(1.11.0으로 갱신)
- 신규 테스트 `tests/test_v1110_mini_widget_topmost.py`:
  1. 버전/문서/예시 설정/스펙 계약(1.11.0) + `v1.2.0` 보이스 전용 회귀 없음 + 새 무거운 의존성 없음
  2. 미니 위젯 오프스크린 생성: 프레임리스·투명(`WA_TranslucentBackground`)·`WindowStaysOnTopHint`·`Tool` 플래그, 텍스트 입력 위젯 0개(`QLineEdit`·`QTextEdit`·`QPlainTextEdit`), `AKI` 라벨·상태 점
  3. 우하단 `availableGeometry` 시계 위 좌표 계산(순수 함수) + 드래그 위치 저장/복원·화면 밖 클램프 + 실제 드래그 후 `position_changed`
  4. `AppearanceBridge` `idle → working → talking` 구독: 상태·감정 색·RMS 반응 갱신, 프로토타입 키 안전 정규화
  5. `click_through` 토글(기본 false → true → false) 및 Qt `WindowTransparentForInput`·Win32 `WS_EX_TRANSPARENT` 경로
  6. `apply_win32_topmost` 상수(`HWND_TOPMOST`·`SWP_NOACTIVATE`·`SWP_NOMOVE`·`SWP_NOSIZE`·`SWP_SHOWWINDOW`)와 mocked `ctypes` 호출 인자 검증, Linux 안전 폴백 `False`, `set_win32_click_through` mocked 검증
  7. `wake_popup` 최상단 헬퍼 연계(소스 계약 + 오프스크린 `raise_on_top`·타이머 시작/닫힘 정지)·`set_topmost_refresh_ms` 클램프
  8. 트레이 `🧸 미니 위젯 표시` 토글·`update_hud_settings`/`update_hud_config` 저장 라운드트립·`validate_config` 검증·소스 계약
- **임시/한계 공개**:
  1. **독점 전체화면(exclusive fullscreen)** 게임은 Windows OS/DirectX 제약으로 최상단 오버레이가 가려질 수 있습니다. 창모드·테두리 없는 전체창모드는 지원합니다.
  2. `Windows SetWindowPos`·`WS_EX_TRANSPARENT` 실제 동작(게임 위 표시·클릭 통과)과 PySide6 투명 위젯의 실기기 렌더링은 자동 테스트(Linux 오프스크린·mocked ctypes)로 검증할 수 없어 Windows 실기기 확인이 필요합니다.
  3. `v0.4` 외형 팩(`agent-appearance-tool`)이 오기 전까지 미니 위젯 안은 미니 오브/링 플레이스홀더입니다(슬롯 자리는 `_MiniOrb`가 담당 — 외형 팩 연동은 다음 단계).
  4. `최상단 재고정`은 1초(`topmost_refresh_ms`)마다 `SetWindowPos`를 한 번씩 부르는 가벼운 방식이라, 다른 앱이 연속으로 최상단을 선점하면 최대 1초가량 뒤로 밀렸다가 되찾습니다.
  5. 트레이 `🧸 미니 위젯 표시`는 `config/agent.json`을 쓰므로 `agent.json`이 없는 첫 실행에서는 `agent.example.json`을 기반으로 새로 만듭니다.
