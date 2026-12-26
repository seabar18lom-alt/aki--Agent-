"""aki-agent v0.6.0 폰용 경량 PWA 리모컨 HTTP API 서버.

보안 원칙:
- 기본 바인딩은 `127.0.0.1`이며, 설정으로 Tailscale IP(`100.64.0.0/10` 또는 `fd7a:115c:a1e0::/48`)만 추가 허용한다.
- `0.0.0.0`, `::`, 일반 LAN/공인 IP 바인딩은 즉시 거부한다(`RemoteAPIError`).
- 모든 `/api/*` 엔드포인트는 공유 토큰 헤더(`X-Aki-Token` 또는 `Authorization: Bearer <token>`) 인증이 필수이며
  누락·불일치·토큰 미설정 시 401 Unauthorized를 반환한다.
- 토큰 값은 코드나 설정 파일에 저장하지 않고 환경 변수(`AKI_REMOTE_TOKEN` 기본)로만 주입한다.
- 원격 버튼 실행은 `JobWatcher`의 동일한 화이트리스트·금지 정책·중복 차단·감사 로그를 그대로 사용한다.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import secrets
import sys
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

from aki_agent import __version__ as PACKAGE_VERSION
from aki_agent.job_watcher import ALLOWED_ACTIONS, JobWatcher

logger = logging.getLogger("aki_agent.remote_api")

DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_BIND_PORT = 8765
DEFAULT_TOKEN_ENV = "AKI_REMOTE_TOKEN"
MAX_REQUEST_BODY_BYTES = 256 * 1024

_TAILSCALE_IPV4_NET = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_IPV6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_ALLOWED_AUDIO_EXTS = frozenset({".wav", ".mp3"})
_ALLOWED_WEB_FILES = frozenset(
    {
        "index.html",
        "styles.css",
        "app.js",
        "manifest.webmanifest",
        "sw.js",
        "icon.svg",
    }
)


class RemoteAPIError(ValueError):
    """원격 API 바인딩/보안 설정 오류."""


def validate_bind_host(host: str, *, allow_tailscale: bool = True) -> str:
    """바인딩 호스트가 127.0.0.1(루프백) 또는 허용된 Tailscale IP인지 검증한다. 0.0.0.0 등은 거부."""
    raw = str(host or "").strip()
    if not raw:
        return DEFAULT_BIND_HOST
    if raw.lower() == "localhost":
        return "127.0.0.1"
    if raw in ("0.0.0.0", "::", "*"):
        raise RemoteAPIError(
            f"보안 정책상 '{raw}' 전체 인터페이스 바인딩은 금지되어 있습니다. "
            "127.0.0.1 또는 Tailscale IP(100.64.0.0/10)만 지정하세요."
        )
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError as exc:
        raise RemoteAPIError(
            f"유효하지 않은 remote_api.host입니다: '{raw}'. 127.0.0.1 또는 Tailscale IP만 허용됩니다."
        ) from exc

    if ip.is_unspecified:
        raise RemoteAPIError(f"전체 인터페이스 바인딩({raw})은 보안상 거부됩니다.")
    if ip.is_loopback:
        return str(ip)
    if allow_tailscale:
        if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_IPV4_NET:
            return str(ip)
        if isinstance(ip, ipaddress.IPv6Address) and ip in _TAILSCALE_IPV6_NET:
            return str(ip)
    raise RemoteAPIError(
        f"허용되지 않은 바인딩 주소입니다: '{raw}'. 127.0.0.1 또는 Tailscale IP(100.64.0.0/10)만 허용됩니다."
    )


def resolve_web_dir(base_dir: Path | None = None) -> Path:
    """PWA 정적 폴더(web/) 경로를 소스 실행과 PyInstaller frozen exe 모두에서 안전하게 찾는다."""
    candidates: list[Path] = []
    if base_dir is not None:
        candidates.append(Path(base_dir).resolve() / "web")
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(getattr(sys, "_MEIPASS")).resolve() / "web")
    candidates.append(Path(__file__).resolve().parent.parent / "web")
    for cand in candidates:
        if cand.exists() and (cand / "index.html").exists():
            return cand
    return candidates[0]


def _extract_request_token(headers: Any) -> str:
    direct = str(headers.get("X-Aki-Token") or "").strip()
    if direct:
        return direct
    auth = str(headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _constant_time_token_ok(provided: str, expected: str) -> bool:
    if not expected or not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


class _ThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _ThreadingHTTPServerV6(_ThreadingHTTPServer):
    import socket as _socket

    address_family = _socket.AF_INET6


class RemoteAPIServer:
    """로컬 루프백 / Tailscale 전용 토큰 인증 PWA 리모컨 HTTP 서버."""

    def __init__(
        self,
        api_cfg: dict[str, Any] | None = None,
        *,
        base_dir: Path | None = None,
        audio_dir: Path | None = None,
        web_dir: Path | None = None,
        job_watcher: JobWatcher | None = None,
        status_provider: Callable[[], dict[str, Any]] | None = None,
        chat_handler: Callable[[str, bool], dict[str, Any]] | None = None,
        token: str | None = None,
    ) -> None:
        cfg = dict(api_cfg or {})
        self.cfg = cfg
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self.audio_dir = Path(audio_dir).resolve() if audio_dir else (self.base_dir / "outputs" / "audio").resolve()
        self.web_dir = Path(web_dir).resolve() if web_dir else resolve_web_dir(self.base_dir)
        self.enabled = bool(cfg.get("enabled", False))
        self.allow_tailscale = bool(cfg.get("allow_tailscale", True))
        self.host = validate_bind_host(
            str(cfg.get("host") or DEFAULT_BIND_HOST),
            allow_tailscale=self.allow_tailscale,
        )
        raw_port = cfg.get("port", DEFAULT_BIND_PORT)
        self.port = int(DEFAULT_BIND_PORT if raw_port is None else raw_port)
        if not (0 <= self.port <= 65535):
            raise RemoteAPIError(f"유효하지 않은 포트 번호입니다: {self.port}")
        self.token_env = str(cfg.get("token_env") or DEFAULT_TOKEN_ENV).strip() or DEFAULT_TOKEN_ENV
        self._explicit_token = token
        self.job_watcher = job_watcher or JobWatcher({}, base_dir=self.base_dir)
        self._status_provider = status_provider
        self._chat_handler = chat_handler

        self._httpd: _ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def resolve_token(self) -> str:
        if self._explicit_token is not None:
            return str(self._explicit_token).strip()
        return os.environ.get(self.token_env, "").strip()

    @property
    def is_running(self) -> bool:
        return self._httpd is not None and self._thread is not None and self._thread.is_alive()

    @property
    def actual_port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self.port

    @property
    def base_url(self) -> str:
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host_fmt}:{self.actual_port}"

    def _build_status_payload(self) -> dict[str, Any]:
        extra = self._status_provider() if self._status_provider else {}
        return {
            "ok": True,
            "version": PACKAGE_VERSION,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "bind_host": self.host,
            "bind_port": self.actual_port,
            "job_watcher": {
                "enabled": self.job_watcher.enabled,
                "running": self.job_watcher.is_running,
                "allowed_actions": sorted(ALLOWED_ACTIONS),
                "allowed_apps": sorted(self.job_watcher.allowed_apps.keys()),
                "allowed_repos": sorted(self.job_watcher.allowed_repos.keys()),
                "allow_shutdown": self.job_watcher.allow_shutdown,
            },
            "agent": extra if isinstance(extra, dict) else {},
        }

    def _make_handler_class(self):
        api_server = self

        class _Handler(BaseHTTPRequestHandler):
            server_version = f"aki-remote/{PACKAGE_VERSION}"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                logger.debug("[RemoteAPI] " + format, *args)

            def _send_json(self, status_code: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _send_bytes(self, status_code: int, content_type: str, data: bytes, cache_control: str = "no-cache") -> None:
                self.send_response(status_code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", cache_control)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)

            def _require_auth(self) -> bool:
                expected = api_server.resolve_token()
                provided = _extract_request_token(self.headers)
                if not _constant_time_token_ok(provided, expected):
                    msg = (
                        f"서버 인증 토큰({api_server.token_env})이 설정되지 않았습니다."
                        if not expected
                        else "인증 토큰이 누락되었거나 일치하지 않습니다."
                    )
                    self._send_json(
                        HTTPStatus.UNAUTHORIZED,
                        {"ok": False, "error_code": "unauthorized", "error": msg},
                        extra_headers={"WWW-Authenticate": 'Bearer realm="aki-remote"'},
                    )
                    return False
                return True

            def _read_json_body(self) -> dict[str, Any] | None:
                raw_len = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_len)
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Content-Length가 올바르지 않습니다."})
                    return None
                if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                    self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "요청 본문이 너무 큽니다."})
                    return None
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "요청 본문이 유효한 JSON이 아닙니다."})
                    return None
                if not isinstance(data, dict):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON 객체(dict)가 필요합니다."})
                    return None
                return data

            def _serve_web_file(self, rel_name: str) -> None:
                name = rel_name.lstrip("/") or "index.html"
                if "/" in name or "\\" in name or name not in _ALLOWED_WEB_FILES:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "파일을 찾을 수 없습니다."})
                    return
                target = (api_server.web_dir / name).resolve()
                if not target.exists() or not target.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"PWA 리소스 없음: {name}"})
                    return
                if name.endswith(".webmanifest"):
                    ctype = "application/manifest+json; charset=utf-8"
                elif name.endswith(".svg"):
                    ctype = "image/svg+xml"
                elif name.endswith(".js"):
                    ctype = "application/javascript; charset=utf-8"
                elif name.endswith(".css"):
                    ctype = "text/css; charset=utf-8"
                elif name.endswith(".html"):
                    ctype = "text/html; charset=utf-8"
                else:
                    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
                self._send_bytes(HTTPStatus.OK, ctype, target.read_bytes())

            def _serve_audio_file(self, filename: str) -> None:
                clean = unquote(filename)
                if not clean or Path(clean).name != clean or ".." in clean or "/" in clean or "\\" in clean:
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "허용되지 않은 오디오 파일명입니다."})
                    return
                if Path(clean).suffix.lower() not in _ALLOWED_AUDIO_EXTS:
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "허용되지 않은 오디오 확장자입니다."})
                    return
                audio_root = api_server.audio_dir.resolve()
                target = (audio_root / clean).resolve()
                if audio_root not in target.parents or not target.is_file() or target.stat().st_size == 0:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "오디오 파일을 찾을 수 없습니다."})
                    return
                ctype = "audio/wav" if target.suffix.lower() == ".wav" else "audio/mpeg"
                self._send_bytes(HTTPStatus.OK, ctype, target.read_bytes(), cache_control="no-store")

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path

                if path == "/" or path.lstrip("/") in _ALLOWED_WEB_FILES:
                    self._serve_web_file(path)
                    return

                if path == "/api/status":
                    if not self._require_auth():
                        return
                    self._send_json(HTTPStatus.OK, api_server._build_status_payload())
                    return

                if path == "/api/jobs":
                    if not self._require_auth():
                        return
                    qs = parse_qs(parsed.query)
                    try:
                        limit = int((qs.get("limit") or ["20"])[0])
                    except ValueError:
                        limit = 20
                    jobs = api_server.job_watcher.recent_jobs(limit=limit)
                    self._send_json(HTTPStatus.OK, {"ok": True, "jobs": jobs})
                    return

                if path.startswith("/api/audio/"):
                    if not self._require_auth():
                        return
                    self._serve_audio_file(path[len("/api/audio/"):])
                    return

                if path.startswith("/api/"):
                    if not self._require_auth():
                        return
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "알 수 없는 경로입니다."})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path

                if not self._require_auth():
                    return

                body = self._read_json_body()
                if body is None:
                    return

                if path == "/api/chat":
                    msg = str(body.get("message") or body.get("text") or "").strip()
                    if not msg:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "메시지가 비어 있습니다."})
                        return
                    want_speak = bool(body.get("speak", True))
                    if api_server._chat_handler is None:
                        self._send_json(
                            HTTPStatus.SERVICE_UNAVAILABLE,
                            {"ok": False, "error": "채팅 엔진 핸들러가 연결되어 있지 않습니다."},
                        )
                        return
                    try:
                        out = api_server._chat_handler(msg, want_speak)
                    except Exception as exc:
                        logger.exception("[RemoteAPI] 채팅 처리 실패")
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": f"채팅 처리 오류: {exc}"})
                        return
                    audio_file = str(out.get("audio_file") or "").strip()
                    audio_url = f"/api/audio/{Path(audio_file).name}" if audio_file else ""
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "reply": str(out.get("reply") or ""),
                            "provider": str(out.get("provider") or ""),
                            "model": str(out.get("model") or ""),
                            "voice_status": str(out.get("voice_status") or ""),
                            "audio_url": audio_url,
                        },
                    )
                    return

                if path == "/api/remote/action":
                    job = dict(body)
                    if not str(job.get("request_id") or "").strip():
                        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                        job["request_id"] = f"remote_{stamp}_{secrets.token_hex(4)}"
                    res = api_server.job_watcher.execute_job_dict(job, source="remote_api")
                    if res.status == "done":
                        self._send_json(HTTPStatus.OK, {"ok": True, **res.to_dict()})
                        return
                    if res.error_code.startswith("forbidden_") or res.error_code == "action_not_whitelisted":
                        code = HTTPStatus.FORBIDDEN
                    elif res.error_code == "duplicate_request_id":
                        code = HTTPStatus.CONFLICT
                    else:
                        code = HTTPStatus.BAD_REQUEST
                    self._send_json(code, {"ok": False, **res.to_dict()})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "알 수 없는 API 엔드포인트입니다."})

        return _Handler

    def start(self) -> str:
        if self.is_running:
            return self.base_url
        handler_cls = self._make_handler_class()
        server_cls = _ThreadingHTTPServerV6 if ":" in self.host else _ThreadingHTTPServer
        self._httpd = server_cls((self.host, self.port), handler_cls)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="aki-remote-api")
        self._thread.start()
        logger.info("[RemoteAPI] 리모컨 서버 시작: %s (토큰 환경변수=%s)", self.base_url, self.token_env)
        return self.base_url

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None

    def __enter__(self) -> RemoteAPIServer:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()
