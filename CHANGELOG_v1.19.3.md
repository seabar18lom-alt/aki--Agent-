# aki-agent v1.19.3 변경 내역

2026-12-31 · 하연님 승인("그랴") — **🎙️ 디코 대리 모드 호출어 유사 발음 변형 인식 (일반 마이크와 동일)**

> 2026-12-31 17:12~17:27 친구와 디코 대리 모드를 테스트했으나, 친구가 여러 번 불러도 반응이 없었습니다.
> 집 PC 진단(`aki-discdiag3-20261231`, 17:22:14 KST): `enabled: true`, `state: "listening"`,
> `listen_device: "Playback Mix(2- Razer Seiren V3 Chroma)"`, `speak_device: "스피커(VB-Audio Virtual Cable)"`,
> `vb_cable_present: true`, `device_missing: false` — 장치·모드는 정상이었고
> `ignored_count: 8`, `reply_count: 0`, `llm_calls: 0`, `saved_transcripts: 0`, `last_error: ""`.
> 원인: `discord_proxy.py`의 `contains_wake_word()`·`strip_wake_word()`가 정확히 `discord_proxy.wake_word`(`"아키야"`) 문자열만
> 부분일치 검사해, STT가 `"악기야"`·`"아키아"`·`"아기야"`·`"아키"`·`"aki"`로 인식한 발화를 전부 `ignored` 처리했습니다.
> 일반 마이크 `wake_word.phrases`는 이미 6개 변형(`아키야`, `아키아`, `아기야`, `악기야`, `아키`, `aki`)을 허용하고 있었습니다.

## 1. 호출어 변형 인식 — `aki_agent/discord_proxy.py`

- **`DISCORD_PROXY_DEFAULT_WAKE_PHRASES`** — 기본 호출어 `"아키야"`의 유사 발음 변형 6개
  (`아키야`, `아키아`, `아기야`, `악기야`, `아키`, `aki`) — 일반 마이크 `wake_word.DEFAULT_WAKE_PHRASES`와 같은 목록입니다.
- **`resolve_wake_phrases(wake_word, wake_phrases)`** — 실제로 인식할 호출어 목록을 결정합니다.
  - `wake_phrases`가 비어 있고 `wake_word`가 기본값(`"아키야"`) → 기본 변형 6개.
  - `wake_phrases`가 비어 있고 커스텀 호출어(예: Agent Factory의 `"별이야"`) → **그 호출어 하나만**
    (아키 변형이 커스텀 에이전트로 새지 않습니다).
  - `wake_phrases`를 직접 지정 → 호출어(`wake_word`) + 지정한 변형 목록(중복·빈 항목 제거, 최대 24개·각 40자).
- **`contains_wake_word(text, wake_word="아키야", wake_phrases=None)`** — 발화에 호출어(또는 변형)가 있는지 판정.
- **`strip_wake_word(text, wake_word="아키야", wake_phrases=None)`** — 호출어를 떼고 남은 요청 문장을 돌려줍니다.
  - **긴 구문 우선**: `"아키야 오늘 날씨"` → `"오늘 날씨"` (`"아키"`가 먼저 매칭돼 `"야 오늘 날씨"`가 남지 않음).
  - 대소문자·공백·문장부호 무시: `"AKI, what time?"` → `"what time?"`, `"아키 야 뭐해"` → `"뭐해"`, `"아키야!"` → `""`.
  - 토큰 경계·조사(`_PARTICLES`: 야·아·가·는 등) 매칭: `"아키가 뭐해"`는 인식하지만
    `"아키텍처 좋다"`, `"making a song"` 같은 무관한 단어는 호출어로 오인하지 않습니다.
- **`DiscordProxyConfig.wake_phrases`** — 선택적 설정 키(기본 `[]` = 자동). `from_mapping`·`to_dict`·`update_config`에 반영.
- **엔진**: `DiscordProxyEngine.handle_transcript()`가 `self.config.wake_phrases`를 함께 넘겨 변형을 인식하고,
  `status()`에 유효 `wake_phrases` 목록을 포함합니다.
- **`build_discord_proxy_wake_config()`** — 디코 대리 모드 전용 리스너의 `phrases`에도 같은 유효 목록을 넣어
  일반 마이크 호출어 매칭과 일관되게 했습니다(기본 호출어 → 변형 6개, 커스텀 → 그 이름만).

## 2. 설정 저장 — `aki_agent/config.py`

