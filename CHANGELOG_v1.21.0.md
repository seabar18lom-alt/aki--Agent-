# aki-agent v1.21.0 변경 내역

2027-01-02 · 하연님 통화(21:48) "아, 리모컨으로 할 수 있게 해주던가."
**🌙 밤 조용 모드 — 폰 리모컨 `PC 데크`에서 모니터 끄기/켜기 + 시스템 음소거를 버튼 한 번으로**

> 배경: 2027-01-02 아침에 만든 `work/pc-quiet-mode/pc_quiet.py`(모니터 끄기 `SC_MONITORPOWER` 브로드캐스트 · 시스템 음소거 COM)는
> Drive 원격 우체통 `shell.run` 한 줄 런처로만 실행돼 PC 앞에서 화면을 꺼야 하는 번거로움이 있었습니다.
> 이번 버전은 그 검증된 동작을 aki-agent 안으로 옮겨, 폰 리모컨(PWA·Android 앱, 4탭 `PC 데크`/`아키`/`승인`/`설정`)에서
> **켜고 끌 수 있게** 했습니다.

## 1. 새 모듈 — `aki_agent/quiet_mode.py` (표준 라이브러리만, Qt·외부 패키지 없음)

- **값 검증**: `monitor`=`off`|`on`|`keep`, `mute`=`true`|`false`|`keep`(문자열 `1/0/on/off/true/false` 허용), `volume`=0.0~1.0 실수(NaN·범위 밖 거부). 허용 키는 `monitor`·`mute`·`volume` 셋뿐(임의 필드 주입 차단), 바꿀 동작이 하나도 없으면 거부.
- **① 모니터 끄기/켜기 (`monitor_power`)**: `user32.SendMessageW(HWND_BROADCAST=0xFFFF, WM_SYSCOMMAND=0x0112, SC_MONITORPOWER=0xF170, 2/-1)` — `2`=끄기, `-1`=켜기. 응답 없는 창에 붙잡히지 않도록 데몬 스레드에서 **4초(`MONITOR_WAIT_SEC`)까지만** 기다리고 `ok_sent`·`completed`·`return_value`·`elapsed_ms`·`error`를 기록합니다. 성공 판정은 `ok_sent`(보냄) 기준이며, 4초 안에 반환하지 않아도 브로드캐스트는 이미 나갔을 수 있어 `ok_sent=true`·`completed=false`로 정직하게 남깁니다.
  - **화면이 실제로 꺼졌는지는 원격에서 확인할 수 없습니다** — Windows에 "모니터 꺼짐" 상태를 읽는 공개 API가 없습니다. "끄기 브로드캐스트를 보냈고 호출이 정상 반환됨"까지가 결과이고, **화면이 꺼지는 것 자체가 결과**입니다(마지막 요청 결과는 `last_monitor`로 표시하되 "확인 불가"라고 적습니다).
- **② 시스템 음소거 (`apply_audio`)**: 1순위 pycaw(설치돼 있으면) → 없거나 실패하면 **ctypes COM 직호출** `IAudioEndpointVolume`(CLSID `BCDE0395-…`, `GetMute` vtable 15 / `SetMute` 14 / `GetMasterVolumeLevelScalar` 9 / `SetMasterVolumeLevelScalar` 7). 항상 **읽기(`mute_before`) → 설정 → 다시 읽기(`mute_after`)** 후 `verified = (mute_after == 요청값)`. `mute=keep`이면 바꾸지 않고 현재 상태만 읽습니다(읽기 성공 시 `verified=true`).
  - **읽지도 못하면 토글(`VK_VOLUME_MUTE`)은 하지 않습니다** — 상태를 모르는 토글은 되레 소리를 켤 수 있으므로. 둘 다 실패하면 `errors`에 이유를 남기고 `ok:false`입니다.
- **③ `QuietController`**: `status()`(읽기 전용 — 음소거 여부·볼륨·`quiet_on`·`last_monitor`)와 `set(monitor=, mute=, volume=)`(실행). 실패는 `QuietActionError`(`quiet_failed`·`unsupported_platform`·`invalid_quiet_payload`·`invalid_quiet_request`)로 사유를 나릅니다. 모니터 성공 후 음소거 검증만 실패하면 "모니터 끄기 신호는 보냈지만 음소거를 확인하지 못했어요 — 이유" 처럼 부분 성공을 숨기지 않습니다.
- **안전 경계**: 종료·재부팅·절전·Tapo/SmartThings를 **절대 건드리지 않습니다**. 종료는 기존 `system.shutdown`(require_confirm=true)만 씁니다. 임의 명령·셸·파일 접근 경로도 없습니다.

