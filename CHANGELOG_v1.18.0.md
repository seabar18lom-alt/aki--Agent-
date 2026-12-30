# aki-agent v1.18.0 변경 내역

2026-12-30 · 하연님 요청("비전(화면 보기) 기능을 넣어 달라" — 하스스톤 같은 카드 게임도 나중에 화면을 보고 판단할 수 있게) + 실기기 확인 결정적 오류 반영(`gemini-2.5-flash` HTTP 404)

## 1. 새 읽기 전용 도구 `screen.look` — 화면 보기(비전) (`aki_agent/vision_tools.py` 신규)

아키가 말로 화면에 무엇이 보이는지 / 무엇을 눌러야 하는지 물으면 **그 순간에만** 주 모니터 화면을 한 번 캡처해
비전 모델(Gemini OpenAI 호환 API)에게 보여 주고 한국어로 답을 돌려받습니다.

- **도구 이름·등급**: `screen.look` · `risk_level=read_only` · 승인 게이트 없음(기존 `RiskPolicy` 규칙 그대로, 제한 패턴에 걸리지 않는 설명·태그).
  파라미터: `question`(선택 — 무엇을 볼지/무엇을 눌러야 하는지), `monitor`(선택 — 기본 1 = 주 모니터).
- **캡처 순서(디스크 저장 없음)**:
  1. Skydive MCP `screenshot` 도구의 **원본 base64**(`SkydiveClient.call_tool` 직접 호출 — `outputs/skydive/`처럼 파일로 저장하지 않음)
     `monitor`·`max_width`·`max_height`를 함께 전달합니다.
  2. 실패 시 **기존 폴백**인 PySide6 `QScreen.grabWindow(0)`을 메모리(QBuffer)로 PNG 인코딩.
  3. 그래도 실패하면 Pillow `ImageGrab.grab()`.
  - 세 경로 모두 실패하면 `status="capture_failed"`와 한국어 사유를 돌려줍니다(크래시 없음).
- **이미지 전처리**: `vision.max_width`(기본 1600)·`vision.max_height`(1200) 안에 맞게 Pillow로 LANCZOS 축소 후 PNG 인코딩하고,
  결과가 `vision.max_image_bytes`(기본 2,000,000)를 넘으면 64px 하한까지 단계적으로 더 줄입니다.
  Pillow가 없으면 Qt `QImage`로 같은 작업을 하고, 둘 다 없으면 **원본 그대로** 보냅니다.
- **전송**: `brain.fallback_api`의 OpenAI 호환 `{base_url}/chat/completions`에
  `messages[].content` 배열 `{type: "image_url", image_url: {url: "data:image/png;base64,..."}}`로 보냅니다.
  모델은 `vision.model`(기본 `gemini-3.5-flash-lite`)을 쓰고, `brain.fallback_api`의 키 환경 변수(기본 `GEMINI_API_KEY`)·
  `base_url`·비용 단가·일일 비용 상한(`DailyCostTracker`)을 공유합니다.
  한국어가 아닌 응답이면 한국어 전용 지시를 붙여 1회 재요청합니다.
- **API 비활성/키 없음 폴백(프라이버시)**: `brain.fallback_api.enabled=false`이거나 API 키 환경 변수가 비어 있으면
  **화면을 캡처조차 하지 않고** `status="vision_unavailable"`과 "비전 모델을 쓸 수 없어요 …" 한국어 안내를 돌려줍니다.
  `vision.enabled=false`면 도구 자체를 등록하지 않습니다.
- **응답 필드**:
  - 성공: `ok: true`, `status: "ok"`, `description`(한국어 답), `question`, `model`, `monitor`, `capture_source`
    (`skydive`·`qt_qscreen`·`pillow_imagegrab`), `image`(`width`·`height`·`original_width`·`original_height`·`bytes`·`resized`·`resampler`),
    `estimated_cost_usd`, `captured_at`.
  - 실패: `ok: false`, `status`(`vision_disabled`·`vision_unavailable`·`cost_limit`·`capture_failed`·`api_error`·`empty_response`), `message`(한국어).
- **프라이버시**: 캡처는 도구가 호출될 때만(상시 캡처·백그라운드 캡처 없음). 캡처 이미지는 메모리에서만 다루며 디스크에 파일을 만들지 않고,
  로그에는 `monitor`·모델명·해상도·바이트 수·출처만 남깁니다(base64·전송 본문·API 키 절대 미기록). 응답 dict에도 이미지·키를 담지 않습니다.
- **시스템 프롬프트·도구 설명**: `tool_loop.py` `VISION_SCREEN_RULE_KO` — "`screen.look`은 사용자가 화면에 무엇이 보이는지·무엇을 눌러야 하는지 물을 때만 호출, 상시 캡처·반복 호출 금지"를
  `build_tool_loop_guidance_ko()`에 추가하고 도구 설명에도 같은 규칙을 적었습니다.
