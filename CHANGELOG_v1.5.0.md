# aki-agent v1.5.0 변경 사항 (2026-12-29)

하연님이 2026-12-29 21:50 KST에 `v1.5.0`으로 승인한 **「Pilot 1 — 안전 화면 제어」**를 구현했습니다.
오픈울트론(`OpenUltron`)은 **UX 아이디어(한 줄 명령·Esc 두 번/마우스 40px 정지·8화면 상한·비번 필드 거부)만 참고**했고
원본 코드·모델·가중치는 복사하지 않았습니다. `v1.2.0` **보이스 전용 규칙은 그대로 유지**합니다 — 텍스트 대화창과
`대화창 열기` 버튼은 부활하지 않았고, HUD의 긴급 정지도 텍스트 입력이 아닌 버튼입니다.

## 1) 안전 화면 제어 엔진 — `aki_agent/pilot_loop.py`, `aki_agent/pilot_adapters.py`

### 주 제어 경로: 기존 Skydive 클라이언트 (프로토콜 분리)
- `PilotEngine`은 `PilotDriver` 프로토콜(`observe / click_element / click_point / type_text / press_keys / scroll / drag`)만
  사용합니다. 기본 구현은 기존 `SkydiveClient`를 감싼 `SkydivePilotDriver`이고, 테스트·시뮬레이션에서는 가짜 드라이버를
  그대로 주입할 수 있습니다(Skydive 미연결에서도 엔진·가드 전부 검증).
- `SkydivePilotDriver.observe()`: HCU 표준 `AX mode=observe(observe="tree")` → 구버전 호환 `AX mode=focused` → `AX mode=observe` 순서로
  활성 창 트리를 읽어 `PilotElement(ref, role, name, value, hint, is_password, rect, focused)` 목록으로 파싱합니다.
  트리 파서는 HCU 텍스트 형식(` - textbox "Search settings" [ref=r15]`, `window: "제목" [ref=w1]`, `isPassword=true`, `bounds=[x,y,w,h]`,
  `<changed>` diff 줄)과 JSON 레코드 형식(`{"elements":[...]}`)을 모두 지원합니다.
- 동작: 참조(ref)가 있는 요소는 `AX mode=act`의 `{"type":"click","ref":...}`·`{"type":"click","ref":...},{"type":"type","text":...}`로
  실행하고(라이브 트리에서 재검증됨), 실패 시 사각형 중앙 좌표로 `mouse` 폴백합니다. 단축키는 `keyboard keypress`, 스크롤·드래그는
  `mouse`(네이티브 좌표)로 보냅니다.
- **원본 UIA/OCR 얇은 보조 어댑터** (`pilot_adapters.py`): `WindowsUiaAdapter`(`uiautomation`이 이미 설치된 Windows에서만),
  `WindowsOcrAdapter`(Windows 내장 `Windows.Media.Ocr` PowerShell 호출, `pilot.ocr_enabled=true`일 때만). 미설치·Linux·호출 실패는
  모두 조용히 비활성 폴백(빈 결과)이며 `requirements.txt`에 무거운 패키지를 추가하지 않았습니다. AX에서 요소를 못 읽을 때만
  UIA → OCR 순으로 보조하고, OCR이 읽은 글자에 `비밀번호` 같은 라벨이 있으면 민감 요소로 표시합니다.

### 안전 가드 (전부 필수 · 실패 폐쇄)

