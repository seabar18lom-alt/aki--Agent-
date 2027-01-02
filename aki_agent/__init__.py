r"""aki-agent v1.22.0 — 🗑️ 디코 대리 모드(discord_proxy) 완전 제거.

v1.22.0 (2027-01-02, 하연님 지시 "그냥 비코 대리 모드를 없애." → "어. 아예 없애."):
1) `aki_agent/discord_proxy.py`·`aki_agent/audio_routing.py` 삭제 — 디코 음성 대리(흘려듣기·VB-Cable 송출·대화 전용 샌드박스·호출어 변형·
   이름 호출어/자리비움 안내·연속 대화·라우팅 점검) 기능을 코드에서 완전히 제거.
2) 설정 `discord_proxy` 섹션·검증·저장 헬퍼(`update_discord_proxy_config`) 제거 — 예전 `config/agent.json`에 남은 `discord_proxy` 키는
   무시하고 정상 기동(설정 검증 오류 없음). `config/agent.example.json`에서도 삭제.
3) 원격 API `POST /api/discord/toggle`·`/api/status.discord_proxy`·`aki_state`의 대리 모드 응답 분기 제거.
4) HUD 홈 탭 디코 대리 패널(상태·토글·세부 설정·장치 선택) 제거. 트레이의 엔진·런타임·시작 자동 재개·HUD 액션 제거.
   폰 리모컨(설정 탭 디코 토글·에이전트 탭 디코 메타 칩) 제거. Agent Factory의 디코 대리 스위치·CLI `--discord` 제거.
5) 유지: 디코와 무관한 기능(마이크 수음 중지·호출어 언급 가드·조용 모드·유튜브 재생·화면 보기·공개 조회 도구 web.weather/fx/news/wiki 등)은 그대로.
   `lookup_tools.py`의 공개 조회 도구는 일반 대화 도구로 계속 등록(`tools.web_lookup_enabled`, 기본 true).
6) 버전 1.22.0 · `CHANGELOG_v1.22.0.md` · `tests/test_v1220_discord_proxy_removed.py`.

aki-agent v1.21.0 — 🌙 밤 조용 모드: 폰 리모컨 PC 데크에서 모니터 끄기/켜기 + 시스템 음소거.

v1.21.0 (2027-01-02, 하연님 통화 "아, 리모컨으로 할 수 있게 해주던가."):
1) `aki_agent/quiet_mode.py` 신규 — 집 PC(Windows) 밤 조용 모드 실행기(`QuietController`).
   - 모니터 끄기/켜기: `SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2/-1)` 데몬 스레드 **4초 제한**.
     화면이 실제로 꺼졌는지는 원격으로 확인할 수 없다 — "끄기 브로드캐스트를 보내고 호출이 정상 반환됨"까지가 결과다.
   - 시스템 음소거: pycaw(있으면) → ctypes COM `IAudioEndpointVolume` — 반드시 **읽기→설정→재읽기**로 `verified` 검증.
     읽지도 못하면 토글(VK_VOLUME_MUTE)은 쓰지 않는다(상태를 모르는 토글은 되레 소리를 켤 수 있음).
   - 종료·재부팅·절전·Tapo/SmartThings는 절대 건드리지 않는다(종료는 기존 `system.shutdown`만).
2) 원격 액션 2종을 화이트리스트에 추가 — `quiet.status`(음소거 여부·볼륨 읽기 전용), `quiet.set`(monitor off/on/keep·mute true/false/keep·volume 0~1).
   실패 시 `quiet_failed`·`invalid_quiet_payload`·`unsupported_platform`으로 사유를 남긴다.
3) 폰 리모컨 API — `GET /api/quiet`(상태: 음소거·볼륨·마지막 모니터 요청·quiet_on), `POST /api/quiet`(검증 후 실행).
   기존 Bearer/세션 토큰 인증 + POST CSRF 검사 그대로. 설정 `remote_api.deck_allow_quiet`(기본 true)로 끌 수 있다.
4) 폰 리모컨 `PC 데크` 탭에 **🌙 밤 조용 모드** 카드 — 조용 모드 켜기(화면 끄기+음소거)/끄기(화면 켜기+소리 복원),
   모니터만 끄기/켜기, 시스템 음소거 토글, 음소거·볼륨·마지막 화면 요청 상태 표시. 실패 시 이유를 토스트·힌트에 보여 준다.
5) 버전 1.21.0 · `CHANGELOG_v1.21.0.md` · `tests/test_v1210_quiet_mode.py`. v1.20.0 슈퍼 대리 모드·v1.19.6 마이크 수음 버튼 등 기존 기능 그대로.

aki-agent v1.20.0 — 🦸 디코 대리 모드 → 슈퍼 대리 모드: 간단한 조회(날씨·환율·뉴스·위키) · 이름으로 부르면 자리비움 안내 · 재미있는 수다(연속 대화).

v1.20.0 (2027-01-01, 하연님 아침 통화 결정 "차라리 그냥 실행되는 모드를 업그레이드해야겠다" → "슈퍼 대리 모드"):
1) `aki_agent/lookup_tools.py` 신규 — 디코 대리 모드용 **읽기 전용 조회 도구 4종**(`web.weather`·`web.fx`·`web.news`·`web.wiki`).
   Open-Meteo(날씨·지오코딩, 주요 40개 한국 도시는 좌표 표로 보정) · open.er-api→frankfurter(환율) · 구글뉴스 RSS · 한국어 위키 요약.
   고정 호스트 외 요청 없음, 쓰기·실행·결제 능력 없음(`RISK_READ_ONLY`), `tools.web_lookup_enabled`·`tools.web_default_place`.
2) 샌드박스 — `SANDBOX_SAFE_TOOLS`에 위 4개만 추가, `memory.*`·`reminder.*`는 새 `SANDBOX_PRIVATE_TOOLS`로 대리 모드에서 차단.
3) 이름 호출어 — `owner_nicknames`(기본 `하연`·`희연`, HUD에서 추가·삭제)를 부르는 형태로만 인식(3인칭 언급 무시, `"아키야"` 우선, 커스텀 에이전트 비오염),
   STT 리스너 `phrases`에도 이름을 넣어(`build_discord_proxy_wake_config`) 이름 호출이 엔진까지 도달하게 배선.
4) 자리비움 안내 — 이름을 부르면 LLM 없이 `away_reply`(`{owner}` 치환)를 말한다. `away_mode`·`away_cooldown_sec`(60초)·`owner_display_name`.
5) 재미있는 수다 — `follow_up_sec`(20초)·`follow_up_max`(3회) 연속 대화, 최근 6턴 기억(메모리 안), `sanitize_spoken_reply`(마크다운·URL·이모지 제거·240자),
   `PROXY_SYSTEM_NOTE_KO` 지침. 트레이는 디코 전용 두뇌를 `memory/discord_proxy/`로 분리하고 장기기억·PC조작·즉답·외부 유료 API를 끈다.
6) HUD — 홈 탭 디코 패널에 `⚙ 세부 설정`(표시 이름·이름 호출어·닉네임·자리비움 문구·연속 대화) + `🎧 디코 장치 점검`.
7) `aki_agent/audio_routing.py` 신규 — 디스코드 클라이언트·설정 파일·계정 미접촉. VoiceMeeter(스위칭 0회)·VB-Cable 단독·장치 없음 세 구성을 장치 목록만으로 판정·안내.
8) 버전 1.20.0 · `CHANGELOG_v1.20.0.md` · `tests/test_v1200_super_proxy.py`. v1.19.6의 🎙 마이크 수음 중지 버튼·호출어 언급 가드·설정 탭 `QScrollArea#hudScroll`은 그대로 유지.

aki-agent v1.19.6 — 🎙 마이크 수음 중지 버튼(항상 보임) + 호출어 오탐(대화 중 언급) 완화.

v1.19.6 (2027-01-01, 하연님 출근길 요청 "아키라는 단어를 설명한다고 꺼내기만 해도 대답을 하더라고. 안 쓸 때는 마이크 수음 멈추게 하는 버튼도 늘, 넣자"):
1) 마이크 수음 중지 버튼 — 모든 탭·로비 모드에서 항상 보이는 `QPushButton#micToggle`(🎙 듣는 중 / 🔇 수음 중지):
   누르면 `WakeWordListener.mute()`가 마이크 스트림을 실제로 닫고 리스너 스레드를 끝내 호출어 감지·CPU·STT 쓰기가 모두 멈춘다
   (TTS 에코 방지용 pause와 달리 장치 핸들을 해제). 다시 누르면 `unmute()`가 스레드를 새로 열어 원래대로 호출어가 동작한다.
   같은 동작을 트레이 메뉴 `🎙 마이크 수음`, 오브(미니 위젯) 우클릭 메뉴, 폰 리모컨 `GET/POST /api/mic`에서도 할 수 있다.
2) 호출어 오탐 완화 — `wake_word.mention_guard`(기본 true)로 호출어가 문장 맨 앞(짧은 추임새 허용)에 있을 때만 호출로 인정하고,
   `wake_word.short_phrase_alone`(기본 true)로 호격이 아닌 짧은 호출어("아키"·"aki")는 그것만 말했을 때만 인정한다.
   `detect_wake()`가 판정 이유(matched/not_leading/short_needs_alone/no_phrase)를 돌려주고, `logs/wake_word.log`와 진단의
   `mention_ignored` 카운터로 확인할 수 있다. 문장 중간의 "... 아키야 ..." 언급은 더 이상 호출로 보지 않는다.
3) 기존 기능·설정 무손상: 디코 대리 모드(v1.19.5 기준) · voice.output_volume 슬라이더 · youtube.search_and_play ·
   qwen2.5:14b-instruct-q4_K_M · 한국어 가드 · screen.look · 샌드박스 하드 차단 그대로.
4) 버전 1.19.6 · `CHANGELOG_v1.19.6.md` · `tests/test_v1196_mic_mute_and_mention_guard.py`.

v1.19.5 — 🖥️ HUD 설정 탭 버튼 글자 소실(빈 박스) 수정 — 설정 페이지 QScrollArea + hudButton 최소 높이 방어.

v1.19.5 (2026-12-31, 하연님 제보 "대화 분위기 프리셋 이쪽 버튼이 좀 깨졌다" 스크린샷):
1) `aki_agent/hud_window.py` `_build_settings_page`: 설정 탭 내용 전체를 `QScrollArea#hudScroll`(위젯 리사이즈 · 가로 스크롤바 끔 ·
   프레임 없음 · 배경 투명 · 슬림 나전 스크롤바)로 감쌌다. v1.19.2에서 `🔊 아키 목소리 크기` 패널(+92px)이 추가되며 세로 요구 높이
   (sizeHint 583 / minimumSizeHint 566)가 기본 창 860×600의 스택 가용 높이(511px)를 넘어, 몰렸던 두 줄 버튼 5개
   (`📍 위젯 위치 초기화`, `간결 답변 모드 OFF`, `기본 비서`, `친근(반말·장난)`, `야간(잔잔)`)가 33px → 11~13px까지 압축되어
   Qt가 라벨 글자를 그리지 않던 문제(빈 박스)를 근본 해결. 이제 기본 창·최소 창(720×480)에서도 버튼은 33px을 유지하고 내용이 스크롤된다.
2) `build_hud_stylesheet()`: `QPushButton#hudButton`에 `min-height: 14px`(내용 14 + 패딩 14 + 테두리 2 = 최소 30px) 방어 추가.
   QScrollArea#hudScroll 배경 투명 + 8px 슬림 스크롤바 QSS 추가(기존 나전 톤 유지).
3) 기존 기능·설정 무손상: youtube.search_and_play · discord_proxy 자동 재개(호출어 6종) · voice.output_volume 슬라이더 ·
   qwen2.5:14b-instruct-q4_K_M · 한국어 가드 · screen.look 규칙 그대로.
4) 버전 1.19.5 · `CHANGELOG_v1.19.5.md` · `tests/test_v1195_hud_settings_scroll.py`.

v1.19.4 — ▶️ 유튜브 검색·바로 재생 도구(`youtube.search_and_play`) · 복합 명령 가로채기/기술 로그 낭독 수정 · 시작 시 디코 대리 모드 자동 재개 · 한국어 가드·screen.look 오탐 완화.

v1.19.4 (2026-12-31, " 하연님 제보 "유튜브 켜서 페이커 최신영상 틀라는데 못알아먹네" + v1.19.3 검증 중 발견):
1) `aki_agent/youtube_tools.py` 신규 — `youtube.search_and_play(query, latest=False)`: YouTube Data API 키·Playwright 없이
   `https://www.youtube.com/results?search_query=...` HTML의 `ytInitialData` JSON(`videoRenderer`)에서 첫 영상의 11자 videoId·제목을
   뽑아 `https://www.youtube.com/watch?v={video_id}`(`^[A-Za-z0-9_-]{11}$` 검증)만 조합해 기본 브라우저로 바로 연다(재생).
   최신 요청은 업로드 날짜순 `sp` 정렬(실측으로 단일 인코딩 `CAI%3D` 사용 — `CAI%253D`는 이중 인코딩으로 정렬이 무시됨).
   결과가 없거나 HTML을 해석하지 못하면 검색 페이지 URL로 폴백. `browser.open`으로 유튜브를 열지 말라고 도구 설명에 명시.
   디코 대리 모드 샌드박스는 `youtube.` 접두사·`youtube.search_and_play` 하드 차단 유지.
2) `aki_agent/skydive.py` — "유튜브 켜 가지고 페이커 최신 영상 틀어 줘", "크롬 열고 ~ 찾아줘" 같은 복합 명령은 단발 열기로
   가로채지 않고 None(LLM 도구 루프)으로 넘긴다. 성공 응답은 raw JSON(`{"focus":...}`)·`Monitor 1: input sent.` 같은
   내부 로그 없이 "유튜브를 열었어요."처럼 한국어 한 문장으로 정리(스크린샷 저장 경로만 필요 시 유지).
3) `aki_agent/tray_app.py` — 앱 시작 시 `discord_proxy.enabled=true`면 HUD를 열지 않아도 장치 캐시 자동 갱신 → 엔진 probe →
   VB-Cable이 준비됐으면 흘려듣기 리스너(`_start_discord_proxy_runtime`)를 자동 시작해 재시작 뒤 `device_missing`에 머물지 않는다.
4) 한국어 가드 · screen.look — 한국어 재요청 지시를 `user` 메시지로 보내고 도구 재호출을 막으며, 원문에 의미 있는 한국어가 있으면
   "죄송해요, 답변을 한국어로 정리하지 못했어요." 대신 원문을 돌려준다. `browser.extract`·`GEMINI_API_KEY` 같은 기술 토큰은
   언어 판정에서 제외. 시스템 프롬프트·`screen.look` 설명에 "일반 잡담에는 도구를 부르지 말고, 화면을 물을 때만 screen.look"을 보강.
5) 버전 1.19.4 · `CHANGELOG_v1.19.4.md` · `tests/test_v1194_youtube_discord_guard.py`.

v1.19.3 — 🎙️ 디코 대리 모드 호출어 유사 발음 변형 인식 (일반 마이크와 동일한 6개 변형 + 긴 구문 우선 제거).

v1.19.3 (2026-12-31, 하연님 승인 "그랴" — 친구와 디코 대리 모드 테스트에서 호출어 무반응 수정):
1) `aki_agent/discord_proxy.py`: `contains_wake_word`/`strip_wake_word`가 `discord_proxy.wake_word` 기본값(`"아키야"`)일 때
   일반 마이크 `wake_word.phrases`와 같은 유사 발음 변형(`아키야`·`아키아`·`아기야`·`악기야`·`아키`·`aki`, 대소문자·공백·문장부호 무시)을 인식.
   `resolve_wake_phrases()` — 기본 호출어일 때만 기본 변형 6개, 커스텀 `wake_word`(예: `"별이야"`)는 그 이름만(아키 변형 비오염),
   선택적 `wake_phrases`(최대 24개)로 직접 지정 가능. 토큰 경계·조사(`_PARTICLES`) 매칭으로 `아키텍처`·`making` 같은 무관한 단어는 거부.
2) `strip_wake_word()`는 **긴 구문 우선** — `"아키야 오늘 날씨"` → `"오늘 날씨"` (`"아키"`가 먼저 매칭돼 `"야 오늘 날씨"`가 남지 않음).
3) `DiscordProxyConfig.wake_phrases` · `config.update_discord_proxy_config(wake_phrases=...)` · `agent.example.json`에 `wake_phrases: []`와 설명 추가.
   `build_discord_proxy_wake_config()`의 전용 리스너 phrases에도 같은 유효 목록을 넣어 일반 마이크 호출어 매칭과 일관.
4) 안전 불변식 유지: 호출어 없는 평소 대화는 `ignored_count`만 증가(LLM 0회 · `saved_transcripts` 0), 샌드박스 하드 차단(`file.*`·`shell.*`·`pilot.*` 등) 그대로.
5) 버전 1.19.3 · `CHANGELOG_v1.19.3.md` · `tests/test_v1193_discord_wake_variants.py`.

v1.19.2 — 🎚️ 아키 목소리 음량 슬라이더 UI (PC HUD 설정 탭 + 폰 리모컨 ⚙️ 설정 탭, 재시작 없이 바로 반영).

v1.19.2 (2026-12-31, 하연님 요청 "내가 슬라이더로 조절하는게 좋은데"):
1) LIVE 반영: `VoiceEngine.set_output_volume(val)` · `output_volume()` 추가 — 재시작 없이 다음 발화부터 적용.
   `coerce_output_volume`이 0.0~1.5 클램프·잘못된 타입 ValueError, `output_volume_percent`(0~150%).
2) 설정 저장: `config.update_voice_output_volume` — `config/agent.json`의 `voice.output_volume`만 원자 저장.
   `brain.ollama_model`·`remote_api.token` 등 다른 설정은 100% 보존, 비밀값 로그 없음.
3) 폰 리모컨 API: `GET /api/voice/volume` · `POST /api/voice/volume`(`{"output_volume": 1.3}`) — 인증 필수·POST CSRF,
   범위 밖 클램프, 잘못된 타입 400, 성공 시 실행 중 VoiceEngine 즉시 반영.
4) PC HUD 설정 탭: 나전칠기 톤 `🔊 아키 목소리 크기` QSlider(0~150%, 5% 단위, 기본 100%)·숫자 표시·300ms 디바운스/릴리스 저장.
5) 폰 리모컨 ⚙️ 설정 탭: `🔊 아키 목소리 크기` range 슬라이더(step 5%, 현재 % 표시, 저장 토스트) · 서비스워커 캐시 `pc-remote-v1192`.
6) 버전 1.19.2 · `CHANGELOG_v1.19.2.md` · `tests/test_v1192_voice_volume_slider.py`.

v1.19.1 — 🔊 아키 목소리만 따로 조절하는 음량 설정 `voice.output_volume`(0.0~1.5, 기본 1.0).

v1.19.1 (2026-12-31, 하연님 요청 "아키 목소리만 소리 크기를 바꿔야 되니까" · "작업 지금 시작해 줘"):
1) 새 설정 `voice.output_volume`(0.0~1.5 실수, 기본 1.0=기존과 동일 · 0.0=무음 · 1.5=최대 1.5배).
   Windows 전체 볼륨은 건드리지 않고 TTS 합성 파일의 PCM 진폭에만 gain을 적용한다.
2) `aki_agent/voice.py`: `resolve_output_volume`(잘못된 값은 기본 1.0 · 범위 밖은 0.0~1.5 클램프) ·
   `apply_output_volume`(WAV PCM 8/16/24/32-bit 샘플 스케일 + 포화 클램프, gain 1.0이면 파일 무변경) ·
   `VoiceEngine.speak`가 GPT-SoVITS·edge_tts 폴백·오프라인 알림음 어느 결과든 재생 직전에 한 번 적용.
   ffmpeg 없는 MP3(edge_tts가 WAV로 못 바꾼 경우)만 Windows MediaPlayer `Volume` 감쇠로 대체(1.0 초과 부스트는 불가).
3) `config/agent.example.json` voice 섹션에 `output_volume: 1.0` + `output_volume_note`, 버전 1.19.1 ·
   `CHANGELOG_v1.19.1.md` · `tests/test_v1191_voice_volume.py`.

v1.19.0 — 📱 「PC 리모컨」 4탭 개편(PC 데크 · 에이전트 전용 탭 · 승인 · 설정) + Agent Factory 블루프린트 주입.

v1.19.0 (2026-12-31, 하연님 승인 "2 그래" — PC 리모컨 4탭 개편):
1) 앱 정체성 전환: "아키 리모컨" → 범용 「PC 리모컨」. 아키는 전용 탭 1개로 분리하고
   PC 조작(볼륨·음소거·미디어·화면 잠금·절전·앱/URL 버튼판·시스템 요약)은 에이전트와 독립인 PC 데크로 분리.
2) 4탭 구조 (`web/` 전면 개편): ① 🖥️ PC 데크(기본 홈) ② ✨ {agent_name}(대화·음성·실시간 화면 캡처·명령)
   ③ 🛡️ 승인(대기·실행 결과 로그·긴급 정지 확인창) ④ ⚙️ 설정(모델 7b/14b·Tailscale/토큰·버튼판 편집).
3) 백엔드 신규 모듈: `aki_agent/pc_deck.py`(볼륨·미디어 가상 키, 잠금·절전 confirm=true 2차 확인,
   허용 앱 별칭·http/https URL만 열기, 버튼판 원자 저장) · `aki_agent/remote_blueprint.py`(블루프린트 JSON 로더·검증).
   신규 API: `GET /api/blueprint` · `GET /api/system` · `GET /api/deck` · `POST /api/deck/action` · `POST /api/board`.
4) Agent Factory 블루프린트 주입: 리모컨 UI의 에이전트 이름·초상·강조색·엔드포인트·탭 구성을 블루프린트
   매니페스트 하나로 주입(파일 `config/remote_blueprint.json` · `remote_api.blueprint_path` · `config/agent.json`
   이름/HUD 테마 파생 · Factory manifest `remote_blueprint` 요약).
5) UX: `sw.js` network-first(구버전 캐시 고착 방지), 터치 타깃 44px+, 채팅 취소 UI + AbortController,
   뒤로가기(히스토리) 시 이전 탭 복귀·채팅 로그 localStorage 유지, 승인 결과 로그 영속화, 나전칠기 다크 톤 유지.
6) 버전 1.19.0 · `CHANGELOG_v1.19.0.md` · `tests/test_v1190_pc_remote.py`.

v1.18.1 — 🎨 아키 UI 6건 통합 수정(오브 단일 상태 표시·테두리 파동·슬림 진행 아크/캡슐·대화상자 최상단 비모달·HUD 숨김).

v1.18.1 (2026-12-31, 하연님 실기기 피드백 "말걸면 오른쪽밑에 자꾸 네모칸 나오고 … 가운데 위에 떠있는 원 저거면
충분하다 말할때나 일할때는 저 원 테두리가 파동치는거면 충분해 … 다운로드든 뭐든 게이지 바도 쓸데없이 커 …
내목소리 3문장 등록은 아키 유아이 밑에 켜져서 만질수도 없고 옮기는것도 경고음뜨고 막혀"):
1) 우하단 호출 팝업(`wake_popup`)을 트레이 런타임에서 제거 — 호출·듣는 중·생각·말하기·도구 작업 상태는
   화면 위 가운데 원형 오브(`mini_widget`) 하나로 표시한다. `apply_wake_state()`가 테두리 잔물결 파동
   (listening 시안·thinking 바이올렛 회전 호·speaking 민트 리플·working 앰버)을 그린다. `wake_popup.py` 모듈은
   하위 호환·모듈 테스트용으로만 남기고 트레이에서 생성/표시하지 않는다.
2) 다운로드·작업 진행은 초상 테두리 바로 바깥의 슬림 진행 아크(2.8px, 불확정이면 회전 호) +
   오브 아래 초소형 다크 캡슐 한 줄(`42% 다운로드`, 최대 16자)로만 표시한다. 큰 진행 카드(320→200px,
   막대 14→6px)와 HUD 나전 게이지(34→26px, 트랙 6→4px)는 슬림화하고, 트레이 런타임은 우하단 진행 카드를
   띄우지 않는다.
3) `configure_app_dialog()` — 내 목소리 3문장 등록·설정·환경 점검·승인 대화상자를 `exec()` 모달 대신
   비모달·최상단(`WindowStaysOnTopHint`)·`WA_DeleteOnClose`로 띄우고, 열려 있는 동안 오브 최상단 재고정을
   잠시 멈춘다(`mini.set_topmost_paused`). 모달이 HUD·오브를 비활성화해 Windows 경고음이 나고 드래그가
   막히던 문제와, 최상단 창에 밀려 뒤에 열리던 문제를 함께 없앤다.
4) HUD `−` 최소화 버튼을 `hide()`(`hide_to_tray`)로 바꾸고 `changeEvent(WindowStateChange+WindowMinimized)`에서도
   잔상 없이 숨긴다. 트레이 토글·`show_and_raise()`가 최소화 상태를 풀고 깨끗하게 복귀한다.
5) 초상 렌더러 확장 지점: `_MiniPortrait.set_frame_source(source)` + `MiniWidget.set_avatar_frame_source(source)`
   (`frame(phase_ms)->QPixmap`) — 지금은 정지 PNG, 나중에 GIF/APNG/프레임 시퀀스·Live2D 뷰를 오브/파동/캡슐/드래그
   코드 변경 없이 끼워 넣는다.
6) 버전 1.18.1 · `CHANGELOG_v1.18.1.md` · `tests/test_v1181_ui_fixes.py`.

v1.18.0 — 👁 화면 보기(비전) 도구 `screen.look` · Gemini 기본 모델 gemini-3.5-flash-lite 전환.

v1.18.0 (2026-12-30, 하연님 요청 "비전(화면 보기) 기능을 넣어 달라" — 하스스톤 같은 카드 게임도 나중에 볼 수 있게):
0) `gemini-2.5-flash` → `gemini-3.5-flash-lite`: Google API가 gemini-2.5-flash를 신규 사용자에게 HTTP 404로 종료해
   `config/agent.example.json`·트레이 설정·env_check 기본값을 모두 `gemini-3.5-flash-lite`로 바꿨다.
   기존 `config/agent.json`의 `brain.fallback_api.model`·`vision.model`이 예전 기본값 `gemini-2.5-flash` 그대로면
   `config.py` `_apply_v1180_migrations`/`_migrate_v1180_models_on_save`가 `gemini-3.5-flash-lite`로 안전 이전한다(직접 바꾼 값은 보존).
1) 새 읽기 전용 도구 `screen.look` (`aki_agent/vision_tools.py` 신규): 아키가 말로 화면을 물을 때만 그 순간 주 모니터(기본 1)를 한 번 캡처해
   Skydive MCP `screenshot` 원본 base64(디스크 저장 없음) → 실패 시 기존 폴백 PySide6 QScreen → Pillow ImageGrab 순으로 확보하고,
   큰 화면은 `vision.max_width`·`vision.max_height` 안에 맞게 Pillow(없으면 Qt QImage)로 축소해 PNG로 인코딩해
   `brain.fallback_api`(OpenAI 호환 chat/completions)에 `image_url` data URL로 보내 화면에 뭐가 보이는지·무엇을 눌러야 하는지를 한국어로 돌려받는다.
   `vision.model` 기본값은 `gemini-3.5-flash-lite`. fallback_api가 꺼져 있거나 API 키(기본 GEMINI_API_KEY)가 없으면
   캡처조차 하지 않고 "비전 모델을 쓸 수 없어요" 한국어 안내를 돌려준다(크래시 없음).
2) 프라이버시·안전: 캡처는 도구를 호출할 때만(상시 캡처 금지), 캡처 이미지는 메모리에서만 다루고 디스크·로그·응답에 base64를 남기지 않는다.
   도구 설명·tool-loop 시스템 프롬프트에 "화면을 볼 때만 호출" 규칙 추가. 디코 대리 모드 샌드박스에서는 `screen.` 접두사·`screen.look`을 하드 차단(대화 전용).
   읽기 전용이라 승인 게이트 없이 기존 RiskPolicy 규칙을 따른다. 일일 외부 API 비용 상한(DailyCostTracker)을 공유한다.
3) 설정 `vision` 섹션(`config/agent.example.json`·`config.py` 검증): enabled(기본 true), model, max_image_bytes(기본 2,000,000),
   max_width(1600)·max_height(1200), timeout_sec(45), max_output_tokens(600), temperature(0.2), monitor(1).
4) 버전 1.18.0 · `CHANGELOG_v1.18.0.md` · `tests/test_v1180_vision.py`.

v1.17.0 (2026-12-30, 하연님 결정 "너무 귀찮다" · "그래, 그렇게 해" — v1.16.0 정밀 점검 잔여 P1·P2):
1) 우체통 전용 무승인 `shell.run` — `aki_agent/job_watcher.py`(`ALLOWED_ACTIONS` 16개 → 17개):
   - Drive 원격 우체통(`04_원격-작업-요청/inbox/`)의 `*.json`/`*.md` 일감이 `action: "shell.run"`이면 승인 UI 없이
     결정적으로 한 번 실행하고 `results/`에 결과 `.json`·`.md`를 남긴다. 종료 코드 0 → `status: "ok"`, 아니면 `failed`(`nonzero_exit`).
   - 출처가 우체통(`inbox`·`inbox_md`)이 아니면 거부(`shell_run_source_denied`). LLM `agent.task`의 `forbidden_shell_exec` 셸 차단은 그대로.
   - 안전: `detect_catastrophic` 재앙급 명령 차단, 셸 해석기 우회(`cmd /c`·`powershell -c`·`pwsh`·`bash`·`wscript`·`mshta`·`rundll32` 등) 차단,
     한 줄만·NUL 금지·명령 2000자 상한, timeout 1~60초(기본 30초), 출력 16KB 상한과 `truncated` 표지,
     stdout/stderr/command 비밀값 마스킹(`redact_sensitive_text`), `cwd`는 절대경로만(있으면 복제 실행기의 작업 폴더로).
   - 결과 필드: `request_id`, `action`, `status`, `title`, `source`, `started_at`/`finished_at`, `command`(마스킹), `cwd`,
     `timeout_sec`, `stdout`, `stderr`, `returncode`, `duration_ms`, `truncated`, `response`, `tool_calls`, `artifacts`,
     `artifact_warnings`, `error_code`, `error`. 중복·검증실패·예외 경로도 결과 문서를 남긴다.
2) 긴급 정지·채팅 취소 전파(`aki_agent/cancel.py` 신규) — `active_cancel_token()`·`cancel_all_active()`·`OperationCancelled`.
   `Brain`(일반 대화·LLM 대기), `run_tool_loop`(LLM HTTP 대기·도구 실행 전), `ShellExecutor`(0.1초 간격 확인 후 프로세스 트리 종료)가
   협조적으로 중단되고 `status="cancelled"`·취소 안내를 돌려준다. `/api/chat/cancel` 추가, `/api/emergency-stop`이 진행 중 요청 전체에 취소 신호.
3) 경량 `GET /api/health` — 인증만 확인하고 통계·승인 목록·`status_provider`를 건드리지 않는 연결 확인용 엔드포인트.
4) 점검 잔여 정리: tool-loop 오류를 조용히 삼키지 않고 일반 대화로 폴백한 이유를 응답 메타에 노출(`tool_loop_error`),
   승인 목록 조회 예외를 `list_error`/`approvals_error`로 표면화, `LocalMemory` 경로별 공유 잠금 + `conversation.jsonl` 회전(무한 증가 방지)
   + 요약 빈도 제한, `SystemStatsProvider` TTL 6초 + `cpu_percent` 웜업(첫 호출 0% 수정), tool_loop A,B,A,B 교대 루프 감지
   (`stopped_reason="alternating_loop"`), 승인 큐 미연결 시 거짓 "올려 두었어요" 문구 수정(`meta.enqueued`).
5) 버전 1.17.0 · `CHANGELOG_v1.17.0.md` · `tests/test_v1170_shell_run.py` · `tests/test_v1170_audit_cleanup.py`.

v1.16.0 (2026-12-30, 하연님 승인 "🚀 v1.16.0 일괄 수정 출발"):
1) 묶음 A — 승인 후 결과 회신 파이프라인: 승인 대기 payload에 origin(채널·원문·음성 여부) 기록(`tool_registry.invoke`),
   `ApprovalRunner`가 종료 코드로 성공/실패를 판정(`rc!=0 → ok=False, error_code=nonzero_exit`), stdout/stderr 발췌(최대 4KB)와
   한 줄 요약(`chat_message`)을 최근 결과 인박스(`data/approval_results.json`, 원자 저장·최근 20건)에 보관, `/api/chat`이
   `approval_required`·`approval_id` 반환, `/api/approvals/decide`가 `success`·`chat_message`·`output_excerpt`·`audio_url`·`origin`
   반환 + `GET /api/approvals/result/<action_id>` 추가, 폰 웹이 승인 즉시 홈 채팅 버블·음성·결과 카드로 회신.
2) 묶음 B — 24시간 세션 토큰 디스크 영속화: `data/remote_sessions.json`에 sha256 해시+만료 epoch만 저장(평문 토큰 금지),
   PC 앱 업데이트·재시작·`remote.enable` 재기동 후에도 폰 세션이 유지됩니다(1회용 PIN은 기존처럼 메모리 전용).
3) 묶음 C — 경로·읽기 전용: `list_directory` 허용 루트를 tools.file_roots/홈으로 통일(구버전 ["workspace"]는 홈 추가),
   승인 없는 폴더 생성 도구 `file.mkdir`, `shell.exec` PowerShell cmdlet 자동 감지 + `~/Desktop`·`$HOME` 홈 경로 자동 치환,
   `system.stats` 디스크 포함·저장공간/네트워크/프로세스/배터리 즉답(MAX_INSTANT_CHARS 96), 중국어·일본어·영어 응답 1회 한국어 재요청 가드.
4) 묶음 D — 모바일 UX: TTS 발음 정규화(`normalize_ko_tts_text` — CPU→씨피유, GB→기가바이트, RTX 3060→알티엑스 삼공육공),
   연결 끊김/401 표시·상단바 고정, 전송 중 중복 방지, 캡처 라이트박스·핀치 줌·KST 시각, Android 토큰 동기화·채팅 로그 유지·플로팅 칩 안전 여백.
5) 버전 1.16.0 · `CHANGELOG_v1.16.0.md` · `tests/test_v1160_audit_fixes.py`.

v1.15.4 (2026-12-30, 하연님 승인 "좋아 진행해줘"):
1) 최대 tool-call 라운드 `max_tool_rounds` 기본값 4 → 12 (`aki_agent/tool_loop.py` DEFAULT_MAX_TOOL_ROUNDS=12,
   MAX_TOOL_ROUNDS_LIMIT=20 클램프, `brain.py`도 같은 기본 상수 사용). 예전 기본값 4 그대로인 사용자 설정은
   `config.py` `_apply_v1154_migrations`가 12로 안전 이전하며, 직접 바꾼 다른 값과 v1.15.4 이상의 명시값은 유지한다.
2) 중복/무한 루프 안전장치 — 같은 도구명 + 정규화된 동일 인자(키 정렬 JSON 해시)로 연속 3회 호출하면
   3번째는 실행하지 않고 조기 중단(`status="loop_detected"`, `stopped_reason="duplicate_call"`)하며
   이유를 한국어로 짧게 반환한다.
3) 상한/조기 중단 시 진행 결과 요약 — `format_progress_summary_ko`가 지금까지 성공한 도구 단계 수와
   이름을 `지금까지 N단계 완료: 1) ... 완료 · 2) ... 완료` 형식으로 덧붙인다(인자·출력·민감 값 제외).
4) 실기기 버그 수정 — `windows_special_folder_lines_ko`가 실제 사용자 홈(`USERPROFILE` → `Path.home()`) 기준
   `바탕화면 = …\Desktop · 다운로드 = …\Downloads · 문서 = …\Documents` 절대 경로와 `항상 자연스러운 한국어로만 답변하세요`
   규칙을 시스템 프롬프트·tool-loop 안내에 동적으로 넣는다(`qwen2.5:7b`가 `.`(설치 폴더)을 바탕화면으로 착각하거나 중국어로 답하던 문제).
   `cli.py` `cmd_remote_api`의 `ApprovalRunner`에 `shell_executor`·`config`·`base_dir` 연결.
5) 버전 1.15.4 · `CHANGELOG_v1.15.4.md` · `tests/test_v1154_tool_rounds_12.py`.

v1.15.3 (2026-12-30):
1) 원격 우체통 화이트리스트 16번째 액션 — `aki_agent/job_watcher.py`(`ALLOWED_ACTIONS` 15개 → 16개):
   - `remote.enable`: PC가 꺼져 있는 것처럼 remote_api가 꺼져 있어도(`remote_api_off`) 원격 우체통으로
     폰 리모컨 서버(`RemoteAPIServer`)를 켠다. 이어서 `remote.pair_card`를 바로 보내면 5분 1회용 PIN 카드가 뜬다.
   - ① 실제 PC 네트워크에서 **Tailscale IPv4(`100.64.0.0/10`) 자동 감지**(`detect_tailscale_ipv4` — 인터페이스 조회 +
     `tailscale ip -4` 폴백) ② 감지 시 `host = <tailscale_ipv4>`, 미감지 시 `host = "127.0.0.1"` +
     `tailscale_detected: false` + 안내(`PC에 Tailscale이 꺼져 있거나 미설치라 127.0.0.1로만 열렸어요`)
     ③ `port`는 기존 설정값 유지(기본 8765) ④ `config/agent.json`의 다른 설정은 100% 보존하면서
     `remote_api.enabled=true`·`host`·`port`만 저장(`update_remote_api_config`). `remote_api.token`이 비어 있으면
     `generate_remote_token()`(32바이트 CSPRNG)으로 랜덤 토큰을 생성해 저장하고, 서버는 명시 토큰 → 환경 변수 →
     설정 `remote_api.token` 순으로 Bearer 토큰을 허용한다.
   - ⑤ 이미 떠 있는 `RemoteAPIServer`는 안전 재기동(`restarted: true`), 꺼져 있으면 즉시 기동 → 재시작 없이
     `remote.pair_card`가 바로 동작한다(TrayController `remote_enable_provider` 콜백 배선).
   - **안전 범위 제한**: 공용 인터넷 노출(`0.0.0.0`·`::`·공인 IP)은 페이로드로도 설정으로도 절대 금지 —
     `validate_bind_host`(127.0.0.1 또는 100.64.0.0/10만) · `remote.enable`은 페이로드의 host/port/token을 무시한다.
   - JSON/MD 결과에는 비비밀 상태 필드만 기록: `status`(`ok`|`tailscale_missing`|`failed`)·`enabled`·`bind_host`·
     `port`·`tailscale_url`·`tailscale_detected`·`server_running`·`restarted` (**토큰·PIN·시크릿 값은 절대 미포함**).
2) 버전 1.15.3 · `CHANGELOG_v1.15.3.md` · `tests/test_v1153_remote_enable.py`.

v1.15.2 (2026-12-30, 하연님 승인 "그래"):
1) 5분 1회용 페어링 PIN — `aki_agent/remote_api.py`:
   - `RemoteAPIServer.issue_one_time_pin(ttl_sec=300)`: 6자리 숫자 PIN을 **메모리에만** 발급(디스크·설정 저장 안 함).
   - `POST /api/pair`는 기존 설정 PIN과 1회용 PIN을 모두 허용. 1회용 PIN은 성공 시 즉시 소비(재사용 불가),
     5분 만료, 기존 60초당 5회 실패 레이트리밋을 그대로 적용받는다. 설정 PIN 성공은 1회용 PIN을 소비하지 않는다.
2) 나전칠기 페어링 카드 창·자동 캡처 — `aki_agent/pair_card_window.py`(신규) + `aki_agent/tray_app.py`:
   - 프레임리스 반투명 최상단 카드(HWND_TOPMOST | SWP_NOACTIVATE): 제목 `📱 아키 리모컨 연결 (1회용)`,
     PC 주소(감지된 Tailscale IPv4 100.x.y.z:포트 우선 → 사설 LAN → 127.0.0.1 + 안내 1줄),
     큰 고정폭 6자리 PIN(`482 917`), 만료 카운트다운(`5분 후 자동 닫힘 · 1회 사용 후 즉시 만료`).
   - 영구 Bearer 토큰은 카드·결과 어디에도 표시하지 않는다. 5분 타이머 만료·`닫기` 클릭·PIN 사용 완료 시 자동 소멸.
   - 카드 단독 PNG 캡처(기본 0.4초 표시 뒤 `QWidget.grab()`, 불투명 배경 합성)를 `outputs/skydive`에 저장.
3) 원격 우체통 화이트리스트 15번째 액션 — `aki_agent/job_watcher.py`(`ALLOWED_ACTIONS` 14 → 15개):
   - `remote.pair_card`: 1회용 PIN 발급 → 카드 팝업·캡처 → `results/`로 스크린샷 아티팩트 복사(기존 `copy_screenshot_artifacts`).
   - JSON/MD 결과에는 `status`, `expires_in_sec`, `bind_host`, `port`, `tailscale_url`, `screenshot_file`만 기록
     (**PIN 평문·영구 토큰은 텍스트 결과에 절대 남기지 않는다** — 필드 화이트리스트 + 캡처 이미지로만 전달).
   - `remote_api`가 꺼져 있으면 친절한 상태 메시지(`remote_api_off`)로 안내한다.
4) 버전 1.15.2 · `CHANGELOG_v1.15.2.md` · `tests/test_v1152_remote_pair_card.py` · 미리보기 `aki-v1152-pair-card.png`.

v1.15.1 (2026-12-30):
1) 업스케일 공식 아키 초상 교체 — `assets/aki_mini_avatar.png`:
   - `downloads/aki-portrait-upscaled-cutout.png`(1024×1024 RGBA 투명 배경)에서 얼굴·상반신 중앙 크롭(720×720,
     귀·머리장식·리본 미절단) 후 LANCZOS 축소한 **512×512 RGBA PNG**(약 305KB).
   - HUD·전신 로비·미니 위젯·Agent Factory 미리보기·PWA 아이콘(`/aki-avatar.png`)이 모두 이 파일을 공유한다.
2) Agent Factory 5단계 `📂 폴더 열기` 버튼 글자 상하 잘림 보정 — `aki_agent/factory_window.py`:
   - 전용 `openFolderButton` 스타일(패딩 9px 16px) + `minimumHeight(36)` + 세로 Fixed 정책.
   - `_show_result`에서 텍스트 갱신 후 패널 `updateGeometry()/adjustSize()`와 상위 레이아웃 `activate()`로
     숨김 시점의 낡은 높이(버튼 21px 압착)가 남지 않게 했다.
3) 버전 1.15.1 · `CHANGELOG_v1.15.1.md` · `tests/test_v1151_upscaled_portrait_and_factory_button.py`.

v1.15.0 (2026-12-30):
1) 모바일 우선 나전칠기(자개) 반투명 홀로그램 PWA 리모컨 (`web/`):
   - `manifest.json` + `manifest.webmanifest` + 오프라인 정적 셸 `sw.js` + 공식 아키 초상 아이콘(`/aki-avatar.png` → `assets/aki_mini_avatar.png`).
   - 딥 네이비-청록 옻칠 유리 + 자개빛 그라데이션(`#5CE1E6 → #B692F6 → #7EE7C8 → #F4A8C7`) + 은은한 한국 전통 창살/뇌문 코너 브래킷.
   - 모바일 원터치 카드 5개: ① 아키 초상·상태 배지(`대기/작업/대화`)·`CPU·RAM·VRAM·GPU` 게이지 바,
     ② 승인 요청(`approval.list`) 원터치 `허용/거부`(재앙급 명령 기존 3중 차단 유지),
     ③ 빠른 토글(`7b ↔ 14b` 모델 스위치 · `디코 대리 모드 ON/OFF` · `긴급 정지`),
     ④ `현재 화면 캡처`(최신 스크린샷 1장 즉시 표시),
     ⑤ 음성/직접 명령 입력(피클 미경유 · 아키 `/api/chat` 직결; PC 데스크톱 v1.2.0 보이스 전용 UI 규칙 유지).
2) 보안 강화 & API 확장 (`aki_agent/remote_api.py`, `aki_agent/config.py`):
   - 기본 바인딩 `127.0.0.1` 유지, Tailscale(`100.64.0.0/10`·`fd7a:115c:a1e0::/48`) 허용, 선택형 사설 LAN(`allow_lan=true`) 허용,
     `0.0.0.0`·`::`·공인 IP 바인딩은 항상 거부.
   - 모든 `/api/*` 엔드포인트 Bearer 토큰(`AKI_REMOTE_TOKEN`) 또는 페어링 PIN(`POST /api/pair` → 세션 Bearer 토큰, 실패 제한 5회/60초) 인증 필수, 무인증 401 차단,
     DNS 리바인딩 방지 Host 헤더 검증 및 상태 변경 POST의 Origin/`Sec-Fetch-Site` CSRF 검증.
   - 확장 엔드포인트: `/api/status`, `/api/approvals`, `/api/approvals/decide`, `/api/model/switch`,
     `/api/discord/toggle`, `/api/emergency-stop`, `/api/capture`, `/api/screenshot/latest`, `/api/chat`, `/api/pair`.
3) 트레이·HUD 설정·CLI 연동 (`aki_agent/tray_app.py`, `aki_agent/hud_window.py`, `aki_agent/cli.py`):
   - 트레이 메뉴 `📱 폰 리모컨 주소·토큰 복사`, 설정 창 & HUD 설정 탭(텍스트 입력칸 없음 — v1.2.0 보이스 전용 유지)에
     폰 리모컨 주소·토큰 복사 버튼 + Tailscale 안내 1줄 추가.
4) 금지 사항 준수: 성인/NSFW 모드·숨은 성인 토글 없음, Obscura 73MB 바이너리 미번들 유지.

v1.14.0 (2026-12-30, 하연님 확정 02:20 KST):
1) Agent Factory 패키지 빌더 — `aki_agent/factory_builder.py`(신규, 순수 Python · Qt 독립):
   - `AgentBlueprint` dataclass(직렬화·검증): 이름·호출어·분위기·성격 한 줄·언어 / 초상·HUD 테마 3종·위젯 위치 /
     목소리(edge_tts 기본 또는 GPT-SoVITS .pth·.ckpt·.wav) / 기능 스위치(Ollama 7b·14b, 브라우저 백엔드,
     디코 대리 모드 기본 OFF, 간결 모드, 파일럿, 원격 우체통 기본 OFF).
   - `build_agent_package(blueprint, output_dir)`: `output_dir/{safe_slug}/`에 `config/agent.json`
     (`load_config()`/`validate_config()` 실제 통과), `config/persona.{slug}.json`, `assets/aki_mini_avatar.png`
     (PNG/JPG 256×256 RGBA 중앙 크롭 또는 이름 모노그램 폴백), `assets/voice/`(GPT-SoVITS 가중치 3개),
     `manifest.json`(생성 시각·factory_version·블루프린트 요약·파일 SHA-256), `README_START.md`(3줄 실행 안내 +
     VB-Cable/Obscura 선택 안내), `run_agent.bat`(UTF-8 안전 · 셸 인젝션 문자 제거)과 `{safe_slug}.zip`을 만든다.
   - 보안: `safe_slug`(한글/영문/숫자, 예약어 CON/PRN/NUL·`..` 차단), 경로 탈출·심볼릭 링크 거부, 같은 이름은
     `-2`·`-3`으로 중복 덮어쓰기 방지.
2) 나전칠기 스타일 5단계 생성 마법사 UI — `aki_agent/factory_window.py`(신규, PySide6 지연 import):
   - 프레임리스 반투명 나전 글라스 + 좌측 5단계 레일 + 우상단 `− / ×`.
   - 1 기본(이름·호출어·분위기·성격) → 2 외형(초상 원형 홀로 링 미리보기·테마 3종·위젯 위치) →
     3 목소리(기본 TTS vs GPT-SoVITS) → 4 기능(7b/14b·브라우저·디코 대리 기본 OFF·간결 모드·파일럿) →
     5 생성(최종 요약 카드 → `📦 패키지 생성` → 완료 경로·manifest.json SHA-256·📂 폴더 열기).
3) 진입점: 트레이 `🧩 새 에이전트 만들기 (Factory)` · HUD 설정 탭 버튼 · CLI `aki-agent factory`
   (인자로 이름·호출어를 주면 헤드리스 패키지 생성, 없으면 마법사 창) · `scripts/run_factory.py`.
4) `hud.widget_anchor`(top_center/bottom_right)·`hud.theme` 설정 검증과 미니 위젯 우하단 기본 위치 지원.
5) 버전 1.14.0 · `CHANGELOG_v1.14.0.md` · `README.md` · `tests/test_v1140_agent_factory.py`.
6) v1.2.0 보이스 전용 규칙 유지 (HUD 텍스트 입력칸·대화창 없음). Obscura 73MB 바이너리 미번들 유지.
   AgentFactory.exe 별도 빌드는 zip 용량(기존 133MB)이 2배가 되어 넣지 않고, 트레이·HUD·CLI 통합으로 제공한다.

v1.13.0 (2026-12-30, 하연님 확정 01:02~01:15 KST):
1) 나전칠기(자개) 반투명 홀로그램 통합 HUD — `aki_agent/hud_window.py`:
   - 기존 흰 제목줄·파란 눈알 플레이스홀더·딱딱한 목록을 폐기. 프레임리스 반투명 딥 네이비-청록 옻칠 유리
     (alpha 74~78%, 둥근 모서리 22px, 드래그 이동, 우상단 `− / ×`).
   - 나전 무지개 그라데이션(`#5CE1E6 → #B692F6 → #7EE7C8 → #F4A8C7`)의 한국 전통 문양(아자살/뇌문 코너 브래킷 +
     창살 격자 결 + 얇은 홀로그램 스캔라인, 12~16% 투명도) + 공식 은발 한복 아키 초상 + 상태별 홀로 링
     (대기 아이스블루 · 작업 앰버 · 대화 민트).
   - 왼쪽 구석 사이드 레일 5개 탭: `🏠 홈` · `🎙️ 음성` · `⚙️ 설정` · `🔄 업데이트` · `📜 로그·승인`.
     홈=초상+CPU/RAM/VRAM/GPU 자개 글로우 게이지+핵심 상태 칩+디코 대리 토글+긴급 정지, 음성=마이크 장치·가상 마이크 경고·
     호출어 재시작·Voice ID 3문장 등록, 설정=Ollama 7b↔14b·브라우저 백엔드·위젯 위치 초기화·간결 모드·대화 분위기 프리셋,
     업데이트=현재 버전·최신 릴리스 확인·원클릭 업데이트·체인지로그, 로그·승인=승인/거부 버튼+최근 로그.
2) 전신 상호작용 로비 모드(Focus/Lobby Mode) — 홈 초상 클릭 → 사이드·게이지·하단 바 숨기고 아키만 크게.
   건전한 히트존 4개(머리 `head_pat` / 볼 `cheek_poke` / 어깨 `shoulder_tap` / 손 `wave`) → 상태 전환
   (`happy/surprised/shy/talking`) + 말풍선 반응 + 분위기 프리셋(`default/friendly/night`) 대사. `Esc`·`↩ 복귀`로 복귀.
   성적/NSFW 모드·숨겨진 성인 터치 토글 없음.
3) 디코 대리 모드(Discord Proxy Mode) — `aki_agent/discord_proxy.py`(신규): 디스코드 API·셀프봇 토큰을 절대 건드리지 않고
   오디오 입출력(루프백 듣기 + VB-Cable 가상 마이크 송출)만 연결. 기본 OFF, 토글 1개, 상태(대기/흘려듣기/응답 중/장치 미설치),
   VB-Cable 미설치 안내, "아키야" 호출어가 들릴 때만 STT → LLM(qwen2.5:7b) → TTS(v3) 송출(평소 대화 저장·LLM 전송 0건),
   대화 전용 샌드박스(`file.*` `shell.*` `pilot.*` `approval.*` `agent.*` `browser.*` 하드 차단 · 기본 거부 allowlist).
4) 설정 검증(`persona_tone`, `discord_proxy.*`) — `aki_agent/config.py`, 시스템 프롬프트 분위기 규칙 — `aki_agent/brain.py`.
5) 버전 1.13.0 · `CHANGELOG_v1.13.0.md` · `README.md` · `tests/test_v1130_najeon_hud_and_discord.py`.
6) v1.2.0 보이스 전용 규칙 유지 (텍스트 입력칸·대화창 없음). Obscura 바이너리 미번들 유지.

v1.12.1 (2026-12-30):
1) 아키 미니 위젯 기본 위치 → **화면 위 가운데(`top_center`)** — `aki_agent/mini_widget.py`:
   - `compute_default_position()`: 주 모니터 `availableGeometry` 가로 중앙(`x = left + (width - w)//2`),
     위쪽 여백 12px(`y = top + 12`). v1.11.x의 우하단 시계 위 기본 위치에서 이동.
   - `position_version`(2) 도입: v1.11.x 우하단 자동 좌표가 저장된 PC는 업데이트 후 한 번만 위 가운데로
     이전(저장 좌표 비우고 `position_version=2` 기록). 사용자가 드래그한 다른 좌표는 보존.
   - 트레이 메뉴 `📍 위젯 위치 초기화 (화면 위 가운데)` + 미니 위젯 우클릭 메뉴 동일 동작.
2) 진행 카드(토스트) ↔ 미니 위젯 비중첩 — `aki_agent/progress.py`:
   - `compute_progress_card_position()`·`rects_overlap()`: 우하단 기본 자리가 미니 위젯과 겹치면(우하단으로
     드래그된 경우 포함) 카드를 위젯 바로 위 → 왼쪽 → 위쪽 순으로 최소 이동. 위 가운데 기본 위젯과는 불겹침.
   - `create_progress_card(avoid_rect_provider=...)`으로 트레이에서 위젯 사각형을 전달.
3) 가상 마이크(Voicemod·VB-Cable·Virtual Audio 등) 감지 경고 — `aki_agent/wake_word.py`, `tray_app.py`,
   `job_watcher.py`:
   - `is_virtual_mic_name()`·`virtual_mic_warning()`, `wake.status`에 `is_virtual_mic`(bool)·`mic_warning`(한국어
     안내) 필드 추가. 리스너/입력 장치를 임의로 바꾸지 않고 설정 창 음성 호출 탭·진단에 경고만 표시.
4) 버전 1.12.1 · `CHANGELOG_v1.12.1.md` · `README.md` · `tests/test_v1121_top_center_and_mic_warn.py`.
5) v1.2.0 보이스 전용 규칙 유지 (텍스트 입력칸·대화창 없음). Obscura 바이너리 미번들 유지.

v1.12.0 (2026-12-30):
1) Obscura v0.3.0(Apache-2.0, h4ckf0r0day/obscura) 초경량 브라우저 백엔드 — `aki_agent/obscura_driver.py`(신규):
   - `ObscuraBrowserDriver`: `obscura fetch <URL> --dump html --quiet --timeout <초>`로 열고 제목·본문·링크를
     표준 HTML 파서로 추출한다. 선택자 추출은 `obscura fetch <URL> --eval <document.querySelector JS>`,
     스크린샷은 `obscura fetch <URL> --screenshot <FILE> --quiet`(렌더 포함 빌드)을 사용한다.
   - `find_obscura_binary()`: `tools.obscura_path` → `base_dir/tools/obscura/obscura.exe` → `PATH` 순 탐지.
   - 드라이버 자동 선택: `tools.browser_backend`(`auto` 기본: obscura → playwright → stdlib / `obscura` /
     `playwright` / `stdlib`). 73MB Obscura 바이너리는 `aki-agent.zip`에 번들하지 않는다.
   - 보안: 모든 요청 전 `UrlGuard.validate()` SSRF 검사(차단 시 프로세스 0건), `shell=False` 리스트 인자,
     Windows `CREATE_NO_WINDOW`, 타임아웃 강제, `scrubbed_env()` + `OBSCURA_ALLOW_PRIVATE_NETWORK`·프록시 제거,
     stdout 16KB·본문 8000자·링크 50개 상한, 스크린샷 `outputs/browser/` 경로 탈출 차단.
   - `click`/`type`은 기존 `high_risk` 승인 게이트·민감 필드 차단을 그대로 거치고, Obscura CLI 읽기 전용
     모드에서는 명확한 한국어 안내(`status="obscura_interaction_unsupported"`)를 돌려준다.
2) 수동 설치 헬퍼 — `aki_agent/obscura_installer.py` + `scripts/install_obscura.py` + CLI `install-obscura`:
   - 자동 실행 0건. 사용자가 직접 실행할 때만 공식 v0.3.0 `obscura-x86_64-windows.zip` + `SHA256SUMS`를
     내려받아 SHA-256 검증 통과 시에만 `tools/obscura/`에 안전 압축 해제한다(불일치 시 추출 0건).
   - `browser.status` 읽기 전용 액션 + CLI `browser status`: 활성 백엔드·경로·버전 탐지 여부를 반환.
3) 버전 1.12.0 · `CHANGELOG_v1.12.0.md` · `README.md` · `tests/test_v1120_obscura_driver.py`.
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 부활 금지.

v1.11.1 (2026-12-29):
1) 하연님이 v1.11.0 실기기 캡처의 파란 눈알 같은 임시 미니 오브(`_MiniOrb`)를 보고 "별론데", "디자인이"라고
   지적 → 파란 눈알 오브를 완전히 제거하고 **공식 아키 초상 원형 포트레이트**로 대개편.
   - 번들 초상 `assets/aki_mini_avatar.png`(256×256 PNG, 얼굴·어깨 정사각 크롭) — `AkiAgent.spec`의
     assets/ 트리와 함께 `sys._MEIPASS/assets/aki_mini_avatar.png`로 번들.
   - 원형 마스크(`QPainterPath.addEllipse` + `setClipPath`) + 부드러운 드롭 섀도우.
   - 상태 반응 글로우 링: idle 은은한 슬레이트/아이스블루 · talking 밝은 민트/시안 펄스(RMS 반응) ·
     working 부드러운 앰버/골드 회전 호 + 감정별 은은한 포인트 호.
   - 크기 `96×118`(초상 원형 72×72 + 글로우 여유 88×88 + 반투명 다크 알약 `AKI ●` 배지).
   - 이미지 없음/로드 실패 시 깔끔한 모노그램(`A`) + 네온 링 폴백.
   - `config.hud.avatar_path`(선택, 기본 "")로 외부 PNG 초상 교체 호환(없으면 번들 아키).
2) 버전 1.11.1 · `CHANGELOG_v1.11.1.md` · `README.md` · `tests/test_v1111_mini_widget_avatar.py`.

v1.11.0 — 작업표시줄 시계 위 투명 미니 위젯 + 부르면 최상단 오버레이(게임·전체창 위).

v1.11.0:
1) 작업표시줄 시계 위 투명 미니 위젯 — `aki_agent/mini_widget.py`(신규):
   - 프레임리스·투명 배경·작업표시줄 미표시(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool),
     텍스트 입력칸 없음(v1.2.0 보이스 전용 유지).
   - 기본 위치: 주 모니터 우하단 `availableGeometry`(작업표시줄 제외) 우하단 = 시계 바로 위.
     드래그 이동 + 위치 기억(`config.hud.widget_x/widget_y`).
   - 표시: v0.4 투명 아키 캐릭터 슬롯 예약 자리의 미니 오브/링 플레이스홀더
     (`AppearanceBridge` 구독 — idle/talking/working · 감정 색 · RMS 반응) + `AKI` 이름 라벨 + 상태 점.
   - 클릭 → HUD 상태창 열기/토글. 우클릭 메뉴: HUD 상태창 · 승인 대기 (N건) · 항상 위 유지 ·
     클릭 투과 · 위젯 숨기기.
   - `click_through`(기본 false): Qt WindowTransparentForInput + Windows WS_EX_TRANSPARENT로 게임 중 마우스 통과.
2) 부르면 최상단으로 뜨기 — `aki_agent/topmost.py`(신규 공용 헬퍼):
   - `raise_on_top()`: Qt WindowStaysOnTopHint + Windows SetWindowPos(hwnd, HWND_TOPMOST, ...,
     SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW) — 포커스(게임 키보드 입력) 비탈취.
   - 호출어 감지·팝업 표시·발화 시작 시 raise_on_top() 실행 + `topmost_refresh_ms`(기본 1000ms) 주기적 재고정
     (팝업·위젯이 보이는 동안만, 닫히면 정지). 기존 호출 팝업(`wake_popup.py`)에도 같은 헬퍼 적용.
   - 한계(정직히): 창모드·테두리 없는 전체창모드 위에는 항상 최상단으로 뜨지만, 구형 독점 전체화면
     (exclusive fullscreen) 게임은 Windows OS/DirectX 제약으로 가려질 수 있음(README·설정에 명시).
3) 설정·트레이 — `config/agent.example.json` `hud` 섹션:
   - `mini_widget_enabled`(기본 true), `always_on_top`(기본 true), `click_through`(기본 false),
     `widget_x`/`widget_y`(선택 저장), `topmost_refresh_ms`(기본 1000, 100~10000).
   - 트레이 메뉴 `🧸 미니 위젯 표시` 체크 토글 + always_on_top 연동(`TrayController.hud_settings`·`update_hud_settings`).
4) 버전 1.11.0 · `CHANGELOG_v1.11.0.md` · `README.md` 요약 · `tests/test_v1110_mini_widget_topmost.py`.

v1.10.0 — 트레이 승인 UI + 원격 승인/거부 + 승인 후 실행 연결.

v1.10.0:
1) 승인 대기 통합 실행기 — `aki_agent/approval_runner.py`(신규, 표준 라이브러리만):
   - `ApprovalQueue`의 대기 항목(`tool_call` → `shell.exec`·`browser.click`·`browser.type`·`memory.forget`·
     `reminder.cancel`, `pilot_action`, 주입된 `extra_handlers`)을 승인 후 실제 핸들러로 실행하는 디스패처
     `ApprovalRunner.decide(action_id, decision)` · `execute_pending_action(action_id)`.
   - `list_pending()`은 `action_id`·kind·요약·실행 대상·위험 사유·생성 시각을 돌려주며, 민감 패턴은
     `redact_sensitive_text()`로 가리고 `browser.type` 입력값 원문은 노출하지 않는다.
   - **이중 재검증(승인으로 우회 불가)**: `shell.exec`은 승인 전·실행 직전·`run_exec`에서
     `detect_catastrophic()`(format·del /s·rmdir /s·Remove-Item -Recurse -Force·reg delete·cipher /w·
     shutdown 등)와 `validate_exec_command()`를 다시 거친다. `browser.type`은 `sensitive_match()` 정적 검사 +
     `BrowserController.execute_approved`의 민감 필드/DOM 속성 재검사를 다시 거친다.
   - 거부(`reject`)는 상태를 `rejected`로 기록하고 실행 0건. 이미 `executed`/`rejected`/`failed`인 항목의
     재실행은 `already_processed`로 차단하고, 잠금으로 동시 승인 요청을 직렬화한다.
   - `ApprovalQueue`에 `block()`(안전 차단 확정 기록)·`mark_failed()` 추가.
2) 트레이 승인 UI — `aki_agent/tray_app.py`:
   - 트레이 메뉴 `⏳ 승인 대기 (N건)`(대기 건수 자동 반영) → 버튼 전용 다크 카드 다이얼로그
     `create_approval_dialog(controller)`(텍스트 입력칸·대화창 없음 — v1.2.0 보이스 전용 유지).
     카드마다 승인 번호·종류·요약·실행 대상·위험 사유·생성 시각 + `✅ 승인 및 실행` / `❌ 거부` 버튼.
   - `TrayController.decide_approval()`은 결과를 트레이 알림 + 짧은 `AppearanceBridge` 상태
     (성공 talking/happy, 차단·실패 idle/sad)로 보여 준다.
3) 원격 우체통 승인 액션 — `aki_agent/job_watcher.py`(`ALLOWED_ACTIONS` 14개 → v1.15.2에서 `remote.pair_card` 추가로 15개 → v1.15.3에서 `remote.enable` 추가로 16개):
   - `approval.list`(읽기 전용): 대기 항목 ID·종류·요약(민감값 마스킹)·위험 사유·생성 시각.
   - `approval.decide`: `{"action_id": "...", "decision": "approve"|"reject"}`만 허용. approve면 통합
     실행기로 실행하고 결과 요약(마스킹·출력 상한)을 반환. action_id 필수·형식·존재 확인, decision 화이트리스트,
     이미 처리된 항목 재실행 차단, 재앙급 명령·민감 필드는 원격 승인으로라도 무조건 차단.
   - `TrayController.start_remote_services()`가 `approval_list_provider`·`approval_decider`를 연결한다.
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 부활 금지. 오픈울트론 원본 코드 복사 없음.
   무거운 패키지 추가 없음(표준 라이브러리만).

v1.9.0 — Playwright 브라우저 자동화 도구(browser.*).

v1.9.0:
1) 브라우저 드라이버 추상화 — `aki_agent/browser_tools.py`:
   - `PlaywrightBrowserDriver`: `playwright.sync_api`가 설치돼 있으면 쓰는 선택적 어댑터(importlib 지연 import,
     requirements.txt에 playwright를 추가하지 않음). 브라우저는 첫 동작 때 지연 기동(헤드리스 기본), 타임아웃,
     안전한 종료. Playwright sync API 스레드 제약을 피하려고 전용 워커 스레드 1개에서 직렬 실행한다.
   - `StdlibReadOnlyDriver`(폴백): Playwright 미설치 시 `urllib` + `html.parser`로 `browser.open`·`browser.extract`·
     `browser.links`를 읽기 전용 수행(제목·본문 텍스트·링크 추출, 원문 16KB·텍스트 8000자·링크 50개 상한).
     `browser.click`·`browser.type`·`browser.screenshot`은 Playwright 필요 안내(`status="playwright_required"`)를 반환.
   - `FakeBrowserDriver`: 테스트·주입용 인메모리 드라이버.
2) SSRF·보안 가드(전부 필수 · 실패 폐쇄):
   - `http://`·`https://`만 허용(`file:`·`javascript:`·`data:`·`ftp:` 즉시 차단).
   - `localhost`·`127.0.0.0/8`·`10.0.0.0/8`·`172.16.0.0/12`·`192.168.0.0/16`·`169.254.0.0/16`·`::1`·`fc00::/7`·
     `fe80::/10` 외 멀티캐스트/예약/CGNAT/IPv4-mapped IPv6까지 차단. DNS 해석 결과가 하나라도 비공개면 거부,
     해석 실패도 거부(주입 가능 resolver).
   - 리다이렉트 3xx 매 hop 재검증(`SafeRedirectHandler` + Playwright `context.route('**/*')`), 최대 5회.
   - `browser.type` 민감 필드(`type="password"`, name/label/placeholder/autocomplete/aria-label/selector에
     비밀번호·PIN·CVC·카드·OTP·주민번호·계좌번호·시크릿) 차단 — 승인 후에도 재검사해 무조건 차단.
   - 본문 8000자·원문 16KB·링크 50개 상한, 스크린샷은 `outputs/browser/`에 저장.
3) `ToolRegistry`·`RiskPolicy` 등록 & `tool_loop` 배선:
   - 읽기 전용(자동 허용): `browser.open`, `browser.extract`, `browser.links`, `browser.screenshot`.
   - 고위험·승인 필수: `browser.click`, `browser.type` → `RiskPolicy`·`ApprovalQueue` 승인 게이트(자동 실행 0건),
     승인 후 `BrowserController.execute_approved(queue, action_id)` 또는 `registry.run_approved()`로만 실행.
   - `build_assistant_tool_registry` 자동 등록, `TrayController._default_brain` 연결 + `AppearanceBridge` working→idle.
   - 설정: `tools.browser_enabled`(기본 true), `tools.browser_headless`(기본 true), `tools.browser_timeout_sec`(기본 20, 1~120).
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 부활 금지. 오픈울트론 원본 코드 복사 없음.

v1.8.0 — 파일 검색·읽기 + 안전한 CMD/PowerShell.

v1.8.0:
1) 파일 검색·본문 읽기 — `aki_agent/file_tools.py` (읽기 전용, 표준 라이브러리만):
   - `file.search`: 허용 루트(`tools.file_roots`, 비어 있으면 사용자 홈 `Path.home()`) 안에서 파일 이름(query)·
     확장자(ext)·본문 키워드(content)를 재귀 검색. 결과 상한 기본 50건(최대 100), 탐색 파일 수·시간 제한,
     `node_modules`·`.git`·`__pycache__`·`.venv`·`AppData` 같은 무거운 폴더 자동 건너뜀.
   - `file.read`: 텍스트 파일을 `start_line`부터 `max_lines`(기본 200·최대 500줄)·`max_bytes`(기본 32KB·최대 64KB)
     상한으로 읽음. UTF-8(BOM 포함)/CP949 폴백 디코딩, 바이너리 확장자·NUL 바이트 파일 거부.
   - 보안 가드(실패 폐쇄): `..`·심볼릭 링크 탈출 차단(resolve 후 허용 루트 확인), 민감 파일(`.env`, `id_rsa*`,
     `*.pem`, `*.pfx`, `*.kdbx`, `credentials*`, `token.json`, `client_secrets*`, `agent.json`, `voice_profile.json`,
     `pending_actions.json`, `aki_memory.db`, `aki_reminders.db` 등)·민감 폴더(`.ssh`·`.gnupg`·`.aws` 등) 차단/숨김.
2) 안전한 CMD/PowerShell — `aki_agent/shell_tool.py`:
   - `shell.read`(read_only, 자동 허용): 화이트리스트 조회 명령(`ls`, `dir`, `Get-ChildItem`, `Get-Process`,
     `Get-Service`, `Get-Content`(허용 루트 검증), `systeminfo`, `whoami`, `ipconfig`, `tasklist`, `nvidia-smi`,
     `ollama list|ps`, `python --version`, `git status|log|branch|diff|show`, `echo`)만 실행. 파이프·체이닝·
     리다이렉션(`;`, `&&`, `||`, `|`, `>`, `<`, 백틱, `$()`, `%VAR%`, `!VAR!`)은 실행 전 차단.
   - `shell.exec`(high_risk·requires_approval): `RiskPolicy` + `ApprovalQueue` 승인 게이트 필수(자동 실행 0건).
     승인 번호 포함 한국어 안내를 돌려주고 `ShellExecutor.execute_approved(queue, action_id)`로 승인 후에만 실행.
     `format`·`diskpart`·`bcdedit`·`del /s`·`rmdir /s`·`Remove-Item -Recurse -Force`·`reg delete`·`cipher /w`·
     `shutdown`·`mkfs`·`dd of=/dev/...` 같은 재앙급 명령은 승인으로도 거부.
   - 공통: 타임아웃 기본 15초(최대 60초), 출력 16KB 상한, Windows `CREATE_NO_WINDOW`, 자식 프로세스 환경변수에서
     API 키·토큰·비밀번호·세션·인증 변수 제거.
3) `build_assistant_tool_registry`에 `file.search`·`file.read`·`shell.read`·`shell.exec` 자동 등록.
   설정: `tools.file_roots`(기본 `[]` → 사용자 홈), `tools.shell_enabled`(기본 true), `tools.shell_timeout_sec`(1~60, 기본 15).
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 부활 금지. 무거운 외부 패키지 추가 없음(stdlib만).

v1.7.0:
1) 장기 기억 저장소 — `aki_agent/memory_store.py` (로컬 SQLite · stdlib only):
   - 사실(fact)·선호(preference)·메모(note)를 `data/aki_memory.db`에 저장·검색·목록·삭제(`remember`, `search`,
     `list_recent`, `forget`). 중복 저장은 새 행을 쌓지 않고 갱신, `max_entries`(기본 500) 상한 초과 시 가장
     오래 갱신되지 않은 기억부터 정리.
   - 민감정보 보호(실패 폐쇄): 비밀번호·API 키·주민번호·카드번호·OTP·계좌번호 패턴이 감지되면 `SensitiveMemoryError`로
     저장을 거부한다.
   - 한국어/영어 키워드 검색(`LIKE` 후보 + 토큰 점수, 임베딩/torch 없음). `format_memory_context(query, limit=3)`가
     질문과 관련된 기억을 최대 3개·400자 이내로 짧게 골라 `Brain` 시스템 문맥에 주입한다.
2) 리마인더 · 스케줄러 — `aki_agent/reminder_scheduler.py` (로컬 SQLite + 데몬 폴러):
   - 1회성(`once`)·매일(`daily`)·매주(`weekly`) 리마인더 생성·목록·취소·완료(`add`, `list_pending`, `cancel`,
     `mark_fired`). 시각 표현은 ISO, `10분 뒤`·`1시간 30분 뒤`·`in 10 minutes`, `내일 09:00`·`모레 아침 7시`,
     `매일 07:00`·`매주 월요일 09:00`을 지원하고 과거·모호·잘못된 시각은 `ReminderTimeError`로 거부한다.
   - 백그라운드 데몬 스레드 폴러(기본 20초 주기, 시작/정지 안전, 정지 시 join 정리)가 도래한 알림을
     `on_reminder_due` 콜백으로 발화. 반복 리마인더는 발화 뒤 다음 회차로 이동(놓친 회차 몰아 발화 없음).
   - `TrayController` 연동: 트레이 알림 + 선택적 TTS(`reminders.speak`, `voice.enabled`일 때) +
     `AppearanceBridge` `talking`/`happy` 짧은 신호(3000ms). `config.reminders.enabled`·`config.memory.enabled` 기본 true.
3) `ToolRegistry` & `tool_loop` 자동 등록 — `aki_agent/tool_loop.py`:
   - `memory.save`(local_write), `memory.search`(read_only), `memory.forget`(high_risk·승인 필요),
     `reminder.add`(local_write), `reminder.list`(read_only), `reminder.cancel`(high_risk·승인 필요).
   - `build_assistant_tool_registry`가 `TrayController._default_brain`에서 자동 연결되어 `Brain.chat` tool-call 루프에서
     말로 바로 호출된다.
   - 원격 우체통 읽기 전용 `reminder.status` 추가(12번째 화이트리스트 action, 대기 건수·다음 예정 시각만 노출 — 원문 비노출).
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 부활 금지. 무거운 외부 패키지 추가 없음(sqlite3만).

v1.6.0:
1) LLM tool-call 루프 — `aki_agent/tool_loop.py`, `brain.py`:
   - `Brain.chat`이 `ToolRegistry.tool_schemas()`를 Ollama `/api/chat`의 `tools` 파라미터(또는 Gemini/OpenAI 호환
     `tools`, 테스트용 모의 클라이언트)로 넘겨 LLM이 스스로 도구를 호출하고, 결과를 다시 LLM에 먹여 최종
     한국어 답변을 받는다. 즉답 라우터(시각·RAM·모델 등)는 계속 먼저 0.1초 즉답한다.
   - 안전 가드: 최대 tool-call 라운드 `max_tool_rounds`(v1.15.4부터 기본 12, 1~20 클램프) 상한에서 안전 종료, `ToolRegistry.invoke()`의
     `approval_required=True`(고위험·제한 패턴 도구)는 자동 실행하지 않고 즉시 루프를 멈춰 `ApprovalQueue`의 승인 번호와
     한국어 승인 안내를 반환, tool-call 미지원·API 오류·타임아웃은 크래시 없이 기존 일반 채팅으로 폴백.
   - 읽기 전용 기본 도구 `list_directory` 추가(`SafeDirectoryLister`): `file_access.allowed_roots` 안에서만 목록 조회,
     `..` 탈출·심볼릭 링크 탈출·민감 파일/폴더 이름(`.env`, `token.json`, `*.key`, `*secret*`, `.git`, `.ssh` 등) 차단/숨김.
     기존 `time.now`·`system.stats`·`ollama.list_models`·`ollama.switch_model` 재사용.
2) 음성/Brain → `PilotEngine` 자연어 연결 — `pilot.execute` 도구(`register_pilot_tool`):
   - LLM이 `pilot.execute(commands=[...])`를 호출하면 `PilotEngine.run()`만 경유한다. v1.5.0의 모든 안전 가드
     (최대 8스텝, 유휴 5분, `Esc`×2·40px 긴급 정지, 비밀번호 필드 차단, 위험 버튼/키/Enter 승인 게이트)를 우회하지 않으며
     LLM이 `max_steps`를 설정값보다 높일 수 없다.
   - 실행 중 `AppearanceBridge`가 `working → idle`로 전이하고, `approval_required`·`stopped(reason)` 결과는 자연스러운
     한국어 한두 문장으로 돌려준다. `TrayController._default_brain`이 기존 `pilot_engine`과 연결한다.
3) 간결 답변 모드 — `brain.concise_mode`(기본 false) + 설정 창 `하이브리드 LLM` 탭 체크박스:
   - 켜면 시스템 프롬프트에 "핵심 결론 → 다음 행동 한 줄부터 짧게, 불필요한 서론·장황한 설명 생략" 규칙을 추가한다.
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 금지.

v1.5.0:
1) Pilot 1 안전 화면 제어 엔진 — `aki_agent/pilot_loop.py`, `aki_agent/pilot_adapters.py`:
   - 주 제어 경로는 기존 Skydive 클라이언트(`AX`/`mouse`/`keyboard`). `PilotDriver` 프로토콜로 분리해
     Skydive 미연결 시에도 테스트/시뮬레이션 드라이버로 동작한다.
   - 안전 가드(전부 필수 · 실패 폐쇄): 최대 스텝 기본 8(설정 1~20), 유휴 타임아웃 기본 300초(5분),
     긴급 정지(`Esc` 2회 또는 사용자 마우스 이동 누적 40px 이상, 주입 가능 감지기 + Windows ctypes 폴링),
     비밀번호/민감 필드(`password`·`비밀번호`·`패스워드`·`pin`·`cvc`·`card`·`otp`·`주민번호`·`api_key`·`secret`
     등, `is_password`) 클릭·입력 무조건 차단, `RiskPolicy`/`ApprovalQueue` 승인 게이트(위험 버튼·위험
     단축키 `Ctrl+W`·`Alt+F4`·`Shift+Del`·`Delete` 등·`Enter` 제출·줄바꿈 입력 → `approval_required`,
     승인 후 `execute_approved()`로만 실행).
   - 선택적 UIA/OCR 얇은 어댑터(`uiautomation` 있으면 사용, Windows OCR PowerShell) — 미설치·Linux는
     조용히 비활성 폴백, 무거운 패키지 추가 없음.
   - `AppearanceBridge` 연동: 실행 중 `base="working"`, 종료·중단 시 `base="idle"` 자동 발신.
   - 원격 우체통 읽기 전용 `pilot.status` 추가(11번째 화이트리스트 action, 상태를 바꾸지 않음).
2) 트레이/HUD 최소 연동:
   - HUD 우측 패널 `Pilot` 행(대기 / 실행 중 / 승인 대기 / 중단됨) + 하단 `🛑 긴급 정지` 버튼(텍스트 입력 아님),
     트레이 메뉴 `🤖 파일럿: <상태>`·`🛑 파일럿 긴급 정지`.
3) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 금지.

v1.4.0:
1) 호출어 안정성 — `aki_agent/wake_word.py`, `aki_agent/wake_log.py`, `job_watcher.py`:
   - `WakeWordListener` 워치독: 마이크 열기 실패·읽기 오류·입력 멈춤(stall)으로 세션이 끝나면
     지수 백오프(기본 1→2→4… 최대 30초, `watchdog_backoff_sec`/`watchdog_backoff_max_sec`)로
     자동 재시작한다. 안정 구간(`watchdog_reset_after_sec`)을 지나면 백오프를 초기화하고,
     `on_restart` 콜백으로 트레이 상태를 동기화한다.
   - 회전 파일 로그 `logs/wake_word.log` (`WakeEventLogger`, RotatingFileHandler 512KB×3):
     시작/중지/에러/재시작/마이크 장치/입력 레벨 요약(15초 간격)/인식 결과 요약.
     **원본 오디오(PCM·WAV)는 절대 저장하지 않으며** 전사문은 숫자 마스킹 + 24자 요약만 남긴다.
   - 원격 우체통 `wake.status` 액션(읽기 전용): 리스너 가동 여부·마이크 이름·재시작 횟수·최근 에러 요약.
2) Voice ID(내 목소리 본인인증) — `aki_agent/voice_id.py`:
   - 오픈울트론의 3문장 등록 UX만 참고한 자체 클린 구현(원본 코드·모델 없음, torch/onnxruntime 없음).
   - numpy가 있으면 numpy, 없으면 표준 라이브러리만으로 멜 로그 에너지 + DCT 케프스트럼(c1..c13)
     평균·표준편차 26차원 특징을 뽑아 코사인 유사도로 검증한다.
   - `config.voice_id`: `enabled`(기본 False), `threshold`(0.30~0.98, 기본 0.70), `profile_path`,
     `min_duration_sec`(기본 0.8초 — 더 짧은 발화는 판정 불가로 통과), `enroll_sentences`.
   - 프로필 파일에는 특징 벡터만 저장(원본 오디오 없음). 미등록·비활성 시 기존 호출어 동작에 영향 0.
   - 설정 창 `음성 호출` 탭: 켜기/끄기, 임계값, 3문장 등록 안내·녹음 버튼, 프로필 삭제, 한계 안내.
3) 울트론형 HUD 미니 상태창 + v0.4 외형 슬롯 계약 — `aki_agent/hud_window.py`, `appearance_bridge.py`:
   - 트레이 `📊 HUD 상태창`으로 열고 닫는 다크 HUD(보이스 전용: 텍스트 입력칸·대화창 없음).
   - 좌/중앙에 투명 배경(`#00000000`) 아키 외형 슬롯 예약 + v0.4 pack 전까지 플레이스홀더 오브/링.
   - `AppearanceBridge`: `{"type":"appearance:state","base":"idle|talking|working",
     "emotion":"neutral|happy|sad|angry|surprised|embarrassed","durationMs":4000,"rms":0.0}`
     검증·클램프·프로토타입 키 방어(`constructor`/`__proto__`/`toString`) + 구독·JSON 파일 브리지.
   - 우측 패널: CPU/RAM/GPU/VRAM/현재 Ollama 모델(7b·14b)/호출어 리스너 상태/Voice ID ON·OFF,
     1.5초 주기 비차단 갱신(수집은 워커 스레드), 창을 닫으면 갱신·애니메이션 타이머 정지.
4) v1.2.0 보이스 전용 규칙 유지 — 텍스트 대화창·`대화창 열기` 버튼은 부활시키지 않는다.
"""

__version__ = "1.22.0"
