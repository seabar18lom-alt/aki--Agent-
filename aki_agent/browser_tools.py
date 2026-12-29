"""aki-agent v1.9.0 — Playwright 기반 브라우저 자동화 도구(`browser.*`).

무엇
- `browser.open`(읽기 전용): 웹페이지를 연다. `http://`·`https://`만 허용하고 로컬·사설·메타데이터
  주소(SSRF)는 매 요청·매 리다이렉트 hop마다 실패 폐쇄로 차단한다.
- `browser.extract`(읽기 전용): 현재 페이지의 제목과 본문 텍스트를 읽는다(최대 8000자).
- `browser.links`(읽기 전용): 현재 페이지의 링크 목록(`text`, `url`)을 최대 50개 돌려준다.
- `browser.screenshot`(읽기 전용): 현재 페이지 스크린샷을 `outputs/browser/`에 저장한다(Playwright 필요).
- `browser.click`(고위험·승인 필수): CSS 선택자의 요소를 클릭한다. `RiskPolicy`·`ApprovalQueue`
  승인 후에만 `BrowserController.execute_approved()` 또는 `registry.run_approved()`로 실행된다(자동 실행 0건).
- `browser.type`(고위험·승인 필수): 요소에 글자를 입력한다. 비밀번호·PIN·CVC·카드·OTP·주민번호·계좌번호·
  시크릿 같은 민감 필드(`type="password"` 또는 name/label/placeholder/autocomplete/aria-label/selector에
  민감 키워드)는 **승인으로도 무조건 차단**한다.

드라이버 (`BrowserDriver` 인터페이스)
- `ObscuraBrowserDriver`(v1.12.0): `aki_agent/obscura_driver.py`의 초경량 Obscura v0.3.0 CLI 어댑터.
  `tools.browser_backend`가 `auto`(기본)이면 Obscura → Playwright → 표준 라이브러리 순으로 선택한다.
  `browser.status`로 활성 백엔드·경로·버전을 확인할 수 있다.
- `PlaywrightBrowserDriver`: `playwright.sync_api`가 설치돼 있으면 선택적 어댑터(importlib 지연 import)로
  사용한다. 브라우저는 처음 실제 동작 때 지연 기동하고, 모든 Playwright 호출은 전용 워커 스레드 1개에서
  직렬 실행해 sync API의 스레드 안전 제약을 지킨다. 헤드리스 기본, 타임아웃, 안전한 `close()`.
  `context.route("**/*")`로 리다이렉트·하위 요청 URL도 매번 SSRF 검사한다.
- `StdlibReadOnlyDriver`(폴백): Playwright 미설치 시 `urllib` + `html.parser`만으로 `browser.open`/
  `browser.extract`/`browser.links`를 읽기 전용 수행한다(제목·본문 텍스트·링크 추출, 원문 16KB·텍스트 8000자·
  링크 50개 상한). 커스텀 리다이렉트 핸들러가 3xx 이동 대상도 hop마다 같은 SSRF 검사로 재검증한다.
  `browser.click`/`browser.type`/`browser.screenshot`은 Playwright가 필요하다는 명확한 한국어 안내
  (`status="playwright_required"`)를 돌려준다.
- `FakeBrowserDriver`: 테스트·주입용 인메모리 드라이버.

보안 가드(전부 필수 · 실패 폐쇄)
- 스킴은 `http`/`https`만. `file:`·`javascript:`·`data:`·`ftp:`·스킴 없는 주소는 즉시 차단.
- `localhost`·`*.localhost`, `127.0.0.0/8`·`10.0.0.0/8`·`172.16.0.0/12`·`192.168.0.0/16`·
  `169.254.0.0/16`·`::1`·`fc00::/7`·`fe80::/10` 외 멀티캐스트/예약/CGNAT/비공개·비글로벌 IP,
  IPv4-mapped IPv6(`::ffff:127.0.0.1`)까지 차단. DNS 해석 결과가 하나라도 비공개면 거부하고,
  해석 실패도 거부한다(주입 가능 resolver로 테스트).
- 리다이렉트 3xx는 매 hop마다 동일한 SSRF 검사를 다시 통과해야 한다(최대 5회).
- `browser.type`의 민감 필드 차단은 승인 이후에도 다시 검사한다(실패 폐쇄).

무거운 외부 패키지를 requirements.txt에 추가하지 않는다 — Playwright는 선택적 어댑터(importlib)이며,
없으면 표준 라이브러리 읽기 전용 폴백으로 동작한다. v1.2.0 보이스 전용 규칙(텍스트 대화창 금지)과 무관하다.
"""

from __future__ import annotations

import importlib
import importlib.util
import ipaddress
import math
import queue
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from aki_agent.tool_registry import RISK_HIGH_RISK, RISK_READ_ONLY, ToolRegistry

# --------------------------------------------------------------------------- 상수

BROWSER_OPEN_TOOL_NAME = "browser.open"
BROWSER_EXTRACT_TOOL_NAME = "browser.extract"
BROWSER_LINKS_TOOL_NAME = "browser.links"
BROWSER_SCREENSHOT_TOOL_NAME = "browser.screenshot"
BROWSER_CLICK_TOOL_NAME = "browser.click"
BROWSER_TYPE_TOOL_NAME = "browser.type"
BROWSER_STATUS_TOOL_NAME = "browser.status"

BROWSER_READ_TOOL_NAMES: tuple[str, ...] = (
    BROWSER_OPEN_TOOL_NAME,
    BROWSER_EXTRACT_TOOL_NAME,
    BROWSER_LINKS_TOOL_NAME,
    BROWSER_SCREENSHOT_TOOL_NAME,
    BROWSER_STATUS_TOOL_NAME,
)
BROWSER_APPROVAL_TOOL_NAMES: tuple[str, ...] = (
    BROWSER_CLICK_TOOL_NAME,
    BROWSER_TYPE_TOOL_NAME,
)
BROWSER_TOOL_NAMES: tuple[str, ...] = BROWSER_READ_TOOL_NAMES + BROWSER_APPROVAL_TOOL_NAMES

DEFAULT_BROWSER_TIMEOUT_SEC = 20.0
MIN_BROWSER_TIMEOUT_SEC = 1.0
MAX_BROWSER_TIMEOUT_SEC = 120.0

DEFAULT_MAX_BYTES = 16 * 1024  # 원문(HTML) 최대 16KB
DEFAULT_MAX_CHARS = 8000  # 본문 텍스트 최대 8000자
HARD_MAX_CHARS = 8000
DEFAULT_MAX_LINKS = 50
HARD_MAX_LINKS = 50
MAX_REDIRECTS = 5
MAX_URL_LENGTH = 2048
MAX_SELECTOR_CHARS = 200
MAX_TYPE_TEXT_CHARS = 2000
OPEN_PREVIEW_CHARS = 400
HARD_MAX_ANCHORS = 500
LINK_TEXT_MAX_CHARS = 200

ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})

# 로컬·사설·메타데이터 등 절대 열면 안 되는 대역(브리프 명시 목록 포함)
_BLOCKED_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "0.0.0.0/8",
        "100.64.0.0/10",  # CGNAT
        "224.0.0.0/4",  # 멀티캐스트
        "240.0.0.0/4",  # 예약
        "255.255.255.255/32",
        "::1/128",
        "::/128",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
        "64:ff9b::/96",  # NAT64 well-known prefix
    )
)

_NAT64_NET = ipaddress.ip_network("64:ff9b::/96")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_WS_RE = re.compile(r"[ \t\r\f\v\u00a0]+")
_MULTI_NL_RE = re.compile(r"\n\s*\n+")


# --------------------------------------------------------------------------- 예외


class BrowserError(RuntimeError):
    """브라우저 도구 공통 오류."""


class BrowserSecurityError(PermissionError):
    """URL 스킴·SSRF·민감 필드 등 보안 정책으로 차단했을 때(실패 폐쇄)."""


class SensitiveFieldError(BrowserSecurityError):
    """비밀번호·PIN·CVC·카드·OTP·주민번호 등 민감 필드 입력 차단."""


class BrowserStateError(BrowserError):
    """페이지를 열지 않은 상태에서 extract/links 등을 호출했을 때."""


class BrowserUnavailableError(BrowserError):
    """Playwright 미설치·브라우저 기동 실패 등으로 기능을 쓸 수 없을 때."""


# --------------------------------------------------------------------------- 유틸


def clamp_timeout(value: Any, default: float = DEFAULT_BROWSER_TIMEOUT_SEC) -> float:
    """타임아웃(초)을 1~120 사이 유한한 숫자로 클램프한다."""
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        num = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(num):
        return float(default)
    return max(MIN_BROWSER_TIMEOUT_SEC, min(MAX_BROWSER_TIMEOUT_SEC, num))


def clamp_chars(value: Any, default: int = DEFAULT_MAX_CHARS) -> int:
    """본문 텍스트 상한(글자 수)을 1~8000으로 클램프한다."""
    if value is None or isinstance(value, bool):
        return int(default)
    try:
        num = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return int(default)
    return max(1, min(HARD_MAX_CHARS, num))


def clamp_links(value: Any, default: int = DEFAULT_MAX_LINKS) -> int:
    """링크 상한을 1~50으로 클램프한다."""
    if value is None or isinstance(value, bool):
        return int(default)
    try:
        num = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return int(default)
    return max(1, min(HARD_MAX_LINKS, num))


def _collapse_whitespace(text: Any) -> str:
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = _WS_RE.sub(" ", s)
    lines = [ln.strip() for ln in s.split("\n")]
    s = "\n".join(lines)
    s = _MULTI_NL_RE.sub("\n\n", s)
    return s.strip()


def validate_selector(selector: Any) -> str:
    """CSS 선택자를 검증한다(빈 값·제어문자·과도한 길이 차단)."""
    if not isinstance(selector, str):
        raise BrowserError("선택자(selector)는 문자열이어야 해요.")
    sel = selector.strip()
    if not sel:
        raise BrowserError("선택자(selector)가 비어 있어요.")
    if len(sel) > MAX_SELECTOR_CHARS:
        raise BrowserError(f"선택자(selector)가 너무 길어요(최대 {MAX_SELECTOR_CHARS}자).")
    if _CONTROL_CHARS_RE.search(sel):
        raise BrowserError("선택자(selector)에 허용되지 않는 제어 문자가 들어 있어 차단했어요.")
    return sel


# --------------------------------------------------------------------------- 민감 필드 패턴

