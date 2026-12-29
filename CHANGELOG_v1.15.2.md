# aki-agent v1.15.2 — 🔑 remote.pair_card (5분 1회용 PIN + 나전 페어링 카드 자동 캡처)

집 밖(근무 중)에서도 **아키가 스스로 `Tailscale 주소 + 5분 1회용 6자리 PIN` 카드를 PC 화면에 띄워 캡처해 보내 주는**
안전 원격 액션 **`remote.pair_card`** 를 추가했습니다. 영구 Bearer 토큰은 카드·캡처·텍스트 결과 어디에도 나오지 않습니다.
`v1.2.0` 보이스 전용 PC UI 규칙과 `config/agent.json` 설정 보존은 그대로입니다.

## 1. 5분(300초) 1회용 페어링 PIN (`aki_agent/remote_api.py`)
- **`RemoteAPIServer.issue_one_time_pin(ttl_sec=300)`**: 6자리 숫자 PIN을 **런타임 메모리에만** 발급합니다.
  - 디스크(`agent.json` 등)에 저장하지 않고 로그에도 남기지 않습니다.
  - 기본 유효 시간 300초(5분), `ttl_sec`는 최대 300초로 클램프합니다. 새로 발급하면 이전 1회용 PIN 슬롯은 즉시 대체됩니다.
  - `one_time_pin_remaining()` · `has_active_one_time_pin()` · `_consume_one_time_pin()` 헬퍼를 제공합니다.
- **`POST /api/pair` 확장**: 기존 설정 PIN(`AKI_REMOTE_PIN`)과 1회용 PIN을 **모두** 허용합니다.
  - 1회용 PIN은 일치 시 **즉시 소비(재사용 불가)**, 5분 만료 후 거부, 기존 실패 레이트리밋(**60초당 5회 → `429 rate_limited`**)을 그대로 적용받습니다.
  - `482 917`처럼 띄어 쓴 입력도 구분자를 지워 비교합니다(폰에서 `482917`로 입력해도 동일).
  - 설정 PIN으로 성공한 경우 1회용 PIN 슬롯은 소비하지 않습니다.
  - 설정 PIN·활성 1회용 PIN이 모두 없으면 기존처럼 `pairing_disabled`를 돌려줍니다.
- **영구 토큰 비노출**: `/api/pair` 응답·오류 메시지·카드·우체통 결과 어디에도 `AKI_REMOTE_TOKEN` 값은 포함되지 않습니다.
- **`one_time_pin_consumed_callback`(선택)**: 폰에서 1회용 PIN이 성공적으로 쓰이면 호출되어, 트레이의 페어링 카드 창을 즉시 닫습니다.

## 2. 나전칠기 페어링 카드 창 & 자동 캡처 (`aki_agent/pair_card_window.py`, 신규 · `aki_agent/tray_app.py`)
- **카드 창(PySide6 지연 import · 860×640)** — 프레임리스·반투명·최상단(`WindowStaysOnTopHint` + Windows `HWND_TOPMOST | SWP_NOACTIVATE`, `WA_ShowWithoutActivating`으로 포커스 비탈취):
  - 제목: **`📱 아키 리모컨 연결 (1회용)`**
  - **PC 주소**: 실제 감지된 **Tailscale IPv4 `100.x.y.z:포트`** 우선 → 사설 LAN IP → `http://127.0.0.1:포트` + 안내 1줄.
    (서버가 `127.0.0.1`에만 묶여 있으면 Tailscale 주소를 보여 주되 "127.0.0.1에만 열려 있으면 접속되지 않아요" 안내를 함께 표시합니다.)
  - **6자리 1회용 PIN**: 큰 고정폭 폰트(108px, `482 917` 형식) — 캡처·OCR/육안 판독이 쉽습니다.
  - **만료 카운트다운**: `⏳ 04:59 남음 · 5분 후 자동 닫힘 · 1회 사용 후 즉시 만료` (250ms 주기 갱신)
  - 하단 `닫기` 버튼 · `영구 토큰은 표시하지 않습니다` 안내. 영구 Bearer 토큰은 이 모듈로 전달되지도 표시되지도 않습니다.
  - 딥 네이비-청록 옻칠 유리 + 나전 무지개 그라데이션(`#5CE1E6 → #B692F6 → #7EE7C8 → #F4A8C7`) 테두리 + 전통 창살 격자·뇌문 코너 브래킷.
