# aki-agent v1.15.1 — ✨ 업스케일 초상 교체 · 📂 폴더 열기 버튼 잘림 보정

`v1.15.0` 모바일 나전칠기 PWA 리모컨과 `v1.14.0` Agent Factory 기능 위에, 흐릿하던 아키 초상을 고해상도 투명 초상으로 바꾸고 5단계 결과 카드의 버튼 잘림을 고친 패치 릴리스입니다. `v1.2.0` 보이스 전용 규칙(텍스트 입력칸 0개)과 Obscura 73MB 바이너리 미번들은 그대로 유지합니다.

## 1. 업스케일 공식 아키 초상 교체 (`assets/aki_mini_avatar.png`)
- **원본**: `downloads/aki-portrait-upscaled-cutout.png` (1024×1024 RGBA, 투명 배경 컷아웃, SHA-256 `04dd5a9d277135ab4798fbeab571a5c1bac76cb08d1ef87c9e37b40cf0d939b6`).
- **중앙 크롭 & 축소**: 얼굴·상반신 비율을 기존 초상과 맞추되 귀·머리장식(흰 꽃 + 파란 리본)·가슴의 빨간 리본이 잘리지 않도록 720×720 영역 `(150, 86) ~ (870, 806)`을 잘라 **512×512 RGBA**로 **LANCZOS** 축소했습니다. 위·좌·우 테두리는 완전 투명(여백), 아래는 한복 치맛자락이 자연스럽게 이어집니다.
- **결과 파일**: `assets/aki_mini_avatar.png` — 512×512 RGBA PNG, 304,854 bytes, SHA-256 `e34f03157d9a3dde5b67d8405e8b1d433ebe5fbe83d24b35bc3131bfb169cea1` (기존 256×256 RGB 90,320 bytes에서 해상도·투명 배경 업그레이드).
- **공유 경로 유지**:
  - HUD 홈 초상·전신 로비 모드(`aki_agent/hud_window.py`), 미니 위젯 72px 원형 포트레이트(`aki_agent/mini_widget.py`)가 `resolve_hud_avatar_path` / `resolve_mini_avatar_path`로 같은 `assets/aki_mini_avatar.png`를 읽습니다.
  - Agent Factory 2단계 초상 미리보기·패키지 빌더 기본 초상도 이 파일을 사용합니다(패키지 빌더의 사용자 지정 초상 256×256 RGBA 중앙 크롭 규칙은 그대로).
  - 모바일 PWA 아이콘 `/aki-avatar.png`는 `aki_agent/remote_api.py`의 `resolve_avatar_file()`이 `assets/aki_mini_avatar.png` 바이트를 그대로 서빙하므로 별도 아이콘 파일 없이 자동으로 새 초상으로 바뀝니다.
  - `AkiAgent.spec`의 `(str(root / "assets"), "assets")` 번들 및 `aki_mini_avatar.png` 존재 확인도 그대로입니다.

## 2. Agent Factory 5단계 `📂 폴더 열기` 버튼 잘림 보정 (`aki_agent/factory_window.py`)
- **원인**: 결과 카드(`result_panel`)가 숨겨져 있던 동안의 낡은 레이아웃 높이가 남아, 패키지 생성 후 카드가 열릴 때 하위 `📂 폴더 열기` 버튼이 실제 크기 힌트(약 29~33px)보다 작은 **21px**로 압착돼 글자가 상하로 잘렸습니다.
- **수정**:
  - 전용 `QPushButton#openFolderButton` 스타일 추가 — 둥근 나전 테두리 + `padding: 9px 16px`, `font-size: 12px`로 버튼 높이 힌트를 여유 있게.
  - `btn_open_folder.setMinimumHeight(36)` + 세로 `QSizePolicy.Fixed` 정책으로 최소 높이를 항상 보장(참고: 다른 `factoryButton` 공통 패딩도 7px→8px 14px로 소폭 여유).
  - `_show_result()`에서 텍스트를 모두 채운 뒤 `result_panel.updateGeometry()` · `adjustSize()` · 상위 페이지 레이아웃 `activate()`를 호출해 새 내용에 맞게 즉시 높이를 다시 계산.
- **결과**: 960×690 및 최소 크기 880×620 오프스크린 렌더에서 `📂 폴더 열기` 버튼이 **100×36px**로 표시되고 글자 상하 여백이 온전합니다.

## 3. 버전 범프 & 미리보기
- 버전 `1.15.1` 일관 갱신: `aki_agent/__init__.py`(`__version__`), `config/agent.example.json`(`version`), `README.md`, `web/index.html`(제목·배지), `web/manifest.json` · `web/manifest.webmanifest`(설명), 기존 테스트들의 버전 계약 문자열.
- 오프스크린 미리보기 3장 재생성:
  - `downloads/aki-v1151-hud-home.png` — 나전칠기 HUD 홈(512×512 초상 원형 적용)
  - `downloads/aki-v1151-widget.png` — 미니 위젯(96×118, 72px 원형 초상, 상태별 렌더)
  - `downloads/aki-v1151-factory-step5.png` — Agent Factory 5단계 완료 카드(`📂 폴더 열기` 무잘림 확인)

## 4. 테스트
- 신규 `tests/test_v1151_upscaled_portrait_and_factory_button.py`:
  - 번들 초상 512×512 RGBA · PNG color type 6 · 크기 200~450KB · 위/좌/우 테두리 완전 투명 · 아래 테두리 한복 픽셀 존재 · 원본 컷아웃 대비 프레이밍(머리장식·리본 위치) 검증.
  - `AkiAgent.spec` 번들, `resolve_hud_avatar_path` / `resolve_mini_avatar_path` / `resolve_avatar_file`(PWA 아이콘)이 모두 새 파일을 가리키는지 확인.
  - 오프스크린 Qt: Factory 5단계 패키지 생성 후 `btn_open_folder` 높이 ≥ 36px, 세로 정책 Fixed, 버튼 Rect 안에 렌더된 텍스트가 들어가는지(픽셀 검사) 확인, 960×690 및 880×620.
  - HUD·미니 위젯이 새 초상을 예외 없이 로드·렌더하는지 확인.
- 기존 `tests/test_v1111_mini_widget_avatar.py`의 256×256·용량 계약을 512×512 RGBA 기준으로 갱신.

## 한계 (솔직히)
- 원본 업스케일 컷아웃의 머리카락 끝 실루엣에 남아 있는 미세한 계단/밝은 테두리는 그대로 상속됩니다(어두운 나전 HUD 배경 위에서는 거의 보이지 않음).
- 크롭 하단(원본 y=806) 아래로 이어지는 빨간 고름 자락 끝은 화면 밖으로 나갑니다(리본 매듭은 온전히 포함).
- Windows 실기기 DWM 반투명·실물 모니터에서의 최종 확인은 기존과 동일하게 실기기 확인이 필요합니다.