## 2. 원격 API 액션 2종 — `quiet.status` · `quiet.set`

- `ALLOWED_ACTIONS`(화이트리스트)에 추가:
  - **`quiet.status`** — 읽기 전용. 현재 음소거 여부·볼륨·`verified`·`errors`·`quiet_on`·`last_monitor`를 돌려줍니다. 아무것도 바꾸지 않습니다.
  - **`quiet.set`** — `{"monitor": "off"|"on"|"keep", "mute": true|false|"keep", "volume": 0.0~1.0}`. 기존 우체통(`inbox`)·`POST /api/remote/action` 어느 경로로 불러도 같은 검증을 거칩니다. 실패는 `failed/`에 `error_code`(`quiet_failed`·`invalid_quiet_payload`·`unsupported_platform`)와 사유를 남깁니다.
- `JobWatcher.__init__(..., quiet_controller=None)` — 폰 리모컨(`RemoteAPIServer`)과 **같은 실행기 인스턴스를 공유**해 마지막 모니터 요청 기록을 함께 봅니다.

## 3. 폰 리모컨 API — `GET /api/quiet` · `POST /api/quiet`

- `GET /api/quiet`(인증 필수): `{ok, enabled, supported, platform, muted, volume, verified, label, quiet_on, last_monitor, errors, method, note, timestamp}` — 읽기 전용 상태.
- `POST /api/quiet`(인증 + 기존 POST CSRF 검사): `monitor`·`mute`·`volume`만 받습니다.
  - 잘못된 값·모르는 필드 → `400 invalid_quiet_request`(한국어 이유)
  - 실행 실패(모니터 호출 실패·음소거 검증 실패) → `500 quiet_failed`(이유 + 부분 결과)
  - Windows가 아니면 `501 unsupported_platform`
  - 설정 `remote_api.deck_allow_quiet=false`면 `403 quiet_disabled`(상태 읽기는 허용) — `deck_allow_power`와 같은 결의 스위치.
- 무인증 401 · CSRF 403은 기존 `/api/deck/action`·`/api/mic`과 동일합니다.
- `config/agent.example.json`의 `remote_api`에 `deck_allow_quiet: true`를 추가했습니다(기존 사용자 `agent.json`은 손대지 않아도 기본 true로 동작).

## 4. 폰 리모컨 `PC 데크` 탭 — 🌙 밤 조용 모드 카드

- **🌙 조용 모드 켜기**: `{monitor: "off", mute: true}` — 화면 끄기 + 시스템 음소거.
- **☀️ 조용 모드 끄기**: `{monitor: "on", mute: false}` — 화면 켜기 + 소리 복원.
- **🖥️ 모니터만 끄기 / 💡 모니터만 켜기**: `{monitor: "off"/"on", mute: "keep"}` — 소리는 그대로.
- **🔇 시스템 음소거 토글**: 현재 음소거 상태를 읽은 뒤에만 반대값을 명시적으로 보냅니다(상태를 모르는 토글 금지 — `toggleQuietMute`). 상태를 아직 못 읽었으면 누르지 말라고 안내합니다.
- **켜짐 상태 표시**: 카드 태그 `🌙 켜짐`(음소거 + 마지막 화면 끄기 요청) / `🔇 음소거됨` / `꺼짐` / `확인 불가` / `지원 안 함` / `설정에서 꺼짐`, 칩 `🔇 음소거됨·🔊 소리 켜짐`, `🔉 볼륨 N%`, `🖥️ 화면 끄기/켜기 요청함(확인 불가)`.
- **실패 시 이유 표시**: 400·403·500·501의 `error` 문구를 토스트와 카드 힌트에 그대로 보여 주고, 상태를 다시 읽어 화면을 맞춥니다.
- **정직한 한계 문구**: "화면이 실제로 꺼졌는지는 원격에서 확인할 수 없어요 — 마지막 요청 결과만 보여 줍니다."
- PWA 서비스워커 캐시 `pc-remote-v1210`, `web/index.html`·`web/manifest.json`·`web/manifest.webmanifest` 버전 표기 1.21.0.
- 터치 타깃 44px+ 유지(`.quiet-mute-row .toggle-pill` min-height 44px), 기존 나전칠기 톤·4탭·`/api/mic` 카드 그대로.

