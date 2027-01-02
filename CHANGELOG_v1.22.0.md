# aki-agent v1.22.0 변경 내역

2027-01-02 · 하연님 지시("그냥 비코 대리 모드를 없애." → "어. 아예 없애.") —
**🗑️ 디코 대리 모드(discord proxy / 디코 슈퍼 대리 모드) 완전 제거**

> 하연님 원문
> - 22:51 "그냥 비코 대리 모드를 없애."
> - 22:52 "어. 아예 없애."

## 1. 왜 지웠나

2027-01-02 저녁 Razer Synapse 에코 문제로 디코 대리 모드를 끄고(`discord-off-20270102-2302` PC 우체통:
`discord_proxy.enabled=false`, `state: off` 확인) 더 이상 쓸 일이 없다고 판단해, 기본 OFF로 두는 것이 아니라
**기능 자체를 코드에서 제거**했습니다. 디코 클라이언트·계정·설정 파일은 이번에도 전혀 건드리지 않습니다.

## 2. 삭제한 모듈·코드

- `aki_agent/discord_proxy.py` 삭제 — 디코 대리 엔진(흘려듣기 리스너·장치 probe·상태 머신), 대화 전용 샌드박스
  (`SandboxedToolRegistry`·`SANDBOX_SAFE_TOOLS`), 디코 대리 호출어 변형(`아키야`·`아키아`·`아기야`·`악기야`·`아키`·`aki`, 긴 구문 우선 제거,
  `wake_phrases`, 커스텀 `별이야` 비오염, 호출어가 없으면 `saved_transcripts` 0·LLM 0회로 버리던 흘려듣기), 이름 호출어·자리비움 안내·연속 대화, TTS 송출, 설정 정규화.
- `aki_agent/audio_routing.py` 삭제 — VoiceMeeter·VB-Cable 단독·장치 없음 라우팅 점검.
- `aki_agent/config.py` — `AgentConfig.discord_proxy` 속성, `discord_proxy.*` 설정 검증, `update_discord_proxy_config()` 삭제.
- `aki_agent/remote_api.py` — `POST /api/discord/toggle`, `/api/status`의 `discord_proxy` 필드, 대리 모드 `aki_state` 분기 삭제.
- `aki_agent/tray_app.py` — 디코 대리 엔진·장치 캐시·런타임(흘려듣기 리스너·TTS 송출·전용 두뇌), 시작 시 자동 재개
  (`resume_discord_proxy_on_startup`·`discord_startup` 신호), HUD 액션(`discord_toggle`·`open_discord_settings`·`discord_routing`·
  `discord_devices`·`set_discord_devices`), 세부 설정 창(`_open_discord_settings_dialog`) 삭제.
- `aki_agent/hud_window.py` — 홈 탭 디코 대리 패널(상태·토글·⚙ 세부 설정·듣기/송출 장치 콤보), `build_discord_proxy_view`,
  `_apply_discord_view`·`_sync_discord_devices` 등 관련 메서드와 QSS(`discordToggle`·`discordPanel`) 삭제.
- `aki_agent/factory_builder.py` · `factory_window.py` — Agent Factory의 `discord_proxy_enabled` 블루프린트 필드·스위치·
  요약/README 안내 삭제.
- `aki_agent/cli.py` — `agent factory --discord` 플래그 삭제.
- `AkiAgent.spec` — `aki_agent.discord_proxy` hiddenimport 삭제.
- `web/index.html` · `web/app.js` · `web/styles.css` — 폰 리모컨 에이전트 탭의 `🎧 디코` 메타 칩, 설정 탭 디코 대리 모드 토글,
  `renderDiscordState()`·`toggleDiscord()`·`/api/discord/toggle` 호출 삭제.
- `config/agent.example.json` — `discord_proxy` 섹션과 관련 note 문구 삭제.

## 3. 옛 설정·호환

- 예전 `config/agent.json`에 남아 있는 `discord_proxy` 키는 **값이 무엇이든 무시**됩니다(검증 오류 없음, 정상 기동).
  HUD·트레이·API 어디서도 이 키를 읽지 않습니다.
