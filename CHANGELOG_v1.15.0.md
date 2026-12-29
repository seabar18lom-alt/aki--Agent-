# aki-agent v1.15.0 — 📱 폰 아키 나전칠기 리모컨 (Tailscale + PWA 홈화면 설치)

Android 폰 브라우저에서 **홈 화면에 추가(PWA)**해 바로 쓸 수 있는 **모바일 우선 나전칠기(자개) 반투명 홀로그램 리모컨**을 추가했습니다.
PC 데스크톱의 `v1.2.0` 보이스 전용 UI 규칙(트레이·HUD·미니 위젯 텍스트 입력칸 0개)과 기존 `config/agent.json` 설정은 100% 그대로 보존됩니다.

## 1. 나전칠기 반투명 홀로그램 모바일 PWA (`web/`)
- **PWA 설치 & 오프라인 셸**:
  - `web/manifest.json` 및 호환 `web/manifest.webmanifest` (`display: standalone`, `orientation: portrait`, `theme_color: #09212e`, 공식 아키 초상 `/aki-avatar.png` 아이콘 포함)
  - `web/sw.js`: 정적 셸(`/`, `/index.html`, `/styles.css`, `/app.js`, `/manifest.json`, `/aki-avatar.png` 등)을 오프라인 캐시하며 `/api/*`·POST·인증 미디어는 절대 캐시하지 않습니다.
- **나전칠기(자개) 디자인**:
  - 딥 네이비-청록 반투명 옻칠 유리(`rgba(9, 29, 41, 0.78)` + `backdrop-filter: blur(18px)`)
  - 자개빛 무지개 그라데이션(`#5CE1E6 → #B692F6 → #7EE7C8 → #F4A8C7`) 헤어라인 & 게이지 바
  - 은은한 한국 전통 창살 격자 배경 및 4코너 전통 창살/뇌문 기하학 브래킷
- **모바일 원터치 카드 5개**:
  1. **아키 초상 + 상태 배지(`대기/작업/대화`) + `CPU · RAM · VRAM · GPU` 게이지 바**
  2. **승인 요청(`approval.list`) 원터치 `허용 / 거부`** — 전용 `🛡️ 승인 대기` 탭과 홈 배너에서 대기 건수를 실시간 표시하며, 재앙급 명령(포맷·재귀삭제·레지스트리 삭제 등)과 비밀번호 입력은 기존 `ApprovalRunner` 3중 차단으로 보호됩니다.
  3. **빠른 토글**: `7b ↔ 14b` Ollama 모델 스위치 · `디코 대리 모드 ON/OFF` · `🛑 긴급 정지`
  4. **`📸 현재 화면 캡처`**: 버튼 한 번으로 PC 최신 화면 1장을 캡처해 토큰 인증 스트리밍으로 즉시 표시
  5. **🎙️ 음성/직접 명령 입력**: Web Speech API 한국어 음성 입력 + 텍스트 입력으로 피클을 거치지 않고 아키 `/api/chat`에 직접 전송(음성 응답 오디오 재생 지원)

