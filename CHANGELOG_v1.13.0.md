# aki-agent v1.13.0 — 나전칠기 홀로그램 통합 HUD · 전신 상호작용 로비 모드 · 디코 대리 모드

2026-12-30 01:02~01:15 KST 하연님 확정 방향을 그대로 구현한 대형 UI·기능 업데이트입니다.
(v1.2.0 **보이스 전용** 규칙 유지 — 텍스트 입력칸·대화창·`대화창 열기` 버튼은 없습니다.)

## 1) 나전칠기(자개) 반투명 홀로그램 통합 HUD — `aki_agent/hud_window.py`

- **프레임리스 반투명 딥 네이비-청록 옻칠 유리**: `Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint`
  + `WA_TranslucentBackground`. 배경은 알파 190~199(약 74~78%)의 딥 네이비-청록 그라데이션, 둥근 모서리 22px,
  배경(또는 헤더·라벨)을 잡고 **드래그 이동**, 우상단 깔끔한 **`−`(최소화) / `×`(닫기)** 버튼.
- **나전 무지개 그라데이션**: `청록 #5CE1E6 → 연보라 #B692F6 → 진주 민트 #7EE7C8 → 소프트 로즈 #F4A8C7`
  (`NAJEON_COLORS`). 유리 테두리·코너 문양·격자 결·게이지 채움·초상 후광 링에 공통 적용.
- **한국 전통 문양(과하지 않게 12~16% 투명도)**:
  - 모서리 **아자살/뇌문 기하학 코너 브래킷**(바깥 L + 안쪽 L + 작은 고리) 4곳 + 상단 가운데 마름모 문장.
  - 미세한 전통 **창살 격자 결**(34px 격자 + 교차점 마름모).
  - 얇은 **홀로그램 스캔라인**(4px 간격) + 상단 유리 하이라이트 + 모서리 나전빛 글로우.
- **공식 은발 한복 아키 초상 + 상태별 홀로 링**: 번들 초상 `assets/aki_mini_avatar.png`를 원형 마스크로 그리고,
  상태별 홀로 글로우 링 — **`대기` 아이스블루 `#7DD3FC` · `작업` 앰버 `#F5C86B` · `대화` 민트 `#5EEAD4`**
  (`HALO_COLORS`). 초상이 없으면 옛 파란 눈알 대신 나전빛 모노그램 `A` 폴백.
  `config.hud.avatar_path`로 외부 PNG 교체 가능(미니 위젯과 같은 경로 규칙).
- **v1.4.0 HUD 공개 API 유지**: `appearance_slot`(`slot_background="#00000000"`), `value_labels[PANEL_LABELS]`,
  `state_badge`, `footer_label`, `stop_button`(🛑 긴급 정지), `apply_snapshot`, `apply_appearance_state`,
  `current_appearance`, `refresh_interval_ms`, `start_timers`/`stop_timers`, `show_and_raise`, `dispose`.

## 2) 왼쪽 구석 사이드 레일 5개 탭 — 모든 기능 통합

| 탭 | 내용 |
|---|---|
| `🏠 홈` | 공식 초상 + `CPU · RAM · VRAM · GPU` 얇은 자개/시안 글로우 게이지 바(`_GaugeBar`) + 핵심 상태 칩(`Ollama 모델`·`호출어`·`Voice ID`·`Pilot`·`Browser`) + **`🎧 디코 대리 모드 ON/OFF` 토글**(상태·듣기/송출 장치·안내) + **`🛑 긴급 정지`** |
| `🎙️ 음성` | 마이크 장치 선택(가상 마이크·루프백 `⚠` 경고), `🔄 장치 새로고침`, 호출어 상태·**`🔁 호출어 재시작`**, **`🎙️ 내 목소리 3문장 등록 열기`**(독립 등록 창) |
| `⚙️ 설정` | Ollama **`7b ↔ 14b`** 원클릭 스위치, 브라우저 백엔드(`auto` / `obscura` / `playwright`), **`📍 위젯 위치 초기화 (화면 위 가운데)`**, 간결 모드 토글, **대화 분위기 프리셋(`기본 비서` / `친근(반말·장난)` / `야간(잔잔)`)** |
| `🔄 업데이트` | 현재 버전, **`🔎 최신 릴리스 확인`**, **`⚡ 원클릭 업데이트`**, 체인지로그 요약(워커 스레드 + 시그널로 비차단) |
| `📜 로그·승인` | 대기 중 `approval.list` 항목의 **`✅ 승인` / `🚫 거부`** 버튼 + 최근 작업·호출어 로그(`logs/wake_word.log` 꼬리) |

