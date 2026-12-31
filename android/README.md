# PC 리모컨 — Android 앱 (`com.aki.remote`, `android/`)

`aki-agent v1.19.0`의 「PC 리모컨」 웹 UI(`web/`, PC 데크·에이전트·승인·설정 4탭)를 **그대로** 감싸 설치형 APK로 제공하는 최소 의존성 Android WebView 앱입니다.
PC의 `aki_agent/remote_api.py`(Tailscale + 토큰/PIN 인증)에 연결해 PC 데크(볼륨·미디어·잠금·절전·버튼판·시스템 요약)·에이전트 대화·승인·설정을 폰 앱으로 씁니다. 앱은 웹 UI를 번들하지 않고 PC 서버의 최신 `web/`를 불러오므로, 서버를 v1.19.0으로 올리면 같은 APK에서도 4탭 UI가 바로 표시됩니다.
기존 Windows `AkiAgent.exe` 빌드·배포·자동 업데이트(`agent.update`)는 전혀 바꾸지 않습니다.

- 패키지명: `com.aki.remote` · 앱 이름: **PC 리모컨**
- 버전: `1.1.0` (versionCode 10100) · minSdk 26 (Android 8.0+) · targetSdk 34 · compileSdk 35
- v1.1.0: 앱 이름·연결 화면 문구를 「PC 리모컨」으로 변경, 하단 4탭 탭바와 겹치지 않도록 우하단 플로팅 칩을 탭바 위(76dp)로 이동. WebView 보안·토큰 동기화·마이크 권한 로직은 그대로.
- 권한: `INTERNET`, `ACCESS_NETWORK_STATE`, `RECORD_AUDIO`(음성 입력용, 런타임 허용)
- 외부 라이브러리 의존성 0개 (AndroidX 미사용, Java + 플랫폼 API만)
- 릴리스 자산: `aki-remote-android-vX.Y.Z.apk` + `.apk.sha256` (GitHub **prerelease** `android-vX.Y.Z`)

## 디렉터리 구조

```
android/
├─ settings.gradle · build.gradle · gradle.properties · gradlew · gradlew.bat · gradle/wrapper/
├─ signing/aki-remote-debug.keystore     # 공개 debug 등급 서명 키(비밀 아님)
├─ tools/generate_icons.py               # assets/aki_mini_avatar.png → mipmap 아이콘 생성기
└─ app/
   ├─ build.gradle
   ├─ proguard-rules.pro
   └─ src/
      ├─ main/AndroidManifest.xml
      ├─ main/java/com/aki/remote/
      │   ├─ MainActivity.java           # 연결 화면 · WebView 호스트 · 권한 · 뒤로가기
      │   ├─ AddressPolicy.java          # 주소 허용 정책 (순수 Java, 단위 테스트 대상)
      │   └─ RemoteApiClient.java        # POST /api/pair · GET /api/status 연결 확인
      ├─ main/res/
      │   ├─ layout/activity_main.xml    # 연결 화면 + WebView + 오류 화면 + 플로팅 칩
      │   ├─ values/{colors,strings,themes}.xml · values-v27/themes.xml
      │   ├─ drawable/*.xml              # 나전 다크 테마 배경/버튼 shape
      │   ├─ xml/network_security_config.xml · xml/data_extraction_rules.xml
      │   └─ mipmap-*/ic_launcher*.png · mipmap-anydpi-v26/ic_launcher*.xml (적응형 아이콘)
      └─ test/java/com/aki/remote/AddressPolicyTest.java   # JUnit 4 · 5개 테스트
```

CI: `.github/workflows/build-android-apk.yml`
- 트리거: `android-v*` 태그 push 또는 `workflow_dispatch`(입력 `version` 기본 `1.0.0`, `publish_release` 기본 true)
- JDK 17(Temurin) + Android SDK platform 35 / build-tools 35.0.0 + Gradle Wrapper 8.9 (AGP 8.7.3)
- `testDebugUnitTest assembleRelease` → `apksigner`/`aapt2 dump badging`/`unzip -l`/테스트 XML 검증 → SHA-256 →
  `softprops/action-gh-release@v2`로 **prerelease: true, make_latest: false** 발행 → `verify-release` 잡이 재다운로드 해시 일치와 `/releases/latest`(Windows) 불변을 확인

## 동작 흐름

