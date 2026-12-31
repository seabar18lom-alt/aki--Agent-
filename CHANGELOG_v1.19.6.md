# aki-agent v1.19.6 변경 내역

2027-01-01 · 하연님 출근길 요청 — **🎙 마이크 수음 중지 버튼을 항상 보이게 + 호출어 오탐(대화 중 "아키" 언급) 완화**

> 하연님 원문: "맞다. PC 아키 말인데. 그냥. 너랑 얘기한다든가 할 때. 아키라는 단어를. 설명한다고 꺼내기만 해도. 대답을 하더라고. 안 쓸 때는 마이크 수음 멈추게 하는 버튼도 늘, 넣자."
>
> 즉 ① 피클과 통화·대화를 하면서 설명하려고 "아키"라는 단어를 입에 올리기만 해도 아키가 호출어로 알아듣고 대답하는 문제, ② **아키를 부를 일이 없을 때는 마이크 수음을 직접 멈출 수 있는 버튼이 어디서나(늘) 보이게** 해 달라는 요청입니다.

## 1. 마이크 수음 중지 버튼 — 모든 화면에 항상 보임

### 1-1. 백엔드: `aki_agent/wake_word.py` `WakeWordListener.mute()` / `unmute()`

- `mute(timeout_sec=1.5)`: `_muted=True`로 두고 `_pause_event`를 세운 뒤 `stop()`으로 **리스너 스레드를 끝내고 마이크 스트림(장치 핸들)을 닫는다.**
  - TTS 자기 목소리 에코 차단용 `pause()`(마이크는 계속 열어 두고 버퍼만 비움)와 다르다 — `mute()`는 장치가 실제로 닫혀서 Windows 마이크 표시도 꺼지고, CPU·네트워크(STT) 쓰기도 0이 된다.
  - `mute()` 이후에는 `start()`·`resume()`(TTS 재생 뒤 자동 재개 요청 포함)이 무시되어 **다시 켜기 전까지 절대 마이크를 열지 않는다.**
- `unmute()`: `_muted=False`로 되돌리고 `start()`로 스레드를 새로 열어 원래대로 호출어를 듣는다. 반환값은 `start()`와 같은 `(ok, 안내문)`.
- `listener_state`에 `"muted"` 상태가 추가되고 `diagnostics()["muted"]`로도 확인할 수 있다.

### 1-2. 트레이 런타임(`aki_agent/tray_app.py`)

- `TrayController.wake_muted`(런타임 상태) + `wake_mute_applier` 콜백 + `set_wake_muted(muted)` · `wake_mic_state()` 추가.
  - `set_wake_muted()`는 HUD 버튼·트레이 메뉴·오브 메뉴·폰 리모컨이 모두 쓰는 단일 진입점이고, `{ok, muted, enabled, listening, state, label, device, message}`를 돌려준다.
  - `_apply_wake_mute_now()`가 플래그에 맞춰 `_stop_wake_runtime()`(리스너 stop → 마이크 핸들 해제) 또는 `_start_wake_runtime()`을 실행한다.
  - HTTP(폰 리모컨)·워커 스레드에서 눌러도 안전하도록 `run_on_qt_main_thread()`로 Qt 메인 스레드에 옮겨 적용한다.
  - **`_start_wake_runtime()`은 수음 중지 상태면 어떤 경로로 불려도(설정 저장·마이크 장치 변경·호출어 재시작·시작 시 자동 실행) 마이크를 다시 열지 않는다.**
  - 트레이의 `🎙️ "아키야" 음성 호출`을 다시 켜면 그 명시적 동작에 한해 수음 중지도 함께 풀린다.
- `hud_snapshot()`에 `mic_muted`와 `wake.muted`가 실려 HUD 버튼이 실제 상태를 따라간다. `wake_status_snapshot()`(원격 `wake.status` 우체통)에도 `muted`가 들어간다.

### 1-3. PC HUD(`aki_agent/hud_window.py`)

- 헤더에 **`QPushButton#micToggle`** 버튼을 상시 노출: `🎙 듣는 중` ↔ `🔇 수음 중지`.
  - 5개 탭(홈·음성·설정·업데이트·로그) 어디에서나 같은 자리에 보인다.
  - 전신 로비 모드에서는 헤더가 숨겨지므로 **로비 상단에 같은 버튼(`lobby_mic_button`)을 하나 더** 두어 로비에서도 끌 수 있다.
  - 누르면 즉시 버튼이 바뀌고(낙관적 표시), 백엔드 응답의 실제 `muted` 값으로 다시 맞춘다. 실패하면 원래대로 되돌린다.
  - 음성 탭의 `호출어 재시작`을 수음 중지 상태에서 누르면 마이크를 다시 켜는 동작으로 바뀐다(직관성).
- 상태 표시 연동: 홈 칩 `호출어`와 하단 바 문구가 `수음 중지`로 표시된다(`WAKE_STATE_LABELS_KO["muted"]`, `WAKE_STATE_LABELS_KO["disabled"]`).
- QSS `QPushButton#micToggle`: 민트 테두리(듣는 중) ↔ 호박빛 채움(수음 중지), 최소 높이 30px(내용 14 + 패딩 10 + 테두리 2)로 글자 잘림 방지.

