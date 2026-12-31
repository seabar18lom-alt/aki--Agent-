# aki-agent v1.19.4 변경 내역

2026-12-31 · 하연님 제보("유튜브켜서 페이커 최신영상 틀라는데 못알아먹네 유튜브만 켜놓고 뭘 안해") + v1.19.3 검증 중 발견 — **▶️ 유튜브 검색·바로 재생 · 복합 명령 가로채기·기술 로그 낭독 수정 · 시작 시 디코 대리 모드 자동 재개 · 한국어 가드·`screen.look` 오탐 완화**

> 집 PC `memory/conversation.jsonl` 실제 기록(2026-12-31):
> - `17:32:40` "유튜브 켜 가지고 페이커 최신 영상 틀어 줘" → `"했어요: 유튜브 열기\n{\"focus\":{\"monitor\":1,\"process\":\"explorer.exe\",\"title\":\"실행\"},\"input_sent\":true}\nMonitor 1: input sent.…"`
>   — `skydive.py`가 앞의 '유튜브 + 켜'만 보고 단발 '유튜브 열기'로 가로채 뒷말(페이커 최신 영상)을 버렸고, raw JSON·내부 로그를 그대로 읽었습니다.
> - `17:33:20` "아니 켜기만 하지 말고 페이커 검색해서 최신 영상" → `"죄송해요, 답변을 한국어로 정리하지 못했어요…"` (한국어 가드가 재요청 단계에서 안내 문구로 대체)
> - `17:34:15` "답변이 문제가 아니라 페이커 영상을 틀어 주라고" → `browser.open`은 유튜브 동적 페이지의 제목·본문·링크가 비어 아무것도 못 찾음
> - `17:19:00` "아니야 그냥 쉬어" → 같은 한국어 안내 문구 / `17:25:03` "농담 좀 해 봐" → `screen.look` 비전 설정 안내가 튐
> - v1.19.3 적용 재시작 뒤 `GET /api/status`: `discord_proxy.enabled=true`인데 `state: "device_missing"`, `vb_cable_present: false` — HUD를 열기 전에는 장치 캐시가 비어 프로브가 실패.

## 1. `youtube.search_and_play` — `aki_agent/youtube_tools.py` (신규)

- **`search_and_play(query, latest=False)`** — YouTube Data API 키·Playwright 없이
  `https://www.youtube.com/results?search_query=...` HTML을 표준 라이브러리 HTTP GET으로 받아
  `ytInitialData` JSON(`videoRenderer`)에서 첫 영상의 11자 `videoId`·제목·채널·게시 시각을 뽑습니다.
  - **`ytInitialData` 추출**: 중괄호 짝 맞춤 스캔(문자열 리터럴 내부 무시)으로 JSON 블록을 꺼내 `json.loads`.
  - **정규식 폴백**: `ytInitialData`가 없거나 깨졌으면 `"videoId":"[A-Za-z0-9_-]{11}"` 패턴으로 ID만이라도 순서대로 모읍니다.
  - **최신 정렬**: `latest=true`면 업로드 날짜순 `sp` 파라미터를 붙입니다. 계획서/공개 예시의 `sp=CAI%253D`는
    이중 인코딩 값이라 2026-12-31 실측에서 '2년 전' 영상이 두 번째에 섞였고, 단일 인코딩 `CAI%3D`가 최근 영상만 정렬됐습니다.
    `normalize_sort_sp()`가 `CAI%253D`·`CAI%3D`를 모두 `CAI%3D`로 정규화합니다.
  - **보안**: 외부로 여는 URL은 `https://www.youtube.com/watch?v={video_id}`(`^[A-Za-z0-9_-]{11}$` 검증 통과한 ID만)와
    실패 폴백용 검색 페이지 URL(`https://www.youtube.com/results?...`)뿐입니다. 검색 결과에서 얻은 문자열로 임의 URL을 조립하지 않습니다.
  - **폴백**: 검색 결과가 없거나 HTML을 해석하지 못하거나 네트워크 오류면 검색 페이지 URL을 열어 둡니다(`fallback: true`).
  - **opener/fetcher 주입**: 테스트에서 네트워크·브라우저 없이 검증할 수 있게 주입 가능(기본은 `webbrowser.open(url, new=2)`).
