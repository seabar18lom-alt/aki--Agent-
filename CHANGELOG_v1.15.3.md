# aki-agent v1.15.3 — 🔓 remote.enable (Tailscale IPv4 자동 감지 · 원격 우체통으로 폰 리모컨 켜기)

근무 중 집에 가지 않아도 **원격 우체통(`04_원격-작업-요청/inbox/`)으로 `remote_api`를 안전하게 켜고**,
바로 이어서 `remote.pair_card`로 `Tailscale 주소 + 5분 1회용 PIN` 카드 캡처를 받을 수 있게 하는
**`remote.enable`** 원격 액션을 추가했습니다. `v1.2.0` 보이스 전용 PC UI 규칙과 `config/agent.json` 설정 보존은 그대로입니다.

## 1. 원격 우체통 16번째 화이트리스트 액션 `remote.enable` (`aki_agent/job_watcher.py`)
- `ALLOWED_ACTIONS` **15개 → 16개**: `remote.enable` 추가.
- **페이로드는 host·port·token을 받지 않습니다** — `{"request_id": "en-v1153-1", "action": "remote.enable", "payload": {"title": "폰 리모컨 원격 켜기"}}`처럼 제목만 보내면 됩니다(공용 인터넷 노출 차단).
- 실행 흐름(`TrayController.remote_enable_mailbox_handler` — `remote_enable_provider` 콜백 배선):
  1. 실제 PC 네트워크 인터페이스에서 **Tailscale IPv4(`100.64.0.0/10`) 자동 감지** (`aki_agent/remote_api.py` `detect_tailscale_ips()` / `detect_tailscale_ipv4()` — 호스트 주소 조회 + `tailscale ip -4` 폴백).
  2. 감지된 경우 `host = <tailscale_ipv4>` · `tailscale_detected: true`, **감지되지 않은 경우 `host = "127.0.0.1"` 유지 + `tailscale_detected: false`** + 친절한 안내(`PC에 Tailscale이 꺼져 있거나 미설치라 127.0.0.1로만 열렸어요`).
  3. `port`는 기존 `remote_api.port` 설정값 유지(기본 `8765`).
  4. `config/agent.json`의 **다른 설정은 100% 보존**하면서 `remote_api.enabled = true` · `remote_api.host = host` · `remote_api.port = port`만 `update_remote_api_config()`로 원자 저장합니다(없으면 `agent.example.json` 기반으로 생성). `remote_api.token`이 비어 있으면 `generate_remote_token()`(32바이트 CSPRNG, URL-safe 43자)으로 랜덤 토큰을 만들어 저장하고, `RemoteAPIServer`는 **명시 토큰 → 환경 변수(`AKI_REMOTE_TOKEN`) → 설정 `remote_api.token`** 순서로 Bearer 토큰을 허용합니다.
  5. 이미 떠 있는 `RemoteAPIServer`가 있으면 **안전 재기동**(`restarted: true`, 실패 시 이전 설정으로 복구 시도), 꺼져 있으면 **즉시 기동**합니다. `TrayController._create_remote_api_server()`로 기존 배선(승인·상태·채팅·긴급정지·1회용 PIN 콜백 등)을 그대로 재사용하므로 **트레이 앱 재시작 없이 바로 `remote.pair_card`가 동작**합니다.
- **안전 범위 제한**: 공용 인터넷 노출(`0.0.0.0`·`::`·`*`·공인 IP)은 `validate_bind_host()`와 `update_remote_api_config()` 검증이 항상 거부합니다. `remote.enable`은 페이로드 값으로 host/port/token을 바꿀 수 없고, 감지된 Tailscale IPv4도 `100.64.0.0/10`만 채택합니다(공인 IP·사설 LAN 주소가 감지돼도 무시 → `127.0.0.1` 폴백).
- **결과 JSON·MD에는 비비밀 상태 필드만**: `status` (`"ok"` | `"tailscale_missing"` | `"failed"`), `enabled`, `bind_host`, `port`, `tailscale_url`, `tailscale_detected`, `server_running`, `restarted` — 결과 화이트리스트로 필터링하며 **토큰·PIN·시크릿 값은 결과 JSON·MD·done 기록·로그 어디에도 남기지 않습니다.**
- 결과 문서(`results/`)는 `status: "tailscale_missing"`이면 `done/`으로 기록되고, MD에는 `tailscale_missing (Tailscale 미감지 — 127.0.0.1로만 열림)`과 리모컨 상태·바인딩·PC 주소·Tailscale 감지 여부를 표시합니다.
- 기존 보안 필터(페이로드 금지 문구·셸 실행 키 차단)와 `request_id` 중복 차단은 `remote.enable`에도 그대로 적용됩니다.