- 탭·버튼·콤보·라벨뿐 — **텍스트 입력 위젯 0개**(`QLineEdit`/`QTextEdit`/`QPlainTextEdit`/`QTextBrowser` 미사용).
- 스냅샷은 기존처럼 워커 스레드에서 1.5초 주기로 수집(`snapshot_ready` 시그널). 액션 콜백은
  `create_hud_window(..., actions={...})`로 주입하며, 없으면 버튼이 안전하게 안내 문구만 표시합니다.

## 3) 전신 상호작용 로비 모드 (건전한 기본 반응만) — `Focus/Lobby Mode`

- 홈의 아키 초상을 클릭하면(`enter_lobby()`) **왼쪽 사이드 버튼·헤더·게이지·하단 바를 전부 숨기고** 아키만 크게(`470px`)
  표시합니다. 창 크기도 세로형(640×720)으로 바뀝니다.
- **건전한 로비 클릭 히트존 4개** — `resolve_lobby_hit(x, y, w, h)` 순수 함수:
  - `머리 head_pat` → `happy` · `볼 cheek_poke` → `shy`(embarrassed) · `어깨 shoulder_tap` → `surprised` · `손 wave` → `talking`
- 상태 전환 + **짧은 말풍선 반응**(`LOBBY_REACTIONS`)이 **대화 분위기 프리셋**(`default` / `friendly` / `night`)에 맞춰 바뀝니다.
  (예: 기본 — "네, 여기 있어요. 쓰다듬어 주셔서 기분이 좋아요." / 친근 — "왜 또 쓰다듬어 ㅋㅋ 기분 좋으니까 좋아~"
  / 야간 — "…조용히 쓰다듬어 주시네요. 고마워요.") 3.2초 뒤 조용히 대기 상태로 돌아갑니다.
- **`Esc` 키**(`QShortcut` + `keyPressEvent` → `handle_escape()`) 또는 우상단 미니 **`↩ 복귀`** 버튼으로 즉시 통합 HUD 복귀.
- **성적/NSFW 모드·숨겨진 성인 터치 토글은 없습니다.**

## 4) 디코 대리 모드 (`Discord Proxy Mode`) — `aki_agent/discord_proxy.py` (신규)

- **디스코드 API·셀프봇 토큰·계정 로그인을 절대 건드리지 않습니다.** 오디오 입출력만 연결:
  - **듣기**: 루프백/스테레오 믹스 입력 장치(또는 사용자가 고른 장치)로 디코 소리를 흘려듣기.
  - **말하기**: `VB-Cable` 가상 마이크(`CABLE Input` 출력 장치)로 TTS(v3) 송출(`play_wav_to_output_device` — PySide6 `QAudioSink`).
- **토글 1개 · 기본 OFF**: HUD 홈 `🎧 디코 대리 모드 ON/OFF`. 상태 표시 **`대기 / 흘려듣기 / 응답 중 / 장치 미설치 / 꺼짐`**.
  VB-Cable이 없으면 `device_missing`(장치 미설치) + **친절한 설치·디스코드 입력 장치 안내 문구**(`VB_CABLE_HINT_KO`).
- **호출어 게이트**: `"아키야"`(설정 `discord_proxy.wake_word`)가 포함된 발화만 STT → LLM(`qwen2.5:7b`) → TTS(`v3`)로 응답.
  호출어가 없는 평소 대화는 **저장 0건 · LLM 호출 0회**(`handle_transcript` → `action="ignored"`, `saved=False`,
  `status()["saved_transcripts"] == 0` — 엔진은 어떤 발화 원문도 보관하지 않습니다).