- **`register_youtube_tools(registry)`** — `youtube.search_and_play`를 읽기 전용(`RISK_READ_ONLY`) 도구로 등록.
  도구 설명(한국어/영어)에 "유튜브에서 특정 인물·주제·최신 영상을 검색하고 바로 틀어 달라고 할 때 사용. `browser.open`으로
  유튜브를 열지 말 것"을 명시했습니다.
- **`build_assistant_tool_registry`** — `tools.youtube_enabled`(기본 true)이면 자동 등록.
- **디코 대리 모드 샌드박스** — `discord_proxy.py` `youtube.` 접두사 하드 차단 유지 + `HARD_BLOCKED_TOOL_NAMES`에
  `youtube.search_and_play` 명시 추가(허용 목록 밖 기본 거부 그대로).

## 2. `skydive.py` 복합 명령 가로채기 해제 + 기술 로그/JSON 낭독 제거

- **복합 명령 통과**: `_OPEN_LINK_VERB_RE`(열고·켜고·열어서·켜서·켜 가지고·켜 놓고 …) + `_OPEN_FOLLOWUP_ACTION_RE`(검색·찾아·틀어·재생·보여·영상·최신·노래·목록·뉴스·확인 …)나
  `_is_compound_open_command()`에 걸리면 `detect_pc_intent()`가 `None`을 돌려줍니다 → LLM 도구 루프(`youtube.search_and_play` 등)가 뒷말까지 처리.
  - `"유튜브 켜 가지고 페이커 최신 영상 틀어 줘"`, `"유튜브 켜서 페이커 검색"`, `"크롬 열고 날씨 찾아줘"`, `"유튜브 열어서 보여줘"` → `None`.
  - 단순 `"유튜브 열어줘"`, `"메모장 켜줘"`, `"크롬 열어줘"`, `"https://www.naver.com 열어줘"` → 기존 `open` 의도 그대로.
  - `"PC에서 강아지 검색해줘"`, `"크롬에서 오늘 날씨 검색해줘"` → 기존 `search` 의도 그대로.
- **성공 응답 정리 (`format_control_success_ko`)**: raw JSON(`{"focus":...}`)·`Monitor 1: input sent.` 같은 내부 기술 로그를
  답변에 붙이지 않고 `"유튜브를 열었어요."`, `"메모장을 열었어요."`, `"'강아지'를 검색했어요."`, `"'안녕'을 입력했어요."`,
  `"(375, 250) 위치를 클릭했어요."`처럼 한국어 한 문장으로 정리합니다(조사 을/를 자동 선택). 스크린샷 저장 경로(`결과 화면 저장: …`)는
  저장된 이미지가 있을 때만 간결히 유지합니다.

## 3. 앱 시작 시 디코 대리 모드 자동 재개 — `aki_agent/tray_app.py`

- **`resume_discord_proxy_on_startup(controller, start_runtime, refresh=None)`** (모듈 함수, 테스트 가능):
  1. `cfg.discord_proxy.enabled`가 `True`일 때만 진행.
  2. `controller.refresh_discord_devices()`로 오디오 장치 캐시(`_discord_devices_cache`)를 자동 갱신(예외는 로그만, 앱 시작을 막지 않음).
  3. `discord_proxy_engine().probe_devices()`로 상태 probe 재실행 → `discord_proxy_engine()`의 프로브 콜백이 갱신된 캐시를 읽음.
  4. `state != "device_missing"`이고 `vb_cable_present`면 `_start_discord_proxy_runtime()`을 자동 호출해 `listening`으로 재개.
  5. 장치 없음/조회 예외면 안전한 `device_missing` 폴백(예외를 밖으로 던지지 않음).