- **자동 소멸**: 5분 타이머 만료 · `닫기` 클릭 · 1회용 PIN 사용 완료(폰 페어링 성공) 중 먼저 일어난 시점에 창이 닫히고 타이머를 정지합니다.
- **자동 캡처**: 카드를 최상단에 띄워 기본 **0.4초** 동안 그린 뒤 `QWidget.grab()`으로 **카드 단독 PNG**를 저장합니다(투명 모서리 뒤에 불투명 배경 `#050D14` 합성). 파일명은 `pair_card_YYYYMMDD_HHMMSS.png`(PIN 미포함).
- **Qt 스레드 안전**: `init_qt_dispatcher()`를 `run_tray_app()`이 `QApplication` 생성 직후 GUI 메인 스레드에서 1회 호출하고, 우체통 처리 스레드는 `run_on_qt_main_thread()`(결과 대기)·`post_to_qt_main_thread()`(대기 없음)로 카드 창 작업을 넘깁니다.
- **트레이 배선 (`TrayController`)**: `start_remote_services()`가 `JobWatcher(pair_card_provider=self.remote_pair_card_mailbox_handler)`와 `RemoteAPIServer(one_time_pin_consumed_callback=...)`를 연결합니다. `_resolved_screenshot_dir()`로 `skydive.screenshot_dir`(기본 `outputs/skydive`)에 캡처를 저장합니다.

## 3. 원격 우체통 15번째 화이트리스트 액션 `remote.pair_card` (`aki_agent/job_watcher.py`)
- `ALLOWED_ACTIONS` **14 → 15개**: `remote.pair_card` 추가.
- 실행 순서: ① 5분 1회용 PIN 발급 ② 페어링 카드 팝업 ③ 0.4초 뒤 카드 단독 PNG 캡처 ④ 기존 `copy_screenshot_artifacts` 흐름으로 `results/`에 스크린샷 아티팩트 복사 ⑤ `results/`에 결과 JSON·MD 기록.
- **JSON/MD 결과에는 비비밀 필드만**: `status`, `expires_in_sec`, `bind_host`, `port`, `tailscale_url`, `screenshot_file`만 기록합니다(결과 화이트리스트로 필터링).
  **PIN 평문과 영구 Bearer 토큰은 텍스트 결과·done 기록·로그 어디에도 넣지 않습니다** — 6자리 PIN은 `results/`의 캡처 이미지에서만 확인합니다.
  `screenshot_file`은 `results/`에 복사된 캡처 파일명을 가리킵니다.
- `remote_api`가 꺼져 있거나 아직 시작되지 않았으면 카드를 띄우지 않고 `status: "remote_api_off"` + 켜는 방법 안내(친절한 한국어 메시지)를 결과로 남깁니다. 트레이 앱이 아닌 CLI에서 실행해 실행기가 없으면 `pair_card_unavailable`로 안내합니다.
- 기존 보안 필터(페이로드 금지 문구·셸 실행 키 차단)와 `request_id` 중복 차단은 `remote.pair_card`에도 그대로 적용됩니다.
- `render_result_markdown()`이 `remote.pair_card` 결과에 PC 주소·바인딩·유효 시간·캡처 파일·"PIN은 이미지에서 확인" 안내를 표시합니다.