1. **첫 실행 연결 화면** (나전 다크 테마 `#0A1624` + `#5CE1E6` 포인트)
   - `PC 주소` — 예: `http://100.x.y.z:8765` (스킴 생략 시 `http://` 자동 보정)
   - `토큰 또는 페어링 PIN` — 비밀번호 마스킹 + `보기/숨김` 토글
   - `연결하기`:
     - 주소를 `AddressPolicy.normalizeBaseUrl()`로 검증(허용 범위 밖이면 즉시 거부 + 안내)
     - 입력값이 **숫자 4~12자리**면 페어링 PIN으로 보고 `POST /api/pair` → 24시간 세션 토큰 발급
     - 그 외에는 Bearer 토큰으로 보고 `GET /api/status`로 토큰·주소·Host 허용 여부를 확인
     - 성공 시 `SharedPreferences("aki_remote", MODE_PRIVATE)`에 주소·토큰 저장 후 WebView 표시
   - 실패 시 서버 메시지(401/403/429/404/5xx)나 네트워크 오류를 한국어로 안내
2. **WebView 리모컨 화면**
   - `web/`의 `v1.15.1` 나전 홀로그램 리모컨 웹 UI를 그대로 로드(앱 내 번들 아님 — PC 서버가 서빙)
   - 페이지 로드 후 `localStorage["aki_remote_token_v1"]`(= `web/app.js`의 `STORAGE_KEY`)에 토큰을 주입하고,
     값이 다르면 한 번 새로고침해 웹 UI가 토큰이 들어간 상태로 시작하게 함(최대 3회)
   - 우측 하단 작은 **플로팅 칩**(`⟳` 새로고침 / `⚙` 설정)으로 언제든 주소·토큰 변경·재시도
   - 연결 오류·오프라인 시 `다시 시도` / `설정 바꾸기` 버튼이 있는 안내 화면
   - 뒤로가기: 설정 화면이면 저장된 화면으로 복귀, WebView 히스토리가 있으면 뒤로, 없으면 종료 확인
   - 상태바·내비게이션바·키보드 겹침 방지: API 30+ `setDecorFitsSystemWindows(false)` + `WindowInsets`(systemBars/displayCutout/ime) 패딩, API 26~29 테마 `statusBarColor/navigationBarColor = #0A1624`
3. **마이크 권한**: WebView `onPermissionRequest`에서 **같은 출처의 `AUDIO_CAPTURE`만** 허용하고, `RECORD_AUDIO` 런타임 권한을 요청합니다(거부 시 안내 토스트).

## 허용 주소 정책 (`AddressPolicy.java`)

| 스킴 | 허용 호스트 | 비고 |
|---|---|---|
| `https://` | 모든 호스트 (`0.0.0.0`, `::` 제외) | 시스템 CA만 신뢰, `onReceivedSslError`는 항상 `handler.cancel()` |
| `http://` | Tailscale IPv4 `100.64.0.0/10`, Tailscale IPv6 `fd7a:115c:a1e0::/48`, `*.ts.net` | MagicDNS 포함 |
| `http://` | `localhost`, `127.0.0.0/8`, `::1` | 루프백 |
| `http://` | `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, IPv6 `fc00::/7`, `fe80::/10` | 같은 Wi-Fi 사설 LAN (PC `remote_api.allow_lan=true` 필요) |
| 차단 | 공인 IP·외부 도메인 `http://`, `0.0.0.0`, `@`(userinfo), `http/https` 외 스킴, 선행 0 IPv4 | WebView 진입 자체를 막고 하위 요청도 403 |

- `network_security_config.xml`은 CIDR을 표현하지 못하므로 `cleartextTrafficPermitted="true"`로 두되, 실제 허용 판정은 위 `AddressPolicy`가 전담합니다.
- `WebViewClient.shouldInterceptRequest`가 모든 `http/https` 하위 요청에 `isAllowedUrl && isSameOrigin(baseUrl)`를 강제하고, 위반 시 빈 `403` 응답을 돌려줍니다. (웹 UI는 모두 같은 출처의 상대 경로만 사용)
- `shouldOverrideUrlLoading`은 같은 출처(PC 리모컨 서버) 밖으로의 이동을 차단합니다.

## WebView 보안 설정 (`MainActivity.ensureWebViewConfigured`)

- 켬: `setJavaScriptEnabled(true)` · `setDomStorageEnabled(true)`(localStorage 토큰) · `setMediaPlaybackRequiresUserGesture(false)`(응답 오디오 재생) · `SafeBrowsing`(API 26+)
- 끔: `allowFileAccess` · `allowContentAccess` · `allowFileAccessFromFileURLs` · `allowUniversalAccessFromFileURLs` · `MIXED_CONTENT_NEVER_ALLOW` · `geolocation` · `SaveFormData` · 팝업 새 창 · `addJavascriptInterface` 브리지 없음
- SSL 오류 무시(`handler.proceed()`) 코드 없음 — 항상 취소
- 토큰·PIN·주소는 앱 전용 `SharedPreferences(MODE_PRIVATE)`에만 저장하고 `allowBackup=false` + `data_extraction_rules.xml`로 클라우드 백업·기기 이전에서 제외. 로그·Intent·하드코딩 없음.