# pilot_loop의 민감 필드 규칙과 같은 취지(자체 정의, 표준 라이브러리만).
# 주의: user_password·card_number·apiKey 같은 식별자는 잡되 spinner/shipping/discard 같은 일반 단어는
# 오탐하지 않도록 [A-Za-z0-9] 경계를 쓴다.
_SENSITIVE_ASCII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("password", re.compile(r"(?:password|passwd|passcode|pwd)", re.IGNORECASE)),
    ("pw", re.compile(r"(?<![A-Za-z0-9])(?:pw|pass)(?![A-Za-z0-9])", re.IGNORECASE)),
    (
        "pin",
        re.compile(r"(?<![A-Za-z0-9])(?:pin|pincode|pin[_\- ]?(?:number|no|code))(?![A-Za-z0-9])", re.IGNORECASE),
    ),
    ("cvc", re.compile(r"(?:cvc|cvv|csc|security[_\- ]?code)", re.IGNORECASE)),
    (
        "card",
        re.compile(
            r"(?<![A-Za-z0-9])(?:card(?:\s*(?:number|no|num))?|credit\s*card|debit\s*card"
            r"|cc[_\- ]?(?:num|number|exp|csc|cvv))(?![A-Za-z0-9])",
            re.IGNORECASE,
        ),
    ),
    (
        "otp",
        re.compile(
            r"(?:otp|totp|one[_\- ]?time[_\- ]?(?:code|password)|verification[_\- ]?code|auth[_\- ]?code|2fa|mfa)",
            re.IGNORECASE,
        ),
    ),
    (
        "secret",
        re.compile(
            r"(?:api[_\- ]?key|apikey|secret|access[_\- ]?token|private[_\- ]?key|auth[_\- ]?token)",
            re.IGNORECASE,
        ),
    ),
    (
        "resident",
        re.compile(
            r"(?<![A-Za-z0-9])(?:ssn|rrn|resident[_\- ]?(?:registration)?[_\- ]?(?:number|no|id)"
            r"|social[_\- ]?security)(?![A-Za-z0-9])",
            re.IGNORECASE,
        ),
    ),
    (
        "account",
        re.compile(
            r"(?<![A-Za-z0-9])(?:account[_\- ]?(?:number|no|num)|bank[_\- ]?account|acct[_\- ]?(?:number|no))(?![A-Za-z0-9])",
            re.IGNORECASE,
        ),
    ),
)

_SENSITIVE_KO_PATTERN = re.compile(
    r"비밀\s*번호|패스\s*워드|비번|주민\s*(?:등록\s*)?번호|카드\s*번호|신용\s*카드|카드"
    r"|인증\s*(?:번호|코드)|보안\s*코드|일회용|핀\s*번호|핀번호|계좌\s*번호|비밀\s*키"
)

_SENSITIVE_FIELD_KEYS: tuple[str, ...] = (
    "type",
    "name",
    "id",
    "placeholder",
    "autocomplete",
    "aria_label",
    "ariaLabel",
    "label",
    "label_text",
    "hint",
    "title",
    "is_password",
)


def sensitive_match(text: Any) -> str:
    """문자열이 민감 필드 패턴에 걸리면 매칭 이름을, 아니면 빈 문자열을 돌려준다."""
    s = str(text or "")
    if not s.strip():
        return ""
    ko = _SENSITIVE_KO_PATTERN.search(s)
    if ko:
        return f"ko:{ko.group(0)}"
    for name, pat in _SENSITIVE_ASCII_PATTERNS:
        if pat.search(s):
            return f"ascii:{name}"
    return ""


def is_sensitive_text(text: Any) -> bool:
    return bool(sensitive_match(text))


def sensitive_field_hit(attrs: Mapping[str, Any] | None) -> str:
    """요소 속성 dict(type·name·id·placeholder·autocomplete·aria-label·label 등)에서 민감 필드 여부를 판정한다."""
    if not isinstance(attrs, Mapping):
        return ""
    flag = attrs.get("is_password")
    if flag is True or str(flag).strip().lower() in ("1", "true", "yes"):
        return "is_password"
    for key in _SENSITIVE_FIELD_KEYS:
        if key == "is_password" or key not in attrs:
            continue
        val = attrs.get(key)
        if val is None:
            continue
        if isinstance(val, (list, tuple)):
            val = " ".join(str(v) for v in val)
        hit = sensitive_match(str(val))
        if hit:
            return f"{key}:{hit}"
    return ""


# --------------------------------------------------------------------------- SSRF · URL 가드


def default_resolver(host: str, port: int) -> list[str]:
    """호스트를 DNS로 해석해 IP 문자열 목록을 돌려준다(주입 가능)."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    out: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        addr = str(sockaddr[0] or "").split("%", 1)[0]
        if addr and addr not in out:
            out.append(addr)
    return out


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """로컬·사설·메타데이터·멀티캐스트 등 공개 인터넷으로 보면 안 되는 IP인지 판정한다(실패 폐쇄)."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_blocked_ip(ip.ipv4_mapped)
        if ip in _NAT64_NET:
            return is_blocked_ip(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    if not ip.is_global:
        return True
    for net in _BLOCKED_NETWORKS:
        if ip.version == net.version and ip in net:
            return True
    return False


def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(str(value).strip().strip("[]"))
    except ValueError:
        return None


class UrlGuard:
    """URL 스킴·로컬/사설/메타데이터 IP·DNS 해석 결과를 검사하는 SSRF 가드.

    `resolver(host, port) -> list[str]`를 주입해 테스트에서 네트워크 없이 검증할 수 있다.
    해석 실패·빈 결과·IP 파싱 실패는 모두 `BrowserSecurityError`로 차단한다(실패 폐쇄).
    """

    def __init__(
        self,
        resolver: Callable[[str, int], Sequence[str]] | None = None,
        *,
        allowed_schemes: Sequence[str] = tuple(ALLOWED_URL_SCHEMES),
        max_url_length: int = MAX_URL_LENGTH,
    ) -> None:
        self._resolver = resolver or default_resolver
        self.allowed_schemes = frozenset(str(s).lower() for s in allowed_schemes)
        self.max_url_length = int(max_url_length)

    def validate(self, url: Any) -> str:
        """URL을 검사하고 정규화된 URL 문자열을 돌려준다. 차단 시 BrowserSecurityError."""
        if not isinstance(url, str):
            raise BrowserSecurityError("URL은 문자열이어야 해요.")
        raw = url.strip()
        if not raw:
            raise BrowserSecurityError("URL이 비어 있어요.")
        if len(raw) > self.max_url_length:
            raise BrowserSecurityError(f"URL이 너무 길어요(최대 {self.max_url_length}자).")
        if _CONTROL_CHARS_RE.search(raw):
            raise BrowserSecurityError("URL에 허용되지 않는 제어 문자(줄바꿈 등)가 들어 있어 차단했어요.")

        try:
            parts = urllib.parse.urlsplit(raw)
        except ValueError as exc:
            raise BrowserSecurityError(f"URL 형식을 해석할 수 없어요: {exc}") from exc

        scheme = str(parts.scheme or "").lower()
        if scheme not in self.allowed_schemes:
            shown = scheme or "(없음)"
            raise BrowserSecurityError(
                f"허용되지 않은 URL 스킴이라 차단했어요({shown}). http:// 또는 https:// 주소만 열 수 있어요."
            )
        if "\\" in (parts.netloc or ""):
            raise BrowserSecurityError("URL 호스트에 허용되지 않는 문자(\\)가 있어 차단했어요.")
        if parts.username is not None or parts.password is not None:
            raise BrowserSecurityError("URL에 사용자 정보(user:pass@)가 들어간 주소는 열지 않아요.")

        try:
            host = parts.hostname
            port = parts.port
        except ValueError as exc:
            raise BrowserSecurityError(f"URL 호스트·포트가 올바르지 않아요: {exc}") from exc
        if not host:
            raise BrowserSecurityError("URL에 호스트가 없어요.")
        host = host.strip().lower().rstrip(".")
        if not host:
            raise BrowserSecurityError("URL에 호스트가 없어요.")
        if "%" in host:
            raise BrowserSecurityError("IPv6 영역(zone)이 붙은 주소는 차단돼요.")
        if host == "localhost" or host.endswith(".localhost"):
            raise BrowserSecurityError(f"로컬 주소(localhost)는 차단됩니다: {host}")

        ip = _parse_ip(host)
        if ip is not None:
            if is_blocked_ip(ip):
                raise BrowserSecurityError(f"로컬·사설·메타데이터 주소({ip})는 차단됩니다: {host}")
        else:
            try:
                host_ascii = host.encode("idna").decode("ascii")
            except UnicodeError as exc:
                raise BrowserSecurityError(f"호스트 이름을 해석할 수 없어 차단했어요: {host}") from exc
            effective_port = port if port is not None else (443 if scheme == "https" else 80)
            try:
                addresses = list(self._resolver(host_ascii, int(effective_port)) or [])
            except BrowserSecurityError:
                raise
            except Exception as exc:  # noqa: BLE001 - 해석 실패는 실패 폐쇄
                raise BrowserSecurityError(
                    f"호스트를 확인할 수 없어 안전하게 차단했어요({host_ascii}): {type(exc).__name__}: {exc}"
                ) from exc
            if not addresses:
                raise BrowserSecurityError(f"호스트의 DNS 결과가 비어 있어 안전하게 차단했어요: {host_ascii}")
            for addr in addresses:
                parsed = _parse_ip(str(addr))
                if parsed is None:
                    raise BrowserSecurityError(f"DNS 결과를 IP로 해석할 수 없어 안전하게 차단했어요: {addr}")
                if is_blocked_ip(parsed):
                    raise BrowserSecurityError(
                        f"DNS 결과에 로컬·사설·메타데이터 주소({parsed})가 있어 차단했어요: {host_ascii}"
                    )
            host = host_ascii

        host_part = f"[{host}]" if ":" in host else host
        netloc = f"{host_part}:{port}" if port is not None else host_part
        path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = urllib.parse.quote(parts.query, safe="=&%:@!$'()*+,;/?-._~")
        return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


# --------------------------------------------------------------------------- HTML 파싱(표준 라이브러리)

_BLOCK_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "div",
        "br",
        "hr",
        "li",
        "ul",
        "ol",
        "tr",
        "td",
        "th",
        "table",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "header",
        "footer",
        "nav",
        "main",
        "aside",
        "blockquote",
        "pre",
        "dt",
        "dd",
        "form",
        "fieldset",
    }
)
# <head>는 통째로 건너뛰되 <title>만 따로 수집한다. <head> 안의 title을 위해 별도 처리.
_SKIP_TAGS_NO_HEAD: frozenset[str] = frozenset({"script", "style", "noscript", "template", "svg"})
_HTML_LIKE_TOKENS: tuple[str, ...] = ("html", "xml", "text/", "xhtml")