- **배선**: `run_tray_app`의 `Bridge`에 `discord_startup = Signal()` 추가 → `_bg_startup`에서 `wake_startup.emit()` 다음에 `discord_startup.emit()`,
  메인 스레드 슬롯이 `resume_discord_proxy_on_startup(controller, _start_discord_proxy_runtime)` 실행. HUD를 열지 않아도 재시작 뒤 자동으로 켜집니다.
- `enabled=false`면 아무것도 하지 않음(상태 `off` 유지).

## 4. 한국어 가드 오탐·재시도 안정화 & `screen.look` 잡담 오호출 방지

- **`tool_loop.py` `_ensure_korean_tool_loop_final`** — 비한국어 최종 응답 재요청 시
  - 지시문을 `user` 메시지로 보내고(일부 채팅 템플릿은 대화 중간 `system` 메시지를 무시),
  - "도구를 다시 부르지 말고 지금 바로 한국어 문장으로만 답하세요."를 함께 넣어 재요청이 도구 호출만 돌려주고 빈 텍스트가 되던 문제를 막으며,
  - 재요청이 실패해도 원문에 의미 있는 한국어가 5자 이상 있으면 "죄송해요, 답변을 한국어로 정리하지 못했어요." 대신 원문을 그대로 돌려줍니다(진짜 비한국어 응답은 기존대로 안내 문구).
- **`tool_loop.py` `is_non_korean_response`** — `browser.extract`·`youtube.search_and_play` 같은 점 표기 식별자와 `GEMINI_API_KEY` 같은
  대문자 상수/환경변수 이름을 언어 판정 전에 제거해, 한국어 답변에 기술 이름이 섞였다고 비한국어로 오탐하지 않습니다(`count_korean_chars()` 추가).
- **`brain.py`** — `_guard_korean_ollama`·`_call_fallback_api`의 한국어 재요청 메시지도 `role: "user"`로 변경.
  `build_system_prompt()`에 "도구 사용 원칙" 추가: "인사·농담·감탄·'그냥 쉬어' 같은 일반 잡담에는 도구를 부르지 말고 대화로만 답하세요.
  화면을 물을 때만 `screen.look`을 쓰고, 화면 얘기가 아닐 때는 비전 모델·API 키·도구 설정 안내를 꺼내지 마세요. 유튜브는 `youtube.search_and_play`를 쓰세요."
- **`vision_tools.py`** — `VISION_TOOL_DESCRIPTION_KO`에 "인사·농담·감탄·'그냥 쉬어' 같은 일반 잡담에서는 절대 호출하지 말고, 화면을 묻지 않았으면 비전 설정 안내를 말하지 마세요"를 명시.
  비전 API를 쓸 수 없을 때 반환하는 `vision_unavailable` 결과에 `instruction`("사용자에게 이 비전 설정 안내를 그대로 읽지 말 것")을 덧붙임.
- **`tool_loop.py` `VISION_SCREEN_RULE_KO`** — 같은 취지의 tool-loop 시스템 규칙 보강.

## 5. 버전·문서·설정

- `aki_agent/__init__.py` `__version__ = "1.19.4"`, `config/agent.example.json` `version: "1.19.4"` + `tools.youtube_enabled: true` + note 설명.
- `README.md` v1.19.4 핵심 변경, `web/index.html`·`manifest*.json`·`app.js` 배지 1.19.4, `sw.js` 캐시 `pc-remote-v1194`.
- 기존 버전 핀 테스트·업데이터 가짜 대상(1.19.5)을 함께 올렸습니다. PC `config/agent.json`은 건드리지 않습니다.

## 6. 검증 — `tests/test_v1194_youtube_discord_guard.py` (신규)

