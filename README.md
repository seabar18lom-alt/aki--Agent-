# aki-agent v1.15.2

Windows 11 Pro PC에서 **콘솔 창 없이 시스템 트레이에 상주하며 '아키야' 호출어로 미니 팝업을 띄우고 연속 음성 대화, 작업표시줄 시계 위 투명 미니 위젯(공식 아키 초상 원형 포트레이트)·부르면 최상단 오버레이(게임·전체창 위), GPT-SoVITS 서버 자동 기동, 현재 시각 기반 한국어 대화, Windows Skydive(PC 제어·Pilot 안전 화면 제어), LLM tool-call 루프로 스스로 도구를 골라 쓰는 두뇌, Playwright·Obscura 초경량 브라우저 자동화(`browser.*` — 읽기 전용 폴백 포함), 파일 검색·읽기와 안전한 CMD/PowerShell, 트레이 승인 대기 UI·원격 승인(`approval.list`·`approval.decide`), 장기 기억(사실·선호·메모)과 리마인더·스케줄러, 실제 측정 기반 진행률 표시, 자동 업데이트 핸드오버(앱 종료 → 임시 업데이터가 교체·재실행), 그리고 Android 폰 브라우저 홈 화면에 설치해 쓰는 나전칠기 홀로그램 PWA 리모컨(Tailscale + 토큰/PIN 인증)**을 지원하는 아키 개인용 작업 에이전트입니다.

## v1.15.2 핵심 변경 (🔑 remote.pair_card — 5분 1회용 PIN + 나전 페어링 카드 자동 캡처 · 보이스 전용 유지)
- **5분(300초) 1회용 페어링 PIN (`aki_agent/remote_api.py`)**: `RemoteAPIServer.issue_one_time_pin(ttl_sec=300)`이 6자리 숫자 PIN을 **런타임 메모리에만**(디스크·설정 저장 안 함) 발급합니다. `POST /api/pair`는 기존 설정 PIN(`AKI_REMOTE_PIN`)과 1회용 PIN을 **모두** 허용하며, 1회용 PIN은 **성공 시 즉시 소비(재사용 불가) · 5분 만료 · 60초당 5회 실패 레이트리밋**을 그대로 적용받습니다. 설정 PIN 성공은 1회용 PIN 슬롯을 소비하지 않고, `482 917`처럼 띄어 쓴 입력도 허용합니다. 영구 Bearer 토큰(`AKI_REMOTE_TOKEN`)은 응답·카드·결과 어디에도 표시되지 않습니다.
- **나전칠기 페어링 카드 창 & 자동 캡처 (`aki_agent/pair_card_window.py`, 신규 · `aki_agent/tray_app.py`)**: 프레임리스·반투명·최상단(포커스 비탈취) 카드에 제목 **`📱 아키 리모컨 연결 (1회용)`**, **PC 주소**(실제 감지된 **Tailscale IPv4 `100.x.y.z:포트`** 우선 → 사설 LAN → `http://127.0.0.1:포트` + 안내 1줄), 큰 고정폭 **6자리 1회용 PIN**(108px, `482 917`), **만료 카운트다운**(`⏳ 04:59 남음 · 5분 후 자동 닫힘 · 1회 사용 후 즉시 만료`)을 표시합니다. 카드를 최상단에 띄워 기본 0.4초 그린 뒤 `QWidget.grab()`으로 **카드 단독 PNG**(불투명 배경 합성)를 저장하고, **5분 타이머 만료 · `닫기` 클릭 · 1회용 PIN 사용 완료** 중 먼저 일어난 시점에 자동으로 사라집니다.
- **원격 우체통 15번째 화이트리스트 액션 `remote.pair_card` (`aki_agent/job_watcher.py`, `ALLOWED_ACTIONS` 14 → 15개)**: ① 5분 1회용 PIN 발급 ② 페어링 카드 팝업 ③ 카드 단독 캡처 ④ 기존 `copy_screenshot_artifacts` 흐름으로 `results/`에 스크린샷 아티팩트 복사 ⑤ 결과 JSON·MD 기록. 결과에는 **`status`, `expires_in_sec`, `bind_host`, `port`, `tailscale_url`, `screenshot_file`만** 기록하고 **PIN 평문·영구 토큰은 텍스트 결과에 남기지 않습니다**(PIN은 캡처 이미지에서만 확인). `remote_api`가 꺼져 있으면 `remote_api_off` 안내 메시지를 남깁니다.
- **검증**: 신규 `tests/test_v1152_remote_pair_card.py` — 1회용 PIN 발급/소비/만료/재사용 거부/레이트리밋, 설정 PIN 공존, `POST /api/pair` HTTP 종단, 카드 라벨·최상단 플래그·PNG 가독성(오프스크린 Qt), `remote.pair_card` 액션 등록·캡처 아티팩트·결과 마스킹, TrayController 종단 흐름. 미리보기 `downloads/aki-v1152-pair-card.png`. 자세한 내용은 `CHANGELOG_v1.15.2.md`를 참고하세요.

## v1.15.1 핵심 변경 (✨ 업스케일 초상 교체 · 📂 폴더 열기 버튼 잘림 보정 · 보이스 전용 유지)
- **업스케일 공식 아키 초상 교체 (`assets/aki_mini_avatar.png`)**: 투명 배경 1024×1024 RGBA 업스케일 원본(`downloads/aki-portrait-upscaled-cutout.png`)에서 얼굴·상반신을 중앙 크롭(720×720 — 귀·머리장식·리본 미절단)해 LANCZOS로 축소한 **512×512 RGBA PNG(약 305KB)**로 교체했습니다. HUD 홈·전신 로비·미니 위젯(72px 원형)·Agent Factory 2단계 미리보기·모바일 PWA 아이콘(`/aki-avatar.png` → `assets/aki_mini_avatar.png`)이 같은 파일을 공유하므로 HiDPI에서도 선명하고, 기존 투명 배경·나전칠기 홀로그램 링·PWA 아이콘 경로는 그대로 유지됩니다. `AkiAgent.spec`의 `assets/` 트리 번들도 그대로 포함됩니다.
- **Agent Factory 5단계 `📂 폴더 열기` 버튼 글자 상하 잘림 보정 (`aki_agent/factory_window.py`)**: 결과 카드가 숨겨져 있던 동안의 낡은 높이(버튼 21px)로 하위 버튼이 압착돼 생기던 잘림을 전용 `openFolderButton` 스타일(패딩 9px 16px)·`minimumHeight(36)`·고정 세로 정책으로 고치고, `_show_result`에서 텍스트 갱신 뒤 패널 `updateGeometry()/adjustSize()`와 상위 레이아웃 `activate()`로 즉시 높이를 다시 계산하도록 했습니다.
- **검증**: 신규 `tests/test_v1151_upscaled_portrait_and_factory_button.py` — 초상 512×512 RGBA·투명 테두리·번들/스펙/PWA 경로 유지, 오프스크린 Qt에서 `📂 폴더 열기` 버튼 렌더 높이 ≥ 36px 및 잘림 없음. v1.2.0 보이스 전용 규칙과 Obscura 미번들 유지는 그대로입니다. 자세한 내용은 `CHANGELOG_v1.15.1.md`를 참고하세요.

## v1.15.0 핵심 변경 (📱 폰 아키 나전칠기 리모컨 — Tailscale + PWA 홈화면 설치 · 보이스 전용 유지)
- **나전칠기(자개) 반투명 홀로그램 모바일 PWA (`web/`)**: Android 폰 브라우저에서 **홈 화면에 추가(PWA)**해 바로 쓸 수 있는 모바일 우선 리모컨입니다. `manifest.json`(및 호환 `manifest.webmanifest`) + 오프라인 정적 셸 `sw.js` + 공식 아키 초상 아이콘(`/aki-avatar.png` → `assets/aki_mini_avatar.png`)을 포함합니다. 딥 네이비-청록 반투명 옻칠 유리 + 자개빛 그라데이션(`#5CE1E6 → #B692F6 → #7EE7C8 → #F4A8C7`) + 은은한 한국 전통 창살/뇌문 코너 브래킷으로 PC `v1.13.0` HUD와 통일했습니다.
- **모바일 원터치 카드 5개**:
  1. **아키 초상 + 상태 배지(`대기/작업/대화`) + `CPU · RAM · VRAM · GPU` 게이지 바**
  2. **승인 요청(`approval.list`) 원터치 `허용 / 거부`** (`/api/approvals`, `/api/approvals/decide` — 재앙급 명령·비밀번호 입력은 기존 `ApprovalRunner` 3중 차단 그대로 유지)
  3. **빠른 토글**: `7b ↔ 14b` 모델 스위치(`/api/model/switch`) · `디코 대리 모드 ON/OFF`(`/api/discord/toggle`) · `긴급 정지`(`/api/emergency-stop`)
  4. **`현재 화면 캡처` 버튼** (`/api/capture` + 인증 스트리밍 `/api/screenshot/latest` — 최신 PC 스크린샷 1장 즉시 표시)
  5. **음성/직접 명령 입력** (Web Speech API 마이크 입력 + 텍스트 입력 → 피클을 거치지 않고 아키 `/api/chat`으로 직결; PC 데스크톱의 `v1.2.0` 보이스 전용 UI 규칙은 일절 건드리지 않음)
