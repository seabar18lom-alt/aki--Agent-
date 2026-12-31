# aki-agent v1.19.5 변경 내역

2026-12-31 · 하연님 제보("대화 분위기 프리셋 이쪽 버튼이 좀 깨졌다" + HUD 설정 탭 스크린샷) — **🖥️ HUD 설정 탭 버튼 글자 소실(빈 박스) 수정 — 설정 페이지 `QScrollArea` + `hudButton` 최소 높이 방어**

> 진단(읽기 전용, `handoffs/🩺-아키-hud-대화-분위기-프리셋-버튼-깨짐-진단`)과 오프스크린 재현으로 확인된 사실:
> - 사용자 스크린샷(860×600): 설정 탭의 `📍 위젯 위치 초기화`, `간결 답변 모드 OFF`, `기본 비서`, `친근(반말·장난)`, `야간(잔잔)` 버튼 5개가 **13px 높이의 빈 박스**로 렌더링(첫 번째만 민트 채움, 나머지는 테두리만). `기본 비서 분위기예요.` 안내 문구는 정상.
> - 원인: v1.19.2(commit `9cfabff`)에서 `🔊 아키 목소리 크기` 패널(+92px)이 추가되며 `_build_settings_page`의 세로 요구 높이(sizeHint **583px**, minimumSizeHint **566px**)가 기본 창 860×600의 스택 가용 높이(**511px**)를 넘었고, `QScrollArea`가 없어 부족분이 압축 가능한 버튼 두 줄에 몰렸다.
> - `QPushButton#hudButton` QSS는 `padding: 7px 12px`(총 16px)뿐 `min-height`가 없어, 레이아웃이 버튼을 **33px → 11~13px**로 찌그러뜨려 Qt가 라벨 텍스트를 그릴 내용 영역이 0이 됐다(클릭 자체는 작동).
> - v1.19.2 검증용 렌더는 모의 데이터 + 다른 폰트 메트릭 환경이라 우연히 28px로 통과했고, Windows Malgun Gothic 메트릭의 실제 PC에서만 터졌다.

## 1. 설정 탭 `QScrollArea` 적용 — `aki_agent/hud_window.py` `_build_settings_page`

- 설정 페이지 내용 전체를 **`QScrollArea#hudScroll`** 로 감쌌습니다.
  - `setWidgetResizable(True)` — 창 폭에 맞춰 내용이 리사이즈되고, 세로로 넘치면 스크롤된다.
  - `setFrameShape(QFrame.Shape.NoFrame)` / `setHorizontalScrollBarPolicy(ScrollBarAlwaysOff)` — 가로 스크롤바 없음, 테두리 없음.
  - `setVerticalScrollBarPolicy(ScrollBarAsNeeded)` — 내용이 짧으면 스크롤바가 보이지 않는다.
  - 내용 위젯은 기존 `settingsPage` 그대로(`self.settings_page`), 스크롤 영역은 `self.settings_scroll`로 보관한다. 레이아웃 오른쪽 여백 8px로 스크롤바와 내용이 겹치지 않는다.
- 가로 넘침 방지: 넓은 폰트 메트릭 환경(Windows CI 실측: 에이전트 팩토리 패널 769px, 폰 리모컨 패널 777px > 뷰포트 742px)에서도 가로 스크롤 없이 내용이 뷰포트 안에 들어오도록, `fhint`(팩토리 안내 문구)와 `remote_url_label`(폰 리모컨 주소)에 가로 `QSizePolicy.Ignored` + stretch를 줘서 남는 폭에 맞춰 줄어들 수 있게 했다. 이 두 줄 덕에 내용 최소 폭이 785px → 378px(Linux Polices 기준)로 줄어 860×600과 720×480 모두 가로 스크롤 범위 0이다(X11/Windows 실기기 폰트에서는 양쪽 모두 충분한 폭이라 전체 문구가 그대로 보인다).
- 기존 위젯·시그널·핸들러(`self.voice_volume_slider`, `self.tone_buttons`, `self.btn_reset_widget_pos`, `self.btn_concise`, `self.model_buttons`, `self.btn_factory`, `self.btn_copy_remote` 등)는 이름·동작 그대로이며 `win.tab_pages["settings"]`가 이제 QScrollArea를 가리킨다(자식 위젯은 그대로 그 안에 있음).

## 2. 버튼 최소 높이 방어 + 스크롤바 QSS — `build_hud_stylesheet()`

- `QPushButton#hudButton`에 **`min-height: 14px;`** 추가.
  - Qt QSS 박스 모델에서 `min-height`는 내용 영역 기준 → 내용 14 + 패딩 7×2 + 테두리 1×2 = **최소 30px**. 글자 높이 밑으로 찌그러지지 않는다.
  - 진단 실측대로 `min-height: 30px` 단독 설정은 600 높이에서 버튼이 46px로 커져 패널이 겹쳤기 때문에, 반드시 위 1번 `QScrollArea`와 함께 적용했다.