class _DocumentParser(HTMLParser):
    """HTML에서 제목·본문 텍스트·링크 목록을 뽑는다(스크립트/스타일 제외, 링크 상한)."""

    def __init__(
        self,
        base_url: str,
        *,
        max_links: int = DEFAULT_MAX_LINKS,
        max_text_chars: int = DEFAULT_MAX_CHARS * 2,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.max_links = max(1, min(HARD_MAX_LINKS, int(max_links)))
        self.max_text_chars = max(1, int(max_text_chars))
        self._title_parts: list[str] = []
        self._in_title = False
        self._skip_depth = 0
        self._text_parts: list[str] = []
        self._text_len = 0
        self._anchor_href: str | None = None
        self._anchor_text: list[str] = []
        self._anchor_total = 0
        self.links: list[dict[str, str]] = []
        self.links_truncated = False

    def _add_text(self, chunk: str) -> None:
        if not chunk or self._text_len >= self.max_text_chars:
            return
        room = self.max_text_chars - self._text_len
        piece = chunk if len(chunk) <= room else chunk[:room]
        self._text_parts.append(piece)
        self._text_len += len(piece)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = str(tag or "").lower()
        if t == "title" and not self._skip_depth:
            self._in_title = True
            return
        if t in _SKIP_TAGS_NO_HEAD:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if t in _BLOCK_TAGS:
            self._add_text("\n")
        if t == "a":
            if self._anchor_href is not None:
                self._finish_anchor()
            href = ""
            for k, v in attrs:
                if str(k).lower() == "href" and v:
                    href = str(v).strip()
                    break
            if href:
                self._anchor_total += 1
                if len(self.links) < self.max_links and self._anchor_total <= HARD_MAX_ANCHORS:
                    self._anchor_href = href
                    self._anchor_text = []
                elif len(self.links) >= self.max_links:
                    self.links_truncated = True

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        t = str(tag or "").lower()
        if t == "title":
            self._in_title = False
            return
        if t in _SKIP_TAGS_NO_HEAD:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if t == "a" and self._anchor_href is not None:
            self._finish_anchor()
        if t in _BLOCK_TAGS:
            self._add_text("\n")

    def _finish_anchor(self) -> None:
        href = self._anchor_href or ""
        text = _collapse_whitespace("".join(self._anchor_text))[:LINK_TEXT_MAX_CHARS]
        self._anchor_href = None
        self._anchor_text = []
        if not href:
            return
        try:
            absolute = urllib.parse.urljoin(self.base_url, href)
            scheme = urllib.parse.urlsplit(absolute).scheme.lower()
        except ValueError:
            return
        if scheme not in ALLOWED_URL_SCHEMES:
            return
        if len(self.links) >= self.max_links:
            self.links_truncated = True
            return
        self.links.append({"text": text or absolute[:LINK_TEXT_MAX_CHARS], "url": absolute})

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._skip_depth:
            return
        if self._anchor_href is not None:
            self._anchor_text.append(data)
        self._add_text(data)

    def result(self) -> dict[str, Any]:
        # 닫히지 않은 <a>가 남아 있으면 마무리한다
        if self._anchor_href is not None:
            self._finish_anchor()
        title = _collapse_whitespace("".join(self._title_parts))[:300]
        text = _collapse_whitespace("".join(self._text_parts))
        return {
            "title": title,
            "text": text,
            "links": list(self.links),
            "links_truncated": bool(self.links_truncated),
        }


def parse_html_document(
    html_text: str,
    base_url: str = "",
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    max_links: int = DEFAULT_MAX_LINKS,
) -> dict[str, Any]:
    """HTML 문자열에서 제목·본문 텍스트·링크를 추출한다(네트워크 없음)."""
    limit = clamp_chars(max_chars, DEFAULT_MAX_CHARS)
    link_limit = clamp_links(max_links, DEFAULT_MAX_LINKS)
    parser = _DocumentParser(base_url, max_links=link_limit, max_text_chars=max(limit * 2, limit + 1))
    try:
        parser.feed(str(html_text or ""))
        parser.close()
    except Exception:  # noqa: BLE001 - 깨진 HTML도 가능한 만큼만 돌려준다
        pass
    parsed = parser.result()
    full_text = parsed["text"]
    text = full_text[:limit]
    return {
        "title": parsed["title"],
        "text": text,
        "total_chars": len(full_text),
        "truncated_text": len(full_text) > limit,
        "links": parsed["links"],
        "links_truncated": bool(parsed["links_truncated"]),
    }


def _decode_html_bytes(raw: bytes, content_type: str = "") -> str:
    charset = ""
    m = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9._-]+)", content_type or "", re.IGNORECASE)
    if m:
        charset = m.group(1)
    if not charset:
        m2 = re.search(rb"charset\s*=\s*[\"']?([A-Za-z0-9._-]+)", raw[:2048], re.IGNORECASE)
        if m2:
            charset = m2.group(1).decode("ascii", "ignore")
    candidates: list[str] = []
    if charset:
        candidates.append(charset)
    candidates += ["utf-8", "cp949", "euc-kr", "latin-1"]
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _is_text_content_type(content_type: str) -> bool:
    ct = str(content_type or "").strip().lower()
    if not ct:
        return True
    return any(tok in ct for tok in _HTML_LIKE_TOKENS)