- **디코 대리 모드 샌드박스**: `discord_proxy.HARD_BLOCKED_TOOL_PREFIXES`에 `"screen."`, `HARD_BLOCKED_TOOL_NAMES`에 `"screen.look"` 추가 —
  디코 대리 모드에서는 하드 차단(대화 전용). `SANDBOX_SAFE_TOOLS`에는 넣지 않았습니다.
- **주입 지점**: `build_assistant_tool_registry()`가 `vision.enabled`(기본 true)일 때 `resolve_vision_controller()`로 등록하며,
  `TrayController._default_brain`과 `cli.build_components`가 `DailyCostTracker`의 `can_spend`/`record`를 연결합니다.

## 2. Gemini 기본 모델 `gemini-2.5-flash` → `gemini-3.5-flash-lite` (실기기 HTTP 404 오류 수정)

집 PC에서 실제 `GEMINI_API_KEY`로 확인한 오류:

> HTTP 404 — `This model models/gemini-2.5-flash is no longer available to new users. Please update your code to use models/gemini-3.5-flash-lite for the latest features and improvements.`

- `config/agent.example.json`의 `brain.fallback_api.model`과 새 `vision.model` 기본값을 **`gemini-3.5-flash-lite`**로 교체했습니다.
- `aki_agent/tray_app.py`(설정 로드 기본값·저장·설정 창 입력칸·저장 버튼 5곳)와 `aki_agent/env_check.py` 기본값도 `gemini-3.5-flash-lite`로 교체했습니다.
- **자동 마이그레이션 (`aki_agent/config.py`)**:
  - 로드 시 `_apply_v1180_migrations`: 사용자 `config/agent.json` 버전이 1.18.0 미만이고 `brain.fallback_api.model`(또는 `vision.model`)이
    구버전 기본값 **`gemini-2.5-flash` 그대로**면 `gemini-3.5-flash-lite`로 이전합니다. 사용자가 직접 다른 모델로 바꾼 값(`gemini-3.5-flash` 등)은 보존합니다.
  - 저장 시 `_migrate_v1180_models_on_save`: 다른 설정 저장(`update_remote_jobs_config`·`update_remote_api_config`·`update_hud_config`·
    `update_persona_tone`·`update_discord_proxy_config`·`update_agent_preferences`)이 버전을 먼저 올려 마이그레이션이 건너뛰어지지 않도록 같은 규칙으로 함께 이전합니다.
  - 이전 내역은 `cfg.migrations`에 `brain.fallback_api.model`·`vision.model`로 남습니다.

## 3. 설정 `vision` 섹션 (`config/agent.example.json` · `config.py`)

```json
"vision": {
  "enabled": true,
  "model": "gemini-3.5-flash-lite",
  "max_image_bytes": 2000000,
  "max_width": 1600,
  "max_height": 1200,
  "timeout_sec": 45,
  "max_output_tokens": 600,
  "temperature": 0.2,
  "monitor": 1,
  "note": "…"
}
```

- `AgentConfig.vision` 속성 추가, `validate_config`가 다음을 검증합니다:
  - `vision` 섹션은 dict, `enabled`는 bool, `model`은 비어 있지 않은 120자 이하 문자열
  - `max_image_bytes` 50,000~8,000,000 · `max_width` 320~4096 · `max_height` 240~4096 · `timeout_sec` 5~180 ·
    `max_output_tokens` 64~4096 · `monitor` 1~16 정수(기존 정수 설정처럼 bool 거부)
  - `temperature` 0~1 숫자.
- 기존 `config/agent.json`에 `vision` 섹션이 없어도 예시 설정과 깊은 병합으로 기본값이 적용됩니다.

## 4. 버전 계약

- `aki_agent/__init__.py` `__version__ = "1.18.0"`, `config/agent.example.json` `version: "1.18.0"`, `README.md`,
  `web/index.html`, `web/manifest.json`, `web/manifest.webmanifest`, `web/sw.js`(`aki-remote-najeon-v1180`).
- 신규 테스트: `tests/test_v1180_vision.py` — 도구 등록(읽기 전용·스키마·vision.enabled=false 시 미등록), 성공 응답 파싱(이미지 data URL·모델·키 미노출),
  API 비활성/키 없음 폴백(캡처 0회), 이미지 축소(Pillow·Qt·원본 폴백), Skydive 실패→QScreen 폴백, 디스크 미저장,
  디코 대리 모드 하드 차단, config 검증(타입·범위), `gemini-2.5-flash`→`gemini-3.5-flash-lite` 마이그레이션(직접 바꾼 값 보존),
  시스템 프롬프트 규칙·tool-loop 종단.
- **한계(솔직히)**: Windows 실기기에서 실제 `GEMINI_API_KEY`로 `gemini-3.5-flash-lite` 비전 호출의 응답 품질·지연은 재검증하지 못했습니다
  (HTTPS 404 오류와 사용 가능 모델 목록은 하연님 PC에서 확인된 사실을 반영, 코드 검증은 오프라인 단위 테스트·가짜 HTTP 응답으로 수행).

자세한 변경 내역 문서: `CHANGELOG_v1.18.0.md`.