- **유튜브**: 검색 URL 구성(한글 인코딩·`latest` 정렬 `sp=CAI%3D`·`CAI%253D` 입력 정규화), `ytInitialData` JSON `videoRenderer` 파싱(제목·채널·게시 시각),
  정규식 폴백, 중복·비정상 ID 차단, `videoId` 11자 검증(`build_watch_url` 거부), `watch?v=` URL만 opener에 전달, 검색 결과 없음/`ytInitialData` 없음/네트워크 예외 시 검색 페이지 URL 폴백,
  빈 검색어 거부, 도구 등록(읽기 전용·스키마·설명에 `browser.open` 금지 문구), `tools.youtube_enabled=false` 시 미등록, 디코 대리 샌드박스 하드 차단(스키마 필터·`SandboxedToolRegistry`·`handle_tool_call`).
- **skydive**: 복합 명령 4종 `None`, 단발 열기·검색 의도 유지, 성공 응답에 JSON·`input sent`·`focus` 없음, `"유튜브를 열었어요."` 문장, 스크린샷 저장 경로만 유지.
- **디코 자동 재개(Qt 오프스크린)**: `enabled=true` 시작 시 캐시 갱신·probe·리스너 시작 호출, `enabled=false` 미호출, 장치 없음 `device_missing` 폴백, 장치 조회 예외에도 예외 없이 폴백, 실제 `DiscordProxyEngine` 상태 `listening` 전이,
  `QObject` Signal(`discord_startup`) 연결로 메인 스레드 슬롯 실행 확인.
- **한국어 가드·도구 설명**: 재요청 메시지 `role == "user"` + 도구 재호출 금지 문구, 재요청이 도구 호출만 돌려줄 때 원문(한국어 포함) 유지, 진짜 비한국어는 기존 안내 문구, 기술 토큰 제거 오탐 방지,
  시스템 프롬프트·`VISION_SCREEN_RULE_KO`·`VISION_TOOL_DESCRIPTION_KO`의 잡담 금지 문구.

## 7. 유지된 기존 계약 (회귀 없음)

- **디코 대리 모드 호출어 변형(v1.19.3)**: 기본 호출어 `아키야`일 때 유사 발음 변형 `아키아`·`아기야`·`악기야`·`아키`·`aki`를 그대로 인식하고,
  `wake_phrases` 선택 목록·커스텀 `wake_word`(예: `별이야`) 비오염·**긴 구문 우선** 제거도 그대로입니다.
- 호출어 없는 평소 대화는 `ignored_count`만 증가(`saved_transcripts` 0·LLM 0회), 디코 대리 모드 **샌드박스** 하드 차단 유지(`file.*`·`shell.*`·`pilot.*`·`browser.*`·`screen.*`·`youtube.*`).
- PWA 서비스워커 캐시는 `pc-remote-v1194`로 올렸고 network-first 전략·4탭 리모컨은 그대로입니다.
- 이전 버전 호출어·화면 보기·음량 슬라이더 계약은 기존 테스트로 함께 검증됩니다.

## 한계(솔직히)

- 실제 `webbrowser.open()` 호출로 유튜브 창이 뜨고 첫 영상이 재생되는 실기기 체감(브라우저 프로필·자동재생 정책·차단 팝업 등)은 하연님 PC 실기기 테스트가 필요합니다.
  이번 검증은 (1) PC와 같은 네트워크에서 실제 YouTube HTML을 받아 파서가 영상 ID·제목을 뽑는 것까지 확인했고(단위 테스트는 mock HTML), (2) 브라우저 창은 자동으로 열지 않았습니다.
- 유튜브가 `ytInitialData` 구조를 바꾸면 정규식 폴백(제목 없이 ID만)으로 동작하다, 그것도 안 되면 검색 페이지를 여는 폴백으로 떨어집니다.
- 친구와의 디코 음성 왕복(루프백 캡처 → STT → 응답 → VB-Cable 송출)은 오디오 장치가 있는 실기기 테스트가 필요합니다. 이번에는 재시작 후 자동으로 `listening`까지 복귀하는지까지만 단위·상태 검증 대상입니다.
- 한국어 가드는 모델이 실제로 영어·중국어로 답한 경우까지 막지는 못합니다(재요청 1회 후 원문 유지 또는 짧은 안내). 실제 `qwen2.5:14b`의 재요청 반응은 PC 실대화에서 확인이 필요합니다.