## 5. 검증 — `tests/test_v1210_quiet_mode.py` (신규)

- **값 검증**: `monitor` off/on/keep, `mute` true/false/keep/문자열, `volume` 0~1 경계·NaN·범위 밖·불리언·타입 오류, 모르는 키·빈 요청 거부.
- **모니터**: 주입한 sender로 성공(`ok_sent`·`completed`·`return_value`), **4초 제한**(제한 시간 안에 안 돌아오면 `ok_sent=true`·`completed=false`), sender 예외 시 `ok_sent=false`, 비-Windows는 `not windows` 오류. 기본 대기는 4.0초(`MONITOR_WAIT_SEC`).
- **음소거**: 주입한 시도 함수로 `verified`(요청값과 재읽기 값 일치) / 불일치 시 `verified=false`, 첫 시도 실패 → 다음 시도 폴백(`errors`에 이유), 전부 실패 시 `verified=false`·`mute_after` 없음, 읽기만(`None`)이면 읽기 성공 시 `verified=true`. **모듈에 `VK_VOLUME_MUTE`·`keybd_event`·`keybd_event` 토글 경로가 없음**을 코드로 확인.
- **`QuietController`**: 켜기(monitor off+mute true → `monitor_fn(2)`, `audio_fn(True, None)`, `quiet_on=true`), 끄기(monitor on+mute false → `-1`, `quiet_on=false`), 모니터만·음소거만(모니터 함수 미호출), 볼륨만, 부분 실패(모니터 성공+음소거 실패 → `quiet_failed`에 이유, `last_monitor`는 기록), 모니터 실패 시 `ok_sent=false`, 비-Windows `unsupported_platform`(501), 읽기 전용 `status()`가 아무것도 바꾸지 않음. **종료·Tapo 문자열이 모듈에 없음**을 코드로 확인.
- **JobWatcher**: `ALLOWED_ACTIONS`에 `quiet.status`·`quiet.set`, `quiet.status` 우체통 실행 → done·결과 필드, `quiet.set` 성공 → done, 모르는 키 → failed `invalid_quiet_payload`, 잘못된 값 → failed, 실패 → failed `quiet_failed`, 기본 실행기(Linux) → failed `unsupported_platform`.
- **HTTP API**: `GET /api/quiet` 401·인증 200·상태 필드, `POST /api/quiet` 401·CSRF 403·400(빈 요청·잘못된 monitor/mute/volume·모르는 키)·`deck_allow_quiet=false` 403·실패 500(`quiet_failed` + 이유)·성공 200 후 GET에 반영(`quiet_on`·`last_monitor`), Linux 기본 컨트롤러 GET은 `ok:false`·`supported:false`, POST는 501.
- **PWA 계약**: `index.html`의 `cardQuiet`·`btnQuietOn`·`btnQuietOff`·`btnMonitorOff`·`btnMonitorOn`·`btnQuietMuteToggle`·`quietStateTag`·`quietHint`, `app.js`의 `renderQuietState`·`fetchQuiet`·`quietAction`·`toggleQuietMute`·`"/api/quiet"`, CSS `.quiet-chip`·`.quiet-mute-row`·`min-height: 44px`, `sw.js` 캐시 `pc-remote-v1210`.
- **UI 실검증(Playwright, 이 환경)**: 모의 `/api/quiet` 서버를 붙인 `web/`를 휴대폰 크기(390×844)로 띄워 PC 데크 카드 렌더·버튼 클릭 시 요청 본문(`{monitor:"off",mute:true}` 등)·상태 표시 전환·500 실패 시 이유 표시까지 확인했습니다. 결과 스크린샷은 `work/aki-v1210-verify/`에 남겼습니다.
- 기존 테스트 전체 통과(회귀 없음).

## 6. 유지된 기존 계약 (회귀 없음)

