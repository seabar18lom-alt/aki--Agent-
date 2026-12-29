# aki-agent v1.12.1 — 미니 위젯 화면 위 가운데 이동 · 진행 카드 비중첩 · 가상 마이크 경고

v1.12.0 실기기 캡처(`2026-12-30 00:55 KST`)에서 우하단 시계 위 아키 미니 위젯이 `PC 확인: 화면 캡처 · 진행 중`
진행 카드에 가려지고, 호출어 입력 마이크가 `마이크(Voicemod)`로 잡혀 `phrase_hits: 0`이던 문제를 마감한 패치입니다.

## 핵심 변경

### 1) 아키 미니 위젯 기본 위치 → 화면 위 가운데 (`top_center`) — `aki_agent/mini_widget.py`
- 하연님 확정(2026-12-30 01:01 KST): **"아하 그래 옮기고 아키같은경우 오른쪽밑에도 좋은데 화면 위 가운데가 좋을거같아"**
- `compute_default_position()`이 주 모니터 `availableGeometry`(작업표시줄 제외) 기준으로
  **가로 중앙** `x = left + (width - w) // 2`, **상단 여백 12px** `y = top + 12`를 돌려줍니다.
  (예: 2560×1080 화면 → `(1232, 12)`, 1920×1040 가용 영역 → `(912, 12)`; 위젯 96×118 기준)
- **한 번만 이전하는 레거시 좌표 마이그레이션**: v1.11.x는 우하단 시계 위 자동 좌표가 `config.hud.widget_x/widget_y`에
  저장돼 있을 수 있어, `position_version`(v1.12.1 = `2`)이 없고 저장 좌표가 옛 우하단 자동 기본값
  (`compute_legacy_bottom_right_position()`, 허용 오차 2px)과 일치하면 업데이트 후 처음 한 번 위 가운데로 옮기고
  저장 좌표를 비웁니다(`clear_widget_position=true`, `position_version=2`).
  사용자가 드래그해 둔 다른 좌표(또는 `position_version >= 2`)는 그대로 보존합니다.
- **트레이 메뉴 `📍 위젯 위치 초기화 (화면 위 가운데)`** 추가. 미니 위젯 우클릭 메뉴에도 같은 항목을 넣어
  저장 좌표를 지우고 위 가운데로 되돌립니다. 드래그로 옮긴 뒤에는 `widget_x/widget_y`와 함께 `position_version=2`를
  기록하므로 이후 업데이트에서 다시 옮겨지지 않습니다.
- `config.hud.position_version` 검증 추가(0 이상의 정수). `HudConfig.to_dict()`·`hud_settings()`에 포함.

### 2) 진행 카드(토스트) ↔ 미니 위젯 비중첩 — `aki_agent/progress.py`, `tray_app.py`
- `compute_progress_card_position()`·`rects_overlap()` 순수 함수 추가. 진행 카드의 우하단 기본 자리
  (여백 12px)가 아키 미니 위젯과 겹치거나 8px 이내로 붙으면 카드를 **위젯 바로 위 → 위젯 왼쪽 → 화면 위쪽** 순으로
  최소 이동합니다.
- `create_progress_card(avoid_rect_provider=...)`으로 트레이가 보이는 미니 위젯 사각형을 넘깁니다.
- 기본 위 가운데 위젯과 우하단 진행 카드(`PC 확인: 화면 캡처 · 진행 중` 등)는 2560×1080·1920×1080 모두에서 겹치지 않으며,
  위젯을 우하단으로 드래그한 경우에도 카드가 겹치지 않게 비켜 뜹니다.

