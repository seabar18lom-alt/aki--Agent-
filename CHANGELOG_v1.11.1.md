# aki-agent v1.11.1 변경 사항 (2026-12-29)

하연님이 `v1.11.0` 실기기 바탕화면 캡처에서 파란 눈알 같은 임시 미니 오브(`_MiniOrb`)를 보고 **`"별론데"`**, **`"디자인이"`**라고 솔직히 지적한 뒤 공식 아키 일러스트를 넣는 `v1.11.1`을 선택했습니다.
**파란 눈알 오브를 완전히 제거**하고, **공식 아키 초상 원형 포트레이트 + 상태 반응 글로우 링**으로 미니 위젯 디자인을 대개편했습니다.
`v1.2.0` **보이스 전용 규칙은 그대로 유지**합니다 — 미니 위젯·팝업 어디에도 텍스트 입력칸·대화창·`대화창 열기` 버튼이 없습니다. 무거운 패키지를 추가하지 않았습니다(표준 라이브러리 + 기존 PySide6만).

## 1) 번들 공식 아키 초상 — `assets/aki_mini_avatar.png` (신규)

- 원본 공식 아키 일러스트(`outfitB` 정통 한복 은발 아키 정면 상반신)에서 **얼굴·어깨 중심 정사각 크롭(520×520)** 후 LANCZOS 리사이즈한 **256×256 PNG**(RGB, 약 90KB, `optimize=True`).
- `AkiAgent.spec`의 `datas`에 `assets/` 트리 전체가 `_MEIPASS/assets`로 번들되므로 PyInstaller `dist/AkiAgent.exe` 안에서도 `sys._MEIPASS/assets/aki_mini_avatar.png`로 깨지지 않고 로드됩니다. spec에 파일 누락 시 빌드를 멈추는 확인(`assets/aki_mini_avatar.png`)을 추가했습니다.
- `resolve_mini_avatar_path(config, base_dir)`가 ① `config.hud.avatar_path`(외부 PNG) → ② `base_dir/assets/aki_mini_avatar.png` → ③ 패키지 루트 `assets/aki_mini_avatar.png` → ④ `sys._MEIPASS/assets/aki_mini_avatar.png` 순으로 찾습니다.

## 2) 미니 위젯 디자인 대개편 — `aki_agent/mini_widget.py`

- **파란 눈알 `_MiniOrb` 완전 제거** — 평면 파란 원 + 회색 점 그리기 코드를 지우고 `_MiniPortrait`(초상 원형 포트레이트)로 교체했습니다.
- **원형 마스크 초상**: `QPainterPath.addEllipse(...)` + `p.setClipPath(...)`로 72×72px 원 안에 초상을 채우고, 아래쪽에 은은한 디테일 섀도우·얇은 글래스 림·상단 하이라이트를 얹었습니다. 초상 뒤에는 **부드러운 드롭 섀도우**가 있습니다.
- **세련된 상태 반응 글로우 테두리 링**:
  - `idle`: 은은한 **슬레이트/아이스블루**(`#9CC4E4`) 숨쉬는 링 + 옅은 외곽 링.
  - `talking`: 밝은 **민트/시안**(`#5EEAD4`) 펄스 — RMS 레벨에 따라 링 굵기·글로우 세기·초상 미세 줌이 살짝 변하고, 물결 리플 2겹이 퍼집니다(TTS RMS 미연결 시 합성 맥동).
  - `working`: 부드러운 **앰버/골드**(`#F5C86B`) 회전 원호 + 꼬리 점.
  - **감정별 은은한 포인트**: neutral이 아니면 감정 색(happy·sad·angry·surprised·embarrassed) 헤일로와 아래쪽 44° 포인트 호를 더합니다.
- **크기 균형 조정 `96×118px`**: 초상 원형 **72×72px** + 글로우/링/섀도우 여유를 담은 포트레이트 위젯 88×88px + **반투명 다크 알약형 `AKI ●` 라벨 배지**(높이 20px, 둥근 모서리, 상태 링 색을 얇은 테두리·점에 동기화).
- **폴백**: 이미지 파일이 없거나 로드 실패(`QPixmap.isNull()`) 시에도 옛 눈알이 아니라 깔끔한 **모노그램 `A` 디스크 + 네온 링** 폴백을 그립니다.
- **외형 팩 교체 호환**: 선택 설정 `config.hud.avatar_path`(기본 `""`=번들 아키)에 외부 PNG 경로를 넣으면 초상을 바로 교체합니다. `MiniWidget.reload_avatar()`, `MiniWidget.set_avatar_pixmap(pixmap)`, `has_avatar_pixmap()`, `avatar_path_used()` 헬퍼를 추가했고 `apply_config()`가 `avatar_path` 변경을 감지해 자동 재로드합니다.
- 위젯 위치 계산·드래그·우클릭 메뉴·클릭 투과·최상단 재고정(`topmost.py`)·`AppearanceBridge` 구독 등 v1.11.0 동작은 그대로입니다.