## 2. 토큰 해석 확장 (`aki_agent/remote_api.py`) · 설정 저장 (`aki_agent/config.py`)
- `generate_remote_token()` — `secrets.token_urlsafe(32)` 32바이트 CSPRNG 랜덤 토큰(값은 결과·로그에 미기록).
- `detect_tailscale_ipv4()` — `detect_tailscale_ips()` 결과에서 `100.64.0.0/10` IPv4만 첫 주소로 반환.
- `RemoteAPIServer.resolve_token()`/`_primary_tokens()` — **명시 토큰 → 환경 변수 → 설정 `remote_api.token`** 순으로 허용(명시 토큰을 넘기면 기존처럼 그것만 사용).
- `update_remote_api_config()` — `config/agent.json`의 `remote_api` 중 전달된 키만 덮어쓰고 다른 설정은 보존, `host`는 `validate_bind_host`로 검증(`0.0.0.0`·`::`·공인 IP 거부), `token`은 비밀값이라 반환 `changes`에 값을 넣지 않음(`token_set: True`만).
- `TrayController._create_remote_api_server()` — `start_remote_services()`와 `remote.enable`이 공유하는 서버 생성 헬퍼.

## 3. 요청 예시
```json
{
  "request_id": "en-v1153-1",
  "action": "remote.enable",
  "payload": {"title": "폰 리모컨 원격 켜기"}
}
```
이어서 바로:
```json
{
  "request_id": "pc-v1153-1",
  "action": "remote.pair_card",
  "payload": {"title": "폰 리모컨 1회용 연결 카드"}
}
```

## 4. 버전 범프 & 테스트
- 버전 `1.15.3` 일관 갱신: `aki_agent/__init__.py`(`__version__`·docstring), `config/agent.example.json`(`version`·`remote_api.note`), `README.md`, `web/index.html`(제목·배지), `web/manifest.json`·`web/manifest.webmanifest`(설명), `web/sw.js` 캐시 `aki-remote-najeon-v1153`, 기존 테스트 버전 계약 문자열.
- 신규 `tests/test_v1153_remote_enable.py`:
  - Tailscale IPv4 감지 시 그 주소로 바인딩 설정·`tailscale_url` 계산·`tailscale_detected: true`
  - Tailscale 미감지 시 `127.0.0.1` 안전 폴백·`status: "tailscale_missing"`·친절한 안내 문구
  - 공인 IP·사설 LAN 주소가 감지돼도 무시(`127.0.0.1` 폴백), `validate_bind_host`·`update_remote_api_config`의 `0.0.0.0`/`::`/공인 IP 거부
  - 설정 보존(다른 키 100% 유지)·토큰 자동 생성 저장·토큰 값 결과/JSON/MD/done 기록 비노출
  - 서버 즉시 기동(재시작 없이 `remote.pair_card` 연동 동작)·이미 실행 중일 때 안전 재기동(`restarted: true`)
  - 페이로드의 host/port/token 무시 · 결과 필드 화이트리스트 · provider 없음/예외 처리
- 기존 테스트 계약 갱신: 버전 문자열 `1.15.2 → 1.15.3`(업데이트 테스트의 "다음 버전" 픽스처는 `1.15.3 → 1.15.4` 포함), `ALLOWED_ACTIONS` 개수 15 → 16.

## 한계 (솔직히)
- **실제 Tailscale 인터페이스 바인딩**은 Tailscale이 설치·로그인되어 `100.64.0.0/10` 주소가 PC에 실제로 할당된 Windows 실기기에서만 가능합니다. 자동 테스트는 감지 함수를 모킹하고 루프백으로 바인딩을 에뮬레이션해 검증했습니다.
- Tailscale이 꺼져 있으면 `127.0.0.1`로만 열리므로 폰에서 직접 접속은 되지 않습니다(같은 PC에서 `remote.pair_card` 캡처 확인은 가능). Tailscale을 켠 뒤 `remote.enable`을 다시 보내면 Tailscale 주소로 재기동됩니다.