## 4. 버전 범프 & 미리보기
- 버전 `1.15.2` 일관 갱신: `aki_agent/__init__.py`(`__version__`·docstring), `config/agent.example.json`(`version`·`remote_api.note`), `README.md`, `web/index.html`(제목·배지), `web/manifest.json`·`web/manifest.webmanifest`(설명), `web/sw.js` 캐시 `aki-remote-najeon-v1152`, 기존 테스트 계약 문자열.
- 오프스크린 미리보기: `downloads/aki-v1152-pair-card.png`(860×640 — 주소·6자리 PIN·만료 문구·나전 테두리 가독성 육안 확인).

## 5. 테스트
- 신규 `tests/test_v1152_remote_pair_card.py`:
  - 1회용 PIN 발급(6자리·300초·디스크 미기록) / 1회 소비·재사용 거부 / 띄어쓰기 입력 / 만료 거부 / 재발급 대체 / TTL 클램프 / 성공 시에만 사용 콜백.
  - 실제 HTTP 서버 `POST /api/pair`: 설정 PIN 없이 1회용 PIN 페어링 성공 + 세션 토큰 인증 + 재사용 401, 만료 401, 설정 PIN과 1회용 PIN 공존, 실패 5회 → 429 레이트리밋, `pairing_disabled`, 영구 토큰 비노출.
  - 주소 해석(Tailscale IPv4 우선 → LAN → localhost) · 모델에 토큰 개념 없음.
  - 오프스크린 Qt: 카드 라벨 문구·최상단 플래그·PNG 860×640·불투명 모서리·나전 테두리 색·PIN 밝은 글자 픽셀·`닫기` 버튼·1초 TTL 자동 닫힘·사용 완료 닫힘·표시 후 캡처 PNG 경로.
  - `remote.pair_card` 우체통 액션: 캡처 아티팩트 `results/` 복사·SHA-256·결과 필드 화이트리스트·결과 JSON/MD/done 기록에 PIN·토큰 미포함·provider 없음/`remote_api_off`/예외 처리·보안 필터·중복 `request_id`.
  - `TrayController` 종단 흐름: `remote_api` 꺼짐 안내, PIN 발급→카드 표시→캡처→폰 페어링 성공 시 카드 자동 닫힘, `JobWatcher` 전체 흐름.
- 기존 테스트 계약 갱신: 버전 문자열 `1.15.1 → 1.15.2`(업데이트 테스트의 "다음 버전" 픽스처는 `1.15.2 → 1.15.3`), `ALLOWED_ACTIONS` 개수 14 → 15.

## 한계 (솔직히)
- **`remote_api`가 켜져 있어야 실제로 페어링됩니다**: `config/agent.example.json` 기본값은 `remote_api.enabled: false`이고 `host: 127.0.0.1`입니다. PC의 `config/agent.json`에서 `remote_api.enabled: true`와 `host`(Tailscale IP `100.x.y.z`)가 설정돼 있지 않으면 `remote.pair_card`는 `remote_api_off` 안내만 남기고 카드를 띄우지 않습니다. `host`가 `127.0.0.1`이면 카드에 Tailscale 주소는 표시되지만 실제 폰 접속은 되지 않습니다(카드 안내 1줄로 알림).
- **실제 Windows 최상단 카드·DWM 반투명·실물 모니터 캡처**는 자동 테스트(Linux 오프스크린)로 검증할 수 없어 실기기 확인이 필요합니다. 캡처는 `QScreen.grabWindow`가 아니라 위젯 `grab()`(카드 단독) 방식이라 다른 창에 가려져도 카드 자체는 온전히 찍힙니다.
- **캡처 이미지를 본 사람은 5분 안에 1회** 그 PIN을 쓸 수 있습니다(설계 의도). `results/` 폴더는 Drive 동기화 폴더이므로 캡처 파일은 Drive 접근 권한이 있는 사람만 볼 수 있다는 전제에 기댑니다. 5분이 지나면 PIN은 서버 메모리에서 무효화됩니다.
- **성인/NSFW 모드 없음 · Obscura 73MB 바이너리 미번들 유지 · v1.2.0 보이스 전용 규칙 유지**.