## 3) 설정 · 트레이 · 패키징

- `config.hud.avatar_path`(문자열, 기본 `""`) 추가: `HudConfig.from_mapping/to_dict`(문자열만 허용·앞뒤 공백 제거·512자 상한), `validate_config()` 검증, `update_hud_config(avatar_path=...)` 저장.
- `config/agent.example.json`: `version` `1.11.1`, `hud.avatar_path: ""`, `hud` note 갱신.
- `tray_app.py`: `create_mini_widget(..., base_dir=controller.base_dir)`로 전달.
- 버전: `aki_agent/__init__.py` `__version__ = "1.11.1"`. `requirements.txt` 변경 없음.

## 4) 미리보기 · 테스트 · 한계

- 신규 테스트 `tests/test_v1111_mini_widget_avatar.py`:
  1. 버전/문서/예시 설정/스펙 계약(1.11.1) + `v1.2.0` 보이스 전용 회귀 없음
  2. 번들 `assets/aki_mini_avatar.png` 존재·PNG IHDR 256×256·용량·`AkiAgent.spec` 번들 확인
  3. `resolve_mini_avatar_path` 번들/외부 교체/없는 외부 경로 시 번들 폴백, `HudConfig.avatar_path`·`update_hud_config`·`validate_config` 검증
  4. PySide6 오프스크린: 초상 로드(`has_avatar_pixmap() == True`), `96×118`·포트레이트 88×88·초상 지름 72, 텍스트 입력 위젯 0개, `idle`/`working`/`talking`×감정 렌더링 예외 0건, 상태별 픽셀 변화, 모노그램 폴백 렌더링
  5. `set_avatar_pixmap`·`apply_config(avatar_path)`·`reload_avatar()` 외부 초상 교체/복귀
  6. 미리보기 시트 렌더(KST 2026-12-29, `/workspace/downloads/aki-v1111-widget-preview.png`)
- 로컬 렌더링 미리보기에서 아이스블루 idle 링 · 민트 talking 펄스 · 앰버 working 회전 호 · 감정 포인트 · 모노그램 폴백을 확인했습니다.
- **Windows CI에서 드러난 승인 큐 읽기/쓰기 경합 수정 (`aki_agent/approval.py`, v1.10.0부터 잠재)**: `ApprovalQueue._save_all`의 `tmp.replace()`가 다른 스레드가 `pending_actions.json`을 읽는 순간 Windows 공유 위반(`PermissionError`)으로 실패할 수 있고, 반대로 쓰기 중 `read_text`가 짧은 `PermissionError`/`FileNotFoundError`를 낼 수 있었습니다. 쓰기 tmp 파일 이름을 프로세스·스레드별로 고유하게 하고, 쓰기·읽기 모두 짧게 최대 25회 재시도(끝까지 실패하면 숨기지 않고 오류로 올림)하도록 바꿨습니다. `tests/test_v1111_mini_widget_avatar.py`에 읽기/쓰기 일시적 오류 재시도·지속 오류 실패 폐쇄·동시 읽기 스트레스 테스트를 추가했습니다.
- **한계(솔직히)**:
  1. Windows 11 실제 작업표시줄 위 DPI 스케일링·반투명 그림자·`AkiAgent.exe`(_MEIPASS) 렌더링은 자동 테스트(Linux 오프스크린)로 완전히 검증할 수 없어 Windows 실기기 확인이 필요합니다.
  2. 원본 일러스트가 밝은 하늘색 배경의 1024×1024 이미지라 얼굴·어깨 정사각 크롭을 그대로 원형 마스크 안에 넣었습니다(배경 제거 투명 누끼는 하지 않음 — 초상 배경이 하늘색 그대로 보입니다). 투명 배경 초상이 필요하면 `config.hud.avatar_path`로 교체할 수 있습니다.
  3. 감정 포인트 호·리플은 50ms 타이머의 `phase` 기반 애니메이션이라 정지 캡처(미리보기 PNG)에는 한 프레임만 보입니다.