### 1-4. 떠 있는 오브(미니 위젯, `aki_agent/mini_widget.py`)

- 우클릭 메뉴에 `🎙 마이크 수음 — 듣는 중 / 🔇 마이크 수음 중지됨 (눌러서 켜기)` 체크 항목 추가 — HUD를 열지 않아도 바로 끌 수 있다.
- 오브 테두리 상태에 `muted`(→ 꺼짐 모양) 매핑 추가, 툴팁에 "마이크 수음 중지" 표시.

### 1-5. 트레이 메뉴(`aki_agent/tray_app.py`)

- `🎙 마이크 수음 — 듣는 중 / 🔇 마이크 수음 중지됨 (눌러서 켜기)` 체크 항목을 음성 호출 항목 바로 아래에 추가. 메뉴를 열 때마다 현재 상태로 갱신되고, 누르면 트레이 알림으로 결과를 알려 준다.

### 1-6. 폰 리모컨(`web/`, `aki_agent/remote_api.py`)

- 새 API
  - `GET /api/mic` → `{ok, muted, enabled, listening, state, label, device, mention_guard, short_phrase_alone}` (Bearer 인증 필수)
  - `POST /api/mic` `{"muted": true|false}` → 수음 중지/재개 후 같은 상태 + `message` 반환. `muted` 누락·잘못된 값은 `400 invalid_muted`, 트레이 앱 미연결이면 `503 mic_unavailable`. 기존 `POST` CSRF 검사(`Origin`/`Sec-Fetch-Site`)를 그대로 통과한다.
  - `GET /api/status`에 `mic` 블록이 추가되어 15초 폴링만으로 폰 화면이 PC 상태와 맞춰진다.
- ✨ 에이전트 탭 히어로 카드에 `🎙 PC 마이크 수음` 줄 + `듣는 중 / 수음 중지` 알약 버튼(터치 타깃 44px+). 누르면 `/api/mic`으로 실제 리스너를 멈추고 토스트로 결과를 알린다.
- PWA 캐시 `pc-remote-v1196`, 버전 표기 1.19.6.

## 2. 호출어 오탐(대화 중 언급) 완화 — `aki_agent/wake_word.py`

- 새 판정 함수 `detect_wake(text, phrases, *, mention_guard=True, short_phrase_alone=True, filler_words=DEFAULT_FILLER_WORDS) -> WakeDetection`
  - `WakeDetection(phrase, remainder, reason, matched_text)` — 판정 이유 `matched` · `not_leading` · `short_needs_alone` · `no_phrase` · `empty`와 한국어 안내(`reason_ko`)를 함께 돌려준다.
- **`mention_guard`(기본 켜짐)**: 호출어가 **문장 맨 앞**에 있어야 실제 호출로 인정한다. 앞에 와도 되는 것은 짧은 추임새(`어·음·아·저기·야·자·그·이봐·거`)뿐이다.
  - `"아키야 오늘 뭐 해?"` → 호출 (남은 문장 "오늘 뭐 해?")
  - `"어, 아키야 뭐 해?"` → 호출
  - `"그런데 아키야 말이야…"`, `"오늘 날씨 알려줘 아키야"` → **호출 아님(언급)** — 피클과 통화하며 설명할 때의 상황
- **`short_phrase_alone`(기본 켜짐)**: 호격이 아닌 짧은 호출어(`아키`·`aki`)는 **그것만 말했을 때만** 인정한다.
  - `"아키"` / `"아키!"` → 호출, `"아키 뭐 해"`, `"아키가 왔네"` → 호출 아님(이름 언급) — 대신 `"아키야 뭐 해"`로 부르면 된다.
  - 호격 판정은 `phrase_is_vocative()` — `아키야`·`아키아`·`아기야`·`악기야`처럼 `야/아`로 끝나는 부르는 형태만 True.
- 두 옵션 모두 `config/agent.json`의 `wake_word`에서 끌 수 있다(`mention_guard: false`, `short_phrase_alone: false`) — 끄면 예전처럼 문장 어디에 있어도 반응한다. `WakeWordConfig` 기본값이 켜짐이라 설정 파일에 따로 적지 않아도 적용된다.
- 리스너(`_process_segment`)와 연속 대화 상태 머신(`WakeConversation.handle_speech`)이 같은 판정을 쓴다.
  - 호출어가 들렸지만 언급으로 판정되면 **LLM·TTS 호출 없이** `logs/wake_word.log`에 `ignored_mention=not_leading|short_needs_alone`으로 남기고, 진단 카운터 `mention_ignored`가 올라간다(오탐이 얼마나 걸러졌는지 확인 가능).
  - 대화 중 문장(`"아키가 뭐야?"` 등)은 예전처럼 그대로 질문으로 처리된다.
- 기존 `find_wake_phrase()` / `strip_leading_wake_phrase()`는 손대지 않았다(문자열 매칭 유틸로 그대로 남아 있고, 판정은 `detect_wake()`가 담당).

## 3. 기존 기능·설정 무손상

