# aki-agent v1.9.0 변경 사항 (2026-12-29)

하연님이 2026-12-29 23:04 KST에 **`aki-agent v1.9.0` (Playwright 브라우저 자동화 도구)** 진행을 승인(`"그래그래"`)해
**브라우저 도구(`browser.open`·`browser.extract`·`browser.links`·`browser.screenshot`·`browser.click`·`browser.type`)** 를 구현했습니다.
`v1.2.0` **보이스 전용 규칙은 그대로 유지**합니다 — 텍스트 대화창과 `대화창 열기` 버튼은 부활하지 않았습니다.
오픈울트론 원본 코드는 복사하지 않은 자체 클린 구현이며, **`requirements.txt`에 `playwright`를 넣지 않고 선택적 어댑터(`importlib`)로만 연결**합니다.

## 1) 브라우저 드라이버 추상화 — `aki_agent/browser_tools.py`

- **`BrowserDriver` Protocol**(덕 타이핑): `open`·`extract`·`links`·`screenshot`·`click`·`type`·`inspect_field`·`close`·`supports_interaction`.
- **`PlaywrightBrowserDriver`** (선택적 어댑터):
  - `playwright.sync_api`를 모듈 import 시점이 아니라 **첫 실제 사용 때 `importlib.import_module`로 지연 import**합니다.
  - Chromium은 첫 페이지 동작 때 **지연 기동**(헤드리스 기본, `tools.browser_headless`), `browser_timeout_sec`(기본 20초)를
    기본 타임아웃으로 사용하고, `close()`는 페이지→컨텍스트→브라우저→Playwright 순으로 예외를 삼키며 안전하게 정리합니다.
  - Playwright sync API는 스레드 안전이 아니므로(특히 `ToolRegistry`는 핸들러를 매번 새 스레드에서 실행)
    **전용 워커 스레드 1개**에서 모든 Playwright 호출을 직렬 실행합니다.
  - `context.route("**/*")`로 리다이렉트·하위 요청 URL까지 매번 SSRF 가드를 통과한 요청만 계속 보내고(`route.continue_()`),
    차단 대상이면 `route.abort("blockedbyclient")` + `BrowserSecurityError`로 알립니다.
- **`StdlibReadOnlyDriver`** (폴백 — Playwright 미설치 시):
  - `urllib` + `html.parser`만으로 `browser.open`·`browser.extract`·`browser.links`를 읽기 전용 수행합니다.
    제목(`<title>`)·본문 텍스트(`script`·`style`·`noscript`·`template`·`svg` 제외, 블록 태그 줄바꿈)·링크(`<a href>`, 상대경로 절대화,
    `javascript:`·`mailto:` 등 제외)를 추출합니다.
  - 상한: 원문(HTML) **최대 16KB**, 본문 텍스트 **최대 8000자**, 링크 **최대 50개**, 리다이렉트 최대 5회.
  - `browser.click`·`browser.type`·`browser.screenshot`은 Playwright가 필요하다는 명확한 한국어 안내
    (`{"ok": False, "status": "playwright_required", "message": "... Playwright ..."}`)를 돌려줍니다.
  - 환경 프록시(`ProxyHandler({})`)를 끄고 우리 `SafeRedirectHandler`만 붙입니다.
- **`FakeBrowserDriver`**: 테스트·주입용 인메모리 드라이버(페이지·링크·스크린샷 바이트·요소 속성·호출 기록).
- 드라이버 선택: `create_default_browser_driver()`가 `playwright_available()`(`importlib.util.find_spec`)로
  설치 여부만 싸게 확인해 Playwright 드라이버 또는 표준 라이브러리 폴백을 고릅니다(브라우저 기동 없음).

## 2) SSRF · 보안 가드 (전부 필수, 실패 폐쇄)

- **스킴 제한**: `http`·`https`만 허용하고 `file:`·`javascript:`·`data:`·`ftp:`·스킴 없는 주소는 즉시 차단(`BrowserSecurityError`).
  URL 안의 제어문자·백슬래시·`user:pass@` 사용자 정보·잘못된 포트·IPv6 영역(`%`)도 차단합니다.
- **로컬·사설·메타데이터 IP 차단**: `localhost`·`*.localhost`, `127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`,
  `192.168.0.0/16`, `169.254.0.0/16`(클라우드 메타데이터), `::1`, `fc00::/7`, `fe80::/10`에 더해
  `0.0.0.0/8`, `100.64.0.0/10`(CGNAT), `224.0.0.0/4`, `240.0.0.0/4`, `::/128`, `ff00::/8`, NAT64 `64:ff9b::/96`,
  IPv4-mapped IPv6(`::ffff:127.0.0.1` 등)까지 차단합니다.
- **DNS 해석 검사(주입 가능 resolver)**: 호스트 이름은 `UrlGuard(resolver=...)`가 해석한 **모든** IP를 검사해
  하나라도 비공개면 거부하고, 해석 실패·빈 결과·IP 파싱 실패도 거부합니다(실패 폐쇄). 테스트는
  `UrlGuard(resolver=lambda host, port: [...])`로 네트워크 없이 검증합니다.
