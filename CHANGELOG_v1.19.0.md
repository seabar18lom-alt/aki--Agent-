# aki-agent v1.19.0 변경 내역

2026-12-31 · 하연님 승인("2 그래") — **「PC 리모컨」 4탭 개편 + Agent Factory 블루프린트 주입**

> 기존 "아키 리모컨"을 범용 **「PC 리모컨」**으로 재정의하고, 아키는 전용 탭 1개로 분리했습니다.
> PC 조작(볼륨·미디어·잠금·절전·앱/URL 버튼판·시스템 요약)은 에이전트와 독립된 **PC 데크**에서 동작합니다.
> 새 무거운 의존성은 없습니다(표준 라이브러리 + 기존 웹 자산만).

## 1. 앱 정체성 전환 — 「PC 리모컨」 4탭 (`web/index.html` · `web/app.js` · `web/styles.css`)

- 상단 브랜드·PWA 이름·매니페스트: `아키 나전칠기 리모컨` → **`PC 리모컨`** (에이전트 이름은 블루프린트로 주입).
- 하단 고정 탭바(4탭, 터치 타깃 44px+, 안전영역 패딩):
  1. **🖥️ PC 데크** (기본 홈) — CPU·RAM·GPU·VRAM·**디스크** 게이지(`GET /api/system`),
     볼륨 −/음소거/볼륨 +, 미디어 이전/재생·정지/다음/정지, **화면 잠금·절전(확인 모달 → `confirm: true`)**, 커스텀 **빠른 실행 버튼판**.
  2. **✨ `{agent_name}`** — 에이전트 상태(대기/작업/대화)·모델 칩, **화면 캡처**(실시간 3초 토글 · `👁 화면 봐줘`),
     대화·음성 응답·폰 마이크, **채팅 취소 버튼**(`AbortController` + `POST /api/chat/cancel`).
  3. **🛡️ 승인** — 승인 대기 목록·허용/거부, **실행 결과 로그**(최근 20건 `localStorage` 유지), **긴급 정지 확인 모달**.
  4. **⚙️ 설정** — Bearer 토큰·6자리 PIN·Tailscale 안내, 모델 전환(`7b`↔`14b`)·디코 대리 토글, **버튼판 편집**(추가·↑↓ 순서·삭제·저장).
- 뒤로가기: 탭 전환마다 `history.pushState` → Android 뒤로가기가 **이전 탭**으로 돌아가고, 채팅 로그는 DOM + `localStorage`(`aki_remote_chatlog_v1`)로 유지됩니다.
- 401이면 자동으로 설정 탭의 인증 카드로 이동합니다. 기존 토큰 저장 키 `aki_remote_token_v1`은 그대로라 Android 앱 주입과 호환됩니다.

## 2. 신규 백엔드 모듈

### `aki_agent/pc_deck.py` — PC 데크 실행기 `DeckController` (표준 라이브러리만 · Qt 독립)
- **볼륨·미디어**: Windows `keybd_event` 가상 키(`VK_VOLUME_UP/DOWN/MUTE`, `VK_MEDIA_*`) — `volume_up`·`volume_down`(steps 1~10, 기본 2)·`mute`·`media_play_pause`·`media_next`·`media_prev`·`media_stop`.
- **화면 잠금·절전**: `LockWorkStation()` · `SetSuspendState()`. **서버도 `confirm: true`가 없으면 실행하지 않습니다**(400 `confirm_required`). `remote_api.deck_allow_power=false`면 403 `power_disabled`.
- **URL 열기**: `http://`·`https://` + 호스트 존재 + userinfo(`@`) 금지 + 2048자 이하만 허용(`file:`·`javascript:`·`data:`·UNC 차단).
- **앱 실행**: `remote_jobs.allowed_apps`에 등록된 별칭만 — 기존 `JobWatcher._handle_app_launch`의 화이트리스트·셸 실행기 차단을 그대로 재사용합니다(임의 실행 경로 없음).
- **버튼판 저장**: `data/remote_deck_board.json`에 원자 저장(최대 16개, 항목별 kind/이름/아이콘/대상 검증, 중복 id 자동 정리).
- 잘못된 입력은 `DeckActionError(error_code, 한국어 메시지, HTTP status)`로 돌려줍니다.

### `aki_agent/remote_blueprint.py` — 에이전트 블루프린트 로더·검증 `RemoteBlueprint`
- 리모컨 UI에 주입할 **블루프린트 매니페스트**: `app_name`, `agent{name, avatar, accent, accent2, endpoint, greeting}`, `tabs[]`, `features{deck_power, live_capture, screen_look}`, `deck.default_board`.
- 우선순위: `remote_api.blueprint_path` → `config/remote_blueprint.json` → `config/agent.json`의 `agent_name`·`hud.theme`(Agent Factory 패키지 포함) → 기본값(아키 · 나전칠기 다크).
- 검증: 강조색은 `#RRGGBB`만, 초상은 같은 출처 절대 경로만(외부 URL·`..` 차단), 엔드포인트는 같은 출처 상대 경로만, 탭은 `deck/agent/approvals/settings` 중 일부만 허용(deck은 항상 포함).
- `Agent Factory` 연동: `factory_builder._build_manifest()`가 생성 패키지의 `manifest.json["remote_blueprint"]`에 같은 매니페스트 요약을 기록합니다.