- **`update_discord_proxy_config(..., wake_phrases=...)`** — `discord_proxy.wake_phrases`만 저장하며
  기존 `config/agent.json`의 다른 키(`brain.ollama_model`, `remote_api.token`, `voice.output_volume` 등)는 100% 보존합니다.
  문자열 목록·쉼표 구분 문자열을 받고, 문자열이 아닌 항목은 무시, 잘못된 타입은 `ConfigError`입니다.

## 3. 예시 설정 — `config/agent.example.json`

- `discord_proxy`에 `"wake_phrases": []`를 추가하고 `note`에 v1.19.3 설명(변형 6개·커스텀 비오염·긴 구문 우선·안전 불변식)을 덧붙였습니다.
- 버전 1.19.3 · `README.md` v1.19.3 핵심 변경 · `web/*` 배지/매니페스트 1.19.3 · `sw.js` 캐시 `pc-remote-v1193`.

## 4. 안전 불변식 (그대로 유지)

- **호출어 없는 평소 대화**: `ignored_count`만 증가, `llm_calls == 0`, `saved_transcripts == 0`, 저장·로깅 없음.
- **샌드박스 하드 차단**: `file.*`, `shell.*`, `pilot.*`, `approval.*`, `agent.*`, `browser.*`, `app.*`, `comfy.*`, `skydive.*`,
  `youtube.*`, `voice.*`, `screen.*` 및 `SANDBOX_SAFE_TOOLS` 밖의 모든 도구는 이름만으로 즉시 차단(기본 거부).
- **커스텀 에이전트 비오염**: `wake_word`가 `"아키야"`가 아니면 아키 변형을 인식하지 않습니다.

## 5. 검증 — `tests/test_v1193_discord_wake_variants.py` (신규)

- **버전 계약(1.19.3)**: `__version__` · `agent.example.json`(`wake_phrases: []` + note 설명) · `CHANGELOG_v1.19.3.md` · README · web 배지/매니페스트/sw 캐시.
- **변형 6개 인식**: `아키야`·`아키아`·`아기야`·`악기야`·`아키`·`aki` (+ 앞뒤 공백·대소문자·문장부호·띄어쓰기 `아 키 야`·`아키 야`·`AKI,`).
- **긴 구문 우선 strip**: `"아키야 오늘 날씨"` → `"오늘 날씨"` (구버전 `"야 오늘 날씨"` 회귀 방지), `"아키아 뭐해"` → `"뭐해"`, `"아기야"` → `""`.
- **무관한 단어 거부**: `"아키텍처 좋다"`, `"making a song"`, `"일반 대화"` → 호출어 아님.
- **커스텀 wake_word 비오염**: `wake_word="별이야"` → `"아키야"`·`"아키"`·`"aki"` 등 아키 변형 전부 거부, `"별이야 뭐해"`만 인식; `wake_phrases` 직접 지정 동작.
- **엔진 종단**: 변형 발화(`"악기야 오늘 날씨 어때?"`, `"아키 뭐해"`, `"AKI, hello"` 등) → `chat_fn`에 호출어 뗀 문장 전달·응답·TTS; 호출어 없는 문장 → `ignored_count` 증가·`llm_calls == 0`·`saved_transcripts == 0`·`saved == False`.
- **샌드박스 차단 유지**: `handle_tool_call`과 `chat_fn`이 돌려준 `file.*`·`shell.*`·`pilot.*` 등 도구 호출 전부 차단(invoker 0회).
- **설정 저장**: `update_discord_proxy_config(wake_phrases=[...])`가 다른 키를 보존하고 `.tmp` 잔여 파일 없이 저장.
- **전용 리스너**: `build_discord_proxy_wake_config` phrases가 기본 `아키야`일 때 변형 6개, 커스텀일 때 `["별이야"]`.
- **일반 마이크와 목록 일치**: `DISCORD_PROXY_DEFAULT_WAKE_PHRASES == wake_word.DEFAULT_WAKE_PHRASES`.

## 한계(솔직히)

- 실제 디스코드 음성 왕복(친구 목소리 → 루프백 → STT → 응답 → VB-Cable)은 오디오 장치가 있는 하연님 PC·친구의 실기기 테스트가 필요합니다.
- 토큰 경계 매칭이라 `"아키텍처"`처럼 호출어가 다른 단어 안에 붙은 경우는 의도적으로 거부합니다(오인 반응 방지).
- `wake_phrases`에 짧은 영어 단어를 직접 넣으면 그 단어가 문장 토큰으로 들어올 때만 반응합니다(부분 문자열 아님).