- **리다이렉트 재검증**: 표준 폴백은 `SafeRedirectHandler.redirect_request()`가 `urljoin`한 매 hop 대상을
  `UrlGuard.validate()`로 다시 검사하고(실패 시 요청 전 예외), Playwright 드라이버는 `context.route("**/*")`로
  리다이렉트·하위 요청을 매번 검사합니다. 컨트롤러도 드라이버가 보고한 `redirects`·최종 `url`을 한 번 더 검증합니다.
- **민감 필드 입력 차단(승인으로도 불가)**: `browser.type`은
  - 선택자 문자열(`input[type=password]`, `#password`, `input[name=card_number]`, `[autocomplete=cc-number]` 등)과
  - 드라이버가 읽은 요소 속성(`type`·`name`·`id`·`placeholder`·`autocomplete`·`aria-label`·`label`·`is_password`)을
  - `password`/`passwd`/`passcode`/`pwd`/`pw`/`pass`, `pin`, `cvc`/`cvv`/`csc`/`security code`, `card`/`credit card`/`cc-num`,
    `otp`/`totp`/`one-time-code`/`verification code`, `secret`/`api_key`/`access_token`, `ssn`/`rrn`/`resident number`,
    `account number`, 그리고 `비밀번호`·`비번`·`패스워드`·`PIN번호`·`CVC`·`카드번호`·`신용카드`·`인증번호`·`보안코드`·`일회용`·`주민번호`·`계좌번호`·`비밀키`
    패턴으로 판정해 `SensitiveFieldError`로 차단합니다.
  - 판정은 승인 대기 등록 때뿐 아니라 **승인 후 실행 직전(`handle_type`·`execute_approved`)에도 다시** 수행합니다.
  - Playwright 드라이버의 `type()` 자체도 입력 전 `inspect_field()` 결과를 다시 검사해 이중으로 막습니다(실패 폐쇄).
- **응답·출력 상한**: 원문 16KB(`DEFAULT_MAX_BYTES`), 본문 8000자(`HARD_MAX_CHARS`), 링크 50개(`HARD_MAX_LINKS`),
  `browser.open` 미리보기 400자, 입력 글자 2000자·선택자 200자 상한. 스크린샷은 `outputs/browser/` 안에만 저장하며
  파일 이름은 영문·숫자·`._-`만 허용하고 `..`·경로 구분자로 빠져나갈 수 없습니다.

## 3) `ToolRegistry` · `RiskPolicy` 등록 & `tool_loop` 배선

- 읽기 전용(`read_only`, 자동 허용): `browser.open`, `browser.extract`, `browser.links`, `browser.screenshot`.
- 변경 동작(`high_risk`, `requires_approval=True`): `browser.click`, `browser.type`.
  - `ToolRegistry.invoke()`는 `PolicyDecision(action="require_approval")`으로 **자동 실행 0건**,
    `ApprovalQueue`(`pending_actions.json`)에 `tool_call` 대기 항목을 만들고 한국어 승인 안내를 돌려줍니다.
  - 승인 후에는 `BrowserController.execute_approved(approval_queue, action_id)` 또는 `registry.run_approved(name, args)`로만 실행합니다.
    `execute_approved`는 승인 항목의 `tool`이 `browser.click`/`browser.type`인지 확인하고, 실행 직전 선택자·민감 필드를 다시 검사합니다.
    승인되지 않은 항목·다른 도구 항목은 거부합니다.
- `build_assistant_tool_registry`가 `browser.*` 6종을 자동 등록합니다(`tools.browser_enabled=false`면 미등록, `tools.disabled`로 개별 비활성 가능).
- **`AppearanceBridge` 연동**: 브라우저 도구가 동작하는 동안 `base="working"`(durationMs 0), 끝나면 `base="idle"`(4000ms)를 발행합니다.
  `TrayController._default_brain`이 기존 `appearance_bridge`를 컨트롤러에 넘기고, `TrayController.shutdown()`이 `close_browser_controller()`로 정리합니다.
- `tool_loop`은 기존 경로 그대로: LLM이 `browser.open`→`browser.extract`를 호출하면 결과 JSON이 다시 LLM에 먹여져 한국어 요약 답변이 됩니다.
  `browser.click`/`browser.type`은 `approval_required`에서 루프를 멈추고 승인 번호 포함 한국어 안내를 반환합니다.
- `browser.type`의 입력값(`text`)은 도구 추적(`_safe_arguments_for_trace`)과 FakeBrowserDriver 호출 기록에서 `***`로 마스킹됩니다.

## 4) 설정 · 버전 · 패키징 · 테스트 · 한계