# --------------------------------------------------------------------------- 리다이렉트 SSRF 재검증


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """3xx 이동 대상 URL을 매 hop마다 `UrlGuard.validate()`로 다시 검사하는 리다이렉트 핸들러.

    같은 오리진·상대 경로 이동도 `urljoin`으로 절대 URL로 만든 뒤 검사한다. 검사 실패 시
    `BrowserSecurityError`를 그대로 올려 보내고 실제 요청은 일어나지 않는다(실패 폐쇄).
    """

    max_repeats = 4

    def __init__(self, guard: UrlGuard, redirects: list[str] | None = None, max_redirections: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self.guard = guard
        self.redirects = redirects if redirects is not None else []
        self.max_redirections = int(max_redirections)

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        target = urllib.parse.urljoin(getattr(req, "full_url", "") or "", str(newurl or ""))
        self.guard.validate(target)  # 매 hop 재검증 — 실패하면 그대로 예외
        if len(self.redirects) >= self.max_redirections:
            raise BrowserSecurityError(f"리다이렉트가 너무 많아요(최대 {self.max_redirections}회).")
        self.redirects.append(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def _playwright_required(action: str) -> dict[str, Any]:
    """Playwright 미설치 폴백에서 click/type/screenshot이 돌려주는 명확한 안내."""
    return {
        "ok": False,
        "status": "playwright_required",
        "driver": "stdlib-readonly",
        "action": action,
        "message": (
            f"browser.{action} 작업은 Playwright(브라우저 자동화)가 설치되어 있어야 해요. "
            "지금은 표준 라이브러리 읽기 전용 폴백(browser.open·browser.extract·browser.links)만 동작해요. "
            "`pip install playwright` 후 `playwright install chromium`을 실행하면 "
            "browser.click·browser.type·browser.screenshot을 쓸 수 있어요."
        ),
    }


# --------------------------------------------------------------------------- 드라이버 1: 표준 라이브러리 읽기 전용 폴백


class StdlibReadOnlyDriver:
    """Playwright가 없을 때 쓰는 읽기 전용 폴백 드라이버(`urllib` + `html.parser`).

    - `open`·`extract`·`links`는 실제로 동작한다(원문 16KB, 텍스트 8000자, 링크 50개 상한).
    - `click`·`type`·`screenshot`은 Playwright가 필요하다는 안내 dict(`status="playwright_required"`)를 돌려준다.
    - 리다이렉트는 `SafeRedirectHandler`로 매 hop SSRF 재검증한다(최대 5회).
    """

    name = "stdlib-readonly"
    supports_interaction = False

    def __init__(
        self,
        *,
        guard: UrlGuard | None = None,
        timeout_s: float = DEFAULT_BROWSER_TIMEOUT_SEC,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_chars: int = DEFAULT_MAX_CHARS,
        max_links: int = DEFAULT_MAX_LINKS,
        max_redirects: int = MAX_REDIRECTS,
        opener_factory: Callable[[SafeRedirectHandler], Any] | None = None,
    ) -> None:
        self.guard = guard or UrlGuard()
        self.timeout_s = clamp_timeout(timeout_s)
        self.max_bytes = max(1024, min(1024 * 1024, int(max_bytes)))
        self.max_chars = clamp_chars(max_chars)
        self.max_links = clamp_links(max_links)
        self.max_redirects = max(1, min(10, int(max_redirects)))
        self._opener_factory = opener_factory or self._default_opener_factory
        self._page: dict[str, Any] | None = None
        self._closed = False

    @staticmethod
    def _default_opener_factory(handler: SafeRedirectHandler) -> Any:
        # 환경 프록시를 끄고(SSRF 검증 우회 방지) 우리 리다이렉트 핸들러만 붙인다.
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), handler)

    def _effective_timeout(self, timeout_s: Any = None) -> float:
        if timeout_s is None or isinstance(timeout_s, bool):
            return self.timeout_s
        try:
            num = float(timeout_s)
        except (TypeError, ValueError):
            return self.timeout_s
        if not math.isfinite(num):
            return self.timeout_s
        return min(self.timeout_s, max(MIN_BROWSER_TIMEOUT_SEC, num))

    def open(self, url: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        target = self.guard.validate(url)
        timeout = self._effective_timeout(timeout_s)
        redirects: list[str] = []
        handler = SafeRedirectHandler(self.guard, redirects, max_redirections=self.max_redirects)
        opener = self._opener_factory(handler)
        req = urllib.request.Request(
            target,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) aki-agent/1.9.0 (read-only)",
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
                "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
            },
            method="GET",
        )
        status = 0
        final_url = target
        content_type = ""
        raw = b""
        try:
            resp = opener.open(req, timeout=timeout)
        except BrowserSecurityError:
            raise
        except urllib.error.HTTPError as exc:
            resp = exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise BrowserError(f"페이지 응답 시간이 초과됐어요({timeout:.0f}초): {target}") from exc
            raise BrowserError(f"페이지를 불러오지 못했어요({target}): {reason}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise BrowserError(f"페이지 응답 시간이 초과됐어요({timeout:.0f}초): {target}") from exc
        except Exception as exc:  # noqa: BLE001 - 크래시 없이 결과로 반환
            raise BrowserError(f"페이지를 불러오지 못했어요({target}): {type(exc).__name__}: {exc}") from exc

        try:
            status = int(getattr(resp, "status", None) or (resp.getcode() if hasattr(resp, "getcode") else 0) or 0)
            final_url = str(
                getattr(resp, "url", "")
                or (resp.geturl() if hasattr(resp, "geturl") else "")
                or target
            )
            self.guard.validate(final_url)  # 최종 URL 재검증(방어 심화)
            headers = getattr(resp, "headers", None)
            if headers is not None and hasattr(headers, "get"):
                content_type = str(headers.get("Content-Type", "") or "")
            read_more = getattr(resp, "read", None)
            raw = read_more(self.max_bytes + 1) if callable(read_more) else b""
            if raw is None:
                raw = b""
            if isinstance(raw, str):
                raw = raw.encode("utf-8", errors="replace")
        except BrowserSecurityError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BrowserError(f"페이지 내용을 읽지 못했어요({target}): {type(exc).__name__}: {exc}") from exc
        finally:
            close = getattr(resp, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass

        if 300 <= status < 400:
            raise BrowserError(f"리다이렉트를 끝까지 따라가지 못했어요(HTTP {status}): {target}")

        truncated = len(raw) > self.max_bytes
        raw = raw[: self.max_bytes]
        text_content = _is_text_content_type(content_type)
        if text_content:
            decoded = _decode_html_bytes(raw, content_type)
            parsed = parse_html_document(
                decoded, final_url, max_chars=self.max_chars, max_links=self.max_links
            )
        else:
            parsed = {
                "title": "",
                "text": "",
                "total_chars": 0,
                "truncated_text": False,
                "links": [],
                "links_truncated": False,
            }
        if final_url not in redirects and final_url != target:
            # 리다이렉트 핸들러를 거치지 않은 최종 URL도 기록해 두어 컨트롤러가 재검증할 수 있게 한다.
            redirects.append(final_url)

        page = {
            "url": final_url,
            "requested_url": target,
            "status": status,
            "content_type": content_type,
            "title": parsed["title"],
            "text": parsed["text"],
            "total_chars": parsed["total_chars"],
            "text_truncated": bool(parsed["truncated_text"]),
            "links": parsed["links"],
            "links_truncated": bool(parsed["links_truncated"]),
            "bytes_read": len(raw),
            "truncated": bool(truncated or parsed["truncated_text"]),
            "redirects": list(redirects),
            "is_text": text_content,
        }
        self._page = page
        self._closed = False
        return {
            "ok": True,
            "driver": self.name,
            "url": final_url,
            "requested_url": target,
            "status": status,
            "title": page["title"],
            "preview": page["text"][:OPEN_PREVIEW_CHARS],
            "text_length": len(page["text"]),
            "links_count": len(page["links"]),
            "content_type": content_type,
            "bytes": len(raw),
            "truncated": page["truncated"],
            "redirects": list(redirects),
            "is_text": text_content,
            **({} if text_content else {"note": "HTML/텍스트가 아닌 응답이라 본문 텍스트를 추출하지 않았어요."}),
        }

    def _require_page(self) -> dict[str, Any]:
        if self._page is None:
            raise BrowserStateError("먼저 browser.open으로 페이지를 열어 주세요.")
        return self._page

    def extract(self, *, max_chars: Any = None, selector: Any = None) -> dict[str, Any]:
        page = self._require_page()
        limit = clamp_chars(max_chars, self.max_chars)
        limit = min(limit, self.max_chars)
        full = page["text"]
        out = full[:limit]
        result: dict[str, Any] = {
            "ok": True,
            "driver": self.name,
            "url": page["url"],
            "title": page["title"],
            "text": out,
            "char_count": len(out),
            "total_chars": len(full),
            "truncated": len(full) > limit or bool(page["text_truncated"]),
        }
        if selector:
            result["note"] = "selector 지정은 Playwright 드라이버에서만 지원돼요. 표준 라이브러리 폴백은 페이지 전체 본문을 돌려줘요."
        return result

    def links(self, *, max_links: Any = None) -> dict[str, Any]:
        page = self._require_page()
        limit = clamp_links(max_links, self.max_links)
        limit = min(limit, self.max_links)
        all_links = list(page["links"])
        items = [dict(x) for x in all_links[:limit]]
        return {
            "ok": True,
            "driver": self.name,
            "url": page["url"],
            "links": items,
            "count": len(items),
            "total": len(all_links),
            "truncated": len(all_links) > limit or bool(page["links_truncated"]),
        }

    def screenshot(self, path: Any = None, *, full_page: bool = False) -> dict[str, Any]:
        return _playwright_required("screenshot")

    def click(self, selector: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        return _playwright_required("click")

    def type(self, selector: str, text: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        return _playwright_required("type")

    def inspect_field(self, selector: str) -> dict[str, Any]:
        return {}

    def close(self) -> None:
        self._closed = True
        self._page = None


# --------------------------------------------------------------------------- 드라이버 2: Playwright (선택적 어댑터)


_FIELD_INSPECT_JS = """(el) => {
  const labels = el.labels && el.labels.length ? Array.from(el.labels).map(l => l.innerText || l.textContent || '').join(' ') : '';
  const aria = el.getAttribute ? (el.getAttribute('aria-label') || '') : '';
  return {
    tag: (el.tagName || '').toLowerCase(),
    type: (el.getAttribute && el.getAttribute('type')) || el.type || '',
    name: (el.getAttribute && el.getAttribute('name')) || el.name || '',
    id: el.id || '',
    placeholder: (el.getAttribute && el.getAttribute('placeholder')) || el.placeholder || '',
    autocomplete: (el.getAttribute && el.getAttribute('autocomplete')) || '',
    aria_label: aria,
    label: labels,
  };
}"""

_LINKS_JS = """() => Array.from(document.querySelectorAll('a[href]')).slice(0, 500).map(a => ({
  text: String(a.innerText || a.textContent || '').trim().slice(0, 200),
  href: String(a.href || '')
}))"""

_BODY_TEXT_JS = """() => {
  if (document.body && typeof document.body.innerText === 'string') return document.body.innerText;
  if (document.documentElement && typeof document.documentElement.innerText === 'string') return document.documentElement.innerText;
  return document.body ? (document.body.textContent || '') : '';
}"""


def _playwright_missing_message() -> str:
    return (
        "Playwright가 설치되어 있지 않아요. 브라우저 조작(클릭·입력·스크린샷)은 "
        "`pip install playwright` 후 `playwright install chromium`이 필요해요."
    )


class PlaywrightBrowserDriver:
    """`playwright.sync_api` 선택적 어댑터 드라이버.

    - import는 첫 실제 사용 때 `importlib.import_module("playwright.sync_api")`로 지연 수행한다.
    - 브라우저(Chromium)는 첫 페이지 동작 때 지연 기동하고 `close()`로 안전하게 정리한다.
    - Playwright sync API는 스레드 안전이 아니므로 모든 Playwright 호출을 전용 워커 스레드 1개에서
      직렬 실행한다(`ToolRegistry`가 핸들러를 매번 새 스레드에서 실행해도 안전).
    - `context.route("**/*")`로 리다이렉트·하위 요청 URL까지 매번 SSRF 검사하고 차단 시
      `route.abort("blockedbyclient")` 한다.
    """

    name = "playwright"
    supports_interaction = True

    def __init__(
        self,
        *,
        guard: UrlGuard | None = None,
        headless: bool = True,
        timeout_s: float = DEFAULT_BROWSER_TIMEOUT_SEC,
        max_chars: int = DEFAULT_MAX_CHARS,
        max_links: int = DEFAULT_MAX_LINKS,
    ) -> None:
        self.guard = guard or UrlGuard()
        self.headless = bool(headless)
        self.timeout_s = clamp_timeout(timeout_s)
        self.max_chars = clamp_chars(max_chars)
        self.max_links = clamp_links(max_links)
        self.blocked_requests: list[str] = []
        self._playwright: Any | None = None
        self._browser: Any | None = None
        self._context: Any | None = None
        self._page: Any | None = None
        self._closed = False
        self._tasks: queue.Queue[Any] | None = None
        self._thread: threading.Thread | None = None
        self._thread_lock = threading.RLock()

    # ---- 워커 스레드 ------------------------------------------------

    def _ensure_worker(self) -> queue.Queue[Any]:
        with self._thread_lock:
            if self._thread is not None and self._thread.is_alive() and self._tasks is not None:
                return self._tasks
            self._tasks = queue.Queue()
            self._thread = threading.Thread(target=self._worker_loop, name="aki-playwright", daemon=True)
            self._thread.start()
            return self._tasks

    def _worker_loop(self) -> None:
        tasks = self._tasks
        if tasks is None:
            return
        while True:
            item = tasks.get()
            if item is None:
                try:
                    self._close_objects()
                except Exception:  # noqa: BLE001
                    pass
                break
            fn, box, done = item
            try:
                box["result"] = fn()
            except BaseException as exc:  # noqa: BLE001 - 호출 스레드로 그대로 전달
                box["error"] = exc
            finally:
                done.set()

    def _submit(self, fn: Callable[[], Any], *, timeout_s: float | None = None) -> Any:
        tasks = self._ensure_worker()
        done = threading.Event()
        box: dict[str, Any] = {}
        tasks.put((fn, box, done))
        wait_s = self._effective_timeout(timeout_s) + 15.0
        if not done.wait(wait_s):
            raise BrowserError(f"브라우저 작업이 제한 시간 안에 끝나지 않았어요({wait_s:.0f}초).")
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def _effective_timeout(self, timeout_s: Any = None) -> float:
        if timeout_s is None or isinstance(timeout_s, bool):
            return self.timeout_s
        try:
            num = float(timeout_s)
        except (TypeError, ValueError):
            return self.timeout_s
        if not math.isfinite(num):
            return self.timeout_s
        return min(self.timeout_s, max(MIN_BROWSER_TIMEOUT_SEC, num))

    # ---- 브라우저 기동·종료 (워커 스레드 안에서만 호출) ----------------

    def _load_api(self) -> Any:
        try:
            return importlib.import_module("playwright.sync_api")
        except Exception as exc:  # noqa: BLE001
            raise BrowserUnavailableError(_playwright_missing_message()) from exc

    def _ensure_page(self, timeout_s: float | None = None) -> Any:
        if self._page is not None:
            try:
                if not self._page.is_closed():
                    return self._page
            except Exception:  # noqa: BLE001
                pass
            self._page = None
        api = self._load_api()
        ms = int(self._effective_timeout(timeout_s) * 1000)
        try:
            self._playwright = api.sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=self.headless)
            self._context = self._browser.new_context(
                locale="ko-KR",
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) aki-agent/1.9.0",
                viewport={"width": 1280, "height": 800},
            )
            self._context.route("**/*", self._guarded_route)
            page = self._context.new_page()
            page.set_default_timeout(ms)
            page.set_default_navigation_timeout(ms)
            self._page = page
            self._closed = False
            return page
        except BrowserError:
            self._close_objects()
            raise
        except Exception as exc:  # noqa: BLE001
            self._close_objects()
            raise BrowserUnavailableError(
                "브라우저(Chromium)를 시작하지 못했어요. `playwright install chromium` 설치 여부를 확인해 주세요: "
                f"{type(exc).__name__}: {exc}"
            ) from exc

    def _guarded_route(self, route: Any) -> None:
        """모든 요청(리다이렉트·하위 요청 포함)을 SSRF 검사한 뒤에만 계속 보낸다."""
        try:
            req_url = str(route.request.url or "")
        except Exception:  # noqa: BLE001
            try:
                route.abort("blockedbyclient")
            except Exception:  # noqa: BLE001
                pass
            return
        scheme = ""
        try:
            scheme = urllib.parse.urlsplit(req_url).scheme.lower()
        except ValueError:
            scheme = ""
        if scheme in ALLOWED_URL_SCHEMES:
            try:
                self.guard.validate(req_url)
            except BrowserSecurityError:
                self.blocked_requests.append(req_url)
                try:
                    route.abort("blockedbyclient")
                except Exception:  # noqa: BLE001
                    pass
                return
        elif scheme not in ("about", "data", "blob"):
            self.blocked_requests.append(req_url)
            try:
                route.abort("blockedbyclient")
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            route.continue_()
        except Exception:  # noqa: BLE001
            pass

    def _close_objects(self) -> None:
        page, ctx, browser, pw = self._page, self._context, self._browser, self._playwright
        self._page = self._context = self._browser = self._playwright = None
        for obj, meth in ((page, "close"), (ctx, "close"), (browser, "close"), (pw, "stop")):
            if obj is not None:
                try:
                    getattr(obj, meth)()
                except Exception:  # noqa: BLE001 - 안전한 종료
                    pass
        self._closed = True

    # ---- 내부 동작 (워커 스레드) ------------------------------------

    @staticmethod
    def _page_text(page: Any) -> str:
        try:
            raw = page.evaluate(_BODY_TEXT_JS)
        except Exception:  # noqa: BLE001
            raw = ""
        return _collapse_whitespace(raw if isinstance(raw, str) else "")

    @staticmethod
    def _page_links(page: Any, max_links: int = HARD_MAX_LINKS) -> list[dict[str, str]]:
        try:
            raw = page.evaluate(_LINKS_JS)
        except Exception:  # noqa: BLE001
            raw = []
        out: list[dict[str, str]] = []
        if not isinstance(raw, list):
            return out
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            href = str(item.get("href") or "").strip()
            if not href:
                continue
            try:
                scheme = urllib.parse.urlsplit(href).scheme.lower()
            except ValueError:
                continue
            if scheme not in ALLOWED_URL_SCHEMES:
                continue
            text = _collapse_whitespace(item.get("text") or "")[:LINK_TEXT_MAX_CHARS] or href[:LINK_TEXT_MAX_CHARS]
            out.append({"text": text, "url": href})
            if len(out) >= max_links:
                break
        return out

    def _do_open(self, target: str, timeout_s: float | None) -> dict[str, Any]:
        page = self._ensure_page(timeout_s)
        before_blocked = len(self.blocked_requests)
        ms = int(self._effective_timeout(timeout_s) * 1000)
        status = 0
        try:
            response = page.goto(target, wait_until="domcontentloaded", timeout=ms)
            if response is not None:
                status = int(response.status or 0)
        except Exception as exc:  # noqa: BLE001
            if len(self.blocked_requests) > before_blocked:
                raise BrowserSecurityError(
                    f"로컬·사설·메타데이터 주소로 향하는 요청을 차단했어요: {self.blocked_requests[-1]}"
                ) from exc
            raise BrowserError(f"페이지를 열지 못했어요({target}): {exc}") from exc
        final_url = str(page.url or target)
        self.guard.validate(final_url)
        try:
            title = str(page.title() or "")
        except Exception:  # noqa: BLE001
            title = ""
        text = self._page_text(page)[: self.max_chars]
        links = self._page_links(page, max_links=HARD_MAX_LINKS)
        return {
            "ok": True,
            "driver": self.name,
            "url": final_url,
            "requested_url": target,
            "status": status,
            "title": title,
            "preview": text[:OPEN_PREVIEW_CHARS],
            "text_length": len(text),
            "links_count": len(links),
            "truncated": False,
            "redirects": [],
        }

    def _require_page_in_worker(self) -> Any:
        if self._page is None:
            raise BrowserStateError("먼저 browser.open으로 페이지를 열어 주세요.")
        return self._page

    def _do_extract(self, selector: Any, max_chars: Any) -> dict[str, Any]:
        page = self._require_page_in_worker()
        limit = clamp_chars(max_chars, self.max_chars)
        limit = min(limit, self.max_chars)
        if selector:
            sel = validate_selector(selector)
            try:
                text = page.locator(sel).first.inner_text(timeout=int(self.timeout_s * 1000))
            except Exception as exc:  # noqa: BLE001
                raise BrowserError(f"선택자({sel})의 내용을 읽지 못했어요: {exc}") from exc
            text = _collapse_whitespace(text or "")
        else:
            text = self._page_text(page)
        out = text[:limit]
        try:
            title = str(page.title() or "")
        except Exception:  # noqa: BLE001
            title = ""
        return {
            "ok": True,
            "driver": self.name,
            "url": str(page.url or ""),
            "title": title,
            "text": out,
            "char_count": len(out),
            "total_chars": len(text),
            "truncated": len(text) > limit,
        }

    def _do_links(self, max_links: Any) -> dict[str, Any]:
        page = self._require_page_in_worker()
        limit = min(clamp_links(max_links, self.max_links), self.max_links)
        all_links = self._page_links(page, max_links=min(HARD_MAX_LINKS, 500))
        items = all_links[:limit]
        return {
            "ok": True,
            "driver": self.name,
            "url": str(page.url or ""),
            "links": [dict(x) for x in items],
            "count": len(items),
            "total": len(all_links),
            "truncated": len(all_links) > limit,
        }

    def _do_screenshot(self, path: str, full_page: bool) -> dict[str, Any]:
        page = self._require_page_in_worker()
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            page.screenshot(path=str(out_path), full_page=bool(full_page))
        except Exception as exc:  # noqa: BLE001
            raise BrowserError(f"스크린샷을 저장하지 못했어요: {exc}") from exc
        size = out_path.stat().st_size if out_path.exists() else 0
        try:
            title = str(page.title() or "")
        except Exception:  # noqa: BLE001
            title = ""
        return {
            "ok": True,
            "status": "saved",
            "driver": self.name,
            "path": str(out_path),
            "bytes": size,
            "url": str(page.url or ""),
            "title": title,
        }

    def _do_click(self, selector: str, timeout_s: float | None) -> dict[str, Any]:
        sel = validate_selector(selector)
        page = self._require_page_in_worker()
        ms = int(self._effective_timeout(timeout_s) * 1000)
        try:
            page.locator(sel).first.click(timeout=ms)
        except Exception as exc:  # noqa: BLE001
            raise BrowserError(f"요소({sel})를 클릭하지 못했어요: {exc}") from exc
        try:
            title = str(page.title() or "")
        except Exception:  # noqa: BLE001
            title = ""
        return {
            "ok": True,
            "status": "clicked",
            "driver": self.name,
            "selector": sel,
            "url": str(page.url or ""),
            "title": title,
        }

    def _do_inspect_field(self, selector: str) -> dict[str, Any]:
        sel = validate_selector(selector)
        page = self._require_page_in_worker()
        try:
            info = page.locator(sel).first.evaluate(_FIELD_INSPECT_JS)
        except Exception as exc:  # noqa: BLE001 - 확인 실패는 실패 폐쇄
            raise BrowserSecurityError(
                f"입력 대상 필드 정보를 확인하지 못해 안전하게 차단했어요({sel}): {exc}"
            ) from exc
        if not isinstance(info, Mapping):
            raise BrowserSecurityError(f"입력 대상 필드 정보를 확인하지 못해 안전하게 차단했어요({sel}).")
        return {str(k): ("" if v is None else str(v)) for k, v in info.items()}

    def _do_type(self, selector: str, text: str, timeout_s: float | None) -> dict[str, Any]:
        sel = validate_selector(selector)
        attrs = self._do_inspect_field(sel)
        hit = sensitive_field_hit(attrs)
        if hit:
            raise SensitiveFieldError(
                f"비밀번호·민감 필드({hit})에는 입력할 수 없어요. 승인으로도 차단됩니다: {sel}"
            )
        page = self._require_page_in_worker()
        ms = int(self._effective_timeout(timeout_s) * 1000)
        try:
            loc = page.locator(sel).first
            loc.click(timeout=ms)
            loc.fill(str(text), timeout=ms)
        except Exception as exc:  # noqa: BLE001
            raise BrowserError(f"요소({sel})에 입력하지 못했어요: {exc}") from exc
        return {
            "ok": True,
            "status": "typed",
            "driver": self.name,
            "selector": sel,
            "length": len(str(text)),
            "url": str(page.url or ""),
        }

    # ---- 공개 API (호출 스레드 → 전용 워커 스레드로 위임) ----------------

    def open(self, url: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        target = self.guard.validate(url)
        return self._submit(lambda: self._do_open(target, timeout_s), timeout_s=timeout_s)

    def extract(self, *, max_chars: Any = None, selector: Any = None) -> dict[str, Any]:
        return self._submit(lambda: self._do_extract(selector, max_chars))

    def links(self, *, max_links: Any = None) -> dict[str, Any]:
        return self._submit(lambda: self._do_links(max_links))

    def screenshot(self, path: Any, *, full_page: bool = False) -> dict[str, Any]:
        return self._submit(lambda: self._do_screenshot(str(path), bool(full_page)))

    def click(self, selector: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        return self._submit(lambda: self._do_click(selector, timeout_s), timeout_s=timeout_s)

    def type(self, selector: str, text: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        return self._submit(lambda: self._do_type(selector, text, timeout_s), timeout_s=timeout_s)

    def inspect_field(self, selector: str) -> dict[str, Any]:
        return self._submit(lambda: self._do_inspect_field(selector))

    def close(self) -> None:
        """워커 스레드에 종료 신호를 보내고 브라우저·컨텍스트·Playwright를 안전하게 닫는다."""
        with self._thread_lock:
            thread = self._thread
            tasks = self._tasks
            self._thread = None
            self._tasks = None
        if thread is None or tasks is None or not thread.is_alive():
            self._close_objects_if_any_dead()
            return
        try:
            tasks.put(None)
            thread.join(timeout=5.0)
        except Exception:  # noqa: BLE001
            pass

    def _close_objects_if_any_dead(self) -> None:
        if any(x is not None for x in (self._page, self._context, self._browser, self._playwright)):
            try:
                self._close_objects()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> "PlaywrightBrowserDriver":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


# --------------------------------------------------------------------------- 드라이버 3: 테스트용 Fake


class FakeBrowserDriver:
    """테스트·주입용 인메모리 브라우저 드라이버.

    `pages` 딕셔너리의 각 항목은 `{"url", "status", "title", "text", "links", "redirects"}`를 가질 수 있다.
    `redirects`에 비공개 URL을 넣어 두면 컨트롤러의 리다이렉트 SSRF 재검증을 시험할 수 있다.
    `fields`는 선택자별 요소 속성 dict로 `browser.type` 민감 필드 판정에 쓰인다.
    """

    name = "fake"

    def __init__(
        self,
        pages: Mapping[str, Mapping[str, Any]] | None = None,
        *,
        fields: Mapping[str, Mapping[str, Any]] | None = None,
        screenshot_bytes: bytes = b"\x89PNG\r\n\x1a\nFAKE-SCREENSHOT",
        supports_interaction: bool = True,
        max_chars: int = DEFAULT_MAX_CHARS,
    ) -> None:
        self.pages: dict[str, dict[str, Any]] = {str(k): dict(v) for k, v in (pages or {}).items()}
        self.fields: dict[str, dict[str, Any]] = {str(k): dict(v) for k, v in (fields or {}).items()}
        self.screenshot_bytes = bytes(screenshot_bytes)
        self.supports_interaction = bool(supports_interaction)
        self.max_chars = clamp_chars(max_chars)
        self.calls: list[tuple[Any, ...]] = []
        self.current_url = ""
        self.current: dict[str, Any] | None = None
        self.closed = False

    def open(self, url: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        self.calls.append(("open", url))
        if url not in self.pages:
            raise BrowserError(f"FakeBrowserDriver에 등록되지 않은 URL이에요: {url}")
        page = self.pages[url]
        self.current = dict(page)
        final_url = str(page.get("url") or url)
        self.current_url = final_url
        text = str(page.get("text") or "")
        links = list(page.get("links") or [])
        return {
            "ok": True,
            "driver": self.name,
            "url": final_url,
            "requested_url": url,
            "status": int(page.get("status", 200)),
            "title": str(page.get("title") or ""),
            "preview": text[:OPEN_PREVIEW_CHARS],
            "text_length": len(text),
            "links_count": len(links),
            "truncated": False,
            "redirects": list(page.get("redirects") or []),
        }

    def _require_page(self) -> dict[str, Any]:
        if self.current is None:
            raise BrowserStateError("먼저 browser.open으로 페이지를 열어 주세요.")
        return self.current

    def extract(self, *, max_chars: Any = None, selector: Any = None) -> dict[str, Any]:
        self.calls.append(("extract", selector, max_chars))
        page = self._require_page()
        limit = min(clamp_chars(max_chars, self.max_chars), self.max_chars)
        full = str(page.get("text") or "")
        out = full[:limit]
        return {
            "ok": True,
            "driver": self.name,
            "url": self.current_url,
            "title": str(page.get("title") or ""),
            "text": out,
            "char_count": len(out),
            "total_chars": len(full),
            "truncated": len(full) > limit,
        }

    def links(self, *, max_links: Any = None) -> dict[str, Any]:
        self.calls.append(("links", max_links))
        page = self._require_page()
        limit = clamp_links(max_links, DEFAULT_MAX_LINKS)
        all_links = list(page.get("links") or [])
        items = [dict(x) for x in all_links[:limit]]
        return {
            "ok": True,
            "driver": self.name,
            "url": self.current_url,
            "links": items,
            "count": len(items),
            "total": len(all_links),
            "truncated": len(all_links) > limit,
        }

    def screenshot(self, path: Any, *, full_page: bool = False) -> dict[str, Any]:
        self.calls.append(("screenshot", str(path)))
        page = self._require_page()
        out_path = Path(str(path))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(self.screenshot_bytes)
        return {
            "ok": True,
            "status": "saved",
            "driver": self.name,
            "path": str(out_path),
            "bytes": len(self.screenshot_bytes),
            "url": self.current_url,
            "title": str(page.get("title") or ""),
        }

    def inspect_field(self, selector: str) -> dict[str, Any]:
        self.calls.append(("inspect_field", selector))
        return dict(self.fields.get(selector, {}))

    def click(self, selector: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        self.calls.append(("click", selector))
        page = self._require_page()
        return {
            "ok": True,
            "status": "clicked",
            "driver": self.name,
            "selector": selector,
            "url": self.current_url,
            "title": str(page.get("title") or ""),
        }

    def type(self, selector: str, text: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        # 입력값 원문은 호출 기록에 남기지 않는다(마스킹)
        self.calls.append(("type", selector, "***"))
        self._require_page()
        return {
            "ok": True,
            "status": "typed",
            "driver": self.name,
            "selector": selector,
            "length": len(str(text)),
            "url": self.current_url,
        }

    def close(self) -> None:
        self.closed = True
        self.calls.append(("close", None))


# --------------------------------------------------------------------------- 드라이버 팩토리


def playwright_available() -> bool:
    """`playwright` 패키지 설치 여부만 저렴하게 확인한다(브라우저 기동 없음)."""
    try:
        return importlib.util.find_spec("playwright") is not None
    except Exception:  # noqa: BLE001
        return False


def create_default_browser_driver(
    tools_cfg: Mapping[str, Any] | None = None,
    *,
    guard: UrlGuard | None = None,
    base_dir: str | Path | None = None,
) -> Any:
    """설정에 따라 드라이버를 고른다(v1.12.0).

    `tools.browser_backend`: `auto`(기본, Obscura → Playwright → 표준 라이브러리),
    `obscura`, `playwright`, `stdlib`.
    """
    cfg = tools_cfg if isinstance(tools_cfg, Mapping) else {}
    timeout_s = clamp_timeout(cfg.get("browser_timeout_sec", DEFAULT_BROWSER_TIMEOUT_SEC))
    headless = bool(cfg.get("browser_headless", True))
    backend = str(cfg.get("browser_backend", "auto") or "auto").strip().lower()
    if backend not in ("auto", "obscura", "playwright", "stdlib"):
        backend = "auto"

    if backend in ("auto", "obscura"):
        from aki_agent.obscura_driver import ObscuraBrowserDriver, find_obscura_binary

        obscura_bin = find_obscura_binary(cfg, base_dir)
        if obscura_bin is not None:
            return ObscuraBrowserDriver(
                obscura_bin,
                tools_cfg=cfg,
                base_dir=base_dir,
                guard=guard,
                timeout_s=timeout_s,
            )
        if backend == "obscura":
            # 명시 선택인데 바이너리가 없으면 자동으로 다른 백엔드로 바꾸지 않고,
            # browser.open에서 설치 안내를 돌려준다(browser.status로 원인 확인 가능).
            return ObscuraBrowserDriver(
                False,
                tools_cfg=cfg,
                base_dir=base_dir,
                guard=guard,
                timeout_s=timeout_s,
            )

    if backend == "playwright" or (backend == "auto" and playwright_available()):
        return PlaywrightBrowserDriver(guard=guard, headless=headless, timeout_s=timeout_s)
    return StdlibReadOnlyDriver(guard=guard, timeout_s=timeout_s)


# --------------------------------------------------------------------------- 컨트롤러(도구 핸들러)


class BrowserController:
    """`browser.*` 도구 핸들러 묶음. 드라이버·SSRF 가드·출력 경로·AppearanceBridge를 담당한다."""

    def __init__(
        self,
        driver: Any | None = None,
        *,
        tools_cfg: Mapping[str, Any] | None = None,
        base_dir: str | Path | None = None,
        guard: UrlGuard | None = None,
        screenshot_dir: str | Path | None = None,
        appearance_bridge: Any | None = None,
        max_chars: int = DEFAULT_MAX_CHARS,
        max_links: int = DEFAULT_MAX_LINKS,
    ) -> None:
        cfg = dict(tools_cfg or {}) if isinstance(tools_cfg, Mapping) else {}
        self.tools_cfg = cfg
        self.enabled = bool(cfg.get("browser_enabled", True))
        self.timeout_s = clamp_timeout(cfg.get("browser_timeout_sec", DEFAULT_BROWSER_TIMEOUT_SEC))
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else Path.cwd().resolve()
        self.guard = guard or UrlGuard()
        if driver is None:
            driver = create_default_browser_driver(cfg, guard=self.guard, base_dir=self.base_dir)
        elif getattr(driver, "guard", None) is None:
            try:
                setattr(driver, "guard", self.guard)
            except Exception:  # noqa: BLE001
                pass
        self.driver = driver
        self.screenshot_dir = (
            Path(screenshot_dir).resolve()
            if screenshot_dir is not None
            else (self.base_dir / "outputs" / "browser").resolve()
        )
        if screenshot_dir is not None and hasattr(self.driver, "screenshot_dir"):
            try:
                setattr(self.driver, "screenshot_dir", self.screenshot_dir)
            except Exception:  # noqa: BLE001
                pass
        self.appearance_bridge = appearance_bridge
        self.max_chars = clamp_chars(max_chars)
        self.max_links = clamp_links(max_links)
        self._lock = threading.RLock()
        self._closed = False

    # ---- 내부 헬퍼 ------------------------------------------------

    def _effective_timeout(self, timeout_s: Any = None) -> float:
        if timeout_s is None or isinstance(timeout_s, bool):
            return self.timeout_s
        try:
            num = float(timeout_s)
        except (TypeError, ValueError):
            return self.timeout_s
        if not math.isfinite(num):
            return self.timeout_s
        return min(self.timeout_s, max(MIN_BROWSER_TIMEOUT_SEC, num))

    def _emit_appearance(self, base: str, duration_ms: int) -> None:
        bridge = self.appearance_bridge
        if bridge is None:
            return
        try:
            bridge.emit(base=base, emotion="neutral", duration_ms=duration_ms)
        except Exception:  # noqa: BLE001 - 외형 브리지 실패가 도구를 막지 않는다
            pass

    def _run_with_appearance(self, fn: Callable[[], Any]) -> Any:
        # v1.9.0: 브라우저 동작 중 AppearanceBridge를 working → idle로 가볍게 연동한다.
        self._emit_appearance("working", 0)
        try:
            return fn()
        finally:
            self._emit_appearance("idle", 4000)

    def _driver_name(self) -> str:
        return str(getattr(self.driver, "name", "browser") or "browser")

    def _normalize_result(self, result: Any) -> dict[str, Any]:
        if not isinstance(result, Mapping):
            raise BrowserError("브라우저 드라이버가 올바른 결과를 반환하지 않았어요.")
        out = dict(result)
        out.setdefault("ok", True)
        out.setdefault("driver", self._driver_name())
        return out

    def _revalidate_result_urls(self, result: Mapping[str, Any]) -> None:
        redirects = result.get("redirects")
        if isinstance(redirects, (list, tuple)):
            for hop in redirects:
                hop_url = hop.get("url") if isinstance(hop, Mapping) else hop
                self.guard.validate(str(hop_url or ""))
        final_url = result.get("url") or result.get("final_url")
        if final_url:
            self.guard.validate(str(final_url))

    def backend_status(self) -> dict[str, Any]:
        """v1.12.0: 현재 활성 백엔드·Obscura 경로·버전 탐지 여부를 돌려준다."""
        active = self._driver_name()
        backend_map = {
            "obscura": "obscura",
            "playwright": "playwright",
            "stdlib-readonly": "stdlib",
        }
        active_backend = backend_map.get(active, active)
        configured = str(self.tools_cfg.get("browser_backend", "auto") or "auto").strip().lower()
        if configured not in ("auto", "obscura", "playwright", "stdlib"):
            configured = "auto"

        obscura_info: dict[str, Any]
        status_fn = getattr(self.driver, "_status_info", None)
        if callable(status_fn):
            try:
                obscura_info = dict(status_fn())
            except Exception as exc:  # noqa: BLE001
                obscura_info = {"available": False, "path": "", "version": "", "version_detected": False, "error": f"{type(exc).__name__}: {exc}"}
        else:
            try:
                from aki_agent.obscura_driver import (
                    OBSCURA_VERSION,
                    find_obscura_binary,
                    probe_obscura_version,
                )

                binary = find_obscura_binary(self.tools_cfg, self.base_dir)
                probe = probe_obscura_version(
                    binary,
                    timeout_s=min(self.timeout_s, 3.0),
                ) if binary is not None else {
                    "detected": False,
                    "version": "",
                    "raw": "",
                    "error": "Obscura 실행 파일을 찾지 못했어요.",
                    "matches_expected": False,
                }
                obscura_info = {
                    "available": binary is not None,
                    "path": str(binary) if binary is not None else "",
                    "version": probe.get("version", ""),
                    "version_detected": bool(probe.get("detected", False)),
                    "matches_expected": bool(probe.get("matches_expected", False)),
                    "expected_version": OBSCURA_VERSION,
                    "version_raw": probe.get("raw", ""),
                    "version_error": probe.get("error", ""),
                }
            except Exception as exc:  # noqa: BLE001
                obscura_info = {
                    "available": False,
                    "path": "",
                    "version": "",
                    "version_detected": False,
                    "matches_expected": False,
                    "expected_version": "0.3.0",
                    "version_error": f"{type(exc).__name__}: {exc}",
                }

        try:
            pw_available = bool(playwright_available())
        except Exception:  # noqa: BLE001
            pw_available = False
        supports_interaction = bool(getattr(self.driver, "supports_interaction", False))

        if active_backend == "obscura":
            if obscura_info.get("available"):
                ver = obscura_info.get("version") or "버전 탐지 실패"
                message = f"현재 활성 브라우저 백엔드는 obscura예요. 실행 파일 {obscura_info.get('path')} · Obscura {ver}."
            else:
                message = (
                    "현재 활성 백엔드는 obscura로 설정됐지만 Obscura 실행 파일을 찾지 못했어요. "
                    "`run.bat install-obscura`로 설치하거나 browser_backend를 auto/playwright/stdlib로 바꿔 주세요."
                )
        elif active_backend == "playwright":
            message = "현재 활성 브라우저 백엔드는 playwright예요. Obscura 바이너리가 없어 Playwright로 동작합니다."
        else:
            message = (
                "현재 활성 브라우저 백엔드는 stdlib(표준 라이브러리 읽기 전용 폴백)예요. "
                "Obscura나 Playwright가 없어 open/extract/links만 동작합니다."
            )

        return {
            "ok": True,
            "action": "browser.status",
            "active_backend": active_backend,
            "configured_backend": configured,
            "driver": active,
            "backend_priority": ["obscura", "playwright", "stdlib"],
            "supports_interaction": supports_interaction,
            "obscura": obscura_info,
            "playwright": {"available": pw_available},
            "stdlib": {"available": True},
            "message": message,
        }

    def handle_status(self, **_: Any) -> dict[str, Any]:
        with self._lock:
            return self.backend_status()

    # ---- 읽기 전용 핸들러 ------------------------------------------

    def handle_open(self, url: Any = "", timeout_s: Any = None, **_: Any) -> dict[str, Any]:
        with self._lock:
            def _do() -> dict[str, Any]:
                target = self.guard.validate(url)
                result = self.driver.open(target, timeout_s=self._effective_timeout(timeout_s))
                out = self._normalize_result(result)
                # 주입된 드라이버(Fake 등)가 보고한 리다이렉트·최종 URL도 동일하게 재검증한다.
                self._revalidate_result_urls(out)
                return out

            return self._run_with_appearance(_do)

    def handle_extract(self, selector: Any = None, max_chars: Any = None, **_: Any) -> dict[str, Any]:
        with self._lock:
            def _do() -> dict[str, Any]:
                limit = min(clamp_chars(max_chars, self.max_chars), self.max_chars)
                result = self.driver.extract(selector=selector, max_chars=limit)
                out = self._normalize_result(result)
                if isinstance(out.get("text"), str):
                    out["text"] = out["text"][:limit]
                return out

            return self._run_with_appearance(_do)

    def handle_links(self, max_links: Any = None, **_: Any) -> dict[str, Any]:
        with self._lock:
            def _do() -> dict[str, Any]:
                limit = min(clamp_links(max_links, self.max_links), self.max_links)
                result = self.driver.links(max_links=limit)
                out = self._normalize_result(result)
                if isinstance(out.get("links"), list):
                    out["links"] = out["links"][:limit]
                    out["count"] = len(out["links"])
                return out

            return self._run_with_appearance(_do)

    def _screenshot_path(self, filename: Any = None) -> Path:
        directory = self.screenshot_dir
        directory.mkdir(parents=True, exist_ok=True)
        name = ""
        if filename not in (None, ""):
            raw = str(filename).strip()
            base = raw.replace("\\", "/").rsplit("/", 1)[-1]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", base):
                raise BrowserError(
                    "스크린샷 파일 이름은 영문·숫자·점(.)·하이픈(-)·밑줄(_)만 쓸 수 있어요(최대 81자)."
                )
            name = base
        if not name:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            name = f"screenshot-{stamp}-{uuid.uuid4().hex[:6]}.png"
        elif not name.lower().endswith(".png"):
            name += ".png"
        directory = directory.resolve()
        path = (directory / name).resolve()
        if path.parent != directory:
            raise BrowserSecurityError("outputs/browser 폴더 밖에는 스크린샷을 저장할 수 없어요.")
        return path

    def handle_screenshot(self, filename: Any = None, full_page: bool = False, **_: Any) -> dict[str, Any]:
        with self._lock:
            def _do() -> dict[str, Any]:
                path = self._screenshot_path(filename)
                result = self.driver.screenshot(str(path), full_page=bool(full_page))
                out = self._normalize_result(result)
                if out.get("ok"):
                    out.setdefault("path", str(path))
                    try:
                        out.setdefault("relative_path", path.relative_to(self.base_dir).as_posix())
                    except ValueError:
                        pass
                return out

            return self._run_with_appearance(_do)

    # ---- 승인 필요(변경) 핸들러 -------------------------------------

    def handle_click(self, selector: Any = "", timeout_s: Any = None, **_: Any) -> dict[str, Any]:
        with self._lock:
            def _do() -> dict[str, Any]:
                sel = validate_selector(selector)
                result = self.driver.click(sel, timeout_s=self._effective_timeout(timeout_s))
                return self._normalize_result(result)

            return self._run_with_appearance(_do)

    def _assert_type_not_sensitive(self, selector: Any, extra: Mapping[str, Any] | None = None) -> str:
        """browser.type 민감 필드 차단(실패 폐쇄). 승인 이후에도 매번 재검사한다."""
        sel = validate_selector(selector)
        hints: list[str] = [sel]
        if isinstance(extra, Mapping):
            for key in ("label", "field_label", "placeholder", "name", "aria_label", "autocomplete", "hint", "title"):
                val = extra.get(key)
                if val not in (None, ""):
                    hints.append(str(val))
        hit = sensitive_match(" ".join(hints))
        if hit:
            raise SensitiveFieldError(
                f"비밀번호·민감 필드({hit})에는 입력할 수 없어요. 승인으로도 차단됩니다: {sel}"
            )
        if bool(getattr(self.driver, "supports_interaction", False)):
            inspect = getattr(self.driver, "inspect_field", None)
            if callable(inspect):
                try:
                    attrs = inspect(sel)
                except BrowserUnavailableError:
                    attrs = {}
                except BrowserSecurityError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 확인 실패는 실패 폐쇄
                    raise BrowserSecurityError(
                        f"입력 대상 필드 정보를 확인하지 못해 안전하게 차단했어요({sel}): {type(exc).__name__}: {exc}"
                    ) from exc
                field_hit = sensitive_field_hit(attrs if isinstance(attrs, Mapping) else None)
                if field_hit:
                    raise SensitiveFieldError(
                        f"비밀번호·민감 필드({field_hit})에는 입력할 수 없어요. 승인으로도 차단됩니다: {sel}"
                    )
                if attrs in ({}, None):
                    # Playwright/Fake 모두 페이지를 연 뒤에는 최소 tag 등이 오지만, 비어 있으면 차단하지 않고
                    # selector 정적 검사만 거친 뒤 드라이버가 실제 요소를 확인한다.
                    pass
        return sel

    def handle_type(
        self,
        selector: Any = "",
        text: Any = "",
        timeout_s: Any = None,
        **extra: Any,
    ) -> dict[str, Any]:
        with self._lock:
            def _do() -> dict[str, Any]:
                sel = self._assert_type_not_sensitive(selector, extra)
                if text is None:
                    payload = ""
                elif isinstance(text, str):
                    payload = text
                else:
                    payload = str(text)
                if len(payload) > MAX_TYPE_TEXT_CHARS:
                    raise BrowserError(f"입력할 글자가 너무 길어요(최대 {MAX_TYPE_TEXT_CHARS}자).")
                if _CONTROL_CHARS_RE.search(payload):
                    raise BrowserError("입력할 글자에 줄바꿈·제어 문자가 들어 있어 차단했어요.")
                result = self.driver.type(sel, payload, timeout_s=self._effective_timeout(timeout_s))
                return self._normalize_result(result)

            return self._run_with_appearance(_do)

    def execute_approved(self, approval_queue: Any, action_id: str) -> Any:
        """승인된 `browser.click`·`browser.type` 대기 항목을 재검사 후 실행하고 갱신된 PendingAction을 돌려준다."""
        action = approval_queue.get(action_id)
        payload = dict(getattr(action, "payload", None) or {})
        tool_name = str(payload.get("tool") or "")
        if getattr(action, "action_type", "") != "tool_call" or tool_name not in BROWSER_APPROVAL_TOOL_NAMES:
            raise BrowserSecurityError("이 승인 항목은 browser.click/browser.type 작업이 아니라 실행할 수 없어요.")
        args = payload.get("args") if isinstance(payload.get("args"), Mapping) else {}

        def _executor(_act: Any) -> dict[str, Any]:
            # 승인 후에도 민감 필드·선택자 검사를 다시 거친다(실패 폐쇄).
            if tool_name == BROWSER_CLICK_TOOL_NAME:
                return self.handle_click(selector=args.get("selector", ""), timeout_s=args.get("timeout_s"))
            return self.handle_type(
                selector=args.get("selector", ""),
                text=args.get("text", ""),
                timeout_s=args.get("timeout_s"),
                **{k: v for k, v in args.items() if k not in ("selector", "text", "timeout_s")},
            )

        return approval_queue.execute_approved(action_id, _executor)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            close = getattr(self.driver, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass


def build_browser_controller_from_config(
    cfg: Mapping[str, Any] | None,
    *,
    base_dir: str | Path | None = None,
    appearance_bridge: Any | None = None,
    driver: Any | None = None,
    guard: UrlGuard | None = None,
) -> BrowserController | None:
    """`tools.browser_enabled`(기본 true)면 설정값으로 BrowserController를 만든다. false면 None."""
    data = cfg if isinstance(cfg, Mapping) else {}
    tools_cfg = data.get("tools") if isinstance(data.get("tools"), Mapping) else {}
    if not bool(tools_cfg.get("browser_enabled", True)):
        return None
    return BrowserController(
        driver,
        tools_cfg=tools_cfg,
        base_dir=base_dir,
        guard=guard,
        appearance_bridge=appearance_bridge,
    )


def resolve_browser_controller(
    cfg: Mapping[str, Any] | None,
    *,
    base_dir: str | Path | None = None,
    appearance_bridge: Any | None = None,
    driver: Any | None = None,
    guard: UrlGuard | None = None,
) -> BrowserController | None:
    """tool_loop에서 부르는 별칭 — 설정(tools.browser_enabled)에 따라 컨트롤러를 만들거나 None."""
    return build_browser_controller_from_config(
        cfg, base_dir=base_dir, appearance_bridge=appearance_bridge, driver=driver, guard=guard
    )


# --------------------------------------------------------------------------- 도구 등록

_BROWSER_OPEN_DESCRIPTION = (
    "웹페이지를 엽니다(읽기 전용). http:// 또는 https:// 주소만 허용하며, localhost·사설 IP·"
    "메타데이터 주소(169.254.169.254 등)와 내부망으로 향하는 리다이렉트는 차단합니다. "
    "연 뒤 browser.extract로 본문을, browser.links로 링크 목록을 읽으세요."
)
_BROWSER_EXTRACT_DESCRIPTION = (
    "현재 열린 웹페이지의 제목과 본문 텍스트를 읽습니다(읽기 전용, 최대 8000자). "
    "선택자(selector)로 특정 영역만 읽기는 Playwright 및 Obscura 드라이버에서 동작합니다."
)
_BROWSER_LINKS_DESCRIPTION = (
    "현재 열린 웹페이지의 링크 목록(text·url)을 최대 50개 돌려줍니다(읽기 전용)."
)
_BROWSER_SCREENSHOT_DESCRIPTION = (
    "현재 열린 웹페이지의 스크린샷을 outputs/browser/ 폴더에 PNG로 저장합니다(읽기 전용). "
    "Playwright 또는 렌더링 포함 Obscura 드라이버가 필요하며, 폴백 드라이버에서는 안내만 돌려줍니다."
)
_BROWSER_STATUS_DESCRIPTION = (
    "현재 활성 브라우저 백엔드(obscura/playwright/stdlib), 설정값, Obscura 실행 파일 경로·버전 탐지 여부를 "
    "확인합니다(읽기 전용)."
)
_BROWSER_CLICK_DESCRIPTION = (
    "현재 웹페이지에서 CSS 선택자(selector)의 요소를 클릭합니다(고위험). "
    "자동 실행하지 않고 반드시 사용자 승인 후에만 실행합니다."
)
_BROWSER_TYPE_DESCRIPTION = (
    "현재 웹페이지의 입력칸(selector)에 글자를 입력합니다(고위험). "
    "자동 실행하지 않고 반드시 사용자 승인 후에만 실행하며, 비밀번호·PIN·CVC·카드·OTP·주민번호·"
    "계좌번호·시크릿 같은 민감 필드는 승인으로도 차단합니다."
)

_BROWSER_OPEN_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "description": "열 웹페이지 주소(http:// 또는 https://만 허용, localhost·사설 IP 차단)",
        },
        "timeout_s": {"type": "number", "description": "선택. 페이지 열기 제한 시간(초, 1~120, 기본 20)"},
    },
    "required": ["url"],
}
_BROWSER_EXTRACT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "selector": {
            "type": "string",
            "description": "선택. CSS 선택자로 특정 영역만 읽기(Playwright에서만 동작)",
        },
        "max_chars": {"type": "integer", "description": "선택. 최대 글자 수(기본 8000, 최대 8000)"},
    },
    "required": [],
}
_BROWSER_LINKS_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {"max_links": {"type": "integer", "description": "선택. 최대 링크 수(기본 50, 최대 50)"}},
    "required": [],
}
_BROWSER_SCREENSHOT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "filename": {
            "type": "string",
            "description": "선택. 저장 파일 이름(영문·숫자·._-만, 생략하면 자동 생성). outputs/browser/에 저장",
        },
        "full_page": {"type": "boolean", "description": "선택. 페이지 전체 캡처 여부(기본 false)"},
    },
    "required": [],
}
_BROWSER_CLICK_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "selector": {"type": "string", "description": "클릭할 요소의 CSS 선택자"},
        "timeout_s": {"type": "number", "description": "선택. 제한 시간(초)"},
    },
    "required": ["selector"],
}
_BROWSER_TYPE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "selector": {"type": "string", "description": "입력할 입력칸의 CSS 선택자"},
        "text": {"type": "string", "description": "입력할 글자(최대 2000자)"},
        "timeout_s": {"type": "number", "description": "선택. 제한 시간(초)"},
    },
    "required": ["selector", "text"],
}
_BROWSER_STATUS_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "required": [],
}