- 스크롤 영역 스타일(나전 톤 유지):
  - `QScrollArea#hudScroll` / 뷰포트 / `settingsPage`: `background-color: transparent; border: none;` — HUD 배경(옅은 옻칠 유리+나전 그라데이션)이 그대로 비친다.
  - 세로 스크롤바: 폭 8px, 트랙 투명, `rgba(92, 225, 230, 110)` 둥근 손잡이(호버 시 `rgba(126, 231, 200, 190)`), 위/아래 화살표 버튼 0px.

## 3. 검증 (로컬 + 오프스크린 Qt)

- **신규 테스트 `tests/test_v1195_hud_settings_scroll.py`**:
  - 버전 계약(1.19.5) · `CHANGELOG_v1.19.5.md` · README · PWA 계약 · `agent.example.json` 버전.
  - QSS 계약: `QPushButton#hudButton`의 `min-height: 14px`, `QScrollArea#hudScroll` 투명 배경·슬림 스크롤바 규칙.
  - 구조 계약: `_build_settings_page` 반환값이 `QScrollArea`, `widgetResizable=True`, 가로 스크롤바 AlwaysOff, 내용 위젯 objectName `settingsPage`.
  - **오프스크린 Qt 회귀**: 기본 창 860×600에서 5개 버튼(`📍 위젯 위치 초기화`, `간결 답변 모드 OFF`, `기본 비서`, `친근(반말·장난)`, `야간(잔잔)`) 각각 실제 높이 **≥ 24px**(로컬 실측 33px), 가로 스크롤바 비표시·가로 스크롤 범위 0, 세로 스크롤 최대값 > 0(스크롤 가능), 아래로 스크롤하면 `📱 폰 리모컨` 패널·`📋 주소·토큰 복사` 버튼이 보임. 최소 창 720×480에서도 5개 버튼 ≥ 24px·가로 스크롤 범위 0. 버튼 클릭 핸들러(분위기 전환·간결 모드)가 그대로 동작.
- **오프스크린 렌더 비교 (`work/aki-v1195-verify/`)**:
  - `before_settings_860x600.png` (수정 전 재현 — 빈 박스), `baseline_repro_860x600.png` (수정 전 860×600, 버튼 11px), `baseline_repro_720x480.png` (수정 전 720×480, 버튼 2px).
  - `after_settings_860x600.png` (수정 후 — 버튼 글자 정상, 슬림 스크롤바), `after_settings_scrolled_860x600.png` (맨 아래로 스크롤 — `📱 폰 리모컨` 패널·`📋 주소·토큰 복사` 노출), `after_settings_720x480.png`, `metrics.json`(버튼 높이·스크롤 값).
- 기존 테스트 전체 통과(회귀 없음).

## 4. 기존 기능·설정 무손상 (보존 확인)

- `youtube.search_and_play`(유튜브 검색 후 바로 재생, v1.19.4) · `skydive.py` 복합 명령 가로채기 해제 · `device_missing` 방지용 디코 대리 모드 자동 재개(v1.19.4) 그대로.
- 디코 대리 모드 호출어 유사 발음 6종(`아키야`·`아키아`·`아기야`·`악기야`·`아키`·`aki`)과 선택 `wake_phrases`, 커스텀 이름(예: `별이야`), 긴 구문 우선 제거, 호출어 없는 대화 비저장(`saved_transcripts` 0), 샌드박스 하드 차단 그대로.
- `voice.output_volume`(0.0~1.5)와 HUD/폰 슬라이더, `qwen2.5:14b-instruct-q4_K_M` 모델 설정, 한국어 가드, `screen.look` 규칙 그대로.
- 이번 릴리스는 **UI 레이아웃 수정만** — 설정 스키마·`agent.json` 변경 없음. 폰 리모컨 PWA 캐시만 `pc-remote-v1195`로 올렸다(버전 표기 1.19.5).

## 한계 / 남은 확인

- Windows 실기기(Malgun Gothic 메트릭)에서의 최종 체감은 하연님 PC 자동 업데이트 후 HUD 설정 탭을 열어 확인해야 한다. 다만 이번 수정은 "내용이 넘치면 스크롤 + 버튼 최소 높이"라 폰트 메트릭과 무관하게 버튼이 30px 밑으로 찌그러지지 않는다.
- 스크롤바는 마우스 휠·드래그로 조작 가능하며, 키보드 포커스 이동 시 QScrollArea가 포커스 위젯을 자동으로 보여 준다.
