# aki-agent v1.19.2 변경 내역

2026-12-31 · 하연님 요청("내가 슬라이더로 조절하는게 좋은데") — **아키 목소리 음량 슬라이더 UI (PC HUD 설정 탭 + 폰 리모컨 ⚙️ 설정 탭)**

> v1.19.1에서 추가한 `voice.output_volume`(0.0~1.5, 기본 1.0)을 파일 편집·재시작 없이
> **슬라이더로 0%~150% 직접 조절 → 저장 즉시 다음 아키 발화부터 바로 반영**되게 했습니다.
> PC HUD와 폰 리모컨 어느 쪽에서 바꾸든 `config/agent.json`의 `voice.output_volume` 하나만 원자적으로 저장되고,
> 실행 중인 보이스 엔진에 즉시 반영됩니다 (다른 설정·`brain.ollama_model`·`remote_api.token` 등은 100% 보존).

## 1. 라이브 반영 (재시작 불필요) — `aki_agent/voice.py`

- **`VoiceEngine.set_output_volume(value)` · `output_volume()`** — 런타임 중 음량을 즉시 바꿉니다.
  `resolve_output_volume`과 같은 **0.0~1.5 클램프**를 적용하고, 잘못된 타입(bool·문자열·NaN/Inf 등)은
  `ValueError`를 올리며 기존 값은 그대로 유지합니다. 다음 `speak()`부터 새 gain이 적용됩니다.
- **`coerce_output_volume(raw)`** — 슬라이더·리모컨 API 입력을 0.0~1.5 실수(소수점 4자리)로 정규화.
  범위 밖 숫자는 0.0(무음)/1.5(최대)로 클램프, 잘못된 타입은 ValueError.
- **`output_volume_percent(volume)`** — 0.0~1.5를 표시용 0~150%로 변환.

## 2. 설정 저장 — `aki_agent/config.py`

- **`update_voice_output_volume(base_dir, value)`** — `config/agent.json`의 `voice.output_volume`만 원자적으로 저장
  (`agent.json.tmp` 작성 → `os.replace`). 기존 파일의 다른 키(모델·토큰·voice의 나머지 키 등)는 **그대로 보존**하며
  비밀값·설정 본문은 로그에 남기지 않습니다. 잘못된 타입은 `ConfigError`.

## 3. 폰 리모컨 API — `aki_agent/remote_api.py`

- **`GET /api/voice/volume`** — 인증(Bearer/세션 토큰) 필수. 현재 값을
  `{"ok", "output_volume", "percent", "min": 0.0, "max": 1.5, "default": 1.0}`으로 돌려줍니다.
- **`POST /api/voice/volume`** — 인증 필수 + 기존 POST CSRF 검사. 본문 `{"output_volume": 1.3}`.
  - 정상 → 200 + 저장된 `output_volume`·`percent`·안내 문구. `config/agent.json` 원자 저장 +
    `TrayController`를 통해 **실행 중 VoiceEngine에 즉시 반영**.
  - 범위 밖 숫자(예: 2.0, -0.5) → **0.0/1.5로 클램프**해 저장.
  - 잘못된 타입(문자열·null·bool·배열·NaN) 또는 필드 누락 → **400 `invalid_output_volume`** (설정 파일 무변경).
  - 무인증 → 401, 다른 출처 Origin/Sec-Fetch-Site → 403.
- `RemoteAPIServer(..., voice_volume_provider=..., voice_volume_setter=...)` 콜백을 새로 받습니다.
  콜백이 없으면(CLI 단독 리모컨 등) `config/agent.json`을 직접 읽고 원자 저장합니다.
- `aki_agent/tray_app.py`: `TrayController.voice_output_volume()` · `set_voice_output_volume(value)` 추가.
  마지막으로 만든 `VoiceEngine`을 보관해 두고 `set_output_volume()`으로 즉시 반영하며, `cfg.raw["voice"]`도 갱신하므로
  이후 새로 만들어지는 엔진에도 같은 값이 적용됩니다. `hud_snapshot()`에 `voice_output_volume`을 포함합니다.

## 4. PC HUD 설정 탭 슬라이더 — `aki_agent/hud_window.py`

- 나전칠기 통합 HUD **⚙️ 설정 탭**에 `🔊 아키 목소리 크기` 패널 추가:
  - `QSlider` 가로 슬라이더 **0%~150%, 5% 단위(step 5%), 기본 100%**, 오른쪽에 현재 **숫자 표시(`100%`)**.
  - 드래그 중에는 300ms 디바운스(연속 변경을 한 번만 저장) 후 저장, **손을 떼면(릴리스) 즉시 저장**.
  - 현재 값으로 초기화되고, 폰 리모컨에서 바꾼 값도 다음 스냅샷(1.5초)에서 슬라이더에 동기화됩니다.
    (사용자가 슬라이더를 잡고 있거나 저장 대기 중일 때는 스냅샷이 덮어쓰지 않습니다.)
  - 나전 패널과 같은 나전칠기 톤 QSS(`QSlider#hudSlider` — 청록→연보라→민트→로즈 그라데이션 트랙, 진주 핸들).
  - 순수 함수 `snap_voice_volume_pct()`로 잘못된 값은 100%, 범위 밖은 0/150으로 안전 처리.