- **보안 강화 (`aki_agent/remote_api.py`, `aki_agent/config.py`)**: 기본 바인딩은 `127.0.0.1` 유지, Tailscale(`100.64.0.0/10`·`fd7a:115c:a1e0::/48`) 허용 및 선택형 사설 LAN(`allow_lan=true`) 허용, 공용 인터넷 노출(`0.0.0.0`·`::`·공인 IP) 절대 금지. 모든 `/api/*` 엔드포인트는 Bearer 토큰(`AKI_REMOTE_TOKEN`) 또는 페어링 PIN(`POST /api/pair` → 세션 Bearer 토큰, 60초당 5회 실패 제한) 인증 필수이며 무인증 요청은 즉시 `401 Unauthorized` 차단합니다. DNS 리바인딩 방지 `Host` 헤더 검증과 상태 변경 `POST` 요청의 `Origin`/`Sec-Fetch-Site` CSRF 검사를 추가했습니다.
- **트레이·설정·HUD 연동 (`aki_agent/tray_app.py`, `aki_agent/hud_window.py`, `aki_agent/cli.py`)**: 트레이 메뉴 **`📱 폰 리모컨 주소·토큰 복사`**, 트레이 설정 창 및 HUD 설정 탭(텍스트 입력칸 없음 — `v1.2.0` 보이스 전용 유지)에 주소·페어링 토큰 복사 버튼과 **Tailscale 안내 1줄**을 추가했습니다.
- **금지 사항 준수 · 한계(솔직히)**: 성인/NSFW 모드나 숨겨진 성인 토글은 없으며 Obscura 73MB 바이너리는 번들하지 않습니다. Android Chrome의 `홈 화면에 추가(PWA)` 자동 설치 배너 및 Web Speech API 마이크 음성 입력은 브라우저 정책상 HTTPS(예: `tailscale serve` HTTPS 또는 `localhost`) 환경에서 가장 안정적으로 동작하며, 순수 HTTP(`http://100.x.y.z:8765`)에서는 Chrome 메뉴의 수동 "홈 화면에 추가"와 텍스트 직접 입력으로 사용할 수 있습니다. 자세한 내용은 `CHANGELOG_v1.15.0.md`를 참고하세요.

## 📱 아키 리모컨 Android 앱 (`android/` — 설치형 APK, v1.0.0)
- v1.15.1 모바일 나전칠기 리모컨(`web/`)을 그대로 감싸는 **최소 의존성 Android WebView 앱** `com.aki.remote`(앱 이름 `아키 리모컨`)를 `android/`에 추가했습니다. Java + 플랫폼 API만 사용하고 외부 라이브러리·AndroidX 의존성은 없습니다.
- 첫 실행 연결 화면(PC 주소 + 토큰/PIN 마스킹 입력) → 주소 허용 검증(`AddressPolicy`: Tailscale `100.64.0.0/10`·`*.ts.net`·루프백·사설 LAN `http` + 모든 `https`만 허용) → 숫자 PIN은 `POST /api/pair`, 토큰은 `GET /api/status`로 확인 → WebView로 `web/` 로드 후 `localStorage["aki_remote_token_v1"]`에 토큰 주입.
- 웹 UI 풀스크린 + 우측 하단 플로팅 칩(`⟳` 새로고침 / `⚙` 설정) + 오류 안내 화면, SSL 오류 무시 없음, 같은 출처만 허용, 마이크 `AUDIO_CAPTURE` 런타임 권한 처리, 런처 아이콘은 `assets/aki_mini_avatar.png`로 생성.
- 릴리스: `.github/workflows/build-android-apk.yml`이 `android-v*` 태그/수동 실행으로 APK 빌드·검증·SHA-256·**prerelease** 발행까지 수행합니다. `releases/latest`(Windows `agent.update`)를 건드리지 않도록 `prerelease: true` + `make_latest: false`이고, 별도 잡이 `/releases/latest` 불변을 재확인합니다. Windows 소스·`AkiAgent.exe` 빌드는 변경 없습니다. 자세한 구조·보안·한계는 `android/README.md`를 참고하세요.

## v1.14.0 핵심 변경 (🧩 Agent Factory — 5단계 에이전트 생성 마법사 · 패키지 1개 · 보이스 전용 유지)
- **아키를 만들었던 과정을 누구나 클릭 몇 번으로 (`aki_agent/factory_window.py`, `aki_agent/factory_builder.py`, 신규)**: 나전칠기 반투명 다크 글라스 스타일(프레임리스 + 우상단 `− / ×` + 좌측 5단계 레일)의 **5단계 생성 마법사**가 자기만의 AI 에이전트(예: 경록님용 에이전트)를 **패키지 1개**로 뽑아 줍니다. ① 기본(에이전트 이름·호출어·분위기 프리셋 `기본/친근/야간`·성격 한 줄) → ② 외형(초상 이미지 선택 시 실시간 원형 홀로 링 미리보기 · HUD 테마 3종 `나전칠기 다크/미드나잇 시안/웜 한지` · 위젯 기본 위치 `화면 위 가운데/화면 우하단`) → ③ 목소리(`기본 TTS (바로 사용 · edge-tts 무료)` vs `GPT-SoVITS 내 목소리 (.pth/.ckpt/.wav)`) → ④ 기능(Ollama `7b/14b` · 브라우저 `auto/obscura/playwright` · `디코 대리 모드` 기본 OFF · `간결 답변 모드` · 파일럿) → ⑤ 생성(최종 요약 카드 + `📦 패키지 생성` → 완료 경로 + **`manifest.json` SHA-256** + `📂 폴더 열기`).
- **패키지 내용 (`build_agent_package`)**: `output_dir/{safe_slug}/`에 `config/agent.json`(기존 `load_config()`/`validate_config()`를 실제로 통과), `config/persona.{slug}.json`(이름·성격 반영), `assets/aki_mini_avatar.png`(PNG/JPG는 **256×256 RGBA 정사각형 중앙 크롭**, 미선택 시 이름 첫 글자 **모노그램 폴백**), `assets/voice/`(GPT-SoVITS 가중치 3개 복사), `manifest.json`(생성 시각·`factory_version: "1.14.0"`·블루프린트 요약·파일 SHA-256 목록), `README_START.md`(비개발자용 3줄 실행 안내 + `VB-Cable`/`Obscura` 선택 안내), `run_agent.bat`(Windows UTF-8 안전 · 셸 인젝션 문자 제거)과 `output_dir/{safe_slug}.zip`을 만듭니다. `edge_tts` 기본 모드는 가중치 없이 바로 생성되고, `gpt_sovits` 모드는 경로·확장자·존재를 검증합니다.
- **안전 가드**: `safe_slug`가 한글/영문/숫자만 남겨 경로 탈출(슬래시·`..`·드라이브 문자)을 막고 Windows 예약어(`CON/PRN/AUX/NUL/COM1..9/LPT1..9`)를 차단합니다. 소스·패키지 안의 **심볼릭 링크 거부**, 모든 파일 상대 경로·zip 엔트리 **경로 탈출 0건** 검증, 같은 이름은 `-2`·`-3`으로 **중복 덮어쓰기 방지**. 성인/NSFW 모드나 숨은 성인 토글은 없습니다.
- **바로 열기**: 트레이 메뉴 **`🧩 새 에이전트 만들기 (Factory)`**, HUD 설정 탭 **`🧩 새 에이전트 만들기 (Factory)`** 버튼, CLI **`aki-agent factory`**(이름·호출어 인자를 주면 헤드리스 패키지 생성, 없으면 마법사 창), 소스 체크아웃용 **`scripts/run_factory.py`**. `hud.widget_anchor`(top_center/bottom_right)·`hud.theme` 설정 검증과 미니 위젯 우하단 기본 위치 지원을 추가했습니다.
- **보이스 전용 유지·미번들 유지**: v1.2.0 보이스 전용 규칙 그대로 — HUD·미니 위젯에는 텍스트 입력칸·대화창이 없습니다(팩토리는 에이전트를 만드는 별도 마법사 창). Obscura 73MB 바이너리는 zip에 넣지 않습니다. **한계(솔직히)**: 목소리 자동 학습은 포함되지 않고(이미 학습된 GPT-SoVITS 가중치 3개를 복사만), 뮤즈 v0.4 파츠 팩 자동 호환은 추후 지원입니다. `AgentFactory.exe` 별도 빌드는 기존 `aki-agent-1.13.0.zip`(132,964,385 bytes)이 두 배로 커져 넣지 않았고 트레이·HUD·CLI 통합으로 제공합니다. 자세한 내용은 `CHANGELOG_v1.14.0.md`를 참고하세요.