- 버전: `aki_agent/__init__.py` `__version__ = "1.9.0"`, `config/agent.example.json` `version: "1.9.0"`.
- 새 설정 키(기존 `agent.json`은 병합 로드로 기본값 적용):
  - `tools.browser_enabled`: 기본 `true` — `false`면 `browser.*` 도구를 등록하지 않음
  - `tools.browser_headless`: 기본 `true` — Playwright Chromium 헤드리스 여부
  - `tools.browser_timeout_sec`: 기본 `20` (1~120)
  - `config.validate_config`가 `browser_enabled`(bool)·`browser_headless`(bool)·`browser_timeout_sec`(1~120 숫자)를 검증합니다.
- `AkiAgent.spec` hiddenimports에 `aki_agent.browser_tools` 추가. **`requirements.txt` 변경 없음 — `playwright`를 필수 의존성에 넣지 않음**(선택적 어댑터).
- 수정/추가 파일:
  - 신규: `aki_agent/browser_tools.py`, `CHANGELOG_v1.9.0.md`, `tests/test_v190_browser_tools.py`
  - 수정: `aki_agent/tool_loop.py`, `aki_agent/tray_app.py`, `aki_agent/config.py`, `aki_agent/__init__.py`,
    `config/agent.example.json`, `AkiAgent.spec`, `README.md`, 기존 버전 계약 테스트들(1.9.0으로 갱신)
- 신규 테스트 `tests/test_v190_browser_tools.py`:
  - 버전/문서/예시 설정/스펙 계약(1.9.0) + `v1.2.0` 보이스 전용 회귀 없음 + `requirements.txt`에 playwright 없음
  - URL 스킴 차단(`file:`·`javascript:`·`data:`·`ftp:`·스킴 없음), SSRF 사설/로컬/메타데이터 IP(`127.0.0.1`·`10.x`·`172.16.x`·
    `192.168.x`·`169.254.169.254`·`::1`·`fc00::`·`fe80::`), DNS 해석 결과 비공개·혼합·해석 실패 차단
  - 리다이렉트 SSRF 재검증(`SafeRedirectHandler` 직접 검사 + 폴백 드라이버 경유 + Fake 드라이버 `redirects` 검증)
  - `StdlibReadOnlyDriver` HTML 제목·본문·링크 추출, 원문 16KB·텍스트 8000자·링크 50개 상한, 비텍스트 응답 처리,
    Playwright 미설치 시 드라이버 선택과 `playwright_required` 안내
  - `FakeBrowserDriver`로 `open`→`extract`→`links`→`screenshot` 정상 동작(`outputs/browser/` 저장) + AppearanceBridge `working`→`idle`
  - `browser.click`/`browser.type` 자동 실행 0건(`approval_required`) + 승인 후 `execute_approved` 실행 + 승인 전·다른 도구 항목 거부
  - `browser.type` 비밀번호·민감 필드(selector 정적 검사, `type="password"`, `name`, `placeholder`, `label`, `autocomplete`) 승인 후에도 무조건 차단
  - `tool_loop` 종단(LLM이 `browser.open`→`browser.extract` 호출 후 한국어 요약 답변, `browser.click`은 승인 대기 안내로 중단)
  - `TrayController._default_brain`이 브라우저 도구와 컨트롤러를 연결하는지 확인
- **임시/한계 공개**:
  1. 표준 라이브러리 폴백은 URL 검증(DNS 해석)과 실제 `urllib` 연결 사이에 DNS가 바뀌는 **DNS 리바인딩(TOCTOU)** 을 완전히 막지 못합니다.
     검증 결과의 모든 IP가 공개 IP인지 확인하고 리다이렉트를 매 hop 재검증하지만, 연결 시점의 재해석까지 고정하지는 않습니다.
     Playwright 드라이버도 `context.route`로 매 요청을 검사하지만 같은 한계가 남습니다.
  2. 실제 웹페이지 대상 Playwright 브라우저 기동·클릭·입력·스크린샷과 Windows 실기기 동작은 자동 테스트(Linux·모의 드라이버)로 검증할 수 없어
     실기기 확인이 필요합니다. Windows CI에는 playwright가 설치되지 않으므로(requirements.txt 미포함) CI에서는 `StdlibReadOnlyDriver` 경로만 실행됩니다.
  3. Playwright 설치는 선택 사항입니다: `pip install playwright` 후 `playwright install chromium`을 실행해야 `browser.click`·`browser.type`·
     `browser.screenshot`이 동작하며, Chromium 바이너리가 없으면 기동 오류를 한국어 안내로 돌려줍니다.
  4. `browser.click`/`browser.type` 승인 후 실행은 기존 v1.6.0 `ApprovalQueue`(`pending_actions.json`) 수준이며, 트레이에 별도 브라우저 승인 버튼 UI는 추가하지 않았습니다.
  5. 표준 라이브러리 폴백의 `browser.extract`는 CSS 선택자(`selector`)를 지원하지 않고(Playwright에서만 지원) 페이지 전체 본문을 돌려줍니다.
  6. `browser.type`은 줄바꿈·제어문자가 들어간 글자를 차단합니다(폼 제출 오입력 방지, 실패 폐쇄).