- **필수 안전 잠금 — 대화·일상 질문 전용 샌드박스(하드 차단 · 기본 거부)**:
  - `is_tool_blocked_in_discord_proxy(name)`: `file.*`, `shell.*`, `pilot.*`, `approval.*`, `agent.*`(→ `agent.update` 포함),
    `browser.*`, `app.*`, `comfy.*`, `skydive.*`, `youtube.*`, `voice.*`, `wake.*`, `ollama.*`, `reminder.*` 는 이름만으로 즉시 차단.
  - **allowlist**(`SANDBOX_SAFE_TOOLS`: `time.now`, `system.stats`, `ollama.list_models`, `wake.status`, `memory.search`,
    `reminder.list`, `reminder.status`) 밖의 도구는 전부 차단.
  - `SandboxedToolRegistry`: 기존 레지스트리를 감싸 허용 도구만 노출하고, 차단 도구 `invoke()`는 내부 레지스트리를
    절대 호출하지 않고 `status="blocked"`를 반환합니다. 승인 큐는 넘기지 않습니다.
  - `DiscordProxyEngine.handle_tool_call()`: 차단 시 `invoker`를 절대 호출하지 않고 `blocked=True` + 차단 로그 기록.
  - 트레이 `_proxy_chat`은 디코 요청에 대해 `skydive_handler=None`·`instant_router=None`으로 Brain을 만들고
    `SandboxedToolRegistry`로 감쌉니다. 친구가 장난으로 "아키야 내 파일 지워줘"라고 해도 실행되지 않습니다.
- **런타임**(`tray_app.py`): ON이면 `"아키야"` 전용 `WakeWordListener`(호출어 = `discord_proxy.wake_word`, VAD·STT 재사용)로
  흘려듣고, 응답 시 캡처를 잠시 pause → TTS 합성(`play=False`) → `CABLE Input`으로 송출 → resume(에코 방지).
  OFF/종료 시 리스너 정리.
- **설정 검증** — `aki_agent/config.py`: `persona_tone`(default/friendly/night) + `discord_proxy.enabled`(bool) ·
  `wake_word` · `llm_model` · `tts_profile` · `stt_backend`(auto/speech_recognition/faster_whisper) ·
  `listen_device`/`speak_device`(str) · `sample_rate`(8000~48000). 저장 헬퍼:
  `update_discord_proxy_config`, `update_persona_tone`, `update_agent_preferences`(concise_mode·browser_backend).
- **대화 분위기 프리셋 시스템 프롬프트 반영** — `aki_agent/brain.py`: `PERSONA_TONE_RULES`를 `build_system_prompt(..., persona_tone=...)`에
  한 줄 추가. `TrayController._default_brain`이 `cfg.persona_tone`을 넘깁니다.
- **TrayController 새 메서드**: `discord_proxy_engine`, `refresh_discord_devices`, `discord_proxy_devices`,
  `update_discord_proxy_settings`, `set_discord_proxy_enabled`, `discord_proxy_status`, `browser_status_snapshot_cached`(20초 TTL),
  `set_persona_tone`, `set_concise_mode`, `set_browser_backend`, `set_wake_input_device`, `recent_activity_logs`.
  `hud_snapshot()`에 `browser`, `browser_backend`, `discord_proxy`, `discord_devices`, `persona_tone`, `concise_mode`,
  `approvals`, `recent_logs`, `version`과 `wake.is_virtual_mic/mic_warning/requested_device`를 추가했습니다.

## 5) 버전·문서·테스트

- `aki_agent.__version__ = "1.13.0"`, `config/agent.example.json` version `1.13.0` + `persona_tone` + `discord_proxy` 섹션,
  `AkiAgent.spec` hiddenimports에 `aki_agent.discord_proxy`, `README.md` 갱신.