- `tools.web_lookup_enabled`·`tools.web_default_place`의 공개 조회 도구(`web.weather`·`web.fx`·`web.news`·`web.wiki`)는 일반 대화 도구로 유지합니다.
- 마이크 입력의 가상 마이크 경고(`Voicemod`·`VB-Cable`·`Virtual Audio`)는 호출어 오탐 안내용이라 그대로 둡니다.

## 4. 유지된 기존 계약 (회귀 없음)

- **v1.21.0 🌙 밤 조용 모드**: `aki_agent/quiet_mode.py` — 모니터 끄기/켜기(`SC_MONITORPOWER`), 시스템 음소거(pycaw→COM
  `IAudioEndpointVolume`, 읽기→설정→재읽기 `verified`, 모르는 상태의 `VK_VOLUME_MUTE` 토글 금지), 원격 `quiet.status`·`quiet.set`,
  `GET/POST /api/quiet`, 설정 `remote_api.deck_allow_quiet`, 폰 `PC 데크`의 밤 조용 모드 카드. 서비스워커 캐시 **`pc-remote-v1220`**.
- **v1.19.6 🎙 마이크 수음 중지·호출어 언급 가드**: `micToggle` 버튼과 `mute()`/`unmute()`, `mention_guard`·`short_phrase_alone`·
  `detect_wake` 판정(`not_leading`·`short_needs_alone`), `mention_ignored` 진단, `/api/mic`, 화면 위 가운데 원형 **오브**(미니 위젯),
  **트레이** 메뉴.
- **v1.19.5 🖥 HUD 설정 탭 스크롤**: `QScrollArea#hudScroll`, `QPushButton#hudButton` `min-height: 14px`, 기본 창 `860×600`·최소 창
  `720×480`에서 `대화 분위기 프리셋` 버튼이 찌그러지지 않음.
- **v1.19.4 ▶️ 유튜브**: `youtube.search_and_play`, 복합 명령 가로채기 수정, `한국어 가드`, `screen.look` 오탐 완화,
  시작 시 디코 대리 자동 재개(`device_missing` 폴백)는 **v1.22.0에서 디코 대리 모드와 함께 삭제**됨(나머지 유튜브 기능은 유지).
- **v1.20.0 공개 조회 도구**: `web.weather`·`web.fx`·`web.news`·`web.wiki`는 일반 대화 도구로 유지.

## 5. 검증

- 신규 `tests/test_v1220_discord_proxy_removed.py` — `aki_agent/discord_proxy.py`·`audio_routing.py` 부재, 소스·설정·웹·스펙에
  남은 디코 대리 참조 없음(역사 문서인 체인지로그·README 이전 버전 기록은 제외), 옛 `discord_proxy` 설정을 넣은 `config/agent.json`이
  검증 오류 없이 로드, `GET /api/status`에 `discord_proxy` 없음·`POST /api/discord/toggle` 404, HUD에 디코 패널 없음, Factory
  블루프린트에 필드 없음, CLI에 `--discord` 없음, `update_discord_proxy_config` 부재.
- 기존 테스트 전체 실행(디코 대리 전용 테스트 삭제·나머지 계약 테스트 갱신), GitHub Actions Windows 빌드·Release 자산 확인.

## 6. 솔직한 한계

- 이 환경(Linux)에서는 Windows 실기기에서 새 EXE를 띄워 HUD·트레이를 직접 눌러 보는 확인은 하지 못했습니다. 집 PC에는 새 버전을
  우체통으로 반영한 뒤, 옛 `config/agent.json`의 `discord_proxy` 키가 남아 있어도 정상 기동하는지와 HUD 홈 탭에 디코 패널이
  없는지 실제 화면으로 확인해야 합니다. 실제 디코 음성 통신은 원래도 디스코드 클라이언트를 건드리지 않았고, 이제는 관련 코드가
  아예 없습니다.
- README의 v1.20.0·v1.19.x·v1.13.0 '핵심 변경' 기록과 `CHANGELOG_v*.md` 과거 파일은 당시 기록 그대로 보존했습니다(v1.22.0에서
  제거되었다는 사실은 이 문서와 README 최상단 v1.22.0 절에 명시).
