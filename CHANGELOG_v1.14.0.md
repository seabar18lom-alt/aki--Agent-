# aki-agent v1.14.0 — 🧩 Agent Factory (5단계 에이전트 생성 마법사)

2026-12-30 02:20 KST, 하연님 확정:
**"아키 v1.13.0 기반 ‘생성 마법사’ 툴 먼저 (이름·호출어·성격·목소리·초상·테마 → 패키지 1개 · 추천)"**

아키를 만들었던 과정(이름·호출어·성격·목소리·초상·테마)을 누구나 클릭 몇 번으로 따라 해
자기만의 AI 에이전트(예: 경록님용 에이전트)를 **패키지 1개**로 뽑을 수 있는 **Agent Factory**를 추가했습니다.

## 1. 핵심 패키지 빌더 — `aki_agent/factory_builder.py` (신규 · 순수 Python · Qt 독립)

- **`AgentBlueprint` dataclass** — 직렬화(`to_dict`/`from_dict`)와 단계별 검증(`validate`/`validate_step`) 포함:
  1. **기본 설정**: `agent_name`(예: `"아키"`, `"루나"`), `wake_phrase`(예: `"아키야"`, `"루나야"`),
     `persona_tone`(`default`/`friendly`/`night`), `persona_prompt`(성격 한 줄, 최대 500자), `language`(`ko`)
  2. **외형**: `avatar_image_path`(PNG/JPG 검증 → **256×256 RGBA 정사각형 중앙 크롭** 복사; 미선택 시 **이름 모노그램 폴백**),
     `hud_theme` 3종(`najeon_dark` 나전칠기 다크 / `midnight_cyan` 미드나잇 시안 / `warm_hanji` 웜 한지),
     `widget_anchor`(`top_center` 화면 위 가운데 / `bottom_right` 화면 우하단)
  3. **목소리**: `tts_mode`(`edge_tts` 기본 무료 모드 — 가중치 없이 바로 생성 / `gpt_sovits` — `.pth`·`.ckpt`·`.wav` 3개 존재·확장자 검증 후 복사)
  4. **기능 스위치**: `ollama_model`(`qwen2.5:7b` / `qwen2.5:14b-instruct-q4_K_M`),
     `browser_backend`(`auto`/`obscura`/`playwright`/`stdlib`), `discord_proxy_enabled`(기본 `False` 안전 기본값),
     `concise_mode`(기본 `False`), `pilot_enabled`(기본 `True`), `allow_remote_mailbox`(기본 `False`)

- **`build_agent_package(blueprint, output_dir, *, template_dir=None, create_zip=True)`** — `output_dir/{safe_slug}/` 생성:
  - `config/agent.json` — 템플릿(`config/agent.example.json`)에 블루프린트를 반영하고 **`load_config()`/`validate_config()`를 실제로 통과**함을 검증
    (호출어 `wake_word.phrases`, `persona_tone`, `brain.ollama_model`, `brain.concise_mode`, `voice.provider`, `voice.gpt_sovits.*`,
    `hud.avatar_path`/`theme`/`widget_anchor`, `tools.browser_backend`, `pilot.enabled`, `discord_proxy.*`, `remote_jobs.enabled`, `agent_factory` 메타)
  - `config/persona.{slug}.json` — 이름·성격 한 줄을 반영한 페르소나(`paths.persona_file`)
  - `assets/aki_mini_avatar.png` — 고른 초상 크롭 복사(256×256 RGBA PNG) 또는 순수 Python 모노그램(테마 그라데이션 + 자개 링 + 첫 글자, 한글 자모 렌더링 포함)
  - `assets/voice/` — GPT-SoVITS 선택 시 `.pth`/`.ckpt`/`.wav` 복사(파일명 충돌 시 안전한 접미사)
  - `manifest.json` — 생성 시각(ISO), `factory_version: "1.14.0"`, 블루프린트 요약(원본 PC 절대 경로 제외),
    테마 토큰, **파일 SHA-256 목록**, `file_count`, `total_bytes`
  - `README_START.md` — 비개발자용 **3줄 실행 안내** + `VB-Cable`/`Obscura` 선택 안내 + 한계
  - `run_agent.bat` — Windows UTF-8 안전 실행 스크립트(`chcp 65001`, `PYTHONUTF8=1`, 기존 `agent.json`은 `.bak` 백업) · **셸 인젝션 문자 제거**(`sanitize_bat_text`)
  - 선택 시 `output_dir/{safe_slug}.zip` 자동 압축(`{slug}/...` 구조)