def register_browser_tools(
    registry: ToolRegistry,
    controller: BrowserController,
    *,
    replace: bool = False,
) -> ToolRegistry:
    """v1.9.0: browser.open/extract/links/screenshot(읽기 전용) + browser.click/type(고위험·승인 필수) 등록."""
    tool_timeout = clamp_timeout(getattr(controller, "timeout_s", DEFAULT_BROWSER_TIMEOUT_SEC)) + 15.0
    registry.register(
        name=BROWSER_OPEN_TOOL_NAME,
        description=_BROWSER_OPEN_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=controller.handle_open,
        timeout_s=tool_timeout,
        tags=("browser", "web", "read"),
        parameters=_BROWSER_OPEN_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=BROWSER_EXTRACT_TOOL_NAME,
        description=_BROWSER_EXTRACT_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=controller.handle_extract,
        timeout_s=tool_timeout,
        tags=("browser", "web", "read"),
        parameters=_BROWSER_EXTRACT_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=BROWSER_LINKS_TOOL_NAME,
        description=_BROWSER_LINKS_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=controller.handle_links,
        timeout_s=tool_timeout,
        tags=("browser", "web", "read"),
        parameters=_BROWSER_LINKS_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=BROWSER_SCREENSHOT_TOOL_NAME,
        description=_BROWSER_SCREENSHOT_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=controller.handle_screenshot,
        timeout_s=tool_timeout,
        tags=("browser", "web", "read"),
        parameters=_BROWSER_SCREENSHOT_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=BROWSER_STATUS_TOOL_NAME,
        description=_BROWSER_STATUS_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=controller.handle_status,
        timeout_s=tool_timeout,
        tags=("browser", "web", "status", "read"),
        parameters=_BROWSER_STATUS_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=BROWSER_CLICK_TOOL_NAME,
        description=_BROWSER_CLICK_DESCRIPTION,
        risk_level=RISK_HIGH_RISK,
        requires_approval=True,
        handler=controller.handle_click,
        timeout_s=tool_timeout,
        tags=("browser", "web", "click"),
        parameters=_BROWSER_CLICK_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=BROWSER_TYPE_TOOL_NAME,
        description=_BROWSER_TYPE_DESCRIPTION,
        risk_level=RISK_HIGH_RISK,
        requires_approval=True,
        handler=controller.handle_type,
        timeout_s=tool_timeout,
        tags=("browser", "web", "type"),
        parameters=_BROWSER_TYPE_PARAMETERS,
        replace=replace,
    )
    return registry


