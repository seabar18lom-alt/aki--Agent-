"""aki-agent v0.8.0 Windows Skydive(PC 제어) 로컬 MCP 클라이언트 · 아키 연결 브리지.

무엇
- 하연님 PC의 `DollarAkshay/Windows-Skydive` v0.2.3 로컬 MCP 서버(`http://127.0.0.1:8766/mcp`)에
  JSON-RPC 2.0(HTTP POST, Bearer 토큰)으로 붙어 6개 도구(`AX`, `system_info`, `screenshot`,
  `mouse`, `keyboard`, `dom`)를 호출한다.
- 호출어('아키야')·채팅·리모컨에서 "화면 보여줘", "메모장에 ... 입력해", "강아지 검색해줘",
  "100,200 클릭해" 같은 PC 조작 요청이 오면 `SkydiveBridge.handle_text()`가 받아 실행한다.

보안 원칙
- 엔드포인트는 로컬(127.0.0.1/localhost/::1:8766)만 허용한다. 외부 주소는 설정해도 거부한다.
- Bearer 토큰은 요청할 때마다 `%LOCALAPPDATA%\\GUI-Owl-MCP\\hermes-token.txt`에서 런타임에만 읽고,
  로그·결과·에러 메시지·예외 문자열 어디에도 남기지 않는다(`_sanitize`로 한 번 더 가린다).
- 읽기 도구(`system_info`/`AX`/`screenshot`/`dom`)는 승인 없이, 조작 도구(`mouse`/`keyboard`)는
  하연님이 2026-12-28 "어차피 그거 시킬 때는 그럴 목적으로 시키는 거니까"라고 명시 승인한
  **직접 UI 조작 모드**(`approval_mode="direct"`, 기본)로 동작한다. 설정에서 `"approval"`로 바꾸면
  `approval.py` 승인 큐를 거친다. 결제·삭제·비밀번호 등 민감한 조작은 direct 모드에서도 승인 큐로 보낸다.
- 스크린샷 JPEG(base64)는 로컬 파일(`outputs/skydive/`)로 저장하고, LLM·대화에는 메타텍스트
  (모니터·해상도·배율·저장 경로)만 전달한다.
- `mouse`/`keyboard` 호출 전에는 반드시 같은 모니터의 `screenshot` 프레임을 확보한다(새 창·모니터
  변경 시 `No previous screenshot`/포커스 거절 방지). 좌표는 기본적으로 스크린샷 이미지 좌표로 보고
  `scale_x`·`scale_y`를 곱해 반올림한다(원본 좌표는 `native_coords=True`).
- 서버가 꺼져 있으면(연결 거부) 크래시 없이 "스카이다이브가 켜져 있지 않아요…" 안내를 돌려준다.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

SKYDIVE_ENDPOINT = "http://127.0.0.1:8766/mcp"
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
ALLOWED_PORT = 8766
TOKEN_SUBDIR = ("GUI-Owl-MCP", "hermes-token.txt")
TOKEN_PATH_ENV = "AKI_SKYDIVE_TOKEN_PATH"  # 테스트/사용자 지정용(선택)
MCP_PROTOCOL_VERSION = "2025-06-18"
CLIENT_NAME = "aki-agent"

READ_TOOLS = frozenset({"AX", "system_info", "screenshot", "dom"})
CONTROL_TOOLS = frozenset({"mouse", "keyboard"})
SUPPORTED_TOOLS = READ_TOOLS | CONTROL_TOOLS
RETRYABLE_RPC_CODES = frozenset({-32000, -32001})
DEFAULT_RETRY_ATTEMPTS = 3
DEFAULT_RETRY_DELAY_SEC = 1.0

UNAVAILABLE_MESSAGE = (
    "스카이다이브가 켜져 있지 않아요. Skydive 앱을 실행하거나 설정에서 '로그인 시 자동 시작'을 켜 주세요."
)
TOKEN_MISSING_MESSAGE = (
    "스카이다이브 인증 토큰을 찾지 못했어요. Skydive 앱을 한 번 실행하면 토큰 파일이 만들어져요."
)
TIMEOUT_MESSAGE = "스카이다이브 응답이 시간 초과됐어요. 잠시 후 다시 시도해 주세요."
BUSY_MESSAGE = "스카이다이브가 바빠서 잠시 응답하지 않았어요. 잠시 후 다시 시도해 주세요."

# direct 모드에서도 반드시 승인을 받아야 하는 위험한 조작 키워드
SENSITIVE_CONTROL_KEYWORDS = (
    "결제",
    "송금",
    "이체",
    "입금",
    "비밀번호",
    "비번",
    "카드번호",
    "주민등록",
    "주민번호",
    "삭제",
    "포맷",
    "초기화",
    "구매",
    "주문",
    "로그인",
    "회원가입",
)


class SkydiveError(RuntimeError):
    """스카이다이브 호출·설정 오류의 공통 상위 예외."""


class SkydiveUnavailable(SkydiveError):
    """로컬 스카이다이브 서버가 꺼져 있거나 연결이 거부됨."""


class SkydiveTokenMissing(SkydiveError):
    """토큰 파일이 없거나 인증이 거부됨(토큰 값은 메시지에 절대 넣지 않는다)."""


class SkydiveConfigError(SkydiveError):
    """엔드포인트·도구 이름 등 설정 오류."""


class SkydiveBusyError(SkydiveError):
    """-32000/-32001 재시도 후에도 서버가 바쁨."""


class SkydiveRpcError(SkydiveError):
    """JSON-RPC 오류 또는 도구 실행 오류."""

    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = int(code or 0)


def _sanitize(text: str, token: str = "") -> str:
    """에러·로그 문자열에 토큰이 섞여 나가지 않도록 가린다."""
    out = str(text or "")
    if token and len(token) >= 8:
        out = out.replace(token, "***")
    return out


def validate_endpoint(url: str) -> str:
    """로컬 Skydive MCP 엔드포인트만 허용한다(외부 호스트·다른 포트 거부)."""
    raw = str(url or "").strip()
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        port = parts.port
    except Exception as exc:
        raise SkydiveConfigError("스카이다이브 주소 형식이 올바르지 않아요.") from exc
    if parts.scheme != "http" or host not in ALLOWED_HOSTS or port != ALLOWED_PORT:
        raise SkydiveConfigError(
            f"스카이다이브는 로컬 주소(http://127.0.0.1:{ALLOWED_PORT}/mcp)만 사용할 수 있어요."
        )
    if parts.path.rstrip("/") != "/mcp":
        raise SkydiveConfigError("스카이다이브 MCP 경로는 /mcp 여야 해요.")
    return raw


def default_token_path() -> Path:
    """`%LOCALAPPDATA%\\GUI-Owl-MCP\\hermes-token.txt` (테스트용 환경변수 우선)."""
    override = os.environ.get(TOKEN_PATH_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base.joinpath(*TOKEN_SUBDIR)


@dataclass(slots=True)
class SkydiveConfig:
    enabled: bool = True
    endpoint: str = SKYDIVE_ENDPOINT
    token_path: str = ""
    timeout_sec: float = 30.0
    retry_attempts: int = DEFAULT_RETRY_ATTEMPTS
    retry_delay_sec: float = DEFAULT_RETRY_DELAY_SEC
    approval_mode: str = "direct"  # "direct" = 하연님이 승인한 UI 조작 모드 | "approval" = approval.py 승인 큐
    screenshot_dir: str = "outputs/skydive"
    frame_max_age_sec: float = 30.0
    max_text_chars: int = 1500

    @property
    def require_approval(self) -> bool:
        return str(self.approval_mode or "direct").strip().lower() == "approval"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SkydiveConfig":
        d = dict(data or {})
        cfg = cls()
        if "enabled" in d:
            cfg.enabled = bool(d.get("enabled"))
        if "endpoint" in d and str(d.get("endpoint") or "").strip():
            cfg.endpoint = validate_endpoint(str(d.get("endpoint")))
        if "token_path" in d:
            cfg.token_path = str(d.get("token_path") or "").strip()
        for key in ("timeout_sec", "retry_delay_sec", "frame_max_age_sec"):
            if key in d:
                try:
                    setattr(cfg, key, max(0.0, float(d[key])))
                except (TypeError, ValueError):
                    pass
        if "retry_attempts" in d:
            try:
                cfg.retry_attempts = max(1, int(d["retry_attempts"]))
            except (TypeError, ValueError):
                pass
        if "approval_mode" in d:
            mode = str(d.get("approval_mode") or "direct").strip().lower()
            cfg.approval_mode = mode if mode in ("direct", "approval") else "direct"
        if "screenshot_dir" in d and str(d.get("screenshot_dir") or "").strip():
            cfg.screenshot_dir = str(d.get("screenshot_dir")).strip()
        if "max_text_chars" in d:
            try:
                cfg.max_text_chars = max(200, int(d["max_text_chars"]))
            except (TypeError, ValueError):
                pass
        return cfg


@dataclass(slots=True)
class ToolResult:
    tool: str
    texts: list[str] = field(default_factory=list)
    images: list[dict[str, str]] = field(default_factory=list)
    structured: Any = None
    is_error: bool = False
    saved_images: list[str] = field(default_factory=list)

    def text(self) -> str:
        return "\n".join(t for t in self.texts if str(t).strip())


@dataclass(slots=True)
class FrameInfo:
    monitor: int
    native_width: int
    native_height: int
    image_width: int
    image_height: int
    scale_x: float
    scale_y: float
    focus: Any
    image_path: str
    captured_at: float
    meta_text: str = ""

    def summary(self) -> str:
        """LLM·대화에 넘기는 메타텍스트(이미지 바이너리는 절대 포함하지 않는다)."""
        lines = [
            f"화면 캡처 저장: {self.image_path or '(저장 못 함)'}",
            (
                f"모니터 {self.monitor} · 원본 {self.native_width}×{self.native_height}"
                f" · 이미지 {self.image_width}×{self.image_height}"
                f" · 좌표 배율 {self.scale_x:g}×{self.scale_y:g}"
            ),
        ]
        if self.focus:
            try:
                focus_text = json.dumps(self.focus, ensure_ascii=False)
            except Exception:
                focus_text = str(self.focus)
            lines.append(f"포커스: {focus_text[:300]}")
        return "\n".join(lines)


def _parse_meta(text: str, structured: Any = None) -> dict[str, Any]:
    """screenshot이 돌려준 메타텍스트(JSON 또는 key: value 줄)를 딕셔너리로 만든다."""
    meta: dict[str, Any] = {}
    if isinstance(structured, dict):
        meta.update(structured)
    raw = str(text or "").strip()
    if not raw:
        return meta
    parsed: Any = None
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = None
    if isinstance(parsed, dict):
        meta.update(parsed)
        return meta
    # "monitor: 1\nnative_width: 1920 ..." 또는 "key=value" 형태 지원
    for line in raw.splitlines():
        line = line.strip().lstrip("-*• ").strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_ ]*?)\s*[:=]\s*(.+)$", line)
        if not m:
            continue
        key = m.group(1).strip().lower().replace(" ", "_")
        meta.setdefault(key, m.group(2).strip())
    return meta


def _to_number(value: Any, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(round(float(str(value).strip())))
    except (TypeError, ValueError):
        return default


_FOCUS_MONITOR_JSON_RE = re.compile(
    r'"focus"\s*:\s*\{[^{}]*"monitor"\s*:\s*(\d+)',
    re.IGNORECASE,
)
_MONITOR_KV_RE = re.compile(
    r'(?:"monitor"|monitor)\s*[:=]\s*(\d+)',
    re.IGNORECASE,
)


def extract_focus_monitor(source: Any, default: int | None = None) -> int | None:
    """Skydive 응답·오류 JSON·FrameInfo·ToolResult에서 focus.monitor 번호(>=1)를 추출한다."""
    if source is None:
        return default
    if isinstance(source, FrameInfo):
        mon = extract_focus_monitor(source.focus, default=None)
        if mon is not None:
            return mon
        return int(source.monitor) if int(source.monitor or 0) >= 1 else default
    if isinstance(source, ToolResult):
        mon = extract_focus_monitor(source.structured, default=None)
        if mon is not None:
            return mon
        for txt in source.texts or []:
            mon = extract_focus_monitor(txt, default=None)
            if mon is not None:
                return mon
        return default
    if isinstance(source, dict):
        focus = source.get("focus")
        if isinstance(focus, dict):
            fm = _to_int(focus.get("monitor"), 0)
            if fm >= 1:
                return fm
        m_val = _to_int(source.get("monitor"), 0)
        if m_val >= 1:
            return m_val
        return default
    if isinstance(source, str):
        raw = source.strip()
        if not raw:
            return default
        # 1) 순수 JSON 또는 문자열 안의 첫 JSON 객체 파싱 시도
        candidates: list[str] = [raw]
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            candidates.append(raw[start : end + 1])
        for cand in candidates:
            try:
                parsed = json.loads(cand)
            except Exception:
                continue
            if isinstance(parsed, dict):
                mon = extract_focus_monitor(parsed, default=None)
                if mon is not None:
                    return mon
        # 2) 부분 문자열/에러 메시지에서 focus.monitor 또는 monitor 정규식 추출
        m = _FOCUS_MONITOR_JSON_RE.search(raw)
        if m:
            val = _to_int(m.group(1), 0)
            if val >= 1:
                return val
        m2 = _MONITOR_KV_RE.search(raw)
        if m2:
            val = _to_int(m2.group(1), 0)
            if val >= 1:
                return val
        return default
    return default


def _default_transport(url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
    """표준 라이브러리 HTTP POST. 연결 거부·타임아웃을 친절한 SkydiveError로 바꾼다."""
    req = Request(url, data=body, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 로컬 주소만 허용(validate_endpoint)
            status = int(getattr(resp, "status", 200) or 200)
            return status, resp.read()
    except HTTPError as exc:
        try:
            data = exc.read()
        except Exception:
            data = b""
        return int(exc.code), data
    except (TimeoutError, socket_timeout_error()) as exc:
        raise SkydiveError(TIMEOUT_MESSAGE) from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket_timeout_error())):
            raise SkydiveError(TIMEOUT_MESSAGE) from exc
        raise SkydiveUnavailable(UNAVAILABLE_MESSAGE) from exc
    except ConnectionError as exc:
        raise SkydiveUnavailable(UNAVAILABLE_MESSAGE) from exc
    except OSError as exc:
        if "timed out" in str(exc).lower():
            raise SkydiveError(TIMEOUT_MESSAGE) from exc
        raise SkydiveUnavailable(UNAVAILABLE_MESSAGE) from exc


def socket_timeout_error() -> type[BaseException]:
    import socket

    return socket.timeout


def _now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]


class SkydiveClient:
    """Skydive 로컬 MCP 서버 클라이언트(토큰은 매 요청 런타임에만 읽는다)."""

    def __init__(
        self,
        config: SkydiveConfig | dict[str, Any] | None = None,
        *,
        base_dir: str | Path | None = None,
        transport: Callable[[str, dict[str, str], bytes, float], tuple[int, bytes]] | None = None,
        token_reader: Callable[[], str] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if isinstance(config, SkydiveConfig):
            self.cfg = config
        else:
            self.cfg = SkydiveConfig.from_dict(config or {})
        self.cfg.endpoint = validate_endpoint(self.cfg.endpoint)
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self._transport = transport or _default_transport
        self._token_reader = token_reader
        self._sleep = sleep_fn or time.sleep
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._request_id = 0
        self._initialized = False
        self._tools_cache: list[dict[str, Any]] | None = None
        self._frames: dict[str, FrameInfo] = {}
        self._last_frame: FrameInfo | None = None
        self._focus_monitor: int | None = None

    def _update_focus_monitor(self, source: Any) -> int | None:
        mon = extract_focus_monitor(source, default=None)
        if mon is not None and mon >= 1:
            with self._lock:
                self._focus_monitor = mon
        return mon

    def focus_monitor(self, default: int = 1) -> int:
        """가장 최근 Skydive 응답/프레임에서 관찰된 포커스 모니터 번호를 반환한다(없으면 default)."""
        with self._lock:
            if self._focus_monitor is not None and self._focus_monitor >= 1:
                return int(self._focus_monitor)
            frame = self._last_frame
        if frame is not None:
            mon = extract_focus_monitor(frame, default=None)
            if mon is not None and mon >= 1:
                return mon
        return max(1, int(default))

    # -- 토큰 · 경로 -------------------------------------------------------
    def token_path(self) -> Path:
        if self.cfg.token_path:
            p = Path(self.cfg.token_path).expanduser()
            return p if p.is_absolute() else (self.base_dir / p).resolve()
        return default_token_path()

    def _read_token(self) -> str:
        if self._token_reader is not None:
            token = str(self._token_reader() or "").strip()
            if not token:
                raise SkydiveTokenMissing(TOKEN_MISSING_MESSAGE)
            return token
        path = self.token_path()
        try:
            if not path.is_file():
                raise SkydiveTokenMissing(TOKEN_MISSING_MESSAGE)
            token = path.read_text(encoding="utf-8", errors="replace").strip()
        except SkydiveTokenMissing:
            raise
        except OSError as exc:
            raise SkydiveTokenMissing(TOKEN_MISSING_MESSAGE) from exc
        if not token:
            raise SkydiveTokenMissing(TOKEN_MISSING_MESSAGE)
        return token

    def screenshot_dir(self) -> Path:
        raw = Path(self.cfg.screenshot_dir).expanduser()
        d = raw if raw.is_absolute() else (self.base_dir / raw)
        d.mkdir(parents=True, exist_ok=True)
        return d

    # -- JSON-RPC ---------------------------------------------------------
    def _rpc(self, method: str, params: dict[str, Any], *, retry: bool = True) -> Any:
        token = self._read_token()
        attempts = max(1, int(self.cfg.retry_attempts)) if retry else 1
        last_err: SkydiveRpcError | None = None
        for attempt in range(attempts):
            with self._lock:
                self._request_id += 1
                req_id = self._request_id
            payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
                "User-Agent": f"{CLIENT_NAME}-skydive",
            }
            try:
                status, raw = self._transport(self.cfg.endpoint, headers, body, float(self.cfg.timeout_sec))
            except SkydiveError:
                raise
            except (ConnectionError, TimeoutError) as exc:
                if isinstance(exc, TimeoutError):
                    raise SkydiveError(TIMEOUT_MESSAGE) from exc
                raise SkydiveUnavailable(UNAVAILABLE_MESSAGE) from exc
            except OSError as exc:
                raise SkydiveUnavailable(UNAVAILABLE_MESSAGE) from exc
            if status in (401, 403):
                raise SkydiveTokenMissing(
                    "스카이다이브 인증에 실패했어요(토큰이 바뀌었을 수 있어요). Skydive를 다시 시작해 주세요."
                )
            if status >= 400:
                raise SkydiveRpcError(f"스카이다이브 HTTP 오류({status})", code=status)
            try:
                text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                data = json.loads(text)
            except Exception as exc:
                raise SkydiveError("스카이다이브 응답을 해석하지 못했어요.") from exc
            if not isinstance(data, dict):
                raise SkydiveError("스카이다이브 응답 형식이 올바르지 않아요.")
            if data.get("error"):
                err = data.get("error")
                code = 0
                msg = ""
                if isinstance(err, dict):
                    try:
                        code = int(err.get("code", 0) or 0)
                    except (TypeError, ValueError):
                        code = 0
                    msg = str(err.get("message", "") or "")
                else:
                    msg = str(err)
                if code in RETRYABLE_RPC_CODES:
                    last_err = SkydiveRpcError(_sanitize(msg, token), code=code)
                    if attempt < attempts - 1:
                        self._sleep(min(2.0, max(0.0, float(self.cfg.retry_delay_sec))))
                        continue
                    raise SkydiveBusyError(BUSY_MESSAGE)
                self._update_focus_monitor(err if isinstance(err, dict) else msg)
                self._update_focus_monitor(msg)
                raise SkydiveRpcError(_sanitize(f"스카이다이브 오류: {msg}", token), code=code)
            if "result" not in data:
                raise SkydiveError("스카이다이브 응답 형식이 올바르지 않아요.")
            return data["result"]
        raise last_err or SkydiveBusyError(BUSY_MESSAGE)

    def initialize(self, *, force: bool = False) -> dict[str, Any]:
        if self._initialized and not force:
            return {"protocolVersion": MCP_PROTOCOL_VERSION}
        result = self._rpc(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": _package_version()},
            },
        )
        self._initialized = True
        return result if isinstance(result, dict) else {}

    def list_tools(self, *, force: bool = False) -> list[dict[str, Any]]:
        if self._tools_cache is not None and not force:
            return list(self._tools_cache)
        if not self._initialized:
            self.initialize()
        result = self._rpc("tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else None
        self._tools_cache = [t for t in (tools or []) if isinstance(t, dict)]
        return list(self._tools_cache)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, retry: bool = True) -> ToolResult:
        if name not in SUPPORTED_TOOLS:
            raise SkydiveConfigError(f"지원하지 않는 스카이다이브 도구예요: {name}")
        if not self._initialized:
            self.initialize()
        result = self._rpc("tools/call", {"name": name, "arguments": dict(arguments or {})}, retry=retry)
        if not isinstance(result, dict):
            raise SkydiveError("스카이다이브 도구 응답 형식이 올바르지 않아요.")
        texts: list[str] = []
        images: list[dict[str, str]] = []
        for item in result.get("content") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text":
                texts.append(str(item.get("text", "")))
            elif item.get("type") == "image":
                images.append({"mime_type": str(item.get("mimeType", "")), "data": str(item.get("data", ""))})
        tool_res = ToolResult(
            tool=name,
            texts=texts,
            images=images,
            structured=result.get("structuredContent"),
            is_error=bool(result.get("isError", False)),
        )
        self._update_focus_monitor(tool_res)
        return tool_res

    # -- 이미지 저장 -------------------------------------------------------
    def _save_image_b64(self, b64_data: str, mime_type: str, monitor: int) -> str:
        if not b64_data:
            return ""
        try:
            raw = base64.b64decode(b64_data)
        except (binascii.Error, ValueError) as exc:
            raise SkydiveError("스크린샷 이미지를 해석하지 못했어요.") from exc
        ext = ".jpg"
        mt = str(mime_type or "").lower()
        if "png" in mt:
            ext = ".png"
        elif "webp" in mt:
            ext = ".webp"
        path = self.screenshot_dir() / f"skydive_m{int(monitor)}_{_now_stamp()}{ext}"
        path.write_bytes(raw)
        return str(path)

    def _hydrate_images(self, result: ToolResult, monitor_hint: int = 1) -> ToolResult:
        """도구 응답의 이미지 content를 파일로 저장하고 경로만 남긴다(대화·LLM에 base64 미전달)."""
        if not result.images:
            return result
        meta = _parse_meta(result.texts[0] if result.texts else "", result.structured)
        mon = _to_int(meta.get("monitor"), monitor_hint)
        for img in result.images:
            try:
                saved = self._save_image_b64(img.get("data", ""), img.get("mime_type", ""), mon)
            except SkydiveError:
                saved = ""
            if saved:
                result.saved_images.append(saved)
        # observe=screenshot 응답이면 좌표 배율을 최신 프레임으로 갱신한다.
        if result.images and meta:
            try:
                self._remember_frame_from_meta(meta, result.saved_images[0] if result.saved_images else "")
            except Exception:
                pass
        return result

    def _remember_frame_from_meta(self, meta: dict[str, Any], image_path: str) -> FrameInfo | None:
        if not meta:
            return None
        mon = _to_int(meta.get("monitor"), 1) or 1
        nw = _to_int(meta.get("native_width"), 0)
        nh = _to_int(meta.get("native_height"), 0)
        iw = _to_int(meta.get("image_width"), nw) or nw
        ih = _to_int(meta.get("image_height"), nh) or nh
        sx = _to_number(meta.get("scale_x"), 1.0) or 1.0
        sy = _to_number(meta.get("scale_y"), 1.0) or 1.0
        focus = meta.get("focus")
        frame = FrameInfo(
            monitor=mon,
            native_width=nw,
            native_height=nh,
            image_width=iw,
            image_height=ih,
            scale_x=sx,
            scale_y=sy,
            focus=focus,
            image_path=image_path,
            captured_at=self._clock(),
            meta_text=json.dumps(meta, ensure_ascii=False),
        )
        with self._lock:
            self._frames[str(mon)] = frame
            self._last_frame = frame
        self._update_focus_monitor(frame)
        return frame

    # -- 도구 래퍼 ---------------------------------------------------------
    def system_info(self, fields: list[str] | None = None) -> ToolResult:
        args: dict[str, Any] = {}
        if fields:
            args["fields"] = list(fields)
        res = self.call_tool("system_info", args)
        return self._hydrate_images(res)

    def ax(self, mode: str = "apps", **kwargs: Any) -> ToolResult:
        args: dict[str, Any] = {"mode": mode}
        for k, v in kwargs.items():
            if v is not None:
                args[k] = v
        res = self.call_tool("AX", args)
        return self._hydrate_images(res)

    def dom(self, **kwargs: Any) -> ToolResult:
        args = {k: v for k, v in kwargs.items() if v is not None}
        res = self.call_tool("dom", args)
        return self._hydrate_images(res)

    def screenshot(
        self,
        monitor: int | None = None,
        *,
        max_width: int | None = None,
        max_height: int | None = None,
    ) -> FrameInfo:
        args: dict[str, Any] = {}
        if monitor is not None:
            args["monitor"] = int(monitor)
        if max_width is not None:
            args["max_width"] = int(max_width)
        if max_height is not None:
            args["max_height"] = int(max_height)
        res = self.call_tool("screenshot", args, retry=True)
        if res.is_error:
            raise SkydiveRpcError(_truncate(res.text() or "스크린샷을 찍지 못했어요.", 400))
        meta_text = res.texts[0] if res.texts else ""
        meta = _parse_meta(meta_text, res.structured)
        mon = _to_int(meta.get("monitor"), int(monitor) if monitor is not None else 1) or 1
        image_path = ""
        if res.images:
            img = res.images[0]
            image_path = self._save_image_b64(img.get("data", ""), img.get("mime_type", ""), mon)
        nw = _to_int(meta.get("native_width"), 0)
        nh = _to_int(meta.get("native_height"), 0)
        iw = _to_int(meta.get("image_width"), nw) or nw
        ih = _to_int(meta.get("image_height"), nh) or nh
        sx = _to_number(meta.get("scale_x"), 1.0) or 1.0
        sy = _to_number(meta.get("scale_y"), 1.0) or 1.0
        frame = FrameInfo(
            monitor=mon,
            native_width=nw,
            native_height=nh,
            image_width=iw,
            image_height=ih,
            scale_x=sx,
            scale_y=sy,
            focus=meta.get("focus"),
            image_path=image_path,
            captured_at=self._clock(),
            meta_text=meta_text,
        )
        with self._lock:
            self._frames[str(mon)] = frame
            self._last_frame = frame
        self._update_focus_monitor(frame)
        return frame

    def last_frame(self, monitor: int | None = None) -> FrameInfo | None:
        with self._lock:
            if monitor is not None:
                return self._frames.get(str(int(monitor)))
            return self._last_frame

    def ensure_frame(self, monitor: int | None = None, *, max_age_sec: float | None = None, force: bool = False) -> FrameInfo:
        """mouse/keyboard 전에 같은 모니터의 스크린샷 프레임을 확보한다."""
        target_monitor: int | None = int(monitor) if monitor is not None else None
        if target_monitor is None:
            with self._lock:
                target_monitor = self._last_frame.monitor if self._last_frame is not None else 1
        age_limit = float(self.cfg.frame_max_age_sec if max_age_sec is None else max_age_sec)
        cached = self.last_frame(target_monitor)
        if not force and cached is not None and (self._clock() - cached.captured_at) <= age_limit:
            return cached
        return self.screenshot(target_monitor)

    @staticmethod
    def scale_point(x: float, y: float, frame: FrameInfo) -> tuple[int, int]:
        """스크린샷 이미지 좌표를 모니터 원본(네이티브 픽셀) 좌표로 변환한다(반올림 half-up)."""
        return (
            int(math.floor(float(x) * frame.scale_x + 0.5)),
            int(math.floor(float(y) * frame.scale_y + 0.5)),
        )

    def mouse(
        self,
        action: str,
        *,
        x: float | None = None,
        y: float | None = None,
        monitor: int | None = None,
        button: str | None = None,
        path: list[Any] | None = None,
        scroll_x: int | None = None,
        scroll_y: int | None = None,
        observe: str | None = None,
        max_width: int | None = None,
        max_height: int | None = None,
        native_coords: bool = False,
        fresh_frame: bool = False,
        on_frame_ready: Callable[[], None] | None = None,
    ) -> ToolResult:
        frame = self.ensure_frame(monitor, force=fresh_frame)
        if on_frame_ready is not None:
            try:
                on_frame_ready()
            except Exception:
                pass
        args: dict[str, Any] = {"action": str(action), "monitor": frame.monitor}
        if x is not None and y is not None:
            if native_coords:
                args["x"], args["y"] = int(round(float(x))), int(round(float(y)))
            else:
                args["x"], args["y"] = self.scale_point(x, y, frame)
        elif x is not None:
            args["x"] = int(round(float(x)))
        elif y is not None:
            args["y"] = int(round(float(y)))
        if button:
            args["button"] = str(button)
        if path:
            pts: list[dict[str, int]] = []
            for p in path:
                if isinstance(p, dict):
                    px, py = float(p.get("x", 0)), float(p.get("y", 0))
                else:
                    px, py = float(p[0]), float(p[1])
                if native_coords:
                    pts.append({"x": int(round(px)), "y": int(round(py))})
                else:
                    sx, sy = self.scale_point(px, py, frame)
                    pts.append({"x": sx, "y": sy})
            args["path"] = pts
        if scroll_x is not None:
            args["scroll_x"] = int(scroll_x)
        if scroll_y is not None:
            args["scroll_y"] = int(scroll_y)
        if observe:
            args["observe"] = str(observe)
        if max_width is not None:
            args["max_width"] = int(max_width)
        if max_height is not None:
            args["max_height"] = int(max_height)
        res = self.call_tool("mouse", args)
        return self._hydrate_images(res, frame.monitor)

    def keyboard(
        self,
        action: str,
        *,
        text: str | None = None,
        keys: list[str] | None = None,
        monitor: int | None = None,
        observe: str | None = None,
        max_width: int | None = None,
        max_height: int | None = None,
        fresh_frame: bool = False,
        on_frame_ready: Callable[[], None] | None = None,
    ) -> ToolResult:
        frame = self.ensure_frame(monitor, force=fresh_frame)
        if on_frame_ready is not None:
            try:
                on_frame_ready()
            except Exception:
                pass
        args: dict[str, Any] = {"action": str(action), "monitor": frame.monitor}
        if text is not None:
            args["text"] = str(text)
        if keys is not None:
            args["keys"] = [str(k) for k in keys]
        if observe:
            args["observe"] = str(observe)
        if max_width is not None:
            args["max_width"] = int(max_width)
        if max_height is not None:
            args["max_height"] = int(max_height)
        res = self.call_tool("keyboard", args)
        return self._hydrate_images(res, frame.monitor)

    # -- 편의 동작 ---------------------------------------------------------
    def open_via_run(self, target: str, *, on_stage: Callable[[int], None] | None = None) -> list[ToolResult]:
        """Win+R 실행 창으로 앱/URL을 연다: WIN+R → (새 창 스크린샷) → 입력 → ENTER."""
        results: list[ToolResult] = []
        results.append(self.keyboard("keypress", keys=["WIN", "R"], observe="focus"))
        frame = self.ensure_frame(force=True)  # 실행 창이 새로 떴으니 같은 모니터를 다시 찍는다
        if on_stage is not None:
            on_stage(2)
        results.append(self.keyboard("type", text=str(target), monitor=frame.monitor))
        results.append(self.keyboard("keypress", keys=["ENTER"], monitor=frame.monitor))
        return results

    def open_url(self, url: str, *, on_stage: Callable[[int], None] | None = None) -> list[ToolResult]:
        return self.open_via_run(str(url), on_stage=on_stage)

    def search_web(self, query: str, *, on_stage: Callable[[int], None] | None = None) -> list[ToolResult]:
        url = "https://www.google.com/search?q=" + quote(str(query))
        return self.open_url(url, on_stage=on_stage)


def _package_version() -> str:
    try:
        from aki_agent import __version__

        return str(__version__)
    except Exception:
        return "0"


def _truncate(text: str, limit: int) -> str:
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


# ---------------------------------------------------------------------------
# 요청 문장 → PC 조작 의도 판별
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class SkydiveIntent:
    kind: str  # screenshot | apps | system_info | dom | open | search | type | click
    arg: str = ""
    x: int | None = None
    y: int | None = None
    label: str = ""


_CLICK_RE = re.compile(r"\(?\s*(\d{1,5})\s*[,/]\s*(\d{1,5})\s*\)?\s*(?:를|을)?\s*(?:클릭|눌러|누르)")
_SCREENSHOT_RE = re.compile(
    r"(스크린\s?샷|스크린샷|화면\s?(?:좀\s?)?(?:찍|캡처|보여|봐|확인|알려)|지금\s?화면|현재\s?화면)"
)
_APPS_RE = re.compile(
    r"(열려\s?있는\s?(?:창|앱|프로그램)|창\s?목록|앱\s?목록|프로그램\s?목록|무슨\s?(?:창|앱|프로그램).*(?:열|떠))"
)
_SYSINFO_RE = re.compile(r"(시스템\s?정보|모니터\s?정보|PC\s?사양|컴퓨터\s?사양|커서\s?위치)")
_DOM_RE = re.compile(
    r"(?:(?:DOM|돔)\s*(?:읽|봐|보여|확인|알려)|(?:웹\s?페이지|탭|페이지)\s?(?:구조|HTML|소스|내용)\s?(?:읽|봐|보여|확인|알려))",
    re.IGNORECASE,
)
_TYPE_RE = re.compile(r"(입력해\s?(?:줘|주세요)?|타이핑해\s?(?:줘|주세요)?|쳐\s?줘|입력\s?좀)")
_QUOTED_RE = re.compile(r"[\"'“”‘’](.+?)[\"'“”‘’]")
_TYPE_VALUE_RE = re.compile(r"(.+?)\s*(?:라고|이라고|이렇게|로)\s*(?:입력|타이핑|쳐)")
_OPEN_VERB_RE = re.compile(
    r"(?:열어\s?(?:줘|주세요|봐)?|켜\s?(?:줘|주세요|봐)?|띄워\s?(?:줘|주세요)?|실행해\s?(?:줘|주세요)?)"
)
_OPEN_SUBJECT_RE = re.compile(
    r"(웹\s?사이트|사이트|브라우저|크롬|엣지|메모장|계산기|탐색기|그림판|유튜브|네이버|구글|노션|카카오톡|카톡)"
)
# v1.19.4: 열기/켜기 뒤에 검색·재생 같은 후속 동작이 이어지는 복합 명령은 단발 '열기'로 가로채지 않는다.
# 예: "유튜브 켜 가지고 페이커 최신 영상 틀어 줘", "유튜브 켜서 ~ 검색", "크롬 열고 ~ 찾아줘" → None(LLM 도구 루프).
_COMPOUND_OPEN_FOLLOWUP_RE = re.compile(
    r"(?:검색|찾아|찾고|틀어|재생|플레이|불러|보여|영상|최신|노래|음악|목록|뉴스|확인|"
    r"켜서|켜\s*가지고|켜\s*놓고|켜고|열어서|열고|틀고)"
)
# "크롬 열고 ~ 찾아줘"처럼 '열고/켜서' + 후속 동작이 이어지는 연결형 복합 명령
_OPEN_LINK_VERB_RE = re.compile(r"(?:열고|켜고|열어서|켜서|켜\s*가지고|켜\s*놓고|띄우고|실행하고)")
_OPEN_FOLLOWUP_ACTION_RE = re.compile(
    r"(?:검색|찾아|찾고|틀어|재생|플레이|불러|보여|영상|최신|노래|음악|목록|뉴스|확인)"
)


def _is_compound_open_command(text: str) -> bool:
    """열기/켜기 동사 뒤에 검색·재생 등 후속 동작이 이어지는 복합 명령인지 판별한다."""
    t = _normalize_text(text)
    if not t or not _COMPOUND_OPEN_FOLLOWUP_RE.search(t):
        return False
    return True
_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_DOMAIN_RE = re.compile(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s\"'<>]*)?)\b", re.IGNORECASE)
_SEARCH_RE = re.compile(
    r"(.+?)\s*(?:을|를|이|가)?\s*(?:검색해\s?(?:줘|주세요)?|검색\s?좀\s?(?:해\s?(?:줘)?)?|찾아봐\s?(?:줘)?|찾아\s?줘)"
)
_SEARCH_PC_MARKERS = ("pc", "컴퓨터", "화면", "브라우저", "크롬", "엣지", "인터넷", "스카이다이브", "구글", "네이버", "유튜브")

_APP_TARGETS: tuple[tuple[str, str], ...] = (
    ("메모장", "notepad"),
    ("계산기", "calc"),
    ("그림판", "mspaint"),
    ("파일 탐색기", "explorer"),
    ("탐색기", "explorer"),
    ("크롬", "chrome"),
    ("엣지", "msedge"),
    ("유튜브", "https://www.youtube.com"),
    ("네이버", "https://www.naver.com"),
    ("구글", "https://www.google.com"),
    ("노션", "https://www.notion.so"),
)


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def detect_pc_intent(text: str) -> SkydiveIntent | None:
    """문장이 Skydive PC 제어 요청인지 판별한다. 아니면 None(일반 LLM 대화로 넘김)."""
    t = _normalize_text(text)
    if not t:
        return None
    m = _CLICK_RE.search(t)
    if m:
        return SkydiveIntent("click", x=int(m.group(1)), y=int(m.group(2)), label=m.group(0))
    if _SCREENSHOT_RE.search(t):
        return SkydiveIntent("screenshot", label="화면 캡처")
    if _APPS_RE.search(t):
        return SkydiveIntent("apps", label="열려 있는 창 목록")
    if _SYSINFO_RE.search(t):
        return SkydiveIntent("system_info", label="시스템 정보")
    if _DOM_RE.search(t):
        return SkydiveIntent("dom", label="브라우저 탭 구조")
    if _TYPE_RE.search(t):
        q = _QUOTED_RE.search(t)
        if q:
            return SkydiveIntent("type", arg=q.group(1).strip(), label="텍스트 입력")
        m2 = _TYPE_VALUE_RE.search(t)
        if m2:
            val = m2.group(1).strip()
            # "메모장에 안녕" 같은 앞머리에서 대상 앱 표현은 제거
            val = re.sub(r"^(?:메모장|탐색기|브라우저|검색창|입력창)(?:에|에서|으로)\s*", "", val).strip()
            if val:
                return SkydiveIntent("type", arg=val, label="텍스트 입력")
        m3 = re.search(r"(?:메모장|검색창|입력창|창)(?:에|에서|으로)\s*(.+?)\s*(?:입력|타이핑|쳐)", t)
        if m3:
            return SkydiveIntent("type", arg=m3.group(1).strip(), label="텍스트 입력")
        return SkydiveIntent("type", arg="", label="텍스트 입력")
    if (
        _OPEN_LINK_VERB_RE.search(t)
        and _OPEN_FOLLOWUP_ACTION_RE.search(t)
        and (_OPEN_SUBJECT_RE.search(t) or _URL_RE.search(t) or _DOMAIN_RE.search(t))
    ):
        # v1.19.4: "크롬 열고 ~ 찾아줘", "유튜브 켜서 ~ 검색"처럼 열기/켜기 뒤에 후속 동작이 이어지는 복합 명령
        return None
    if _OPEN_VERB_RE.search(t) and (_OPEN_SUBJECT_RE.search(t) or _URL_RE.search(t) or _DOMAIN_RE.search(t)):
        # v1.19.4: "유튜브 켜 가지고 ~ 틀어 줘" 같은 복합 명령은 Skydive 단발 열기로 가로채지 않고
        # LLM 도구 루프(youtube.search_and_play 등)가 뒷말까지 처리하게 넘긴다.
        if _is_compound_open_command(t):
            return None
        url = _URL_RE.search(t)
        if url:
            return SkydiveIntent("open", arg=url.group(0), label=f"{url.group(0)} 열기")
        domain = _DOMAIN_RE.search(t)
        if domain and _OPEN_SUBJECT_RE.search(t) is None:
            target = domain.group(1)
            if not target.lower().startswith("http"):
                target = "https://" + target
            return SkydiveIntent("open", arg=target, label=f"{domain.group(1)} 열기")
        for kw, target in _APP_TARGETS:
            if kw in t:
                return SkydiveIntent("open", arg=target, label=f"{kw} 열기")
        if _OPEN_SUBJECT_RE.search(t):
            return SkydiveIntent("open", arg="", label="웹사이트 열기")
    m = _SEARCH_RE.search(t)
    if m:
        lowered = t.lower()
        has_marker = any(k in lowered for k in _SEARCH_PC_MARKERS)
        if has_marker:
            query = m.group(1).strip()
            query = re.sub(
                r"^(?:pc|컴퓨터|화면|브라우저|크롬|엣지|인터넷|스카이다이브|구글|네이버|유튜브)\s*(?:에서|으로|에|로)?\s*",
                "",
                query,
                flags=re.IGNORECASE,
            ).strip()
            if query:
                return SkydiveIntent("search", arg=query, label=f"'{query}' 검색")
    return None


def _is_sensitive_control(text: str) -> bool:
    low = str(text or "").lower()
    return any(kw in low for kw in SENSITIVE_CONTROL_KEYWORDS)


def _has_batchim(word: str) -> bool:
    """마지막 글자에 받침이 있는지(한글 음절·숫자 발음 기준) — 조사 을/를 선택용."""
    s = str(word or "").strip()
    if not s:
        return False
    ch = s[-1]
    if "가" <= ch <= "힣":
        return (ord(ch) - 0xAC00) % 28 != 0
    if ch.isdigit():
        return ch in "013678"
    return False


def _object_particle(word: str) -> str:
    return "을" if _has_batchim(word) else "를"


def format_control_success_ko(plan: dict[str, Any] | None, desc: str = "") -> str:
    """v1.19.4: PC 조작 성공 응답을 깔끔한 한국어 한 문장으로 정리한다(raw JSON·기술 로그 금지).

    예: open_via_run(\"https://www.youtube.com\", \"유튜브 열기\") → \"유튜브를 열었어요.\"
    """
    data = plan if isinstance(plan, dict) else {}
    op = str(data.get("op") or "").strip()
    if op == "open_via_run":
        label = str(desc or "").strip()
        if label.endswith(" 열기"):
            label = label[:-3].strip()
        subject = label or str(data.get("target") or "").strip()
        if subject.lower().startswith(("http://", "https://")):
            return f"{subject} 페이지를 열었어요."
        if subject:
            return f"{subject}{_object_particle(subject)} 열었어요."
        return "열었어요."
    if op == "search":
        query = str(data.get("query") or "").strip()
        if query:
            return f"'{query}'{_object_particle(query)} 검색했어요."
        return "검색했어요."
    if op == "type":
        text = str(data.get("text") or "").strip()
        short = text[:40] + ("…" if len(text) > 40 else "")
        if short:
            return f"'{short}'{_object_particle(short)} 입력했어요."
        return "입력했어요."
    if op == "click":
        return f"({data.get('x')}, {data.get('y')}) 위치를 클릭했어요."
    clean = re.sub(r"\s+", " ", str(desc or "")).strip()
    return f"했어요: {clean}" if clean else "완료했어요."


# ---------------------------------------------------------------------------
# 승인 연동 브리지
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class SkydiveResponse:
    ok: bool
    kind: str
    text: str
    handled: bool = True
    needs_approval: bool = False
    action_id: str = ""


_MAX_FIELD_CHARS = 1500


class SkydiveBridge:
    """채팅·호출어·리모컨 문장을 Skydive 도구 호출로 잇는 최소 진입점."""

    def __init__(
        self,
        config: SkydiveConfig | dict[str, Any] | None = None,
        *,
        base_dir: str | Path | None = None,
        client: SkydiveClient | None = None,
        approvals: Any = None,
        tracker: Any = None,
    ) -> None:
        if isinstance(config, SkydiveConfig):
            self.cfg = config
        else:
            self.cfg = SkydiveConfig.from_dict(config or {})
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self.client = client or SkydiveClient(self.cfg, base_dir=self.base_dir)
        self._approvals = approvals
        self._tracker = tracker

    # -- 내부 --------------------------------------------------------------
    def _get_tracker(self) -> Any:
        if self._tracker is None:
            try:
                from aki_agent.progress import get_progress_tracker

                self._tracker = get_progress_tracker()
            except Exception:
                return None
        return self._tracker

    def _get_approvals(self) -> Any:
        if self._approvals is None:
            from aki_agent.approval import ApprovalQueue

            self._approvals = ApprovalQueue(self.base_dir / "pending_actions.json")
        return self._approvals

    def _limit(self, text: str) -> str:
        return _truncate(text, int(self.cfg.max_text_chars))

    # -- 공개: 문장 처리 ---------------------------------------------------
    def handle_text(self, text: str) -> SkydiveResponse | None:
        """PC 조작 의도면 실행(또는 승인 요청)하고 응답을, 일반 문장이면 None을 반환한다."""
        intent = detect_pc_intent(text)
        if intent is None:
            return None
        if not self.cfg.enabled:
            return SkydiveResponse(
                ok=False,
                kind=intent.kind,
                text="스카이다이브 PC 제어가 설정에서 꺼져 있어요(config/agent.json의 skydive.enabled).",
            )
        if intent.kind in ("screenshot", "apps", "system_info", "dom"):
            return self._handle_read(intent)
        return self._handle_control(intent, original_text=text)

    def _handle_read(self, intent: SkydiveIntent) -> SkydiveResponse:
        tracker = self._get_tracker()
        stages = {
            "screenshot": ["화면 캡처·이미지 저장"],
            "apps": ["열려 있는 창 목록 요청"],
            "system_info": ["시스템 정보 요청"],
            "dom": ["브라우저 탭 구조 요청"],
        }.get(intent.kind, [intent.label or "요청"])
        title = f"PC 확인: {intent.label or intent.kind}"
        if tracker is not None:
            tracker.start(title, stages)
        try:
            if intent.kind == "screenshot":
                frame = self.client.screenshot()
                reply = "화면을 찍었어요.\n" + frame.summary()
            elif intent.kind == "apps":
                res = self.client.ax("apps")
                if res.is_error:
                    raise SkydiveRpcError(self._limit(res.text() or "창 목록을 읽지 못했어요."))
                reply = "열려 있는 창 목록이에요.\n" + self._limit(res.text() or "(목록이 비어 있어요)")
            elif intent.kind == "system_info":
                res = self.client.system_info()
                if res.is_error:
                    raise SkydiveRpcError(self._limit(res.text() or "시스템 정보를 읽지 못했어요."))
                body = res.text()
                if not body and res.structured is not None:
                    body = json.dumps(res.structured, ensure_ascii=False)
                reply = "시스템 정보예요.\n" + self._limit(body or "(내용이 비어 있어요)")
            else:  # dom
                res = self.client.dom()
                if res.is_error:
                    raise SkydiveRpcError(self._limit(res.text() or "브라우저 탭 구조를 읽지 못했어요(확장 프로그램 필요)."))
                reply = "브라우저 탭 구조예요.\n" + self._limit(res.text() or "(내용이 비어 있어요)")
            if tracker is not None:
                tracker.finish(True, f"{intent.label or intent.kind} 완료")
            return SkydiveResponse(ok=True, kind=intent.kind, text=reply)
        except SkydiveError as exc:
            if tracker is not None:
                tracker.finish(False, str(exc))
            return SkydiveResponse(ok=False, kind=intent.kind, text=str(exc))
        except Exception as exc:  # 예상하지 못한 오류도 크래시 없이 안내
            msg = f"PC 확인 중 문제가 생겼어요: {exc}"
            if tracker is not None:
                tracker.finish(False, msg)
            return SkydiveResponse(ok=False, kind=intent.kind, text=msg)

    def _build_control_plan(self, intent: SkydiveIntent) -> tuple[dict[str, Any], str]:
        if intent.kind == "open":
            if not intent.arg:
                return {}, "어떤 주소를 열까요? 주소나 사이트 이름을 말해 주세요."
            return {"op": "open_via_run", "target": intent.arg}, f"{intent.label or intent.arg}"
        if intent.kind == "search":
            return {"op": "search", "query": intent.arg}, f"{intent.label or ('검색: ' + intent.arg)}"
        if intent.kind == "type":
            if not intent.arg:
                return {}, "무엇을 입력할까요? 입력할 문장을 따옴표로 말해 주세요."
            return {"op": "type", "text": intent.arg}, f"텍스트 입력: {intent.arg[:40]}"
        if intent.kind == "click":
            return {"op": "click", "x": intent.x, "y": intent.y}, f"({intent.x}, {intent.y}) 클릭"
        return {}, "알 수 없는 PC 조작 요청이에요."

    def _handle_control(self, intent: SkydiveIntent, *, original_text: str) -> SkydiveResponse:
        plan, desc = self._build_control_plan(intent)
        if not plan:
            return SkydiveResponse(ok=False, kind=intent.kind, text=desc)
        need_approval = self.cfg.require_approval or _is_sensitive_control(original_text)
        if need_approval:
            try:
                queue = self._get_approvals()
                action = queue.enqueue(
                    "skydive_control",
                    f"PC 조작: {desc}",
                    {"plan": plan, "request": str(original_text)},
                )
            except Exception as exc:
                return SkydiveResponse(ok=False, kind=intent.kind, text=f"PC 조작 승인 요청을 저장하지 못했어요: {exc}")
            return SkydiveResponse(
                ok=True,
                kind=intent.kind,
                text=(
                    f"PC 조작 승인이 필요해요: {desc}\n"
                    f"승인하면 실행할게요. (승인 ID: {action.action_id} → run.bat approvals approve {action.action_id} --execute)"
                ),
                needs_approval=True,
                action_id=action.action_id,
            )
        return self._execute_control(plan, desc, kind=intent.kind)

    def _execute_control(self, plan: dict[str, Any], desc: str, *, kind: str = "control") -> SkydiveResponse:
        tracker = self._get_tracker()
        if tracker is not None:
            tracker.start(f"PC 조작: {desc}", ["화면 준비", "조작 실행"])
        try:
            op = plan.get("op")
            stage_fn = (lambda idx: tracker.set_stage(idx)) if tracker is not None else None
            if op == "open_via_run":
                results = self.client.open_via_run(str(plan.get("target", "")), on_stage=stage_fn)
            elif op == "search":
                results = self.client.search_web(str(plan.get("query", "")), on_stage=stage_fn)
            elif op == "type":
                results = [
                    self.client.keyboard(
                        "type", text=str(plan.get("text", "")), on_frame_ready=stage_fn
                    )
                ]
            elif op == "click":
                results = [
                    self.client.mouse(
                        "click",
                        x=plan.get("x"),
                        y=plan.get("y"),
                        button=str(plan.get("button") or "left"),
                        on_frame_ready=stage_fn,
                    )
                ]
            else:
                raise SkydiveConfigError(f"알 수 없는 PC 조작 계획이에요: {op}")
            for res in results:
                if res is not None and res.is_error:
                    raise SkydiveRpcError(self._limit(res.text() or "PC 조작이 거절됐어요."))
            # v1.19.4: raw JSON({"focus":...})·'Monitor 1: input sent.' 같은 내부 기술 로그를 답변에 붙이지 않는다.
            lines = [format_control_success_ko(plan, desc)]
            for res in results:
                if res is None:
                    continue
                for path in res.saved_images:
                    lines.append(f"결과 화면 저장: {path}")
            if tracker is not None:
                tracker.finish(True, f"{desc} 완료")
            return SkydiveResponse(ok=True, kind=kind, text="\n".join(lines))
        except SkydiveError as exc:
            if tracker is not None:
                tracker.finish(False, str(exc))
            return SkydiveResponse(ok=False, kind=kind, text=str(exc))
        except Exception as exc:
            msg = f"PC 조작 중 문제가 생겼어요: {exc}"
            if tracker is not None:
                tracker.finish(False, msg)
            return SkydiveResponse(ok=False, kind=kind, text=msg)

    # -- 승인된 작업 실행 --------------------------------------------------
    def execute_pending_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """approval.py의 `skydive_control` 항목을 승인 후 실행한다."""
        plan = payload.get("plan") if isinstance(payload, dict) else None
        if not isinstance(plan, dict) or not plan.get("op"):
            raise SkydiveError("승인된 PC 조작 계획이 비어 있어요.")
        desc = str(payload.get("request") or plan.get("op"))
        res = self._execute_control(plan, desc, kind="approved")
        return {"ok": res.ok, "text": res.text}

    # -- 상태 요약(CLI status) --------------------------------------------
    def status(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "enabled": self.cfg.enabled,
            "endpoint": self.cfg.endpoint,
            "approval_mode": self.cfg.approval_mode,
            "token_file_exists": self.client.token_path().is_file(),
        }
        try:
            tools = self.client.list_tools()
            info["connected"] = True
            info["tools"] = [str(t.get("name", "")) for t in tools]
        except SkydiveError as exc:
            info["connected"] = False
            info["error"] = str(exc)
        return info


def build_skydive_handler(
    cfg_raw: dict[str, Any] | None,
    *,
    base_dir: str | Path | None = None,
    approvals: Any = None,
    tracker: Any = None,
) -> Callable[[str], SkydiveResponse | None] | None:
    """config의 `skydive` 섹션이 켜져 있으면 Brain에 넘길 handle_text 콜백을 만든다."""
    if not isinstance(cfg_raw, dict):
        return None
    data = cfg_raw.get("skydive")
    if not isinstance(data, dict) or not bool(data.get("enabled", True)):
        return None
    try:
        sk_cfg = SkydiveConfig.from_dict(data)
    except SkydiveConfigError:
        # 잘못된 엔드포인트(외부 주소 등)는 PC 제어를 끄고 일반 대화로 유지한다.
        return None
    bridge = SkydiveBridge(sk_cfg, base_dir=base_dir, approvals=approvals, tracker=tracker)
    return bridge.handle_text


def execute_skydive_action(action: Any, cfg: Any) -> dict[str, Any]:
    """cli `approvals approve <id> --execute` 에서 skydive_control 항목을 실행한다."""
    payload = dict(getattr(action, "payload", {}) or {})
    sk_cfg = SkydiveConfig.from_dict((cfg.raw.get("skydive") or {}) if hasattr(cfg, "raw") else {})
    base_dir = getattr(cfg, "base_dir", None)
    approvals_holder = None
    try:
        from aki_agent.approval import ApprovalQueue

        if base_dir is not None and hasattr(cfg, "pending_actions_file"):
            approvals_holder = ApprovalQueue(cfg.pending_actions_file)
    except Exception:
        approvals_holder = None
    bridge = SkydiveBridge(sk_cfg, base_dir=base_dir, approvals=approvals_holder)
    return bridge.execute_pending_payload(payload)