- **보안 가드**:
  - `safe_slug()` — 한글/영문/숫자/`-`/`_`만 남기고 공백·문장부호·슬래시·점을 `-`로 접어 **경로 탈출(`..`, 절대 경로, 드라이브 문자) 차단**,
    Windows 예약어(`CON`/`PRN`/`AUX`/`NUL`/`COM1..9`/`LPT1..9`)는 `-agent`를 붙여 차단, 길이 48자 상한, 빈 값은 `agent` 폴백
  - 원본·패키지 안의 **심볼릭 링크 거부**, 모든 상대 경로 `_safe_relpath()` 검사, zip 생성 후 **엔트리 경로 탈출 0건** 재검증, 중복 엔트리 거부
  - 같은 이름의 폴더/zip이 있으면 `-2`, `-3`…을 붙여 **중복 덮어쓰기 방지**(실패 시 반쪽 패키지 정리)
  - 성인/NSFW 모드·숨은 성인 토글 없음. Obscura 73MB 바이너리는 패키지에 넣지 않음(안내만).

## 2. 나전칠기 스타일 5단계 생성 마법사 UI — `aki_agent/factory_window.py` (신규 · PySide6 지연 import)

- v1.13.0의 나전칠기 반투명 다크 글라스 스타일 토큰 재사용 — **프레임리스 + 우상단 `− / ×` + 좌측 5단계 스텝 인디케이터**.
- **5단계**:
  - **1단계 · 기본**: 에이전트 이름 · 호출어 · 분위기 프리셋(`기본 비서 / 친근(반말·장난) / 야간(잔잔)`) · 성격 한 줄
  - **2단계 · 외형**: 초상 이미지 선택(실시간 **원형 홀로 링 미리보기**, 미선택 시 모노그램) · HUD 테마 3종(`나전칠기 다크` / `미드나잇 시안` / `웜 한지`) · 위젯 기본 위치(`화면 위 가운데` / `화면 우하단`)
  - **3단계 · 목소리**: `기본 TTS (바로 사용)` vs `GPT-SoVITS 내 목소리(.pth/.ckpt/.wav)` — 가중치 경로 선택 패널
  - **4단계 · 기능**: `7b / 14b` · 브라우저 백엔드(`auto/obscura/playwright`) · `디코 대리 모드(기본 OFF)` · 간결 답변 모드 · 파일럿
  - **5단계 · 생성**: 최종 요약 카드 + **`📦 패키지 생성`** 버튼 → 완료 경로 + **`manifest.json` SHA-256** + zip 정보 + **`📂 폴더 열기`** 안내
- 단계 이동 시마다 해당 단계 검증 오류를 하단 배너로 안내하고, 오류가 있으면 넘어가지 않습니다.
- **트레이 통합**: `aki_agent/tray_app.py` 트레이 메뉴 **`🧩 새 에이전트 만들기 (Factory)`** · HUD 설정 탭 버튼(`self.btn_factory`, 액션 `open_factory`)
- **CLI**: `aki-agent factory` (`--name/--wake/--tone/--persona/--avatar/--theme/--anchor/--tts/--pth/--ckpt/--wav/--model/--browser/--discord/--concise/--no-pilot/--remote-mailbox/--output/--no-zip/--json/--gui`)
  — 이름을 주면 헤드리스 패키지 생성(JSON 출력 가능), 비우거나 `--gui`면 마법사 창.