- 신규 테스트 `tests/test_v1130_najeon_hud_and_discord.py`:
  - 버전/문서/예시 설정/스펙 계약, `persona_tone`·`discord_proxy.*` 설정 검증 및 저장 라운드트립
  - 순수 함수: 나전 팔레트·게이지·상태 칩·디코 뷰·`resolve_lobby_hit`·`lobby_reaction`(3개 분위기 프리셋 × 4개 히트존)·
    `strip_wake_word`·`choose_model_for_param`
  - 엔진: ON/OFF 상태 머신, 장치 미설치 상태, 호출어 비포함 문장(LLM 0회·저장 0건), 호출어 포함 문장(LLM·TTS 응답),
    호출어만 부른 경우, **모든 고위험 도구 하드 차단**(`file.*`/`shell.*`/`pilot.*`/`approval.*`/`agent.update`/`browser.*` 등 + 미등록 도구),
    `SandboxedToolRegistry`·`filter_tool_schemas_for_discord_proxy`
  - 오프스크린 Qt 렌더링: 5개 탭 전환, 보이스 전용(텍스트 입력 위젯 0개), 로비 진입/복귀(`Esc`·`↩ 복귀` 버튼),
    로비 히트존 반응·분위기 프리셋 전환, 디코 토글 버튼, 설정(7b↔14b·브라우저·간결·분위기), 업데이트(확인 결과 반영),
    승인/거부 버튼, **나전칠기·전통 문양 페인팅 무오류 오프스크린 렌더링**(`QWidget.grab().save(...)`).

## 사용 방법

- 트레이 `📊 HUD 상태창`으로 열고, 왼쪽 레일 5개 탭으로 모든 기능을 씁니다. 창 위를 잡고 끌어 이동, 우상단 `− / ×`.
- 홈의 아키 초상을 누르면 전신 로비 모드 — 머리·볼·어깨·손을 눌러 보고 `Esc` 또는 `↩ 복귀`로 돌아옵니다.
- 디코 대리 모드: VB-Cable 설치 → 디스코드 음성 설정 입력을 `CABLE Output (VB-Audio Virtual Cable)`으로 →
  HUD 홈 `🎧 디코 대리 모드`를 ON. 듣기 장치는 스테레오 믹스/루프백 장치를 고릅니다. **기본은 OFF**입니다.
- 대화 분위기: `⚙️ 설정` 탭에서 `기본 비서 / 친근(반말·장난) / 야간(잔잔)`을 고르면 대화·로비 반응에 바로 반영됩니다.

## 한계 (솔직히)

- **반투명 유리(알파 74~78%) 배경의 실제 Windows DWM 블러/합성**은 이 환경에서 실기기 확인이 필요합니다.
  오프스크린 렌더링 미리보기(`downloads/aki-v1130-hud-*.png`)로 레이아웃·문양·초상·게이지를 확인했습니다.
- **디코 대리 모드의 실제 Windows WASAPI 루프백·VB-Cable 실음성 왕복**은 오디오 장치가 있는 Windows 실기기에서
  확인해야 합니다. 이 환경에는 오디오 장치·VB-Cable이 없어 `장치 미설치` 상태·VB-Cable 안내 문구로 안전하게 멈추는 것만 검증했습니다.
  루프백 듣기는 '스테레오 믹스/루프백' 입력 장치 선택 방식이라, 드라이버에 해당 장치가 없으면 사용 가능한 루프백 입력이 필요합니다.
- 디코 대리 모드의 STT는 기존 `wake_word` STT 백엔드(SpeechRecognition 온라인 한국어 또는 faster-whisper)를 재사용하며,
  STT 엔진이 없는 PC에서는 리스너가 시작되지 않고 상태만 `흘려듣기`로 남습니다.
- HUD 업데이트 탭의 원클릭 업데이트는 `TrayController.perform_update_now()`를 그대로 호출합니다. 자동 재시작 핸드오버는
  기존 트레이 업데이트 경로와 같은 updater 동작을 따르며, 이번 HUD 작업에서 별도 재시작 UX를 새로 만들지는 않았습니다.
- v1.4.0 공개 API(`appearance_slot`, `value_labels`, `state_badge`, `footer_label`, `stop_button`)는 유지했습니다.
  `slot_caption` 라벨은 새 디자인에서 `portrait_caption`으로 대체됐습니다.
- v1.2.0 보이스 전용 규칙 유지 — 텍스트 입력칸·대화창·`대화창 열기` 버튼 없음. Obscura 바이너리 미번들 유지.