- 폰 리모컨 4탭(`PC 데크`·`아키`·`승인`·`설정`), `/api/mic` 마이크 수음 중지 버튼(v1.19.6), `/api/deck/action` 볼륨·미디어·화면 잠금·절전(confirm 2차 확인), `/api/voice/volume` 아키 목소리 크기 슬라이더(v1.19.2), 버튼판 편집, `/api/system`, 블루프린트 주입.
- v1.20.0 슈퍼 대리 모드 — `web.weather`·`web.fx`·`web.news`·`web.wiki` 조회 도구, `owner_nicknames` 이름 호출어·`away_reply` 자리비움 안내·`follow_up_sec` 연속 대화·`sanitize_spoken_reply`·`SANDBOX_PRIVATE_TOOLS`·`VoiceMeeter` 라우팅.
- v1.19.0 `DeckController`·`RemoteBlueprint`, `Agent Factory`, `Obscura`, `GPT-SoVITS`, `Pilot 1`, `Skydive`, `Playwright` 브라우저 도구, `ApprovalQueue`·`ApprovalRunner`.
- 보안: Bearer/세션 토큰 인증, 24시간 세션 영속화(`remote_sessions.json`), 1회용 PIN, POST CSRF 검사, 재앙급 명령 차단 — 그대로.

### 유지된 이전 버전 계약 (회귀 없음 — 토큰 보강)

- **v1.19.6 마이크 수음 중지·호출어 언급 가드**: HUD 헤더·로비 `micToggle` 버튼, `WakeWordListener.mute()`/`unmute()`로 마이크 스트림을 실제로 닫음, `detect_wake` 판정(`not_leading`·`short_needs_alone`), `mention_guard`·`short_phrase_alone` 옵션, 진단 카운터 `mention_ignored`, `오브` 우클릭 메뉴, `트레이` 메뉴, `/api/mic`.
- **v1.19.5 HUD 설정 탭 스크롤**: 설정 페이지 `QScrollArea`(`#hudScroll`), `QPushButton#hudButton` `min-height: 14px`, 860×600·720×480 창에서 버튼 글자 보존, `대화 분위기 프리셋` 버튼.
- **v1.19.4 YouTube·자동 재개·가드**: `youtube.search_and_play`, 시작 시 디코 대리 모드 자동 재개(`device_missing` 방지), `한국어 가드`, `screen.look`, `복합 명령` 가로채기 수정.
- **v1.19.3 디코 대리 모드 호출어 변형**: `아키야`·`아키아`·`아기야`·`악기야`·`아키`·`aki`, `긴 구문` 우선 제거, `wake_phrases`, 커스텀 에이전트 `별이야` 비오염, 호출어 없는 대화 `saved_transcripts` 0·`샌드박스` 하드 차단.

## 한계(솔직히)

- **실기기 미검증(이 환경)**: 이 작업 환경은 Linux라 Windows 모니터·오디오 장치가 없습니다. `monitor_power`·`apply_audio`의 실제 Windows 동작은 2027-01-02 07:48 `pc_quiet.py`로 실기기 검증된 코드를 옮긴 것이고, 이번 버전에서는 주입 테스트로 경로를 검증했습니다. 폰에서 버튼을 눌러 **화면이 꺼지는지·소리가 음소거되는지는 집 PC에서 한 번 확인**이 필요합니다(당시 PC는 꺼져 있어 HTTP 8765 응답이 없었습니다).
- **화면 상태 확인 불가**: 원격에서 "모니터가 꺼졌다"를 확인할 방법이 없어 `last_monitor`는 "마지막 요청 결과(확인 불가)"로만 표시합니다. 화면이 꺼진 뒤 PC 앞에서 마우스를 움직이거나 키를 누르면 다시 켜집니다.
- **pycaw 미설치**: 집 PC Python 3.11에는 pycaw가 없어 실제 경로는 ctypes COM 직호출입니다(07:48 실측 `method: ctypes-com`, `mute_before false → mute_after true`, `verified true`). pycaw가 있으면 그쪽을 먼저 시도합니다.
- **음소거 토글은 읽은 상태 기준**: 상태를 못 읽으면 토글 버튼은 안내만 하고 아무것도 보내지 않습니다(의도된 안전 동작).
- **알림 없음**: 조용 모드는 알림·소리·메시지를 따로 보내지 않습니다. 종료가 필요하면 기존 `system.shutdown`만 씁니다.