| 가드 | 기본값 | 동작 |
|---|---|---|
| 최대 스텝/화면 상한 | `max_steps=8` (1~20 설정) | 실행 전 카운터가 상한에 도달하면 다음 명령을 실행하지 않고 `stopped(max_steps)`로 안전 중단 |
| 유휴 타임아웃 | `idle_timeout_sec=300` (5분, 1~3600) | 마지막 활동(관찰·실행) 후 초과하면 `stopped(idle_timeout)`로 자동 종료 |
| 긴급 정지 (Kill Switch) | `esc_double_window_sec=1.0`, `mouse_move_threshold_px=40` | `Esc` 두 번(1초 안) 또는 사용자 마우스 이동 **누적 40px 이상** 감지 시 즉시 중단(`kill_switch_esc` / `kill_switch_mouse`). 수동 `emergency_stop()`도 동일 |
| 비밀번호·민감 필드 차단 | 항상 켜짐 | 이름·역할·타입·라벨·힌트·값 등이 `password`, `비밀번호`, `패스워드`, `비번`, `pin`, `cvc`/`cvv`, `card`, `otp`, `주민번호`, `api_key`, `secret`, `인증번호`, `보안코드` 등이거나 `is_password=True`·역할 `password text`이면 **클릭·입력 무조건 차단**(승인으로도 해제 불가, `blocked(sensitive_field)`) |
| RiskPolicy 승인 게이트 | 항상 켜짐 | 위험 버튼(삭제/전송/결제/구매/송금/종료/제출/보내기/로그아웃/초기화/delete/pay/send/submit/uninstall 등), 위험 단축키(`Ctrl+W`, `Alt+F4`, `Shift+Del`, `Delete`, `Ctrl+Q`, `Ctrl+Shift+Delete`, `Enter` 및 `Ctrl+Enter` 등), 줄바꿈이 포함된 텍스트 입력 → 자동 실행 금지, `approval_required=True` 반환 후 `ApprovalQueue`에 `pilot_action` 대기 항목 생성. 사용자가 `approve`한 뒤 `execute_approved(action_id)`로만 실행(재검사 후) |

- **긴급 정지 감지기**: `KillSwitch`는 `on_key("ESC")`·`on_mouse_move(x, y)` 이벤트 주입으로 단위 테스트 가능하고, `poll() -> 사유`
  인터페이스로 다른 감지기로 교체 주입할 수 있습니다. Windows 실기기에서는 `WindowsInputKillSwitch`가 표준 라이브러리 `ctypes`
  (`GetAsyncKeyState(VK_ESCAPE)`·`GetCursorPos`)만으로 폴링하며(추가 패키지 없음), Pilot 자신의 클릭·스크롤·드래그 직후에는
  `reset_mouse()`로 기준점을 초기화해 오탐을 막습니다.
- **실패 폐쇄 규칙**: 이름/참조로 대상 요소를 찾지 못하면 클릭·입력을 하지 않습니다(`target_not_found`). 이름이 여러 요소와
  일치하면 잘못 클릭하지 않도록 멈춥니다(`target_ambiguous`). 대상 없는 입력은 화면에 민감 필드가 있거나 화면 요소를 읽지
  못하면 차단합니다(`sensitive_field` / `screen_unverified`). 좌표 클릭은 그 좌표에 해당하는 화면 요소가 확인될 때만 허용하고
  (`unverified_target` 차단), 민감 요소 사각형 안 좌표는 차단합니다. 승인 후 실행(`execute_approved`)에서도 민감 필드·킬 스위치를
  다시 검사합니다.
- **RiskPolicy 재사용**: `v1.3.0`의 `RiskPolicy`/`ToolSpec`에 Pilot 전용 패턴(제출·로그아웃·로그인·초기화·설치/제거 등)을 더해
  `build_pilot_risk_policy()`로 사용합니다. 요소 이름·역할·힌트와 명령 사유를 설명으로 넣어 정책이 평가하고, 단축키는 위험
  분류(`classify_hotkey`)에 따라 `high_risk`로 평가합니다. 승인 항목은 `ApprovalQueue`의 `pilot_action` 타입으로 저장됩니다.
- **AppearanceBridge 연동**: 실행 시작 시 `base="working"`(durationMs=0 유지), 정상 완료·중단·승인 대기·오류 등 모든 종료 경로에서
  `finally`로 `base="idle"`을 자동 발신합니다.