## 2. 원격 API 확장 & 보안 강화 (`aki_agent/remote_api.py`, `aki_agent/config.py`)
- **바인딩 보안**: 기본 바인딩 `127.0.0.1` 유지, Tailscale(`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) 허용, 선택형 사설 LAN(`allow_lan: true`) 허용, 공용 인터넷 노출(`0.0.0.0`, `::`, `*`, 공인 IP) 절대 금지.
- **필수 인증**: 모든 `/api/*` 엔드포인트에 `Authorization: Bearer <token>` 또는 `X-Aki-Token` 필수(미설정·누락·불일치 시 `401 Unauthorized`). 선택형 6자리 페어링 PIN(`POST /api/pair`, `AKI_REMOTE_PIN`)은 60초당 5회 실패 제한과 상수시간 비교 후 세션 Bearer 토큰을 발급합니다.
- **CSRF & Host 검증**: 모든 요청의 `Host` 헤더를 루프백/Tailscale(/LAN) 허용 목록으로 검증(DNS 리바인딩 방어)하고, 상태 변경 `POST` 요청은 `Origin` 동일 출처 및 `Sec-Fetch-Site: cross-site` 차단(`403 Forbidden`)을 적용합니다.
- **확장 엔드포인트**:
  - `GET /api/status` (아키 상태·CPU/RAM/VRAM/GPU 게이지·모델·디코 대리·파일럿·승인 건수 확장)
  - `GET /api/approvals`, `POST /api/approvals/decide`
  - `POST /api/model/switch`, `POST /api/discord/toggle`, `POST /api/emergency-stop`
  - `POST /api/capture`, `GET /api/screenshot/latest`, `GET /api/screenshot/<filename>`
  - `POST /api/pair`, `GET /manifest.json`, `GET /aki-avatar.png`

## 3. 트레이 · HUD · CLI 페어링 안내 (`aki_agent/tray_app.py`, `aki_agent/hud_window.py`, `aki_agent/cli.py`)
- 트레이 메뉴 **`📱 폰 리모컨 주소·토큰 복사`** 추가.
- 트레이 설정 창 및 HUD 설정 탭(텍스트 입력칸 없음 — `v1.2.0` 보이스 전용 유지)에 **폰 리모컨 주소·토큰 복사 버튼 + Tailscale 안내 1줄** 추가.
- `aki-agent remote-api` CLI 실행 시 모바일 제어 핸들러 연결 및 Tailscale 안내 출력.

## 4. 테스트 & 미리보기
- 신규 테스트 `tests/test_v1150_mobile_pwa_remote.py`:
  - 정적 PWA 자산(`/`, `/manifest.json`, `/manifest.webmanifest`, `/sw.js`, `/aki-avatar.png`, `/styles.css`, `/app.js`) 및 `manifest.json` 스키마·아이콘 유효성 검증
  - 무인증 `401` 차단, `0.0.0.0`/공인 IP 바인딩 거부, 악성 `Host` 헤더 차단, 교차 출처 `Origin`/`Sec-Fetch-Site` CSRF `403` 차단, 페어링 PIN 교환 및 실패 횟수 제한 `429` 검증
  - 인증 후 `/api/status`, `/api/approvals`, `/api/approvals/decide`(정상 승인·거부 + 재앙급 명령 `format C:` / `Remove-Item -Recurse -Force` 3중 차단 `403`), `/api/model/switch`(`7b ↔ 14b`), `/api/discord/toggle`, `/api/emergency-stop`, `/api/capture` + `/api/screenshot/latest`, `/api/chat` 종단 검증
  - `v1.2.0` PC 데스크톱 보이스 전용 규칙 회귀 없음 및 성인/NSFW·Obscura 미번들 검증
- 모바일 뷰포트(390×844) 미리보기 PNG 2장:
  - `downloads/aki-v1150-mobile-home.png` (홈 리모컨 화면)
  - `downloads/aki-v1150-mobile-approvals.png` (승인 대기 카드 화면)

## 한계 (솔직히)
- **HTTPS와 PWA 설치/음성 입력**: Android Chrome에서 자동 "홈 화면에 추가" 배너와 Web Speech API 마이크 인식은 보안 출처(`https://` 또는 `localhost`)가 필요합니다. 순수 HTTP(`http://100.x.y.z:8765`)로 접속하면 Chrome 메뉴의 수동 "홈 화면에 추가"와 텍스트 직접 입력을 쓰거나, PC에서 `tailscale serve https / http://127.0.0.1:8765`로 HTTPS를 씌워 사용하는 것을 권장합니다.
- **QR 코드 이미지 미생성**: 외부 `qrcode` 패키지를 추가하지 않아 트레이/설정 창에서는 **원클릭 주소·토큰 복사** 방식으로 제공합니다.
- **화면 캡처 환경 의존성**: PC에서 Skydive MCP 서버가 꺼져 있고 헤드리스(디스플레이 없음) 환경이면 `/api/capture`가 캡처 불가 안내를 반환합니다(Windows 실기기에서는 Skydive 또는 Pillow `ImageGrab`으로 동작).
- **성인/NSFW 모드 없음 · Obscura 미번들 유지**.