## v1.13.0 핵심 변경 (나전칠기 홀로그램 통합 HUD · 전신 로비 모드 · 디코 대리 모드 · 보이스 전용 유지)
- **나전칠기(자개) 반투명 홀로그램 통합 HUD (`aki_agent/hud_window.py`)**: 기존 흰 제목줄·파란 눈알 플레이스홀더·딱딱한 목록을 전부 폐기하고 **프레임리스 반투명 딥 네이비-청록 옻칠 유리**(alpha 74~78%, 둥근 모서리 22px, 드래그 이동, 우상단 `− / ×`)로 다시 그렸습니다. **나전 무지개 그라데이션**(`#5CE1E6 → #B692F6 → #7EE7C8 → #F4A8C7`)의 한국 전통 문양(아자살/뇌문 코너 브래킷 + 창살 격자 결 + 얇은 홀로그램 스캔라인, 12~16% 투명도) + **공식 은발 한복 아키 초상**(`assets/aki_mini_avatar.png`) + 상태별 홀로 링(`대기` 아이스블루 · `작업` 앰버 · `대화` 민트).
- **왼쪽 구석 사이드 레일 5개 탭**: `🏠 홈`(초상 + CPU·RAM·VRAM·GPU 자개 글로우 게이지 + Ollama/호출어/Voice ID/Pilot/Browser 상태 칩 + `🎧 디코 대리 모드 ON/OFF` + `🛑 긴급 정지`) · `🎙️ 음성`(마이크 장치 선택·가상 마이크 경고·호출어 재시작·Voice ID 3문장 등록) · `⚙️ 설정`(Ollama `7b ↔ 14b`·브라우저 백엔드 `auto/obscura/playwright`·`📍 위젯 위치 초기화 (화면 위 가운데)`·간결 모드·대화 분위기 프리셋 `기본 비서 / 친근(반말·장난) / 야간(잔잔)`) · `🔄 업데이트`(현재 버전·최신 릴리스 확인·원클릭 업데이트·체인지로그 요약) · `📜 로그·승인`(대기 중 승인 승인/거부 버튼 + 최근 작업·호출어 로그). 텍스트 입력칸·대화창은 없습니다(v1.2.0 보이스 전용 유지).
- **전신 상호작용 로비 모드 (건전한 기본 반응만)**: 홈의 아키 초상을 클릭하면 사이드 버튼·게이지·하단 바를 숨기고 아키만 크게 표시합니다. 건전한 클릭 히트존 4개 — `머리(head_pat)` / `볼(cheek_poke)` / `어깨(shoulder_tap)` / `손(wave)` → 상태 전환(`happy/surprised/shy/talking`) + 짧은 말풍선 반응 + 선택한 분위기 프리셋(`기본 / 친근 / 야간`) 대사. `Esc` 키나 우상단 `↩ 복귀` 버튼으로 즉시 통합 HUD로 돌아옵니다. **성적/NSFW 모드나 숨겨진 성인 터치 토글은 없습니다.**
- **디코 대리 모드 (`aki_agent/discord_proxy.py`, 신규 · 기본 OFF · 토글 1개 · 안전 샌드박스)**: 디스코드 API·셀프봇 토큰을 **절대 건드리지 않고** 오디오 입출력(루프백/스테레오 믹스 듣기 + `VB-Cable` 가상 마이크 송출)만 연결합니다. 상태 표시(`대기/흘려듣기/응답 중/장치 미설치`), 디코 듣기·송출 오디오 장치 선택, VB-Cable 미설치 시 친절한 설치 안내. **"아키야" 호출어가 들릴 때만 STT → LLM(`qwen2.5:7b`) → TTS(`v3`)로 송출하고 평소 대화는 저장·LLM 전송 0건.** 디코에서 들어온 요청은 **대화·일상 질문 전용 샌드박스** — `file.*`·`shell.*`·`pilot.*`·`approval.*`·`agent.*`·`browser.*` 등 고위험 도구를 하드 차단(기본 거부 allowlist)합니다.
- **설정 검증·문서·테스트**: `persona_tone`(default/friendly/night)과 `discord_proxy.*` 검증(`aki_agent/config.py`), 시스템 프롬프트 분위기 규칙(`aki_agent/brain.py`), `tests/test_v1130_najeon_hud_and_discord.py` 신규. **한계(솔직히)**: 실제 Windows `VB-Cable` 루프백 실음성 왕복과 반투명 DWM 블러는 실기기 확인이 필요합니다. 자세한 내용은 `CHANGELOG_v1.13.0.md`를 참고하세요.

## v1.12.1 핵심 변경 (미니 위젯 화면 위 가운데 · 진행 카드 비중첩 · 가상 마이크 경고 · 보이스 전용 유지)
- **아키 미니 위젯 기본 위치 → 화면 위 가운데 (`top_center`)**: 하연님 확정 `"화면 위 가운데가 좋을거같아"`(2026-12-30 01:01 KST)에 따라 `aki_agent/mini_widget.py`의 기본 좌표를 주 모니터 `availableGeometry` 기준 **가로 중앙 · 상단 12px**으로 옮겼습니다(2560×1080 → `(1232, 12)`, 1920×1040 → `(912, 12)`). v1.11.x의 **우하단 자동 좌표**로 저장돼 있던 설정은 `position_version`(2)으로 업데이트 후 **처음 한 번만** 위 가운데로 이전하고 저장 좌표를 비우며, 사용자가 드래그한 좌표는 그대로 보존합니다. 트레이 메뉴·미니 위젯 우클릭 메뉴에 **`📍 위젯 위치 초기화 (화면 위 가운데)`** 추가.
- **진행 카드(토스트) 비중첩 (`aki_agent/progress.py`)**: 우하단 `PC 확인: 화면 캡처 · 진행 중` 진행 카드가 아키 위젯과 겹치던 문제를 해소합니다. `compute_progress_card_position()`이 보이는 미니 위젯 사각형(`avoid_rect_provider`)을 피해 카드를 위젯 바로 위 → 왼쪽 → 화면 위쪽 순으로 최소 이동합니다. 기본 위 가운데 위젯과 우하단 카드는 2560×1080·1920×1080 모두 불겹침, 위젯을 우하단으로 드래그해도 비켜 뜹니다.
- **가상 마이크 경고 (`aki_agent/wake_word.py`, `tray_app.py`, `job_watcher.py`)**: `Voicemod`·`VB-Cable`·`VB-Audio Virtual Cable`·`Virtual Audio`·`Stereo Mix`·`Loopback` 등 **가상 마이크**가 입력 장치로 잡히면 `wake.status`에 **`is_virtual_mic`**(bool)·**`mic_warning`**(한국어 안내)을 싣고, 설정 창 `음성 호출` 탭 경고 줄·장치 라벨·입력 진단 문구에 1줄 표시합니다. `마이크(Realtek Audio)`·`USB Condenser Mic` 같은 실제 마이크는 경고하지 않습니다. **리스너/입력 장치를 임의로 바꾸지 않고 안내만 합니다.**
- **보이스 전용·미번들 유지**: `v1.2.0` 보이스 전용 규칙 그대로 — 텍스트 입력칸·대화창·`대화창 열기` 버튼 없음. Obscura 바이너리 미번들 유지. 자세한 내용은 `CHANGELOG_v1.12.1.md`를 참고하세요.