## 3. API 확장 (`aki_agent/remote_api.py`)

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/blueprint` | 리모컨 UI에 주입할 에이전트 블루프린트(이름·초상·강조색·탭·기능 플래그) |
| GET | `/api/system` | PC 데크 홈용 시스템 요약(CPU/RAM/GPU/VRAM 정규화 + 디스크 요약/목록) |
| GET | `/api/deck` | PC 데크 상태(플랫폼·허용 동작·전원 허용·버튼판·허용 앱 별칭) |
| POST | `/api/deck/action` | 볼륨·음소거·미디어·잠금·절전(`confirm: true`)·URL·앱 실행 |
| POST | `/api/board` | 버튼판 편집 저장(검증 후 `data/remote_deck_board.json`) |

- 모두 기존 Bearer/세션 토큰 인증 필수, POST는 기존 Host·Origin·`Sec-Fetch-Site` CSRF 검사를 그대로 통과합니다.
- 기존 `/api/health`(경량 — 통계/승인 목록을 건드리지 않음)·`/api/status`·`/api/pair`·`POST /api/chat`·`/api/chat/cancel`·`/api/approvals/*`·세션 디스크 영속화(`data/remote_sessions.json`)·`remote_api.token` 호환은 변경 없습니다.

## 4. PWA · UX

- `web/sw.js`: **network-first** 전략 — 정적 셸도 네트워크를 먼저 시도해 성공 시 캐시를 갱신하고, 오프라인일 때만 캐시로 폴백합니다(구버전 캐시 고착 방지). `/api/*`·비 GET은 캐시하지 않습니다. 캐시 이름 `pc-remote-v1190`.
- `web/manifest.json`·`manifest.webmanifest`: 이름 `PC 리모컨`, 설명 v1.19.0(아이콘 `/aki-avatar.png` 유지).
- `UI UX Pro Max` 기준 반영: 모든 버튼·입력·탭 44px+ 터치 타깃, 다크 나전칠기 톤(`#5CE1E6`·`#B692F6`·`#7EE7C8`·`#F4A8C7`, WCAG 대비), 커스텀 체크박스, 확인 모달, 토스트 피드백, 카드형 레이아웃.
- 설정 `config/agent.example.json`: `remote_api.blueprint_path`(기본 `""`) · `remote_api.deck_allow_power`(기본 `true`) 추가.

## 5. 검증

- 로컬: `python -m unittest discover -s tests` 전체 통과 + 신규 `tests/test_v1190_pc_remote.py`.
- Playwright 모바일 뷰포트(390×844) 종단: PIN 페어링 → PC 데크 게이지/볼륨/미디어/버튼판/잠금 확인창 → 에이전트 탭 캡처·채팅·취소 → 승인 허용·결과 로그·긴급 정지 확인창 → 설정 모델 전환·버튼판 편집·저장 → 뒤로가기 탭 복귀 → 새로고침 후 채팅 로그·버튼판 유지 → 터치 타깃 44px 검사.
- Windows GitHub Actions(`release-windows.yml`): unittest → PyInstaller 빌드 → Release ZIP + SHA-256.

## 한계 (솔직히)

- **Windows 실기기 미검증**: 볼륨·미디어 가상 키, `LockWorkStation`·`SetSuspendState`, 실제 `nvidia-smi`/디스크 수치는 Linux 단위 테스트·가짜 콜백·Playwright 모의 서버로만 검증했습니다. 집 PC에서 최종 확인이 필요합니다.
- **`keybd_event` 볼륨 단계**: Windows 볼륨은 2% 단위 가상 키 반복이라 "정확히 몇 %"로 설정하는 기능은 아닙니다(올리기/내리기·음소거만).
- **URL/앱 버튼판**: 앱 버튼은 `remote_jobs.allowed_apps`에 별칭이 등록돼 있어야 동작하고, URL 버튼은 `http/https`만 열립니다(PC 브라우저 기본 프로그램 사용).
- **Android APK 워크플로 파일은 아직 저장소에 없음**(GitHub App `workflows` 권한 제약으로 이전에 보류) — 웹/PWA 리모컨이 정본이며, 기존 Android WebView 앱은 PC 서버의 새 `web/`를 그대로 불러와 4탭 UI를 표시합니다(앱 라벨 등은 Android v1.1.0에서 정리).