- 디코 대리 모드(v1.19.5 기준 동작·샌드박스 하드 차단·호출어 6종) 그대로 — 이번 버전은 디코 대리 모드 코드를 건드리지 않았다.
- `voice.output_volume`(PC HUD·폰 슬라이더), `youtube.search_and_play`, `qwen2.5:14b-instruct-q4_K_M`, 한국어 가드, `screen.look`, HUD 설정 탭 QScrollArea(v1.19.5), Voice ID, 워치독 자동 재시작 그대로.
- 새 설정 키는 `wake_word.mention_guard`·`wake_word.short_phrase_alone` 두 개이며, 둘 다 코드 기본값(켜짐)으로 동작하므로 기존 `config/agent.json`을 고치지 않아도 된다.

## 4. 검증

- 신규 `tests/test_v1196_mic_mute_and_mention_guard.py`:
  - 버전·문서·PWA 계약(1.19.6), `micToggle` QSS, `detect_wake` 판정 표(호출 9건·언급 6건), `WakeWordConfig` 기본값·`from_dict`/`to_dict` 왕복, 스크립트 오디오로 **mute 시 마이크가 실제로 닫히고 STT 호출이 0건**·`unmute` 후 다시 동작, `resume()`이 mute 중 무시되는지, 리스너 `mention_ignored` 카운터, `WakeConversation` 언급 무시, 컨트롤러 `set_wake_muted`/`wake_mic_state`/HUD 스냅샷, `/api/mic` GET·POST(인증·400·503·상태 반영), `/api/status`의 `mic` 블록, 웹 UI(`btnMicToggle`·`renderMicState`·`/api/mic`) 계약.
  - 오프스크린 Qt: HUD 헤더·로비에 `micToggle` 버튼이 존재하고 모든 탭에서 보이며, 스냅샷 `mic_muted`로 문구가 `🔇 수음 중지`로 바뀌고, 클릭 시 `set_mic_muted` 액션이 호출되는지.
- 기존 테스트 전체 통과(회귀 없음), Windows GitHub Actions(`release-windows.yml`)에서 unittest 전체 + PyInstaller 빌드 + 릴리스 발행.

## 5. 이전 버전 기능 보존 확인 (회귀 방지 체크 — v1.13.0~v1.19.5)

- v1.19.5 HUD 설정 탭 레이아웃 수정 그대로: `QScrollArea`(`hudScroll`, 투명 배경·슬림 스크롤바) · `QPushButton#hudButton`의 `min-height: 14px` 방어 · 기본 창 860×600과 최소 창 720×480에서 버튼 높이 유지 · `대화 분위기 프리셋` 버튼 글자 정상.
- v1.19.4: `youtube.search_and_play`(유튜브 검색 후 바로 재생) · 복합 명령은 단발 열기로 가로채지 않음 · 디코 대리 모드 `device_missing` 방지용 시작 시 자동 재개.
- v1.19.3: 디코 대리 모드 호출어 유사 발음 6종(`아키야`·`아키아`·`아기야`·`악기야`·`아키`·`aki`) · 선택 `wake_phrases` · 커스텀 이름(예: `별이야`) · 긴 구문 우선 제거 · 호출어 없는 대화 비저장(`saved_transcripts` 0) · 샌드박스 하드 차단.
- 이전 버전 기능 그대로: `voice.output_volume`(0.0~1.5, PC HUD·폰 슬라이더) · `qwen2.5:14b-instruct-q4_K_M` · 한국어 가드 · `screen.look` · 한국어만/TTS 발음 규칙 · 워치독 자동 재시작 · Voice ID.

## 한계 / 남은 확인

- **호출어 오탐을 100% 막을 수는 없다.** 문장 맨 앞에서 `"아키야, ..."`로 시작하는 잡담은 여전히 호출로 볼 수 있고, STT가 문장을 끊어 두 세그먼트로 나눠 주면 첫 세그먼트가 `"아키"`로 끝날 수 있다. 그래서 이번 요청의 본론인 **마이크 수음 중지 버튼**이 실질적인 해결책이다 — 피클과 통화하거나 아키를 부를 일이 없을 때 버튼 한 번(또는 오브 우클릭·트레이 메뉴·폰 리모컨)으로 마이크와 호출어 감지를 완전히 끌 수 있다.
- 수음 중지 상태는 **런타임 상태**라 앱을 다시 켜면 기본(듣는 중)으로 돌아간다(설정 파일은 바꾸지 않는다). 다시 켜진 걸 알아채기 쉽도록 HUD 버튼·오브 툴팁·폰 리모컨이 모두 `수음 중지`를 표시한다.
- Windows 실기기에서 Malgun Gothic 메트릭 기준 버튼 폭·글자 잘림 최종 확인은 하연님 PC에 자동 업데이트가 적용된 뒤 HUD를 열어 봐야 한다(최소 높이 30px 방어 적용).
- 디코 대리 모드의 흘려듣기(listening) 리스너는 마이크가 아니라 PC 소리(루프백)를 듣기 때문에 이번 수음 중지 버튼의 대상이 아니다(디코 대리 모드는 자체 토글로 켜고 끈다).