- **별도 실행 진입점**: `scripts/run_factory.py` (소스 체크아웃·zip 안에서 실행).
- **`AgentFactory.exe` 별도 빌드 포함 여부 판단 — 넣지 않음**: v1.13.0 `aki-agent-1.13.0.zip`이 이미 **132,964,385 bytes**이고
  `AkiAgent.exe`와 같은 PySide6 런타임을 가진 exe를 하나 더 빌드하면 CI 빌드 시간·zip 용량이 약 2배가 되어 과도합니다.
  대신 **AkiAgent.exe 안에 `factory_window`·`factory_builder`를 포함**(`AkiAgent.spec` hiddenimports)해 트레이 메뉴·HUD 설정 탭에서
  바로 열고, CLI `aki-agent factory`·`scripts/run_factory.py`로도 같은 마법사를 제공합니다.

## 3. 설정·미니 위젯 연결

- `config/agent.example.json`에 `hud.widget_anchor`(`top_center`), `hud.theme`(`najeon_dark`) 추가, 버전 `1.14.0`.
- `aki_agent/config.py` — `hud.widget_anchor`(top_center/bottom_right)·`hud.theme`(najeon_dark/midnight_cyan/warm_hanji) 검증.
- `aki_agent/mini_widget.py` — `HudConfig.widget_anchor` 파싱·저장, `resolve_widget_position()`이 저장 좌표가 없을 때
  `bottom_right`면 화면 우하단(작업표시줄 시계 위 여백), 아니면 위 가운데로 배치.
- `AkiAgent.spec` — `aki_agent.factory_builder`, `aki_agent.factory_window` hiddenimports 추가.

## 4. 테스트 — `tests/test_v1140_agent_factory.py`

- `AgentBlueprint` 검증(이름/호출어 공백 거부, 잘못된 확장자/누락 가중치 거부, 예약어/경로 탈출 slug 차단, 직렬화 라운드트립)
- `build_agent_package()` 실제 생성 → `config/agent.json`이 기존 `load_config()`/`validate_config()` 통과 + `manifest.json` SHA-256 전부 일치
  + zip 엔트리 검증(경로 탈출 0건) + 심볼릭 링크 거부 + 중복 이름 `-2` 방지
- `edge_tts` 기본 모드(가중치 없이 즉시 생성) + `gpt_sovits` 모드(가중치 3개 복사·경로 반영) 검증
- 초상 256×256 RGBA 중앙 크롭 · 모노그램 폴백 · `run_agent.bat` 인젝션 문자 제거
- CLI `aki-agent factory --name ... --json` 헤드리스 E2E
- 오프스크린 Qt 5단계 전환·검증 오류 안내·패키지 생성 버튼 E2E · 미리보기 PNG(`QWidget.grab().save()`)
- `v1.2.0` 보이스 전용 규칙 회귀 없음(HUD에 텍스트 입력칸 없음) · HUD 설정 탭 팩토리 버튼/트레이 메뉴 연결
- 미리보기: `downloads/aki-v1140-factory-step1.png`, `downloads/aki-v1140-factory-step2.png`, `downloads/aki-v1140-factory-step5.png`

## 한계 (솔직히)

- **목소리 자동 학습 미포함** — GPT-SoVITS는 이미 학습된 `.pth`/`.ckpt`/`.wav` 가중치 3개를 복사해 연결만 합니다.
- **뮤즈 v0.4 파츠 팩 자동 호환은 추후** — 생성 패키지는 `v1.14.0` 설정·초상 PNG·모노그램까지만 다룹니다.
- `AgentFactory.exe` 별도 실행 파일은 넣지 않았습니다(위 판단 참고) — 트레이 메뉴·HUD 설정 탭·CLI·`scripts/run_factory.py`로 열 수 있습니다.
- 초상은 PNG는 순수 Python 디코더로도 처리하지만, JPG는 Pillow 또는 PySide6(Qt)가 필요합니다(Windows 배포본은 PySide6 포함).
- 생성된 패키지는 `run_agent.bat`으로 기존 aki-agent 폴더에 설정·초상을 복사해 적용합니다(PC별 모니터 좌표·장치 이름 등은 각 PC에서 다시 잡혀요).
- 실제 Windows DWM 투명 블러·실기기 마우스 드래그는 실기기 확인이 필요합니다(오프스크린 렌더링으로 검증).
- v1.2.0 보이스 전용 규칙 유지 — HUD·미니 위젯에는 텍스트 입력칸·대화창이 없습니다(팩토리는 에이전트를 만드는 별도 마법사 창).