## 5. 폰 리모컨 ⚙️ 설정 탭 슬라이더 — `web/*`

- **`web/index.html`**: ⚙️ 설정 탭에 `🔊 아키 목소리 크기` 카드(`#cardVoiceVolume`) —
  `<input id="voiceVolumeSlider" type="range" min="0" max="150" step="5" value="100">` + 현재 `%` 표시(`#voiceVolumeValue`).
- **`web/app.js`**: 설정 탭 진입·새로고침 때 `GET /api/voice/volume`으로 현재 값 동기화,
  드래그(`input`) 중 350ms 디바운스 저장, 손을 떼면(`change`) 즉시 `POST /api/voice/volume` 저장 + 성공 토스트
  ("아키 목소리 크기를 130%로 바꿨어요. 다음 말부터 바로 적용됩니다."). 실패 시 토스트 안내 후 서버 값으로 복원.
- **`web/styles.css`**: 나전칠기 그라데이션 트랙(`#5CE1E6 → #B692F6 → #7EE7C8 → #F4A8C7`)과 진주 핸들의
  터치 타깃 44px+ 슬라이더 스타일(WebKit·Firefox 모두).
- **`web/sw.js`**: 캐시 버프 `pc-remote-v1191` → **`pc-remote-v1192`** (network-first 유지).
  Android APK는 WebView가 PC `web/*`를 그대로 불러오므로 별도 APK 재빌드가 필요 없습니다.

## 6. 검증 — `tests/test_v1192_voice_volume_slider.py` (신규)

- **버전 계약(1.19.2)**: `__version__` · `agent.example.json` · `CHANGELOG_v1.19.2.md` · README · web 배지/manifest/sw 캐시.
- **`coerce_output_volume`**: 경계 0·0.05·1.0·1.3·1.5, 범위 밖 클램프(2.0→1.5, -1→0.0), 잘못된 타입(문자열·null·bool·배열·NaN/Inf) → ValueError.
- **`VoiceEngine.set_output_volume` 라이브 반영**: 같은 엔진 인스턴스에서 1.0 → 0.5로 바꾼 직후 다음 `speak()`의 WAV 샘플이 절반,
  1.5 부스트 포화 클램프, 잘못된 값은 예외 + 기존 값 유지, `output_volume()` 반환값.
- **설정 파일 보존**: `brain.ollama_model`·`remote_api.token`·voice의 다른 키·사용자 커스텀 키가 그대로 남고
  `voice.output_volume`만 바뀜, `.tmp` 잔여 파일 없음, 로그에 토큰 미노출, 범위 밖 클램프, 잘못된 타입 `ConfigError`.
- **리모컨 API 종단(실제 HTTP)**: 무인증 GET/POST 401 · CSRF 403 · 기본값 1.0/100% · POST 1.3 저장·조회 일치 ·
  경계 0·1.0·1.5 · 범위 밖 클램프 · 잘못된 타입/누락 400(파일 무변경) · 콜백으로 실행 중 엔진에 즉시 반영 → 다음 발화 gain 확인.
- **`TrayController`**: `set_voice_output_volume`이 파일 저장 + `cfg.voice` + 실행 중 엔진(`_last_voice_engine`) 즉시 반영, `hud_snapshot()["voice_output_volume"]`.
- **PC HUD 슬라이더(PySide6 오프스크린)**: 슬라이더 존재·범위 0~150·단위 5·기본 100%·라벨 `100%` ·
  스냅샷 `voice_output_volume 1.3` → 130% 동기화 · 값 변경 → 라벨 즉시 갱신 + 디바운스 타이머 → 액션 `set_voice_output_volume` 호출(1.35) ·
  릴리스 즉시 저장 · 드래그/저장 대기 중 스냅샷이 덮어쓰지 않음 · 5% 스냅 · `snap_voice_volume_pct` 순수 함수.
- **폰 UI 계약**: HTML 슬라이더 요소·`min=0 max=150 step=5`·JS 이벤트(`input`/`change`)·CSS 나전 색·44px 타깃·
  Playwright 모바일 뷰포트(390×844) 실제 화면에서 설정 탭 슬라이더 조작→저장→토스트→값 유지 확인(캡처 PNG 별도 저장).

## 한계(솔직히)

- 실제 Windows 스피커에서의 체감 크기는 이번에도 로컬 PCM 값 검증으로만 확인했고, 하연님 PC에서 슬라이더를 한 번 움직여 들어 보는 확인이 필요합니다.
- `1.0` 초과(150% 부스트)는 v1.19.1과 같은 디지털 gain이라 이미 큰 소리는 포화되어 찌그러질 수 있습니다(자동 리미터 없음).
- ffmpeg 없이 MP3로 재생되는 예외 경로에서는 1.0 미만 감쇠만 적용됩니다.
- HUD 슬라이더 저장은 300ms 디바운스/릴리스 시점이며, 값 변경이 PC의 `agent.json` 쓰기와 겹쳐도 파일 잠금 시 잠시 기다렸다 기록됩니다.
