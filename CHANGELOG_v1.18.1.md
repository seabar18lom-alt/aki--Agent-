# aki-agent v1.18.1 변경 내역

2026-12-31 · 하연님 실기기 피드백(2026-12-31 05:16 KST)
> "일단이대로 해보고 아키 유아이 말인데 말걸면 오른쪽밑에 자꾸 네모칸 나오고 이거 없애라고 한지 오래인데 그냥 가운데 위에 떠있는 원 저거면 충분하다고 말할때나 일할때는 저 원 테두리가 파동치는거면 충분해 ...다운로드든 뭐든 게이지 바도 쓸데없이 커... 그리고 호출할때 내목소리 문장 3개 그거는 누르니까 아키 유아이 밑에 켜져서 만질수도 없어 아키유아이를 옮기는것고 경고음뜨고 막혀"

UI 6건을 근본 원인부터 고쳤습니다. 새 무거운 의존성은 없습니다.

보이스 전용 규칙 유지 — 텍스트 입력 위젯·대화창은 여전히 없고, 상태 표시만 오브 하나로 통합했습니다.

## 1. 말 걸면 우하단에 뜨던 네모칸(호출 팝업) 제거 — 화면 위 가운데 원형 오브 하나로 통합

- **원인**: `aki_agent/tray_app.py`가 `create_wake_popup()`으로 만든 우하단 카드(`aki_agent/wake_popup.py`, 376px 폭)를
  `bridge.wake_show`·`wake_state`·`wake_assistant_text`·`wake_notice`에 연결해 호출·듣는 중·생각·말하기·진행률마다 표시했다.
  또 `progress_card`(320px 폭)도 우하단에 띄우고 있었다.
- **수정**:
  - `tray_app.py`에서 `wake_popup` 생성·표시·최상단 재고정·진행률 표시·핀/닫기 연결을 **전부 제거**했다.
    호출 대화 신호(`wake_show`·`wake_hide`·`wake_state`·`wake_assistant_text`·`wake_notice`)는 모두
    화면 위 가운데 원형 오브(`MiniWidget`)로만 흐른다(`_orb_apply_wake_state`, `_on_wake_show`, `_on_wake_hide` 등).
    마지막 발화·안내 문구는 화면에 띄우지 않고 오브 툴팁에만 남긴다(`set_wake_text`).
  - 호출·듣기·생각·말하기·도구 작업 어느 경로에서도 우하단 팝업이 다시 나타나지 않는다.
    `wake_popup.py` 모듈 자체는 하위 호환·기존 모듈 단위 테스트용으로만 남겨 두고, 트레이 런타임은 더 이상 import하지 않는다.
  - 우하단 진행 카드(`create_progress_card`)도 트레이 런타임에서 제거하고 진행률을 오브로 옮겼다.

## 2. 상태 피드백을 원형 오브 테두리 파동으로 통합 (`aki_agent/mini_widget.py`)

- `_MiniPortrait.set_activity()` / `MiniWidget.apply_wake_state(state)` 추가 — 호출 대화 상태를 오브 테두리에 직접 반영:
  - `listening`: 시안(`#38BDF8`) 테두리 + 잔물결 파동 + 바깥으로 퍼지는 리플 2겹
  - `thinking`: 바이올렛(`#A78BFA`) 회전 원호 + 잔물결 파동
  - `speaking`/`talking`: 민트(`#5EEAD4`) 리플(RMS 반응) + 잔물결 파동
  - `working`: 앰버(`#F5C86B`) 회전 원호 + 잔물결 파동
  - `idle`: 은은한 아이스블루 호흡 링(기존 유지), `disabled`: 흐린 링
- 테두리 파동은 원 둘레를 따라 사인 변조된 폴리라인(`_wavy_border`, 96점)으로 그려 끊김 없는 잔물결을 만들고,
  애니메이션 주기는 40ms(25fps)로 맞췄다. 상태 색은 `ORB_STATE_COLORS`로 모아 두었다.
- `idle`로 돌아오면 오버라이드가 풀리고 외형 기본 상태(`idle`/`talking`/`working`)로 복귀한다.

## 3. 다운로드·작업 게이지 바 슬림화

- **진행률(오브)**: `MiniWidget.set_progress(percent, text, state)` / `clear_progress()`
  - 초상 테두리 바로 바깥(`r + 2.4px`)의 **얇은 진행 아크(2.8px)**로 퍼센트를 표시한다. 퍼센트를 모르면 회전하는 70° 호.
    색: 진행 중 `#38BDF8`, 완료 `#34D399`, 실패 `#F87171`.
  - 오브 바로 아래 **초소형 다크 캡슐 한 줄**(`miniStatusCapsule`, 18px 높이 · 최대 16자 · 말줄임)에
    `42% 다운로드`처럼 압축한 문구를 표시한다(`compact_progress_label`). 캡슐이 보일 때만 위젯 높이가 118→138px로 늘고,
    평소에는 기존 96×118px 그대로다. 완료/실패 표시는 3초 뒤 자동으로 사라진다(PROGRESS_DONE_VISIBLE_MS=3000).
- **진행 카드 모듈**(`aki_agent/progress.py`, 지금은 트레이 런타임에서 띄우지 않음): 320→200px 폭, 막대 14→6px 높이,
  여백·글꼴 크기 축소.
- **HUD 나전 게이지**(`aki_agent/hud_window.py` `_GaugeBar`): 높이 34→26px, 트랙 6→4px, 글꼴 10px.