- **상태**: `idle`(대기) / `running`(실행 중) / `approval_pending`(승인 대기) / `stopped`(중단됨). 한 번에 한 실행만 허용합니다
  (`already_running`).

## 2) 트레이·HUD 상태 표시와 긴급 정지

- **HUD** (`aki_agent/hud_window.py`): 우측 패널에 `Pilot` 행 추가 — `대기 / 실행 중 / 승인 대기 / 중단됨`(실행 중은 `(스텝/상한)`,
  중단 시 사유 표시). 하단에 **`🛑 긴급 정지`** 버튼 추가(텍스트 입력 위젯 아님). `create_hud_window(..., on_emergency_stop=...)`
  콜백으로 `PilotEngine.emergency_stop()`에 연결합니다.
- **트레이** (`aki_agent/tray_app.py`): 메뉴에 **`🤖 파일럿: <상태>`**(비활성 표시)와 **`🛑 파일럿 긴급 정지`** 액션 추가.
  `TrayController.pilot_status_snapshot()`·`emergency_stop_pilot()`·`hud_snapshot()["pilot"]` 제공. 긴급 정지를 누르면
  실행 중인 Pilot을 즉시 중단하고 트레이 알림을 띄웁니다.
- 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기`·HUD 텍스트 입력 없음.

## 3) 원격 우체통 `pilot.status` (읽기 전용, 선택적)

- `ALLOWED_ACTIONS`에 11번째로 **`pilot.status`** 추가. 상태를 바꾸지 않고 스냅샷만 반환합니다(`readonly: true`).
- 응답: `state`, `state_label`, `running`, `approval_pending`, `steps_executed`, `steps_attempted`, `max_steps`, `idle_timeout_sec`,
  `esc_double_window_sec`, `mouse_move_threshold_px`, `last_stop_reason`, `last_message`, `approval_id`, `updated_at`, `version`,
  `timestamp`. 공급자(`JobWatcher(pilot_status_provider=...)`)가 없거나 예외면 `available: false`와 안내만 돌려줍니다(크래시 없음).
- `TrayController.start_remote_services()`가 `pilot_status_provider=self.pilot_status_snapshot`을 자동 연결합니다.
- 기존 안전 가드(화이트리스트·금지 페이로드 검사·`cmd`/`powershell` 키 차단)는 그대로 유지·강화 없음. Pilot을 원격에서
  **실행하는 액션은 추가하지 않았습니다** — 상태 읽기만 가능합니다.

## 4) 버전 · 설정 · 패키징 · 테스트 · 한계

- 버전: `aki_agent/__init__.py` `__version__ = "1.5.0"`, `config/agent.example.json` `version: "1.5.0"` + `pilot` 섹션 추가
  (`enabled: true`, `max_steps: 8`, `idle_timeout_sec: 300`, `esc_double_window_sec: 1.0`, `mouse_move_threshold_px: 40`,
  `max_elements: 60`, `max_wait_sec: 10`, `uia_enabled: true`, `ocr_enabled: false`). 기존 `agent.json`은 병합 로드라 그대로 호환.
- `AkiAgent.spec` hiddenimports: `aki_agent.pilot_loop`, `aki_agent.pilot_adapters` 추가. `requirements.txt` 변경 없음.
- 수정/추가 파일:
  - 신규: `aki_agent/pilot_loop.py`, `aki_agent/pilot_adapters.py`, `CHANGELOG_v1.5.0.md`, `tests/test_v150_pilot.py`
  - 수정: `aki_agent/hud_window.py`, `aki_agent/tray_app.py`, `aki_agent/job_watcher.py`, `aki_agent/__init__.py`,
    `config/agent.example.json`, `AkiAgent.spec`, `README.md`, 기존 버전 계약 테스트들(1.5.0으로 갱신)
- 신규 테스트 `tests/test_v150_pilot.py`: 최대 8스텝 중단(9번째 미실행)·설정/실행 인자 상한·done 예외, 기본 300초 유휴 타임아웃 초과/직전,
  Esc×2 시간 창·마우스 40px 누적·reset_mouse·실행 중 주입 정지·수동 긴급 정지·새 실행 시 초기화, 한 번에 한 실행, 민감 필드
  패턴·역할·힌트·`is_password`·ref 클릭·대상 없는 입력·화면 미확인·좌표 클릭·모호한 이름·승인 우회 불가, 위험 버튼 12종·위험
  단축키/Enter·줄바꿈 입력·승인 전 실행 거부·승인 후 실행·다른 action 거부, 정상 클릭/타이핑/단축키 완료, AppearanceBridge
  `working→idle`, abort/done/wait/scroll/drag/잘못된 명령/드라이버 예외, Skydive 미연결·연결 거부·비활성 폴백·Skydive 드라이버
  AX observe/act·keyboard·mouse 통합·AX 파서(HCU 트리/JSON), UIA/OCR Linux 비활성 폴백·OCR 민감 라벨, `pilot.status` 화이트리스트·
  읽기 전용·예외 안전·금지 페이로드 거부, HUD Pilot 행·긴급 정지 버튼(Qt offscreen)·비대화, TrayController 상태/긴급 정지·소스 토큰.
- **임시/한계 공개**:
  1. **실제 Windows Skydive(AX/act)와 실기기 Esc·마우스 훅은 자동 테스트로 검증 불가**합니다(Linux 오프스크린·모의 전송만 검증).
     실제 HCU AX 트리 텍스트 형식(역할·이름·`isPassword` 표기)은 문서 예시 기준 파서로 대응했으며, 설치된 Skydive 0.2.3 실응답에서
     요소 파싱·`AX act` 클릭·`isPassword` 플래그가 그대로 잡히는지 실기기 확인이 필요합니다. 파싱이 안 되면 실패 폐쇄 원칙상
     이름 클릭·대상 없는 입력이 차단되므로 기능이 조용히 막힐 수 있습니다(우회 실행 없음).
  2. **Windows OCR·UIA 어댑터는 얇은 선택 어댑터**입니다. `uiautomation` 미설치·Windows OCR 언어팩 없음·Linux에서는 비활성 폴백이며,
     실기기 OCR 정확도·한국어 인식·UIA 비밀번호 판별은 검증하지 않았습니다. OCR 좌표는 줄 단위(좌표 0)로만 반환되어 OCR 요소를
     좌표 클릭에 쓰지는 않습니다.
  3. **좌표 기반 클릭은 화면 요소 사각형이 확인될 때만 허용**합니다(실패 폐쇄). AX가 사각형(bounds)을 주지 않는 화면에서는 이름/ref
     클릭만 동작합니다. Skydive `AX act` ref 클릭이 실패했을 때의 좌표 폴백은 AX 사각형이 모니터 네이티브 픽셀 기준이라고 가정합니다
     (다중 모니터 절대 좌표인 경우 오차 가능 — 실기기 확인 필요).
  4. **Pilot을 시작하는 원격/음성 진입점은 이번 버전에 넣지 않았습니다.** 엔진(`PilotEngine.run`)·트레이/HUD 상태·긴급 정지·원격
     `pilot.status`까지가 v1.5.0 범위이며, LLM이 명령을 생성해 루프를 돌리는 연결은 후속 버전 몫입니다. 유휴 타임아웃과 긴급 정지는
     단계 경계·대기 루프에서 확인하므로 한 번의 Skydive 호출이 오래 블로킹되면 그 호출이 끝난 뒤에 반영됩니다(Skydive 자체 타임아웃 30초).
  5. 위험 단어 목록은 보수적입니다(예: `로그인`, `제거`, `install`, `초기화` 버튼도 승인 필요). 일상 작업에서 승인 요청이 잦으면
     `pilot_loop.py`의 패턴을 조정할 수 있습니다.