## 서명 · 키스토어 (솔직한 안내)

- `signing/aki-remote-debug.keystore`는 **저장소에 공개된 debug 등급 키스토어**입니다(비밀 아님: storepass/keypass `android`, alias `akiremote`, RSA 2048, 인증서 DN `CN=Aki Remote Debug, O=Aki Remote, C=KR`).
- 같은 키로 서명하면 CI에서 빌드가 재현되고, 다음 버전 APK를 **덮어쓰기 업그레이드**할 수 있습니다. 실기기 설치에 문제없습니다.
- 공개 키이므로 서명 자체를 신뢰의 근거로 삼지 마세요(누구나 같은 키로 APK를 만들 수 있음). 배포처는 이 저장소 Releases뿐이며 SHA-256을 함께 공개합니다.
- 운영 등급 비밀 키가 필요하면 CI 시크릿으로 `AKI_REMOTE_KEYSTORE_PATH`(파일 경로)·`AKI_REMOTE_KEYSTORE_PASS`·`AKI_REMOTE_KEY_ALIAS`·`AKI_REMOTE_KEY_PASS`를 주입하면 `app/build.gradle`이 그대로 사용합니다.

## 로컬 빌드 · 테스트

```bash
# 준비: JDK 17, Android SDK(platforms;android-35, build-tools;35.0.0), ANDROID_HOME 설정
cd android
./gradlew --no-daemon -PakiVersionName=1.0.0 -PakiVersionCode=1 testDebugUnitTest assembleRelease
# 산출물: app/build/outputs/apk/release/app-release.apk
```

- 단위 테스트: `AddressPolicyTest` (허용/거부 주소, 같은 출처 판정 — 5개 테스트)
- 아이콘 재생성: `python3 android/tools/generate_icons.py` (입력 `assets/aki_mini_avatar.png` 512×512 RGBA)

## GitHub Actions 사용법

```bash
gh workflow run build-android-apk.yml -R seabar18lom-alt/aki--Agent- --ref main -f version=1.0.0 -f publish_release=true
# 또는 태그 push: git tag android-v1.0.0 && git push origin android-v1.0.0
```

## 한계 (솔직히)

- **Web Speech API(음성 인식)**: Android WebView에는 Chrome의 `SpeechRecognition` 엔진이 기본 제공되지 않습니다(`webkitSpeechRecognition` undefined). 웹 UI는 이 경우 안내 문구를 띄우고 **텍스트 직접 입력은 그대로 동작**합니다. 앱은 `onPermissionRequest`로 `AUDIO_CAPTURE`(getUserMedia/WebRTC 마이크)를 런타임 권한과 함께 허용해 두었고, 마이크 캡처가 필요한 기능은 HTTPS(`tailscale serve`)에서 가장 안정적입니다.
- **PIN 세션 토큰 24시간 만료**: PIN으로 페어링한 세션 토큰은 `remote_api.py`의 `SESSION_TOKEN_TTL_SEC`(24h)이 지나면 401이 됩니다. 그때는 `⚙` 설정에서 PIN을 다시 입력하거나 Bearer 토큰을 넣으면 됩니다.
- **평문 HTTP 구간**: `http://100.x.y.z:8765`는 Tailscale(VPN) 터널 안의 평문 HTTP입니다. 같은 Wi-Fi 사설 LAN(`allow_lan=true`) HTTP는 그 네트워크 안에서 보호되지 않습니다. 민감한 환경이면 `tailscale serve https / http://127.0.0.1:8765`로 HTTPS를 씌우세요(앱은 `https://`도 허용).
- **실기기 E2E 미실행**: 이 환경에는 Android 에뮬레이터/실기기가 없어 정적 빌드·단위 테스트·APK 서명/배지 검증·실서버 API 계약(`POST /api/pair`, `GET /api/status`, Host 가드 403)까지만 자동 검증했습니다. 실제 폰에서의 설치·WebView 렌더·마이크 동작은 실기기 확인이 필요합니다.
- **웹 UI 번들 없음**: 앱은 PC 서버의 `web/`를 불러옵니다. PC가 꺼져 있거나 `remote_api`가 멈추면 오류 화면이 뜨고 `다시 시도`를 누르면 됩니다.