## 4. "내 목소리 3문장 등록" 창이 아키 UI 밑에 깔리던 Z-순서 수정

- **원인**: `_open_voice_enroll_dialog()`가 부모 없는 `QDialog()`를 `edlg.exec()`로 띄웠다.
  최상단(`WindowStaysOnTopHint`) HUD와 1초마다 `SetWindowPos(HWND_TOPMOST)`로 최상단을 재고정하는 오브(`topmost.py`)보다
  Z-순서가 낮아 뒤에 깔렸고, 모달이 끝날 때까지 HUD·오브가 비활성화됐다.
- **수정**: `tray_app.py`에 `configure_app_dialog(dialog, topmost=True)`를 추가 — 대화상자를
  **비모달(`setModal(False)` + `WindowModality.NonModal`) · 최상단(`WindowStaysOnTopHint`) · `WA_DeleteOnClose`**로 설정한다.
  `_show_app_dialog(dlg, key)`가 대화상자를 추적(딕셔너리 참조 유지)하며 `show()` → `raise_()` → `activateWindow()` →
  Windows `SetWindowPos(HWND_TOPMOST)`로 올리고, 열려 있는 동안 오브의 최상단 재고정을 멈춘다(`mini.set_topmost_paused(True)`).
  닫히면 자동으로 재개한다.
- 적용 대상: HUD 음성 탭의 `🎙️ 내 목소리 3문장 등록 열기`(`_open_voice_enroll_dialog`), 설정 창 안의 Voice ID 3문장 등록,
  설정 창(`_open_settings`), 환경 점검(`_open_env_check`), 승인 대기 창(`_open_approvals`, `ApprovalDialog`도 비모달).
  모두 `exec()` 모달 루프를 없앴다.

## 5. 아키 UI를 옮길 때 Windows 경고음이 나고 막히던 문제

- **원인**: 4번의 모달 `QDialog.exec()`가 애플리케이션 모달로 HUD·미니 위젯을 비활성화했다.
  비활성화된 창을 클릭·드래그하면 Windows가 시스템 경고음("ding")을 내고 마우스 이동을 받지 않는다.
- **수정**: 앱 대화상자를 전부 비모달로 바꿔 HUD·오브가 계속 활성 상태다. 추가로 오브 드래그 중에는
  최상단 재고정(`_refresh_topmost`)과 `raise_on_top`을 잠시 건너뛰어 드래그가 끊기지 않는다.
  HUD 드래그(`HudWindow.mousePressEvent/mouseMoveEvent`)는 그대로 동작하며, 대화상자가 떠 있어도 막히지 않는다.
- `QMessageBox.information` 같은 저장 완료 안내는 짧은 표준 메시지 창이라 그대로 두었다.

## 6. HUD 최소화 버튼 좌상단 잔상 슬라이버 수정 (`aki_agent/hud_window.py`)

- **원인**: 프레임리스 + `WA_TranslucentBackground` + `WindowStaysOnTopHint` 창을 `showMinimized()`로 내리면
  Windows DWM이 좌상단 모서리 일부만 다시 그려 슬라이버(잔상)로 남는다.
- **수정**:
  - `min_button.clicked`를 `self.showMinimized` → `self.hide_to_tray`(`self.hide()`)로 교체.
  - `changeEvent()`에서 `QEvent.Type.WindowStateChange` + `Qt.WindowState.WindowMinimized`면
    `QTimer.singleShot(0, self._hide_after_minimize)`로 최소화 상태를 풀고 `hide()`한다(작업표시줄·단축키 등으로 OS가 최소화해도 잔상 없음).
  - `show_and_raise()`가 남아 있는 최소화 상태를 먼저 풀고 `show()`·`raise_()`·`activateWindow()`한다.
    트레이 `📊 HUD 상태창` 토글·오브 클릭 복귀 모두 깨끗하게 다시 열린다.

## 확장 지점 — 초상 애니메이션 (하연님 메모: "나중에 애니메이션 생기면 애니메이션으로 작동하게 하고")

- `MiniWidget.set_avatar_frame_source(source)` / `_MiniPortrait.set_frame_source(source)`:
  `frame(phase_ms) -> QPixmap`을 가진 객체만 넘기면 초상 렌더러가 교체된다.
  기본값은 정지 PNG 소스(`_StaticAvatarSource`)이며, 나중에 GIF/APNG/프레임 시퀀스나 Live2D·QWebEngine 뷰를
  오브의 테두리 파동·진행 아크·캡슐·드래그 코드 변경 없이 붙일 수 있다. 무거운 애니메이션 인프라는 지금 넣지 않았다.

## 검증

- 로컬(리눅스 헤드리스 Qt offscreen): 전체 `python -m pytest -q` 통과 + 신규 `tests/test_v1181_ui_fixes.py`.
- Windows GitHub Actions(`release-windows.yml`): `python -m unittest discover -s tests -v` → PyInstaller 빌드 → Release zip.
- 오프스크린 렌더 시트로 상태별 파동(시안/바이올렛/민트/앰버)·진행 아크·캡슐을 확인했다(`work/aki-v1181-verify/orb-sheet.png`).
- **정직한 한계**: Windows 실제 DWM 잔상 제거·파동 애니메이션의 부드러움·대화상자 최상단 Z-순서 체감은
  오프스크린/단위 테스트로 100% 검증할 수 없어 하연님 PC에서 최종 확인이 필요하다.