__all__ = [
    "BROWSER_APPROVAL_TOOL_NAMES",
    "BROWSER_CLICK_TOOL_NAME",
    "BROWSER_EXTRACT_TOOL_NAME",
    "BROWSER_LINKS_TOOL_NAME",
    "BROWSER_OPEN_TOOL_NAME",
    "BROWSER_READ_TOOL_NAMES",
    "BROWSER_SCREENSHOT_TOOL_NAME",
    "BROWSER_STATUS_TOOL_NAME",
    "BROWSER_TOOL_NAMES",
    "BROWSER_TYPE_TOOL_NAME",
    "BrowserController",
    "BrowserError",
    "BrowserSecurityError",
    "BrowserStateError",
    "BrowserUnavailableError",
    "DEFAULT_BROWSER_TIMEOUT_SEC",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_MAX_CHARS",
    "DEFAULT_MAX_LINKS",
    "FakeBrowserDriver",
    "PlaywrightBrowserDriver",
    "SafeRedirectHandler",
    "SensitiveFieldError",
    "StdlibReadOnlyDriver",
    "UrlGuard",
    "build_browser_controller_from_config",
    "clamp_chars",
    "clamp_links",
    "clamp_timeout",
    "create_default_browser_driver",
    "default_resolver",
    "is_blocked_ip",
    "is_sensitive_text",
    "parse_html_document",
    "playwright_available",
    "register_browser_tools",
    "resolve_browser_controller",
    "sensitive_field_hit",
    "sensitive_match",
    "validate_selector",
]
