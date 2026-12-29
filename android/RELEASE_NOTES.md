## 📱 아키 리모컨 Android v1.0.0 — 변경 내용

- `android/` 추가: `com.aki.remote` 최소 의존성 WebView 앱 (Java, AndroidX 미사용, 외부 라이브러리 0개)
  - 첫 실행 연결 화면(나전 다크 테마 `#0A1624` · 포인트 `#5CE1E6`): PC 주소 + 토큰/PIN 마스킹 입력 + 보기 토글 + `연결하기`
  - 숫자 PIN → `POST /api/pair`로 세션 토큰 발급 / 토큰 → `GET /api/status`로 유효성 확인 후 저장
  - 로드 후 `localStorage["aki_remote_token_v1"]`에 토큰 주입(웹 UI `web/app.js`의 `STORAGE_KEY`와 동일) → 필요 시 1회 새로고침
  - `v1.15.1` 나전 홀로그램 리모컨 웹 UI 풀스크린 · 우측 하단 플로팅 칩(`⟳` 새로고침 / `⚙` 설정) · 연결 오류 안내 화면(`다시 시도` / `설정 바꾸기`) · 뒤로가기 히스토리/종료 확인 · WindowInsets로 상태바·내비바·키보드 겹침 방지
  - WebView 보안: JavaScript/DOM storage만 켜고 파일·콘텐츠 접근·혼합 콘텐츠·지오로케이션·팝업·JS 브리지 없음, SSL 오류 항상 취소, 하위 요청·페이지 이동은 같은 출처만 허용
  - 마이크 `onPermissionRequest`: 같은 출처 `AUDIO_CAPTURE`만 런타임 `RECORD_AUDIO` 권한 확인 후 허용
- 런처 아이콘: `assets/aki_mini_avatar.png`(512×512 RGBA 업스케일 공식 아키 초상)를 다크 네이비 배경 `#0A1624` + 원형 여백으로 `mipmap-{mdpi..xxxhdpi}`(ic_launcher/ic_launcher_round/ic_launcher_foreground)와 적응형 아이콘(`mipmap-anydpi-v26`)으로 생성 (`android/tools/generate_icons.py`)
- `.github/workflows/build-android-apk.yml`: `android-v*` 태그 push 또는 수동 실행(`workflow_dispatch`)으로 JDK 17 + Android SDK 35 + Gradle Wrapper 8.9 빌드 → 단위 테스트(5개) → `apksigner`/`aapt2`/`unzip` 검증 → SHA-256 → prerelease 발행 → 재다운로드 해시 일치 + `/releases/latest`(Windows) 불변 확인
- 단위 테스트 `AddressPolicyTest`: Tailscale/루프백/사설 LAN/HTTPS 허용, 공인 IP·외부 도메인 http·`0.0.0.0`·`@`·비허용 스킴·잘못된 포트 거부, 같은 출처 판정
- Windows 쪽 변경 0건 (`AkiAgent.exe` 빌드·`agent.update`·`web/`·`aki_agent/` 소스는 그대로)

## 한계 (솔직히)

- **서명**: 저장소에 공개된 debug 등급 키스토어(`android/signing/aki-remote-debug.keystore`, 비밀 아님)로 서명한 release APK입니다. 실기기 설치·같은 키로 덮어쓰기 업그레이드는 되지만, 공개 키이므로 서명 자체를 신뢰 근거로 삼지 말고 이 Releases의 SHA-256과 함께 쓰세요.
- **음성 인식**: Android WebView에는 Chrome의 Web Speech API 음성 인식 엔진이 없어, 웹 UI의 마이크 인식은 안내 문구로 대체될 수 있습니다. 텍스트 직접 입력은 그대로 동작하고, 앱은 `AUDIO_CAPTURE` 권한 요청을 지원합니다(HTTPS에서 가장 안정적).
- **PIN 세션 24시간 만료**: 만료(401)되면 `⚙` 설정에서 PIN을 다시 입력하거나 Bearer 토큰을 넣으세요.
- **평문 HTTP**: Tailscale 터널 또는 같은 Wi-Fi 사설 LAN 안의 `http://`입니다. 민감한 환경이면 `tailscale serve https`로 HTTPS를 씌우세요.
- **실기기 E2E 미실행**: 빌드·단위 테스트·APK 서명/배지/아이콘/권한 검증·실서버 API 계약 검증까지 자동 확인했고, 실제 폰에서의 설치·WebView 렌더·마이크 동작은 실기기 확인이 필요합니다.
