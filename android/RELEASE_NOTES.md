## 📱 PC 리모컨 Android v1.1.0 — 변경 내용

- 앱 이름·연결 화면 문구: `아키 리모컨` → **`PC 리모컨`** (`com.aki.remote` 패키지·서명 키·보안 정책 그대로 → 기존 v1.0.0 위에 덮어쓰기 업그레이드 가능)
- `versionName 1.1.0` / `versionCode 10100`
- 하단 4탭 탭바(PC 데크·에이전트·승인·설정)와 겹치지 않도록 우측 하단 플로팅 칩(`⟳`/`⚙`)을 탭바 위(`layout_marginBottom=76dp`)로 이동
- 웹 UI는 앱에 번들되지 않고 PC 서버의 `web/`를 그대로 불러옵니다 — `aki-agent v1.19.0` 서버와 함께 4탭 「PC 리모컨」(PC 데크: 시스템 요약·볼륨/미디어·화면 잠금/절전 확인창·버튼판, 에이전트 탭: 채팅·음성·실시간 화면 캡처·채팅 취소, 승인 탭: 승인·실행 로그·긴급 정지 확인창, 설정 탭: 모델 전환·Tailscale/토큰·버튼판 편집)이 표시됩니다.
- WebView 보안 설정·같은 출처 차단·SSL 오류 취소·토큰 localStorage 동기화·`RECORD_AUDIO` 런타임 권한·`AddressPolicy` 주소 허용 정책은 v1.0.0과 동일합니다.

## 한계 (솔직히)

- **실기기 E2E 미실행**: 이 환경에는 Android 에뮬레이터/실기기가 없어 로컬 Gradle 빌드·단위 테스트(`AddressPolicyTest` 5개)·`apksigner`/`aapt2` 배지·APK 구성 검증까지만 자동 확인했습니다. 실제 폰에서의 설치·WebView 렌더는 실기기 확인이 필요합니다.
- **서명**: 저장소에 공개된 debug 등급 키스토어(`android/signing/aki-remote-debug.keystore`, 비밀 아님)로 서명한 release APK입니다. SHA-256을 함께 확인하세요.
- **음성 인식**: Android WebView에는 Chrome의 Web Speech API 음성 인식 엔진이 없어 웹 UI의 마이크 인식은 안내 문구로 대체될 수 있습니다. 텍스트 직접 입력은 정상 동작합니다.
- **PIN 세션 24시간 만료**: 만료(401)되면 `⚙` 설정(설정 탭)에서 PIN을 다시 입력하거나 Bearer 토큰을 넣으세요.
- **평문 HTTP**: Tailscale 터널 또는 같은 Wi-Fi 사설 LAN 안의 `http://`입니다. 민감한 환경이면 `tailscale serve https`로 HTTPS를 씌우세요.
- **워크플로 파일**: `.github/workflows/build-android-apk.yml`은 GitHub App `workflows` 권한 제약으로 아직 저장소에 커밋되지 않았고, 이 APK는 같은 소스·같은 절차(JDK 17 + Android SDK 35 + Gradle 8.9, `testDebugUnitTest assembleRelease`)를 로컬에서 실행해 빌드·검증했습니다.