### 3) 가상 마이크(Voicemod·VB-Cable·Virtual Audio 등) 감지 경고 — `aki_agent/wake_word.py`, `tray_app.py`, `job_watcher.py`
- `is_virtual_mic_name()`·`virtual_mic_warning()` 추가: `Voicemod`, `Voicemeeter`, `VB-Audio`, `VB-Cable`,
  `Virtual Audio`, `Virtual Cable`, `CABLE Output/Input`, `Stereo Mix`, `Loopback`, `스테레오 믹스`, `가상 마이크` 등을
  대소문자 무시로 매칭합니다. `마이크(Realtek Audio)`, `USB Condenser Mic` 같은 실제 마이크는 경고하지 않습니다.
- 원격 `wake.status`와 `wake_input_device_info()`·`WakeWordListener.diagnostics()`에 **`is_virtual_mic` (bool)**,
  **`mic_warning` (한국어 안내 문자열)** 필드 추가. `JobWatcher._handle_wake_status()`도 두 필드를 그대로 전달합니다.
- 설정 창 `음성 호출` 탭의 입력 장치 경고 줄과 장치 라벨 태그(`⚠ 가상 마이크`), 입력 진단 문구에도 1줄 표시합니다.
- **호출어 리스너나 입력 장치를 임의로 끄거나 바꾸지 않습니다 — 안전하게 안내만 합니다.**

### 4) 버전·문서·테스트
- `aki_agent.__version__ = "1.12.1"`, `config/agent.example.json` version `1.12.1` (+ `hud.note` 갱신), `README.md` 갱신.
- 신규 테스트 `tests/test_v1121_top_center_and_mic_warn.py`:
  - `top_center` 기본 좌표 계산(2560×1080, 1920×1040, 보조 모니터·작은 화면 클램프)
  - 이전 우하단 자동 좌표 1회 마이그레이션 vs 사용자 드래그 좌표 보존, `clear_widget_position`/`position_version` 저장
  - 아키 위젯 ↔ 진행률 토스트 비중첩(기본 위 가운데 vs 우하단, 우하단 드래그 시 회피)
  - 가상 마이크 감지(`마이크(Voicemod)`, `CABLE Output (VB-Audio Virtual Cable)` → 경고 O /
    `마이크(Realtek Audio)`, `USB Condenser Mic` → 경고 X) + `wake.status` 필드
  - 오프스크린 Qt: 위젯 위 가운데 배치·레거시 좌표 이전·드래그 저장·위치 초기화, 진행 카드 회피
- 기존 버전 계약 테스트를 `1.12.1`로 갱신.

## 사용 방법
- 업데이트 후 아키를 다시 시작하면 미니 위젯이 자동으로 화면 위 가운데로 옮겨집니다.
  (예전에 우하단 그대로 드래그해 둔 경우는 그 위치를 유지합니다.)
- 다시 위 가운데로 되돌리려면 트레이 우클릭 → **`📍 위젯 위치 초기화 (화면 위 가운데)`**
  (또는 미니 위젯 우클릭 → 같은 항목).
- `wake.status`에서 `is_virtual_mic: true`가 보이면 설정 창 → `음성 호출` 탭 → 입력 장치에서
  `마이크(Realtek Audio)` 등 실제 마이크를 직접 골라 주세요.

## 한계 (솔직히)
- 레거시 우하단 자동 좌표 판별은 현재 화면의 옛 우하단 기본 좌표(오차 2px)와 비교합니다. 모니터 해상도를 바꾼 뒤처럼
  현재 화면 기준 옛 기본 좌표와 맞지 않는 저장 좌표는 사용자가 옮긴 위치로 보고 그대로 둡니다.
- 가상 마이크 경고는 이름 패턴 기반이라 USB 마이크 상표에 따라 오탐/누락 가능성이 있습니다(자동 변경 없음, 안내만).
- 진행 카드 회피는 위젯 1개 기준 최소 이동이며, 위젯을 화면 전체에 걸쳐 놓을 수는 없으므로 아주 작은 화면에서는
  두 창이 겹칠 수 있습니다.
- v1.2.0 보이스 전용 규칙 유지 — 텍스트 입력칸·대화창·`대화창 열기` 버튼 없음. Obscura 바이너리 미번들 유지.