## v1.12.0 핵심 변경 (Obscura v0.3.0 초경량 브라우저 백엔드 — 읽기 전용 CLI 어댑터 · 보이스 전용 유지)
- **Obscura 드라이버 (`aki_agent/obscura_driver.py`, 신규 · 표준 라이브러리만)**: [Obscura](https://github.com/h4ckf0r0day/obscura) **v0.3.0**(`h4ckf0r0day/obscura`, **Apache-2.0**, 무료 오픈소스) CLI를 서브프로세스로 실행하는 초경량 읽기 전용 브라우저 백엔드입니다. 실제 v0.3.0에서 확인한 플래그만 사용합니다 — `obscura fetch <URL> --dump html --quiet --timeout <초>`(open: 제목·본문 8000자·링크 50개), `--eval`의 `document.querySelector`(선택자 추출), `--screenshot <FILE>`(렌더 포함 기본 빌드에서 PNG 저장). `obscura --version`은 `obscura 0.3.0`을 출력합니다.
- **자동 선택 순서**: `config.tools.browser_backend`(`auto` 기본 / `obscura` / `playwright` / `stdlib`). `auto`는 `ObscuraBrowserDriver` → `PlaywrightBrowserDriver` → `StdlibReadOnlyDriver` 순서입니다. 탐지 순서는 `tools.obscura_path` → `base_dir/tools/obscura/obscura.exe` → `PATH`의 `obscura`입니다.
- **수동 설치(자동 실행 없음)**: `run.bat install-obscura`(CLI `aki-agent install-obscura`) 또는 `python scripts/install_obscura.py`를 사용자가 직접 실행할 때만 공식 GitHub `v0.3.0` 릴리스의 `obscura-x86_64-windows.zip`(73,233,076 bytes)과 `SHA256SUMS`를 내려받아 **SHA-256 검증 통과 시에만** `tools/obscura/`에 압축 해제합니다. 불일치 시 압축 해제 0건이며 Zip Slip·심볼릭 링크·zip bomb도 차단합니다. **73MB 바이너리는 `aki-agent.zip`·`AkiAgent.exe`에 번들하지 않습니다(미번들).**
- **`browser.status` 액션 + CLI `browser status`**: 현재 활성 백엔드(`obscura`/`playwright`/`stdlib`), 설정값, Obscura 바이너리 경로·버전 탐지 여부를 반환합니다.
- **보안 유지**: 모든 URL은 프로세스 실행 전에 `UrlGuard.validate()`로 SSRF 차단(차단 시 Obscura 실행 0건). `shell=False` 리스트 인자 · Windows `CREATE_NO_WINDOW` · 타임아웃 강제 · `scrubbed_env()`에서 `OBSCURA_ALLOW_PRIVATE_NETWORK`·프록시 제거 · stdout 16KB/본문 8000자/링크 50개 상한 · 스크린샷은 `outputs/browser/`만 허용. `browser.click`·`browser.type`은 기존 `high_risk` 승인 게이트와 민감 필드 차단을 그대로 거치고, Obscura CLI 읽기 전용 모드에서는 명확한 한국어 미지원 안내(`obscura_interaction_unsupported`)를 돌려줍니다.
- **보이스 전용 유지**: `v1.2.0` 보이스 전용 규칙 그대로 — 텍스트 대화창·`대화창 열기` 버튼 없음. 무거운 pip 패키지 추가 없음. **출처·라이선스**: Obscura 원작자 `h4ckf0r0day/obscura`, **Apache License 2.0** — 이 저장소는 바이너리를 재배포하지 않고 공식 릴리스에서 사용자가 직접 설치합니다. 자세한 내용은 `CHANGELOG_v1.12.0.md`를 참고하세요.

## v1.11.1 핵심 변경 (아키 공식 초상 미니 위젯 리디자인 — 파란 눈알 오브 퇴출 · 보이스 전용 유지)
- **파란 눈알 오브 퇴출 → 공식 아키 초상 원형 포트레이트**: v1.11.0 실기기 캡처를 보고 하연님이 `"별론데"`, `"디자인이"`라고 지적한 평면 파란 원 + 회색 점 `_MiniOrb`를 완전히 제거했습니다. 번들 공식 아키 일러스트에서 얼굴·어깨를 정사각 크롭한 **`assets/aki_mini_avatar.png`(256×256 PNG, 약 90KB)** 를 `QPainterPath.addEllipse` 원형 마스크 + `setClipPath`로 그리고, 부드러운 드롭 섀도우를 깔았습니다. 이 파일은 `AkiAgent.spec`의 `datas`(`assets/` 트리 전체)로 `sys._MEIPASS/assets/aki_mini_avatar.png`에 번들되어 exe에서도 그대로 로드됩니다(빌드 시 파일 누락 방지 체크 포함).
- **크기 `96×118px`**: 초상 원형 **72×72px** + 글로우/링 여유(88×88px) + 작고 깔끔한 **반투명 다크 알약형 `AKI ●` 배지**(상태 점 색·테두리 틴트가 상태 링과 동기화).
- **세련된 상태 반응 글로우 테두리 링**: `idle`=은은한 슬레이트/아이스블루 숨쉬는 링, `talking`=밝은 민트/시안 펄스 + RMS 기반 링 굵기·발광·물결 리플, `working`=부드러운 앰버/골드 회전 원호, **감정별**(happy·sad·angry·surprised·embarrassed) 은은한 헤일로 + 아래쪽 포인트 호.
- **폴백·외형 팩 호환**: 이미지가 없거나 로드 실패 시에도 옛 눈알이 아니라 깔끔한 모노그램 `A` + 네온 링 폴백. 선택 설정 **`config.hud.avatar_path`(기본 `""`=번들 아키)** 에 외부 PNG 경로를 넣으면 미니 위젯 초상을 바로 교체할 수 있습니다(`reload_avatar()`/`set_avatar_pixmap()` 헬퍼, 빈 경로면 번들 아키로 복귀).
- **유지**: `v1.2.0` 보이스 전용 규칙 그대로 — 미니 위젯·팝업 어디에도 텍스트 입력칸·대화창·`대화창 열기` 버튼이 없습니다. 무거운 패키지 추가 없음. 자세한 내용은 `CHANGELOG_v1.11.1.md`를 참고하세요.

## v1.11.0 핵심 변경 (시계 위 투명 미니 위젯 + 부르면 최상단 오버레이 — 보이스 전용 유지)
- **작업표시줄 시계 위 투명 미니 위젯 (`aki_agent/mini_widget.py`, 신규 · 표준 라이브러리만)**: 프레임리스·투명 배경·작업표시줄 미표시(`Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool`) 위젯을 **주 모니터 우하단 `availableGeometry`의 우하단 = 작업표시줄 시계 바로 위**에 띄웁니다. 드래그로 옮기면 위치를 기억하고(`config.hud.widget_x/widget_y`), 다음 시작 때 화면 안으로 클램프해 복원합니다. 안에는 `v0.4` 투명 아키 캐릭터 슬롯을 예약한 자리의 **미니 오브/링 플레이스홀더**(`AppearanceBridge` 실시간 구독 — `idle`/`talking`/`working` 상태 색·감정 색·RMS 반응) + 작은 이름 라벨 **`AKI`** + **상태 표시 점**이 있습니다. **좌클릭 → HUD 상태창 열기/토글**, **우클릭 메뉴 → `📊 HUD 상태창` · `⏳ 승인 대기 (N건)` · `📌 항상 위 유지` · `🖱️ 클릭 투과` · `🙈 위젯 숨기기`**. `click_through`(기본 `false`)를 켜면 Qt `WindowTransparentForInput` + Windows `WS_EX_TRANSPARENT`로 게임 중 마우스 클릭이 위젯을 통과합니다. 텍스트 입력칸·대화창은 없습니다(v1.2.0 보이스 전용 유지).
- **부르면 최상단으로 뜨기 (`aki_agent/topmost.py`, 신규 공용 헬퍼)**: 호출어 감지·팝업 표시·발화 시작 시 `raise_on_top()`을 실행해 Qt `WindowStaysOnTopHint` + Windows `SetWindowPos(hwnd, HWND_TOPMOST, ..., SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)`로 **포커스(게임 키보드 입력)를 빼앗지 않으면서** 최상단 Z-오더로 올립니다. 위젯·호출 팝업이 떠 있는 동안 `topmost_refresh_ms`(기본 1000ms)마다 가볍게 최상단을 재고정하고 닫히면 정지합니다. 기존 `wake_popup.py` 호출 팝업에도 같은 헬퍼(`raise_on_top`)를 적용했습니다.
- **설정·트레이 (`config.py`, `tray_app.py`, `config/agent.example.json`)**: `config.hud`에 `mini_widget_enabled`(기본 `true`) · `always_on_top`(기본 `true`) · `click_through`(기본 `false`) · `widget_x`/`widget_y`(선택 저장) · `topmost_refresh_ms`(기본 `1000`, 100~10000)를 추가했습니다. 트레이 메뉴에 **`🧸 미니 위젯 표시`** 체크 토글을 넣고 `always_on_top`·`click_through`·위치 저장을 `TrayController.hud_settings()`/`update_hud_settings()`로 연동합니다.
- **보이스 전용 유지**: 텍스트 대화창·`대화창 열기` 버튼은 v1.2.0 그대로 없습니다. **한계(솔직히)**: 창모드·테두리 없는 전체창모드(borderless fullscreen) 위에는 항상 최상단으로 뜨지만, **구형 독점 전체화면(exclusive fullscreen) 게임은 Windows OS/DirectX 제약으로 가려질 수 있습니다.** 실제 Windows `SetWindowPos`·`WS_EX_TRANSPARENT` 게임 위 동작과 PySide6 투명 렌더링은 실기기 확인이 필요하며, `v0.4` 외형 팩이 오기 전까지 미니 위젯 안은 오브/링 플레이스홀더입니다(v1.11.1에서 공식 아키 초상 원형 포트레이트로 교체). 자세한 내용은 `CHANGELOG_v1.11.0.md`를 참고하세요.

## v1.10.0 핵심 변경 (트레이 승인 UI + 원격 승인/거부 + 승인 후 실행 연결 — 보이스 전용 유지)
- **승인 대기 통합 실행기 (`aki_agent/approval_runner.py`, 신규 · 표준 라이브러리만)**: `ApprovalQueue`(`pending_actions.json`)에 쌓인 대기 항목을 승인 후 실제 핸들러로 실행하는 `ApprovalRunner.decide(action_id, decision)`·`execute_pending_action(action_id)`를 추가했습니다. `shell.exec`(`ShellExecutor.execute_approved`)·`browser.click`/`browser.type`(`BrowserController.execute_approved`)·`memory.forget`(`MemoryStore.forget`)·`reminder.cancel`(`ReminderScheduler.cancel`)·`pilot_action`(`PilotEngine.execute_approved`) 및 주입된 `extra_handlers`를 디스패치합니다. `list_pending()`은 `action_id`·종류·요약·실행 대상·위험 사유·생성 시각을 돌려주며 민감 패턴은 `redact_sensitive_text()`로 가리고 `browser.type` 입력값 원문은 노출하지 않습니다. `reject`는 상태를 `rejected`로 기록하고 **실행 0건**, 이미 `executed`/`rejected`/`failed`인 항목의 재실행은 `already_processed`로 차단합니다(잠금으로 동시 승인 직렬화).
- **재앙급 명령·민감 필드 이중 재검증(승인으로 우회 불가)**: `shell.exec`은 승인 전 1차 + 실행 직전 2차 + `run_exec` 내부에서 `detect_catastrophic()`(`format`·`diskpart`·`bcdedit`·`del /s`·`rmdir /s`·`Remove-Item -Recurse -Force`·`reg delete`·`cipher /w`·`shutdown`·`mkfs`·`dd of=/dev` 등)와 `validate_exec_command()`를 다시 거치고, 차단 시 항목을 `rejected`(`blocked=true`)로 확정 기록합니다. `browser.type`은 `sensitive_match()` 정적 검사 + `BrowserController.execute_approved`의 민감 필드/DOM 속성(`inspect_field`) 재검사를 거치며 비밀번호·PIN·CVC·카드·OTP·주민번호·계좌번호·시크릿 필드는 **원격 승인으로라도 무조건 차단**됩니다.
- **트레이 승인 대기 메뉴 & 다크 카드 다이얼로그 (`aki_agent/tray_app.py`)**: 트레이 메뉴에 **`⏳ 승인 대기 (N건)`**(대기 건수 자동 반영)을 추가하고, 클릭하면 **버튼 전용 다크 카드 다이얼로그**(`create_approval_dialog`)가 열립니다. 카드마다 **종류 · 승인 번호 · 요약 · 실행 대상 · 위험 사유 · 생성 시각**과 **`✅ 승인 및 실행`** / **`❌ 거부`** 버튼이 있으며 텍스트 입력칸·대화창은 없습니다. 결정은 워커 스레드에서 `TrayController.decide_approval()`을 호출하고 결과를 **트레이 알림 + 짧은 `AppearanceBridge` 상태**(성공 `talking`/`happy` 2500ms, 차단·실패 `idle`/`sad` 2500ms)로 표시합니다.
- **원격 우체통 승인 액션 (`aki_agent/job_watcher.py`, `ALLOWED_ACTIONS` 14개)**: 읽기 전용 **`approval.list`**(대기 항목 ID·종류·요약(민감값 마스킹)·위험 사유·생성 시각)와 **`approval.decide`**(`{"action_id": "...", "decision": "approve"|"reject"}`만 허용 — action_id 필수·형식·존재 확인, decision 화이트리스트, 이미 처리된 항목 재실행 차단, approve면 통합 실행기로 실제 실행 후 결과 요약(마스킹·출력 상한) 반환)를 추가했습니다. `TrayController.start_remote_services()`가 `JobWatcher`에 `approval_list_provider`·`approval_decider`를 연결합니다.
- **보이스 전용 유지**: 텍스트 대화창·`대화창 열기` 버튼은 v1.2.0 그대로 없습니다. 한계(솔직히): 트레이 다이얼로그의 승인 실행은 워커 스레드 동기 실행이라 `shell.exec`이 오래 걸리면 그동안 다이얼로그가 응답하지 않고 취소 버튼이 없으며, 레거시 action_type(`youtube_upload`·`cmd_execute`·`file_delete`·`skydive_control` 등)은 기본 실행기에서 `unsupported_kind`로 차단됩니다. 실제 Windows 트레이 알림·실기기 승인 흐름은 실기기 확인이 필요합니다. 자세한 내용은 `CHANGELOG_v1.10.0.md`를 참고하세요.

## v1.9.0 핵심 변경 (Playwright 브라우저 자동화 도구 `browser.*` — 보이스 전용 유지)
- **브라우저 드라이버 추상화 (`aki_agent/browser_tools.py`)**: ① **`PlaywrightBrowserDriver`** — `playwright.sync_api`가 설치돼 있으면 쓰는 **선택적 어댑터**(importlib 지연 import, `requirements.txt`에 playwright를 넣지 않아 exe 용량 영향 없음). Chromium은 첫 동작 때 **지연 기동**(헤드리스 기본), 타임아웃, 안전한 `close()`를 지원하고, Playwright sync API의 스레드 제약을 피하려고 전용 워커 스레드 1개에서 모든 호출을 직렬 실행합니다. ② **`StdlibReadOnlyDriver`(폴백)** — Playwright 미설치 시 `urllib` + `html.parser`만으로 `browser.open`·`browser.extract`·`browser.links`를 읽기 전용 수행합니다(제목·본문 텍스트·링크 목록, 원문 16KB·텍스트 8000자·링크 50개 상한). `browser.click`·`browser.type`·`browser.screenshot`은 Playwright가 필요하다는 명확한 한국어 안내(`status="playwright_required"`)를 돌려줍니다. ③ 테스트용 **`FakeBrowserDriver`** 주입 가능.
- **SSRF · 보안 가드(전부 필수 · 실패 폐쇄)**: `http://`·`https://`만 허용하고 `file:`·`javascript:`·`data:`·`ftp:`는 즉시 차단합니다. `localhost`·`127.0.0.0/8`·`10.0.0.0/8`·`172.16.0.0/12`·`192.168.0.0/16`·`169.254.0.0/16`·`::1`·`fc00::/7`·`fe80::/10` 외 멀티캐스트/예약/CGNAT/IPv4-mapped IPv6까지 차단하고, **DNS 해석 결과가 하나라도 비공개거나 해석에 실패하면 거부**합니다(주입 가능 resolver). **리다이렉트 3xx는 매 hop마다 같은 SSRF 검사를 재검증**합니다(표준 폴백은 `SafeRedirectHandler`, Playwright는 `context.route("**/*")`, 최대 5회). **`browser.type`은 비밀번호·PIN·CVC·카드·OTP·주민번호·계좌번호·시크릿 필드(`type=\"password\"` 또는 name/label/placeholder/autocomplete/aria-label/selector에 민감 키워드)를 승인 후에도 무조건 차단**합니다. 스크린샷은 `outputs/browser/`에만 저장합니다.
- **도구 등록과 승인 게이트**: 읽기 전용(자동 허용) **`browser.open`·`browser.extract`·`browser.links`·`browser.screenshot`**, 고위험·승인 필수 **`browser.click`·`browser.type`**은 `RiskPolicy`·`ApprovalQueue`를 거쳐 자동 실행 0건으로 동작하며 승인 후 `BrowserController.execute_approved(queue, action_id)`(또는 `registry.run_approved()`)로만 실행합니다. `build_assistant_tool_registry`가 자동 등록하고 `TrayController._default_brain`이 `AppearanceBridge`(동작 중 `working` → 끝나면 `idle`)와 함께 연결합니다. 설정은 `tools.browser_enabled`(기본 `true`)·`tools.browser_headless`(기본 `true`)·`tools.browser_timeout_sec`(1~120, 기본 20)입니다.
- **보이스 전용 유지**: 텍스트 대화창·`대화창 열기` 버튼은 v1.2.0 그대로 없습니다. 한계(솔직히): 표준 라이브러리 폴백의 DNS 검증과 실제 연결 사이에 DNS가 바뀌는 리바인딩(TOCTOU)은 완전히 막지 못하며, 실제 웹페이지 대상 Playwright 동작은 실기기/네트워크 환경에서 확인이 필요합니다. 자세한 내용은 `CHANGELOG_v1.9.0.md`를 참고하세요.

## v1.8.0 핵심 변경 (파일 검색·읽기 + 안전한 CMD/PowerShell — 보이스 전용 유지)
- **파일 검색·본문 읽기 (`aki_agent/file_tools.py`)**: `file.search`(읽기 전용)가 허용 루트(`tools.file_roots`, 비어 있으면 사용자 홈 `Path.home()`) 안에서 파일 이름(`query`)·확장자(`ext`)·본문 키워드(`content`)로 재귀 검색합니다. 결과 상한 기본 50건(최대 100)·시간/탐색 상한이 있고 `node_modules`·`.git`·`__pycache__`·`.venv`·`AppData` 같은 무거운 폴더는 건너뜁니다. `file.read`(읽기 전용)는 텍스트 파일을 앞/지정 줄 범위에서 `max_lines`(기본 200·최대 500줄)·`max_bytes`(기본 32KB·최대 64KB) 상한으로 읽으며 UTF-8/CP949 폴백 디코딩과 바이너리 거부를 지원합니다. `..`·심볼릭 링크 탈출, 허용 루트 밖 경로, 민감 파일(`.env`·`id_rsa*`·`*.pem`·`*.pfx`·`*.kdbx`·`credentials*`·`token.json`·`client_secrets*`·`agent.json`·`voice_profile.json`·`pending_actions.json`·`aki_memory.db` 등)과 민감 폴더(`.ssh`·`.gnupg`·`.aws` 등)는 모두 차단/숨김합니다.
- **안전한 CMD/PowerShell (`aki_agent/shell_tool.py`)**: `shell.read`(읽기 전용)는 화이트리스트 조회 명령(`ls`·`dir`·`Get-ChildItem`·`Get-Process`·`Get-Service`·`Get-Content`(허용 루트 검증)·`whoami`·`ipconfig`·`systeminfo`·`tasklist`·`nvidia-smi`·`ollama list|ps`·`python --version`·`git status|log`·`echo`)만 실행하고 파이프·체이닝·리다이렉션(`;`, `&&`, `|`, `>`, `$()`, `%VAR%`)은 실행 전에 차단합니다. `shell.exec`은 **고위험·승인 필수**로 `RiskPolicy` + `ApprovalQueue` 승인 게이트를 반드시 거치며(자동 실행 0건, 승인 번호 포함 한국어 안내), 승인 후 `ShellExecutor.execute_approved(queue, action_id)`로만 실행합니다. `format`·`diskpart`·`bcdedit`·`del /s`·`rmdir /s`·`Remove-Item -Recurse -Force`·`reg delete`·`cipher /w`·`shutdown` 같은 재앙급 명령은 승인으로도 거부합니다. 타임아웃 기본 15초(최대 60초), 출력 16KB 상한, Windows `CREATE_NO_WINDOW`, 자식 프로세스 환경변수에서 API 키·토큰·비밀번호 제거.
- **자동 등록**: `build_assistant_tool_registry`가 `file.search`·`file.read`·`shell.read`·`shell.exec`를 자동 등록해 `Brain.chat` tool-call 루프에서 말로 바로 호출합니다. 설정은 `tools.file_roots`·`tools.shell_enabled`(기본 `true`)·`tools.shell_timeout_sec`(기본 15)입니다.
- **보이스 전용 유지**: 텍스트 대화창·`대화창 열기` 버튼은 v1.2.0 그대로 없습니다. 설정·한계는 `CHANGELOG_v1.8.0.md`를 참고하세요.

## v1.7.0 핵심 변경 (기억 · 리마인더 · 스케줄러 — 보이스 전용 유지)
- **장기 기억 저장소 (`aki_agent/memory_store.py`)**: 사실(`fact`)·선호(`preference`)·메모(`note`)를 로컬 SQLite(`data/aki_memory.db`)에 저장·검색·목록·삭제합니다(표준 라이브러리 `sqlite3`만, 임베딩/torch 없음). **민감정보 보호(실패 폐쇄)**: 비밀번호·API 키·주민번호·카드번호·OTP·계좌번호 패턴이 감지되면 `SensitiveMemoryError`로 저장을 거부합니다. 한국어/영어 키워드 검색은 `LIKE` 후보 + 토큰 점수이며, `format_memory_context(query, limit=3)`가 질문과 관련된 기억을 최대 3개·400자 이내로 짧게 골라 `Brain` 시스템 문맥에 주입합니다. 중복 저장은 새 행을 쌓지 않고 갱신하고 `max_entries`(기본 500) 상한을 넘으면 오래된 기억부터 정리합니다.
- **리마인더 · 스케줄러 (`aki_agent/reminder_scheduler.py`)**: 1회성(**`once`**)·매일(**`daily`**)·매주(**`weekly`**) 리마인더를 로컬 SQLite(`data/aki_reminders.db`)에 저장하고 백그라운드 데몬 폴러(기본 20초 주기)가 도래한 알림을 발화합니다. 시각은 ISO(`2026-12-31 09:00`), `10분 뒤`·`1시간 30분 뒤`·`in 10 minutes`, `내일 09:00`·`모레 아침 7시`, `매일 07:00`·`매주 월요일 09:00`을 지원하고 **과거·모호·잘못된 시각은 `ReminderTimeError`로 거부**합니다. 발화 시 `TrayController`가 **트레이 알림 + 선택적 TTS(`reminders.speak`, `voice.enabled`일 때) + `AppearanceBridge` `talking`/`happy` 짧은 신호(3000ms)**를 보냅니다. 반복 리마인더는 발화 뒤 다음 회차로 옮겨가고 놓친 회차를 몰아 발화하지 않습니다.
- **말로 쓰는 도구 6종 (`ToolRegistry` & `tool_loop` 자동 등록)**: `memory.save`(로컬 쓰기) · `memory.search`(읽기 전용) · `memory.forget`(삭제 — 승인 필요) · `reminder.add`(로컬 쓰기) · `reminder.list`(읽기 전용) · `reminder.cancel`(취소·삭제 — 승인 필요). `build_assistant_tool_registry`가 `TrayController._default_brain`에서 자동 연결해 `Brain.chat` tool-call 루프에서 말로 바로 호출합니다.
- **원격 우체통 읽기 전용 `reminder.status`**(12번째 화이트리스트 action): **대기 건수·다음 예정 시각만** 반환하며 리마인더 원문은 노출하지 않습니다. 설정은 `config.memory.enabled`·`config.reminders.enabled`(둘 다 기본 `true`)입니다.
- **보이스 전용 유지**: 텍스트 대화창·`대화창 열기` 버튼은 v1.2.0 그대로 없습니다. 설정·한계는 `CHANGELOG_v1.7.0.md`를 참고하세요.

## v1.6.0 핵심 변경 (LLM tool-call 루프 · Pilot 자연어 연결 · 간결 답변 모드 — 보이스 전용 유지)
- **LLM tool-call 루프** (`aki_agent/tool_loop.py`, `aki_agent/brain.py`): `Brain.chat`이 `ToolRegistry.tool_schemas()`를 Ollama `/api/chat`의 `tools` 파라미터(또는 Gemini/OpenAI 호환 `tools`, 모의 클라이언트)로 넘겨 **LLM이 스스로 도구를 호출**하고, 그 결과를 다시 LLM에 먹여 최종 한국어 답변을 만듭니다. `지금 몇 시야?`·`RAM 상태`·`무슨 모델` 같은 간단한 질문은 기존 `instant_router`가 먼저 0.1초 즉답합니다.
  - **안전 가드**: ① 최대 tool-call 라운드 **`max_tool_rounds`(기본 4, 설정 1~8)** 상한에서 안전 종료 ② `ToolRegistry.invoke()`가 **`approval_required=True`**(고위험·삭제·외부 연락·결제·제한 패턴 도구)를 돌려주면 자동 실행하지 않고 **즉시 루프를 멈춰** `ApprovalQueue`에 쌓인 승인 번호와 한국어 승인 안내를 반환 ③ tool-call 미지원 모델·API 오류·타임아웃이면 크래시 없이 **기존 일반 채팅 응답으로 안전 폴백**.
  - **기본 읽기 전용 도구 `list_directory`**: `file_access.allowed_roots`(기본 `workspace`) 안에서만 파일·폴더 이름 목록을 조회하며 **`..` 경로 탈출·심볼릭 링크 탈출·민감 경로(`.env`, `token.json`, `*.key`, `*secret*`, `.git`, `.ssh` 등)를 차단**하고 목록에서도 숨깁니다. 기존 `time.now`·`system.stats`·`ollama.list_models`·`ollama.switch_model`도 tool-call 스키마로 재사용합니다.
- **음성/Brain → `PilotEngine` 자연어 연결 (`pilot.execute` 도구)**: "화면에서 저장 버튼 눌러줘" 같은 요청을 LLM이 `pilot.execute` 도구로 호출하면 기존 `PilotEngine.run()`으로 안전하게 연결합니다. **v1.5.0의 모든 안전 가드(최대 8스텝, 5분 유휴, `Esc` 두 번·40px 마우스 긴급 정지, 비밀번호 필드 차단, 위험 버튼/키/Enter 승인 게이트)를 우회하지 않으며**, LLM이 `max_steps`를 설정값보다 높일 수도 없습니다. 실행 중 `AppearanceBridge`가 `working → idle`로 바뀌고, `approval_required`·`stopped(reason)` 결과는 자연스러운 한국어 한두 문장으로 돌려줍니다. `TrayController`가 기존 `pilot_engine`과 자동으로 연결합니다.
- **간결 답변 모드 (`brain.concise_mode`, 기본 `false`)**: 설정 창 **`하이브리드 LLM`** 탭 체크박스로 켜면 시스템 프롬프트에 "**핵심 결론 → 다음 행동 한 줄부터 짧게**, 불필요한 서론·장황한 설명 생략" 규칙을 추가합니다(울트론 ADHD 모드 UX 참고, 자체 클린 구현).
- **보이스 전용 유지**: 텍스트 대화창·`대화창 열기` 버튼은 v1.2.0 그대로 없습니다. 설정·한계는 `CHANGELOG_v1.6.0.md`를 참고하세요.

## v1.5.0 핵심 변경 (Pilot 1 — Skydive 기반 안전 화면 제어 · 보이스 전용 유지)
- **Pilot 1 안전 화면 제어 엔진** (`aki_agent/pilot_loop.py`, `aki_agent/pilot_adapters.py`): 기존 **Skydive** 클라이언트(`AX`·`mouse`·`keyboard`)를 주 제어 경로로 감싸고, 테스트·시뮬레이션을 위해 `PilotDriver` 프로토콜로 분리했습니다. 활성 창의 접근성 요소를 이름/참조(ref)로 찾아 **클릭·입력·단축키·스크롤·드래그**를 수행하며, 원본 코드 복사 없이 자체 클린 구현입니다.
- **안전 가드(전부 필수 · 실패 폐쇄)**: ① 최대 스텝 **`max_steps=8`**(1~20 설정, 초과 시 다음 명령 전 안전 중단) ② 유휴 타임아웃 **`idle_timeout_sec=300`(5분)** 초과 시 자동 종료 ③ 긴급 정지 — **`Esc` 두 번**(1초 안) 또는 **사용자 마우스 이동 40px 이상** 감지 시 즉시 중단(주입 가능 감지기 + Windows `ctypes` 폴링, 수동 `emergency_stop`) ④ **비밀번호/민감 필드 차단** — 이름·역할·타입·라벨·힌트가 `password`·`비밀번호`·`패스워드`·`pin`·`cvc`·`card`·`otp`·`주민번호`·`api_key`·`secret` 등이거나 `is_password`이면 클릭·입력 **무조건 차단**(승인으로도 해제 불가) ⑤ **RiskPolicy/ApprovalQueue 승인 게이트** — 위험 버튼(삭제/전송/결제/구매/송금/종료/제출/보내기/delete/pay/send/submit/uninstall 등)·위험 단축키(`Ctrl+W`, `Alt+F4`, `Shift+Del`, `Delete`, `Ctrl+Q`, `Enter` 등)·줄바꿈 입력은 자동 실행하지 않고 `approval_required=True` 반환 후 승인(`approval`)된 항목만 `execute_approved()`로 실행합니다. 이름/대상 미확인·모호한 이름·화면 미확인 입력·확인되지 않은 좌표 클릭도 차단(실패 폐쇄).
- **선택적 UIA/OCR 보조 어댑터**: `uiautomation`이 이미 설치된 Windows에서는 UIA 요소 이름 검색, `pilot.ocr_enabled=true`이면 Windows 내장 OCR을 얇게 보조합니다. 미설치·Linux에서는 조용히 비활성 폴백이며 무거운 패키지를 추가하지 않았습니다.
- **AppearanceBridge 연동**: Pilot 실행 중 `base="working"`, 종료·중단·승인 대기 시 `base="idle"`을 자동 발신합니다.
- **트레이/HUD 상태·긴급 정지**: HUD 우측 패널 **`Pilot`** 행(`대기 / 실행 중 / 승인 대기 / 중단됨`)과 하단 **`🛑 긴급 정지`** 버튼, 트레이 메뉴 **`🤖 파일럿: <상태>`**·**`🛑 파일럿 긴급 정지`**를 추가했습니다(텍스트 대화창 없음 — 보이스 전용 유지).
- **원격 우체통 `pilot.status`**(읽기 전용, 11번째 화이트리스트 action): 상태·스텝·마지막 중단 사유를 반환하며 상태를 바꾸지 않습니다. Pilot을 원격에서 실행하는 액션은 추가하지 않았습니다.
- **한계(솔직히)**: 실제 Windows Skydive AX/act 응답과 실기기 Esc·마우스 훅, Windows OCR/UIA 동작은 자동 테스트(Linux·오프스크린·모의 전송)로 검증할 수 없어 실기기 확인이 필요합니다. 자세한 내용은 `CHANGELOG_v1.5.0.md`를 참고하세요.

## v1.4.0 핵심 변경 (Voice 2.0 + HUD 미니 상태창 — 보이스 전용 유지)
- **호출어 안정성 (워치독 + 회전 로그 + 원격 진단)**: `WakeWordListener`가 마이크 열기 실패·읽기 오류·입력 멈춤으로 멈추면 **지수 백오프(1→2→4… 최대 30초)**로 자동 재시작하고 `on_restart`로 트레이 상태를 동기화합니다. 이벤트는 `logs/wake_word.log`(512KB×3 회전)에 시작/중지/에러/재시작/마이크 장치/입력 레벨 요약/인식 결과 요약만 남기며 **원본 오디오는 저장하지 않습니다**(전사문은 숫자 마스킹 + 24자 요약). 원격 우체통에 읽기 전용 `wake.status` 액션(리스너 가동 여부·마이크 이름·재시작 횟수·최근 에러 요약)을 추가했습니다.
- **Voice ID (내 목소리 본인인증)** (`aki_agent/voice_id.py`): 설정 창 `음성 호출` 탭에서 **한국어 3문장을 녹음해 내 목소리 프로필을 등록**하면, 내 목소리로 '아키야'를 불렀을 때만 반응합니다. 오픈울트론 원본 코드·torch/onnxruntime 없이 numpy(있으면) 또는 표준 라이브러리만으로 뽑는 경량 스펙트럼 특징(멜 로그 에너지 + DCT 케프스트럼 c1..c13 평균·표준편차)의 코사인 유사도로 판정합니다. `config.voice_id.enabled`는 **기본 `false`**라 미등록·미사용 시 기존 호출어 동작에 영향이 없고, 임계값(0.30~0.98, 기본 0.70) 조정·프로필 삭제 버튼이 있습니다. **한계(솔직히)**: 신경망 화자 모델(WeSpeaker 등)이 아니라 고전 스펙트럼 통계 특징이라 같은 마이크·조용한 환경에서 등록해야 하며, 환경이 바뀌면 유사도가 흔들릴 수 있습니다. 0.8초 미만의 짧은 발화는 판정 불가로 통과하고, 프로필에는 특징 벡터만 저장합니다(원본 음성 없음).
- **울트론형 HUD 미니 상태창** (`aki_agent/hud_window.py`, `aki_agent/appearance_bridge.py`): 트레이 메뉴 **`📊 HUD 상태창`**으로 열고 닫는 다크 HUD(보이스 전용 — **텍스트 입력칸·대화창 없음**). 좌/중앙에 **투명 배경(`#00000000`) 아키 외형 슬롯**을 예약하고 `v0.4` 외형 팩이 들어오기 전까지 상태 색·`rms`에 반응하는 미니 오브/링 플레이스홀더를 표시합니다. `AppearanceBridge`는 확정 규격 `{"type":"appearance:state","base":"idle|talking|working","emotion":"neutral|happy|sad|angry|surprised|embarrassed","durationMs":4000,"rms":0.0}`를 검증·클램프하고 `constructor`/`__proto__` 같은 프로토타입 키를 차단하며, `outputs/hud/appearance_state.json`으로도 브리지합니다. 우측 패널은 **CPU / RAM / GPU / VRAM / 현재 Ollama 모델(7b·14b) / 호출어 리스너 상태 / Voice ID ON·OFF**를 1.5초 주기로 비차단 갱신하고 창을 닫으면 타이머를 정지합니다.
- **보이스 전용 유지**: 텍스트 대화창·`대화창 열기` 버튼은 v1.2.0 그대로 없습니다.
- 자세한 변경 사항은 `CHANGELOG_v1.4.0.md`를 참고하세요.

## v1.3.0 핵심 변경 (오픈울트론 강점 흡수 — 보이스 전용 유지)
- **도구 레지스트리 + 위험 정책** (`aki_agent/tool_registry.py`): 도구 메타데이터(`read_only` / `local_write` / `high_risk`)를 등록하고, 고위험·외부 연락·삭제·결제·전원 패턴은 승인 없이 자동 실행하지 않습니다(승인 큐 `tool_call` 연계, 타임아웃·예외는 안전한 결과로 반환).
- **LLM 없는 즉답 라우터** (`aki_agent/instant_router.py`, `aki_agent/system_stats.py`): `지금 몇 시야?`, `오늘 무슨 요일`, `CPU/GPU/VRAM 상태`, `지금 무슨 모델 쓰고 있어?` 같은 짧은 질문을 LLM 호출 없이 바로 답합니다. `psutil`/`nvidia-smi`가 없어도 표준 라이브러리 폴백과 사유 안내로 안전하게 동작하고, 매칭되지 않거나 오류가 나면 기존 Ollama/Gemini 흐름으로 폴백합니다.
- **Ollama 모델 원클릭 전환** (`aki_agent/ollama_models.py`): 트레이 `🧠 Ollama 모델 전환` 서브메뉴와 설정 창 `하이브리드 LLM` 탭에서 설치된 모델(`/api/tags` → `ollama list` 폴백)을 골라 `brain.ollama_model`만 즉시 교체·저장합니다. 14b 이상 또는 8GB 초과 모델은 RTX 3060 12GB 실측 근거(14b 여유 79 MiB·약 31 tok/s vs 7b 여유 3,816 MiB·약 61 tok/s)로 경고합니다.
- **보이스 전용 유지**: 텍스트 대화창·`대화창 열기` 버튼은 v1.2.0 그대로 없습니다.
- 자세한 변경 사항은 `CHANGELOG_v1.3.0.md`를 참고하세요.

## v1.2.0 핵심 변경 (보이스 전용 전환)
- **텍스트 대화창 제거**: 호출 팝업의 `대화창 열기` 버튼, 트레이 메뉴 `대화 창 열기`, 텍스트 대화창(`chat_dlg`)을 없앴습니다. 아키와의 호출어 대화는 **음성으로만** 진행합니다(호출어 → 응답 멘트 → STT 질문 → 두뇌 응답 → TTS).
- **팝업 정리**: 하단 버튼은 **`📌 핀 고정` 하나**와 닫기(×) 버튼만 남았습니다. 듣는 중 안내는 `듣고 있어요 — 말씀해 주세요`로 바뀌었습니다.
- **트레이 더블클릭**: 이제 텍스트 대화창 대신 `🪟 아키 팝업 열기`와 같은 호출 팝업을 엽니다. 원격 API `/api/chat`(폰 리모컨)과 PC 조작·자동 업데이트 등 기존 기능은 그대로입니다.
- 자세한 변경 사항은 `CHANGELOG_v1.2.0.md`를 참고하세요.

## v0.8.0 핵심 변경
- **Windows Skydive PC 제어 연결**: 로컬 Skydive MCP(`http://127.0.0.1:8766/mcp`)로 화면 캡처·창 목록·시스템 정보·브라우저 DOM 읽기, 마우스·키보드 조작. 토큰은 런타임에만 읽고 절대 로그·에러에 남기지 않으며, 스크린샷은 파일로 저장하고 대화·LLM에는 메타텍스트만 전달합니다. "아키야, 메모장 열어줘", "화면 보여줘", "PC에서 강아지 검색해줘", "320, 200 클릭해줘" 같은 말로 동작합니다(조작은 하연님이 승인한 직접 UI 조작 모드, 결제·삭제·로그인 등 민감 조작은 승인 큐). CLI: `run.bat skydive status|screenshot|apps|request ...`
- **진행률 표시**: 업데이트 다운로드(실제 바이트)·GPT-SoVITS 서버 기동·음성 합성·PC 조작의 진행 상황을 트레이 아이콘(주황 링)·툴팁(`⏳ 작업 중 42% — 다운로드`)·미니 진행 카드·호출 팝업 상태 영역에 표시합니다. 퍼센트는 실제 측정값(바이트)에서만 계산하고, 모르면 "단계 2/4"만 보여 줍니다. 설정 → 자동 업데이트 탭에서 끌 수 있습니다(`progress.enabled`).
- **자동 업데이트 핸드오버**: 업데이트를 누르면 앱이 `%TEMP%\aki_updater_*`로 업데이터(런처) 사본을 복사해 detached로 띄우고 스스로 종료 → 사본이 PID 종료를 기다렸다가 `.update_staging`을 안전 교체(실패 시 롤백) → 영구 `dist\AkiAgentLauncher.exe`는 건드리지 않고 → `dist\AkiAgent.exe`를 자동 재실행합니다. 사용자가 런처를 찾아 켤 필요가 없습니다. 실패하면 `.update_last_error.json`으로 다음 시작 때 알립니다.
- 자세한 변경 사항은 `CHANGELOG_v0.8.0.md`를 참고하세요.

## v0.7.3 핵심 변경 (버그픽스)
- **가중치 빈 경로 거짓 경고 수정**: 설정 창 보이스 탭이 `.pth`/`.ckpt` 경로가 실제로 채워져 있는데도 "학습 가중치 경로가 비어 있어 서버 기본 가중치로 말합니다" 경고를 띄우던 문제를 고쳤습니다. 이제 대화상자의 실제 입력값으로 진단하고, 파일이 없을 때만 "파일이 없습니다" 경고를 냅니다.
- **temperature 칸 빈칸 수정**: config의 `extra_params.temperature`가 `null`/`""`이면 설정 창에 기본값 `1`로 보이고 저장 시에도 `1`로 정리합니다. `0.6` 같은 기존 값은 유지합니다.
- **호출 팝업 정리**: `'아키야'` 호출 시 고정 인사(ack) 문구가 말풍선에 떠 데모 화면처럼 보이던 것을 없애고 실제 응답만 말풍선에 표시합니다(인사 음성은 유지). 하단 **'🎙️ 말하기' 버튼을 제거**해 버튼은 `대화창 열기`·`📌 핀 고정` 두 개만 남았습니다(v1.2.0에서 `대화창 열기`도 제거되어 지금은 `📌 핀 고정` 하나만 남습니다).
- 자세한 변경 사항은 `CHANGELOG_v0.7.3.md`를 참고하세요.

## v0.7.2 핵심 변경
- **실행 전 업데이트 우선 구조 `AkiAgentLauncher.exe`**: 앱을 켜기 전에 런처가 먼저 최신 GitHub 릴리즈를 확인 → SHA-256 검증 다운로드 → 안전 추출 → **AkiAgent.exe가 떠 있지 않은 상태에서** 파일 교체(사용자 데이터 보존, 실패 시 `.backup_prev` 백업 롤백) → 새 버전 실행. 실행 중 파일을 덮어쓰다 나던 `python311.dll LoadLibrary` 오류를 없앱니다. 앱 안 `업데이트 확인`은 실행 중 교체 대신 "스테이징 예약 → 다음 실행 때 런처가 적용"으로 동작합니다.
- **호출 팝업 개선**: 겹침·잘림 수정(QScrollArea + 동적 높이 + 최대 높이 제한), 반투명 카드(`rgba(12, 18, 32, 186)`), 텍스트 입력줄·사용자 말풍선 제거(아키가 하는 말만 표시), 아키 아이콘 주위 **원형 파동 링**(`_RadialPulse`, 레벨·상태 반응).
- **현재 시각 주입·한국어 고정**: 매 요청 시스템 프롬프트에 현재 날짜·요일·시각·시간대(KST/로컬)를 넣어 "지금 몇 시지" 같은 질문에 정확히 답하고, 항상 한국어로만 답하게 고정했습니다.
- **GPT-SoVITS 서버 자동 기동**: `install_dir`이 비어 있어도 일반적인 위치에서 GPT-SoVITS 폴더를 자동 탐지해 `auto_start`로 서버를 켜고, 첫 음성 호출 때도 지연 기동합니다. 기본 목소리(`edge_tts`)로 폴백되면 팝업·트레이에 **한 번** 눈에 띄게 안내하고, 설정 창에 서버 상태·경고·`폴더 자동 찾기`·`서버 실행` 버튼을 추가했습니다.
- 자세한 변경 사항은 `CHANGELOG_v0.7.2.md`를 참고하세요.

## v0.7.1 핵심 추가
- **마이크 입력 장치 선택**: 설정 창 **음성 호출** 탭의 드롭다운에서 `시스템 기본 사용` 또는 실제 마이크 장치를 고르고 `config/agent.json`의 `wake_word.input_device`에 저장합니다. 지정 장치가 사라지면 `[WARN]` 안내 뒤 시스템 기본 장치로 폴백합니다.
- **루프백 장치 경고**: `Playback Mix`·`Stereo Mix`·`What U Hear`·`Loopback` 같은 PC 소리 되돌림 장치를 선택하면 설정 탭·툴팁·트레이 툴팁에 경고를 표시합니다(자동 변경은 하지 않음).
- **호출어 진단**: 환경 점검에 `오디오 입력: 마이크 N개 → 사용 중: <장치명>`을 표시하고, 설정 창 **음성 호출** 탭에 실시간 입력 레벨 막대와 최근 들린 문장(마지막 3건)을 보여 줍니다.
- 자세한 변경 사항은 `CHANGELOG_v0.7.1.md`를 참고하세요.

## v0.7.0 핵심 추가
- **"아키야" 호출어**: 백그라운드에서 마이크로 호출어를 듣다가 감지하면 우측 하단 미니 팝업을 띄우고 응답 멘트를 말한 뒤 연속 질문을 받습니다(`wake_word` 설정, VAD 무음 필터, TTS 재생 중 리스너 자동 pause/resume으로 에코 방지).
- 자세한 변경 사항은 `CHANGELOG_v0.7.0.md`를 참고하세요.

## 실행 방법 3줄 요약
1. `aki-agent-1.12.1.zip`을 기존 `aki-agent` 폴더에 덮어쓰기로 풉니다(`config/agent.json`·`memory/`·`outputs/`·`data/`는 유지됨). 처음이라면 `install.bat`을 실행합니다. 압축 안 `dist\`에는 `AkiAgent.exe`와 `AkiAgentLauncher.exe` 두 파일이 있습니다.
2. **바로가기를 `dist\AkiAgentLauncher.exe`로 바꿉니다**(기존 `AkiAgent.exe` 바로가기를 지우고 새로 만들거나, `AkiAgentLauncher.exe`를 직접 실행). 이제 켤 때마다 앱이 뜨기 전에 런처가 업데이트를 먼저 확인·적용합니다.
3. **`AkiAgentLauncher.exe`** 하나만 실행하면 콘솔 창 없이 트레이에 올라옵니다. (소스에서 직접 실행할 때만 `run.bat` 사용)

## v0.4.2 핵심 완료 사항
- **자동 업데이트 end-to-end 연결**: 트레이 시작 시 자동 확인 + 트레이 메뉴 **`업데이트 확인`**(수동 확인) → `QMessageBox` 확인(또는 `auto_apply: true` 자동 적용) → 스트리밍 다운로드 → **SHA-256 검증** → `.backup_prev` 백업 및 인플레이스 적용(Windows `.exe`는 `updater.bat`으로 종료·교체·재실행).
- **설정 창 업데이터 UI 추가**: JSON을 직접 열지 않고도 트레이 **설정** 창에서 `updater.enabled`, `manifest_url`, `auto_apply`를 설정할 수 있습니다. (기본값: GitHub Releases API `releases/latest` 자동 확인, `auto_apply: false` — 적용 전 Yes/No 확인)
- **GitHub Releases 자동 빌드**: `v*` 태그를 푸시하면 GitHub Actions(`.github/workflows/release-windows.yml`)가 Windows에서 단위 테스트 → `dist/AkiAgent.exe` 빌드 → `aki-agent-<버전>.zip`(+`.sha256`) 패키징 → Release에 첨부까지 자동으로 진행합니다.
- **확정 레퍼런스 음성 `assets/18_ref_cut.wav` 실제 포함**: `458,478 bytes`, 모노 `24kHz` `16-bit PCM`, `9.550초` 실파일이 기본값으로 포함되어 있습니다.
- **트레이 `설정` 찾아보기 5종**: `GPT-SoVITS 폴더`, `tts_infer.yaml`, `SoVITS (.pth)`, `GPT (.ckpt)`, `레퍼런스 음성 (.wav/.mp3)` 선택 및 재시작 없는 가중치 교체 지원.
- **폴백 원인 한국어 표시**: `edge_tts`로 폴백될 때 원인을 한국어로 요약해 트레이 툴팁·알림·호출 팝업에 표시합니다.

## 주요 문서
- `CHANGELOG_v1.13.0.md`, `CHANGELOG_v1.12.1.md`, `CHANGELOG_v1.12.0.md`, `CHANGELOG_v1.11.1.md`, `CHANGELOG_v1.11.0.md`, `CHANGELOG_v1.10.0.md`, `CHANGELOG_v1.9.0.md`, `CHANGELOG_v1.8.0.md`, `CHANGELOG_v1.7.0.md`, `CHANGELOG_v1.6.0.md`, `CHANGELOG_v1.5.0.md`, `CHANGELOG_v1.4.0.md`, `CHANGELOG_v1.3.0.md`, `CHANGELOG_v1.2.0.md`, `CHANGELOG_v1.1.0.md`, `CHANGELOG_v0.8.0.md`, `CHANGELOG_v0.7.3.md`, `CHANGELOG_v0.7.2.md`, `CHANGELOG_v0.7.1.md`, `CHANGELOG_v0.7.0.md`, `CHANGELOG_v0.4.2.md`, `CHANGELOG_v0.4.1.md`, `CHANGELOG_v0.4.md`, `UPGRADE_v0.3.md`
- GPT-SoVITS 한국어 패치 안내(`korean.py` · `start_api_v2.bat`): `docs/GPT_SOVITS_KOREAN_PATCH.md`
- 확정 레퍼런스 및 v3 가중치 안내: `assets/aki_ref_10s_README.md`

## 기존 안전 원칙 유지
- `video_worker.py`의 `--dim`은 반드시 `int` 타입(0~90 정수 퍼센트) 유지.
- YouTube `private` 기본값, 아동용 아님, 채널 ID `UC0ddYeG_lC9uwZ_mRhClB-g` 가드, 승인 게이트, `.gitignore` 비밀 보호 유지.
- `install.bat` · `run.bat` · `build_exe.bat` 순수 ASCII + CRLF + 끝 `pause` 유지.
