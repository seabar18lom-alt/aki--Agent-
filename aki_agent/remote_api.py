"""aki-agent v1.15.0 폰 아키 나전칠기 리모컨(Tailscale + PWA 홈화면 설치) HTTP API 서버.

보안 원칙:
- 기본 바인딩은 `127.0.0.1`이며, 설정으로 Tailscale IP(`100.64.0.0/10` 또는 `fd7a:115c:a1e0::/48`)를 허용한다.
  사설 LAN IP(`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`)는 `allow_lan=true`를 명시한 경우에만 허용한다.
- `0.0.0.0`, `::`, `*`, 공인 IP 바인딩은 어떠한 경우에도 즉시 거부한다(`RemoteAPIError`).
- 모든 `/api/*` 엔드포인트는 Bearer 토큰(`Authorization: Bearer <token>` 또는 `X-Aki-Token`) 인증이 필수이며
  누락·불일치·토큰 미설정 시 `401 Unauthorized`를 반환한다.
  선택형 페어링 PIN(`POST /api/pair`)은 실패 횟수 제한(60초당 5회)과 상수시간 비교를 거쳐 세션 Bearer 토큰을 발급한다.
  v1.15.3: 원격 우체통 `remote.enable`이 `remote_api.token`이 비어 있을 때만 랜덤 토큰(`generate_remote_token`)을
  `config/agent.json`에 저장하며, 서버는 **명시 토큰 → 환경 변수(`AKI_REMOTE_TOKEN`) → 설정 `remote_api.token`** 순서로
  Bearer 토큰을 허용한다. 토큰 값은 응답·결과·로그 어디에도 남기지 않는다.
- v1.15.2: `issue_one_time_pin(ttl_sec=300)`으로 **5분 1회용 6자리 PIN**을 메모리에만 발급할 수 있다.
  `POST /api/pair`는 설정 PIN과 1회용 PIN을 모두 허용하며, 1회용 PIN은 성공 시 즉시 소비되어 재사용 불가·5분 만료·기존 실패 레이트리밋을 그대로 적용받는다.
  디스크(`agent.json` 등)에는 저장하지 않는다.
- 모든 요청의 `Host` 헤더를 허용된 루프백/Tailscale(/LAN) 호스트로 검증하고, 상태 변경 `POST` 요청은
  `Origin` 동일 출처 및 `Sec-Fetch-Site` CSRF 검사를 적용한다.
- 승인 결정(`/api/approvals/decide`)은 `ApprovalRunner`의 기존 3중 재앙급 명령 차단을 그대로 경유한다.
- 토큰·PIN 값은 코드에 저장하지 않고 환경 변수(`AKI_REMOTE_TOKEN` / `AKI_REMOTE_PIN`) 또는 런타임 메모리로 주입한다.
  (v1.15.3: `remote.enable`이 토큰이 비어 있을 때만 `config/agent.json`의 `remote_api.token`에 랜덤 토큰을 저장한다.)
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, unquote, urlparse

from aki_agent import __version__ as PACKAGE_VERSION
from aki_agent.cancel import (
    CANCEL_REASON_EMERGENCY,
    CANCEL_REASON_USER,
    OperationCancelled,
    active_cancel_token,
    cancel_all_active,
)
from aki_agent.job_watcher import ALLOWED_ACTIONS, JobWatcher
from aki_agent.pc_deck import DeckActionError, DeckController
from aki_agent.quiet_mode import QuietActionError, QuietController, QuietValueError, parse_quiet_set
from aki_agent.remote_blueprint import RemoteBlueprint, load_remote_blueprint
from aki_agent.voice import (
    OUTPUT_VOLUME_DEFAULT,
    OUTPUT_VOLUME_MAX,
    OUTPUT_VOLUME_MIN,
    coerce_output_volume,
    output_volume_percent,
    resolve_output_volume,
)

logger = logging.getLogger("aki_agent.remote_api")

DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_BIND_PORT = 8765
DEFAULT_TOKEN_ENV = "AKI_REMOTE_TOKEN"
DEFAULT_PAIRING_PIN_ENV = "AKI_REMOTE_PIN"
MAX_REQUEST_BODY_BYTES = 256 * 1024
SESSION_TOKEN_TTL_SEC = 24 * 3600
# v1.16.0: 24시간 세션 토큰을 디스크(data/remote_sessions.json)에 sha256 해시 + 만료시각으로 영속화
SESSION_STORE_FILENAME = "remote_sessions.json"
SESSION_STORE_VERSION = 1
MAX_SESSION_TOKENS = 32
_ACTION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PAIR_MAX_FAILURES = 5
PAIR_WINDOW_SEC = 60.0
#: v1.15.2: 5분 1회용 페어링 PIN
ONE_TIME_PIN_TTL_SEC = 300
ONE_TIME_PIN_MAX_TTL_SEC = 300
ONE_TIME_PIN_DIGITS = 6

MODEL_PRESET_7B = "qwen2.5:7b"
MODEL_PRESET_14B = "qwen2.5:14b-instruct-q4_K_M"

TAILSCALE_GUIDE_KO = (
    "Tailscale 안내: PC와 폰 모두 Tailscale을 설치·로그인한 뒤, "
    "PC의 Tailscale IP(100.x.y.z) 주소와 페어링 토큰으로 접속해 홈 화면에 추가하세요."
)

_TAILSCALE_IPV4_NET = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_IPV6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_LAN_IPV4_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_ALLOWED_AUDIO_EXTS = frozenset({".wav", ".mp3"})
_ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_ALLOWED_WEB_FILES = frozenset(
    {
        "index.html",
        "styles.css",
        "app.js",
        "manifest.webmanifest",
        "manifest.json",
        "sw.js",
        "icon.svg",
        "aki-avatar.png",
    }
)

_AKI_STATE_LABELS_KO: dict[str, str] = {
    "idle": "대기",
    "working": "작업",
    "talking": "대화",
}


class RemoteAPIError(ValueError):
    """원격 API 바인딩/보안 설정 오류."""


def _is_tailscale_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv4Address):
        return ip in _TAILSCALE_IPV4_NET
    return ip in _TAILSCALE_IPV6_NET


def _is_private_lan_ipv4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return isinstance(ip, ipaddress.IPv4Address) and any(ip in net for net in _LAN_IPV4_NETS)


def validate_bind_host(
    host: str,
    *,
    allow_tailscale: bool = True,
    allow_lan: bool = False,
) -> str:
    """바인딩 호스트가 127.0.0.1(루프백), 허용된 Tailscale IP, 또는(명시 시) 사설 LAN IP인지 검증한다.

    `0.0.0.0`, `::`, `*`, 공인 IP는 항상 거부한다.
    """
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
    if allow_tailscale and _is_tailscale_ip(ip):
        return str(ip)
    if allow_lan and _is_private_lan_ipv4(ip):
        return str(ip)
    raise RemoteAPIError(
        f"허용되지 않은 바인딩 주소입니다: '{raw}'. 127.0.0.1 또는 Tailscale IP(100.64.0.0/10)만 허용됩니다."
    )


def _parse_host_header(host_header: str) -> tuple[str, int | None]:
    """HTTP Host 헤더에서 (정규화된 호스트명/IP, 포트)를 안전하게 추출한다."""
    raw = str(host_header or "").strip()
    if not raw or any(ch in raw for ch in ("/", "\\", "@", " ", "\r", "\n")):
        return "", None
    parsed = urlparse(f"http://{raw}")
    hostname = (parsed.hostname or "").strip().lower()
    try:
        port = parsed.port
    except ValueError:
        return "", None
    return hostname, port


def validate_host_header(
    host_header: str,
    *,
    bind_host: str,
    allow_tailscale: bool = True,
    allow_lan: bool = False,
) -> bool:
    """DNS 리바인딩 방지를 위해 요청 Host 헤더가 허용 범위인지 검증한다."""
    hostname, _port = _parse_host_header(host_header)
    if not hostname:
        return False
    if hostname in ("localhost", "127.0.0.1", "::1"):
        return True
    norm_bind = str(bind_host or "").strip().lower().strip("[]")
    if norm_bind and hostname == norm_bind:
        return True
    if allow_tailscale and hostname.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if allow_tailscale and _is_tailscale_ip(ip):
        return True
    if allow_lan and _is_private_lan_ipv4(ip):
        return True
    return False


def validate_csrf_headers(headers: Any, *, host_header: str) -> tuple[bool, str, str]:
    """상태 변경 요청(POST)의 CSRF 방어 검사(Sec-Fetch-Site & Origin 동일 출처)."""
    sec_fetch = str(headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch == "cross-site":
        return False, "csrf_cross_site", "교차 사이트 요청(Sec-Fetch-Site: cross-site)은 차단되었습니다."

    origin = str(headers.get("Origin") or "").strip()
    if not origin:
        return True, "", ""
    if origin.lower() == "null":
        return False, "csrf_origin_mismatch", "null Origin 요청은 CSRF 보안 정책상 차단되었습니다."
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False, "csrf_origin_mismatch", "유효하지 않은 Origin 헤더입니다."

    req_host, req_port = _parse_host_header(host_header)
    if not req_host:
        return False, "invalid_host", "유효하지 않은 Host 헤더입니다."
    orig_host = (parsed.hostname or "").strip().lower()
    try:
        orig_port = parsed.port
    except ValueError:
        return False, "csrf_origin_mismatch", "유효하지 않은 Origin 포트입니다."

    default_port = 443 if parsed.scheme == "https" else 80
    eff_orig_port = orig_port if orig_port is not None else default_port
    eff_req_port = req_port if req_port is not None else default_port
    if orig_host != req_host or eff_orig_port != eff_req_port:
        return False, "csrf_origin_mismatch", f"Origin({origin})이 서버 Host({host_header})와 일치하지 않습니다."
    return True, "", ""


def detect_tailscale_ips() -> list[str]:
    """현재 호스트에 할당된 Tailscale IPv4/IPv6 주소를 읽기 전용으로 탐지한다."""
    found: list[str] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None)
        for info in infos:
            raw_ip = str(info[4][0] or "").split("%", 1)[0]
            try:
                ip = ipaddress.ip_address(raw_ip)
            except ValueError:
                continue
            if _is_tailscale_ip(ip) and str(ip) not in found:
                found.append(str(ip))
    except Exception:
        pass
    if not found:
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                ["tailscale", "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
                creationflags=creationflags,
            )
            if proc.returncode == 0:
                for line in (proc.stdout or "").splitlines():
                    cand = line.strip()
                    try:
                        ip = ipaddress.ip_address(cand)
                    except ValueError:
                        continue
                    if _is_tailscale_ip(ip) and str(ip) not in found:
                        found.append(str(ip))
        except Exception:
            pass
    return found


def generate_remote_token() -> str:
    """v1.15.3: `remote.enable`이 설정에 저장할 안전한 랜덤 Bearer 토큰(URL-safe 43자)을 만든다.

    세션 토큰(`issue_session_token`)과 같은 32바이트 CSPRNG(`secrets.token_urlsafe(32)`)를 쓴다.
    이 함수의 반환값은 결과 JSON·MD·로그에 절대 남기지 않는다.
    """
    return secrets.token_urlsafe(32)


def detect_tailscale_ipv4() -> str:
    """v1.15.3: 현재 PC에 할당된 Tailscale IPv4(100.64.0.0/10) 첫 주소를 돌려준다(없으면 빈 문자열)."""
    for cand in detect_tailscale_ips():
        try:
            ip = ipaddress.ip_address(str(cand).strip())
        except ValueError:
            continue
        if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_IPV4_NET:
            return str(ip)
    return ""


def build_remote_connection_info(
    api_cfg: Mapping[str, Any] | None,
    *,
    actual_port: int | None = None,
    token: str = "",
    pairing_pin: str = "",
    running: bool = False,
    tailscale_ips: list[str] | None = None,
) -> dict[str, Any]:
    """트레이/설정 창/HUD에 표시할 폰 리모컨 접속 주소·토큰 상태·Tailscale 안내 정보를 만든다."""
    cfg = dict(api_cfg or {})
    host = str(cfg.get("host") or DEFAULT_BIND_HOST).strip() or DEFAULT_BIND_HOST
    port = int(actual_port if actual_port is not None else (cfg.get("port") or DEFAULT_BIND_PORT))
    token_env = str(cfg.get("token_env") or DEFAULT_TOKEN_ENV).strip() or DEFAULT_TOKEN_ENV
    pin_env = str(cfg.get("pairing_pin_env") or DEFAULT_PAIRING_PIN_ENV).strip() or DEFAULT_PAIRING_PIN_ENV

    host_fmt = f"[{host}]" if ":" in host else host
    bind_url = f"http://{host_fmt}:{port}"
    ts_ips = list(tailscale_ips) if tailscale_ips is not None else detect_tailscale_ips()
    tailscale_url = ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        try:
            if _is_tailscale_ip(ipaddress.ip_address(host)):
                tailscale_url = bind_url
        except ValueError:
            pass
    if not tailscale_url and ts_ips:
        ts0 = ts_ips[0]
        ts_fmt = f"[{ts0}]" if ":" in ts0 else ts0
        tailscale_url = f"http://{ts_fmt}:{port}"

    clean_token = str(token or "").strip()
    clean_pin = str(pairing_pin or "").strip()
    token_masked = (
        f"{clean_token[:4]}••••{clean_token[-2:]}"
        if len(clean_token) >= 8
        else ("••••" if clean_token else "(미설정)")
    )
    pin_masked = f"{clean_pin[:2]}••••" if len(clean_pin) >= 4 else ("••••" if clean_pin else "(미설정)")

    return {
        "enabled": bool(cfg.get("enabled", False)),
        "running": bool(running),
        "bind_host": host,
        "port": port,
        "url": tailscale_url or bind_url,
        "bind_url": bind_url,
        "tailscale_url": tailscale_url,
        "tailscale_ips": ts_ips,
        "token_env": token_env,
        "token_present": bool(clean_token),
        "token_masked": token_masked,
        "pairing_pin_env": pin_env,
        "pairing_pin_present": bool(clean_pin),
        "pairing_pin_masked": pin_masked,
        "tailscale_guide": TAILSCALE_GUIDE_KO,
    }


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


def resolve_avatar_file(base_dir: Path | None = None, web_dir: Path | None = None) -> Path | None:
    """공식 아키 초상 PNG(`assets/aki_mini_avatar.png`) 경로를 소스·frozen exe 모두에서 찾는다."""
    candidates: list[Path] = []
    if web_dir is not None:
        candidates.append(Path(web_dir).resolve() / "aki-avatar.png")
    if base_dir is not None:
        candidates.append(Path(base_dir).resolve() / "assets" / "aki_mini_avatar.png")
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(getattr(sys, "_MEIPASS")).resolve() / "assets" / "aki_mini_avatar.png")
    pkg_root = Path(__file__).resolve().parent.parent
    candidates.append(pkg_root / "assets" / "aki_mini_avatar.png")
    candidates.append(pkg_root / "web" / "aki-avatar.png")
    for cand in candidates:
        if cand.exists() and cand.is_file() and cand.stat().st_size > 0:
            return cand
    return None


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


def _normalize_one_time_pin(provided: str) -> str:
    """`482 917`·`482-917`처럼 띄어쓰기·하이픈이 섞인 입력에서 구분자를 지운다."""
    raw = str(provided or "").strip()
    for ch in (" ", "\t", "\u00a0", "-"):
        raw = raw.replace(ch, "")
    return raw


def _infer_model_tier(model_name: str) -> str:
    low = str(model_name or "").strip().lower()
    if "14b" in low:
        return "14b"
    if "7b" in low:
        return "7b"
    return "custom"


def _normalize_mobile_stats(raw_stats: Mapping[str, Any] | None) -> dict[str, Any]:
    """`system_stats.collect_system_stats` 결과를 모바일 게이지 바용 구조로 정규화한다."""
    s = raw_stats if isinstance(raw_stats, Mapping) else {}
    cpu_pct = s.get("cpu_percent")
    ram_pct = s.get("ram_percent")
    ram_used = s.get("ram_used_gb")
    ram_total = s.get("ram_total_gb")

    gpu_obj = s.get("gpu") if isinstance(s.get("gpu"), Mapping) else None
    gpu_name = ""
    vram_used_mb: float | None = None
    vram_total_mb: float | None = None
    vram_free_mb: float | None = None
    vram_pct: float | None = None
    gpu_pct: float | None = None

    if gpu_obj is not None:
        gpu_name = str(gpu_obj.get("name") or "GPU").strip()
        raw_used = gpu_obj.get("vram_used_mb")
        raw_total = gpu_obj.get("vram_total_mb")
        raw_free = gpu_obj.get("vram_free_mb")
        if isinstance(raw_used, (int, float)):
            vram_used_mb = round(float(raw_used), 1)
        if isinstance(raw_total, (int, float)):
            vram_total_mb = round(float(raw_total), 1)
        if isinstance(raw_free, (int, float)):
            vram_free_mb = round(float(raw_free), 1)
        if vram_used_mb is not None and vram_total_mb and vram_total_mb > 0:
            vram_pct = round(max(0.0, min(100.0, (vram_used_mb / vram_total_mb) * 100.0)), 1)
        raw_util = gpu_obj.get("utilization_percent")
        if raw_util is None:
            raw_util = gpu_obj.get("gpu_percent")
        if isinstance(raw_util, (int, float)):
            gpu_pct = round(max(0.0, min(100.0, float(raw_util))), 1)
        elif vram_pct is not None:
            gpu_pct = vram_pct

    return {
        "cpu_percent": round(float(cpu_pct), 1) if isinstance(cpu_pct, (int, float)) else None,
        "ram_percent": round(float(ram_pct), 1) if isinstance(ram_pct, (int, float)) else None,
        "ram_used_gb": round(float(ram_used), 1) if isinstance(ram_used, (int, float)) else None,
        "ram_total_gb": round(float(ram_total), 1) if isinstance(ram_total, (int, float)) else None,
        "gpu_name": gpu_name,
        "gpu_percent": gpu_pct,
        "vram_used_mb": vram_used_mb,
        "vram_total_mb": vram_total_mb,
        "vram_free_mb": vram_free_mb,
        "vram_percent": vram_pct,
        "gpu_error": str(s.get("gpu_error") or "").strip(),
    }


def _resolve_aki_state(extra: Mapping[str, Any], pilot: Mapping[str, Any], discord_proxy: Mapping[str, Any]) -> dict[str, str]:
    """아키 상태 배지(`대기` / `작업` / `대화`)를 결정한다."""
    app_state = extra.get("appearance") if isinstance(extra.get("appearance"), Mapping) else {}
    raw_base = str(app_state.get("base") or "").strip().lower()
    emotion = str(app_state.get("emotion") or "neutral").strip().lower()
    if raw_base in _AKI_STATE_LABELS_KO:
        return {"base": raw_base, "label": _AKI_STATE_LABELS_KO[raw_base], "emotion": emotion}
    if bool(pilot.get("running")):
        return {"base": "working", "label": "작업", "emotion": emotion}
    if str(discord_proxy.get("state") or "").strip().lower() == "responding":
        return {"base": "talking", "label": "대화", "emotion": emotion}
    return {"base": "idle", "label": "대기", "emotion": emotion}


class _ThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _ThreadingHTTPServerV6(_ThreadingHTTPServer):
    import socket as _socket

    address_family = _socket.AF_INET6


class RemoteAPIServer:
    """로컬 루프백 / Tailscale 전용 토큰·PIN 인증 나전칠기 PWA 리모컨 HTTP 서버."""

    def __init__(
        self,
        api_cfg: dict[str, Any] | None = None,
        *,
        base_dir: Path | None = None,
        audio_dir: Path | None = None,
        screenshot_dir: Path | None = None,
        web_dir: Path | None = None,
        job_watcher: JobWatcher | None = None,
        status_provider: Callable[[], dict[str, Any]] | None = None,
        stats_provider: Callable[[], dict[str, Any]] | None = None,
        chat_handler: Callable[[str, bool], dict[str, Any]] | None = None,
        approval_list_provider: Callable[[], list[dict[str, Any]]] | None = None,
        approval_decider: Callable[[str, str], dict[str, Any]] | None = None,
        model_provider: Callable[[], str] | None = None,
        model_switcher: Callable[[str], dict[str, Any]] | None = None,
        discord_status_provider: Callable[[], dict[str, Any]] | None = None,
        discord_toggler: Callable[[bool], dict[str, Any]] | None = None,
        emergency_stop_handler: Callable[[str], dict[str, Any]] | None = None,
        capture_handler: Callable[[], dict[str, Any]] | None = None,
        approval_audio_handler: Callable[[str], Any] | None = None,
        token: str | None = None,
        pairing_pin: str | None = None,
        one_time_pin_consumed_callback: Callable[[], Any] | None = None,
        session_store_path: Path | str | None = None,
        approval_list_error_provider: Callable[[], str] | None = None,
        deck_controller: DeckController | None = None,
        blueprint: RemoteBlueprint | Mapping[str, Any] | None = None,
        voice_volume_provider: Callable[[], Any] | None = None,
        voice_volume_setter: Callable[[Any], Any] | None = None,
        # v1.19.6: 마이크 수음(음소거) 상태·전환 — 폰 리모컨에서도 끄고 켤 수 있다.
        mic_state_provider: Callable[[], dict[str, Any]] | None = None,
        mic_muted_setter: Callable[[bool], dict[str, Any]] | None = None,
        # v1.21.0: 🌙 밤 조용 모드(모니터 끄기/켜기·시스템 음소거) — 주입 없으면 JobWatcher와 같은 실행기를 쓴다.
        quiet_controller: QuietController | None = None,
    ) -> None:
        cfg = dict(api_cfg or {})
        self.cfg = cfg
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self.audio_dir = Path(audio_dir).resolve() if audio_dir else (self.base_dir / "outputs" / "audio").resolve()
        self.screenshot_dir = (
            Path(screenshot_dir).resolve()
            if screenshot_dir
            else (self.base_dir / "outputs" / "skydive").resolve()
        )
        self.web_dir = Path(web_dir).resolve() if web_dir else resolve_web_dir(self.base_dir)
        self.enabled = bool(cfg.get("enabled", False))
        self.allow_tailscale = bool(cfg.get("allow_tailscale", True))
        self.allow_lan = bool(cfg.get("allow_lan", False))
        self.host = validate_bind_host(
            str(cfg.get("host") or DEFAULT_BIND_HOST),
            allow_tailscale=self.allow_tailscale,
            allow_lan=self.allow_lan,
        )
        raw_port = cfg.get("port", DEFAULT_BIND_PORT)
        self.port = int(DEFAULT_BIND_PORT if raw_port is None else raw_port)
        if not (0 <= self.port <= 65535):
            raise RemoteAPIError(f"유효하지 않은 포트 번호입니다: {self.port}")
        self.token_env = str(cfg.get("token_env") or DEFAULT_TOKEN_ENV).strip() or DEFAULT_TOKEN_ENV
        self.pairing_pin_env = (
            str(cfg.get("pairing_pin_env") or DEFAULT_PAIRING_PIN_ENV).strip() or DEFAULT_PAIRING_PIN_ENV
        )
        self._explicit_token = token
        self._explicit_pairing_pin = pairing_pin

        self.job_watcher = job_watcher or JobWatcher({}, base_dir=self.base_dir)
        # v1.21.0: 밤 조용 모드 — 우체통/원격 액션(JobWatcher)과 같은 실행기를 공유해 마지막 모니터 요청도 함께 본다.
        self.quiet = quiet_controller or getattr(self.job_watcher, "quiet_controller", None) or QuietController()
        # v1.21.0: 설정 remote_api.deck_allow_quiet=false면 폰에서의 조용 모드 실행을 거부한다(읽기 상태는 허용).
        self._quiet_api_enabled = bool(cfg.get("deck_allow_quiet", True))
        self._status_provider = status_provider
        self._stats_provider = stats_provider
        self._chat_handler = chat_handler
        self._approval_list_provider = approval_list_provider
        self._approval_list_error_provider = approval_list_error_provider
        self._last_approval_list_error = ""
        self._approval_decider = approval_decider
        self._model_provider = model_provider
        self._model_switcher = model_switcher
        self._discord_status_provider = discord_status_provider
        self._discord_toggler = discord_toggler
        self._emergency_stop_handler = emergency_stop_handler
        self._capture_handler = capture_handler
        self._approval_audio_handler = approval_audio_handler
        # v1.19.2: 아키 목소리 음량(voice.output_volume) 조회·변경 콜백 — 없으면 설정 파일에서 읽고 저장한다.
        self._voice_volume_provider = voice_volume_provider
        self._voice_volume_setter = voice_volume_setter
        # v1.19.6: 마이크 수음(음소거) 콜백
        self._mic_state_provider = mic_state_provider
        self._mic_muted_setter = mic_muted_setter
        # v1.16.0: 세션 저장소 경로(테스트 격리용 `session_store_path` 인자 지원)
        if session_store_path is not None and str(session_store_path).strip():
            self.session_store_path = Path(session_store_path).resolve()
        else:
            self.session_store_path = (self.base_dir / "data" / SESSION_STORE_FILENAME).resolve()

        self._session_lock = threading.Lock()
        # 메모리에는 "토큰의 sha256 해시 → monotonic 만료시각"만 둔다(평문 토큰 미보관)
        self._session_tokens: dict[str, float] = {}
        self._pair_failures: dict[str, list[float]] = {}
        # v1.15.2: 5분 1회용 PIN 슬롯 — 메모리에만 보관(디스크·로그·설정 저장 안 함)
        self._one_time_pin: str = ""
        self._one_time_pin_expires: float = 0.0
        self._one_time_pin_ttl: float = 0.0
        self._one_time_pin_consumed_callback = one_time_pin_consumed_callback
        self._last_capture_path: Path | None = None
        # v1.19.0: 「PC 리모컨」 PC 데크(볼륨·미디어·잠금·절전·앱/URL·버튼판) — 에이전트와 독립.
        allow_power = cfg.get("deck_allow_power", True)
        if isinstance(cfg.get("deck"), Mapping) and "allow_power" in cfg["deck"]:
            allow_power = cfg["deck"].get("allow_power")
        self.deck = deck_controller or DeckController(
            base_dir=self.base_dir,
            allow_power=bool(allow_power),
            board_store_path=(self.base_dir / "data" / "remote_deck_board.json"),
        )
        # v1.19.0: Agent Factory 블루프린트 주입(없으면 config/agent.json·기본값에서 로드).
        self._blueprint_injected = blueprint

        self._httpd: _ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        # v1.16.0: 이전 프로세스(업데이트·재시작·remote.enable 재기동)에서 저장한 세션을 복원한다.
        self._load_sessions()

    def _configured_token(self) -> str:
        """v1.15.3: `remote.enable`이 저장한 설정 토큰(`remote_api.token`) — 비어 있으면 빈 문자열."""
        return str(self.cfg.get("token") or "").strip()

    def resolve_token(self) -> str:
        """우선순위: 명시 토큰 → 환경 변수 → v1.15.3 설정 `remote_api.token`."""
        if self._explicit_token is not None:
            return str(self._explicit_token).strip()
        env_token = os.environ.get(self.token_env, "").strip()
        if env_token:
            return env_token
        return self._configured_token()

    def _primary_tokens(self) -> list[str]:
        """v1.15.3: 상시 유효한 1차 Bearer 토큰 목록(명시 토큰이 있으면 그것만, 없으면 환경 변수 + 설정 토큰 모두)."""
        if self._explicit_token is not None:
            return [str(self._explicit_token).strip()]
        tokens: list[str] = []
        env_token = os.environ.get(self.token_env, "").strip()
        if env_token:
            tokens.append(env_token)
        cfg_token = self._configured_token()
        if cfg_token and cfg_token not in tokens:
            tokens.append(cfg_token)
        return tokens

    def resolve_pairing_pin(self) -> str:
        if self._explicit_pairing_pin is not None:
            return str(self._explicit_pairing_pin).strip()
        return os.environ.get(self.pairing_pin_env, "").strip()

    @staticmethod
    def _hash_session_token(token: str) -> str:
        """세션 토큰의 sha256 hex — 평문 토큰은 메모리 저장소에도 남기지 않는다."""
        return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()

    def _load_sessions(self) -> None:
        """v1.16.0: 디스크 세션 저장소(해시+만료 epoch)를 읽어 만료분을 빼고 메모리로 복원한다."""
        path = self.session_store_path
        loaded = 0
        changed = False
        try:
            if not path.is_file():
                return
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - 손상된 저장소는 무시하고 새로 시작(메모리 동작 유지)
            logger.warning("[RemoteAPI] 세션 저장소 읽기 실패(무시): %s", exc)
            return
        items = data.get("sessions") if isinstance(data, Mapping) else None
        if not isinstance(items, list):
            return
        now_epoch = time.time()
        mono_now = time.monotonic()
        with self._session_lock:
            for it in items:
                if not isinstance(it, Mapping):
                    changed = True
                    continue
                sid = str(it.get("id") or "").strip().lower()
                try:
                    exp_raw = float(it.get("expires_at"))
                except (TypeError, ValueError):
                    changed = True
                    continue
                if not re.fullmatch(r"[0-9a-f]{64}", sid):
                    changed = True
                    continue
                remaining = exp_raw - now_epoch
                if remaining <= 0:
                    changed = True
                    continue
                # 최대 개수 상한: 만료가 늦은 것부터 유지
                if len(self._session_tokens) >= MAX_SESSION_TOKENS:
                    changed = True
                    break
                self._session_tokens[sid] = mono_now + remaining
                loaded += 1
            self._prune_sessions_locked()
            if changed:
                self._save_sessions_locked()
        if loaded:
            logger.info("[RemoteAPI] 디스크에서 세션 %d건 복원", loaded)

    def _save_sessions_locked(self) -> bool:
        """호출자가 self._session_lock을 잡은 상태에서 세션 저장소를 원자적으로 저장한다(실패해도 예외 없음)."""
        path = self.session_store_path
        now_epoch = time.time()
        mono_now = time.monotonic()
        sessions: list[dict[str, Any]] = []
        for sid, exp_mono in sorted(self._session_tokens.items(), key=lambda kv: kv[1], reverse=True):
            remaining = exp_mono - mono_now
            if remaining <= 0:
                continue
            sessions.append(
                {
                    "id": sid,
                    "expires_at": round(now_epoch + remaining, 3),
                }
            )
            if len(sessions) >= MAX_SESSION_TOKENS:
                break
        payload = {"version": SESSION_STORE_VERSION, "sessions": sessions}
        tmp = path.with_name(path.name + f".tmp.{os.getpid()}.{threading.get_ident()}")
        last_err: Exception | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001 - 작성 실패가 메모리 세션을 막지 않는다
            logger.warning("[RemoteAPI] 세션 저장소 폴더 생성 실패: %s", exc)
            return False
        for attempt in range(4):
            try:
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(str(tmp), str(path))
                return True
            except PermissionError as exc:  # Windows 파일 잠김 재시도
                last_err = exc
                time.sleep(0.05 * (attempt + 1))
            except Exception as exc:  # noqa: BLE001 - 쓰기 실패는 로그만 남기고 메모리 동작 유지
                last_err = exc
                break
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:  # noqa: BLE001
            pass
        logger.warning("[RemoteAPI] 세션 저장소 쓰기 실패(메모리 세션은 유지): %s", last_err)
        return False

    def issue_session_token(self) -> str:
        tok = secrets.token_urlsafe(32)
        sid = self._hash_session_token(tok)
        with self._session_lock:
            removed = self._prune_sessions_locked()
            # 최대 개수 상한 — 가장 먼저 만료될 세션부터 정리
            while len(self._session_tokens) >= MAX_SESSION_TOKENS:
                oldest = min(self._session_tokens.items(), key=lambda kv: kv[1])[0]
                self._session_tokens.pop(oldest, None)
            self._session_tokens[sid] = time.monotonic() + SESSION_TOKEN_TTL_SEC
            self._save_sessions_locked()
        return tok

    # --- v1.15.2: 5분 1회용 6자리 PIN(메모리 전용) ---------------------------
    def issue_one_time_pin(self, ttl_sec: float = ONE_TIME_PIN_TTL_SEC) -> dict[str, Any]:
        """5분(기본 300초) 1회용 6자리 숫자 PIN을 메모리에만 발급한다.

        - 디스크(`agent.json` 등)에 저장하지 않는다.
        - 새로 발급하면 이전 1회용 PIN 슬롯은 즉시 대체된다.
        - 반환값의 `pin`은 카드 화면·캡처에만 쓰고 로그·텍스트 결과에 남기지 않는다.
        """
        try:
            ttl = float(ttl_sec)
        except (TypeError, ValueError):
            ttl = float(ONE_TIME_PIN_TTL_SEC)
        if ttl <= 0 or ttl != ttl:  # 0·음수·NaN 방어
            ttl = float(ONE_TIME_PIN_TTL_SEC)
        ttl = min(ttl, float(ONE_TIME_PIN_MAX_TTL_SEC))
        pin = f"{secrets.randbelow(10 ** ONE_TIME_PIN_DIGITS):0{ONE_TIME_PIN_DIGITS}d}"
        expires = time.monotonic() + ttl
        with self._session_lock:
            self._one_time_pin = pin
            self._one_time_pin_expires = expires
            self._one_time_pin_ttl = ttl
        return {"pin": pin, "ttl_sec": ttl, "expires_in_sec": ttl}

    def one_time_pin_remaining(self) -> float:
        """현재 1회용 PIN의 남은 유효 시간(초). 없거나 만료면 0."""
        with self._session_lock:
            if not self._one_time_pin:
                return 0.0
            remaining = self._one_time_pin_expires - time.monotonic()
            if remaining <= 0:
                self._one_time_pin = ""
                self._one_time_pin_expires = 0.0
                self._one_time_pin_ttl = 0.0
                return 0.0
            # v1.15.4: 부동소수점 monotonic 오차로 발급 TTL을 아주 조금 넘는 값(300.00000000000006)이
            # 돌아오지 않도록 TTL 상한으로 클램프한다(Windows CI에서 간헐 실패하던 원인).
            if self._one_time_pin_ttl > 0:
                remaining = min(remaining, self._one_time_pin_ttl)
            return float(remaining)

    def has_active_one_time_pin(self) -> bool:
        return self.one_time_pin_remaining() > 0.0

    def _consume_one_time_pin(self, provided: str) -> bool:
        """제공된 PIN이 활성 1회용 PIN과 일치하면 즉시 소비하고 True(재사용 불가)."""
        cand = _normalize_one_time_pin(provided)
        if not cand:
            return False
        now = time.monotonic()
        with self._session_lock:
            pin = self._one_time_pin
            expires = self._one_time_pin_expires
            if not pin:
                return False
            if now >= expires:
                self._one_time_pin = ""
                self._one_time_pin_expires = 0.0
                self._one_time_pin_ttl = 0.0
                return False
            if _constant_time_token_ok(cand, pin):
                self._one_time_pin = ""
                self._one_time_pin_expires = 0.0
                self._one_time_pin_ttl = 0.0
                consumed = True
            else:
                consumed = False
        if consumed:
            cb = self._one_time_pin_consumed_callback
            if callable(cb):
                try:
                    cb()
                except Exception as exc:  # noqa: BLE001 - 콜백 실패가 페어링을 깨면 안 된다
                    logger.warning("[RemoteAPI] 1회용 PIN 사용 콜백 실패: %s", exc)
        return consumed

    def _reset_one_time_pin_for_tests(self) -> None:
        with self._session_lock:
            self._one_time_pin = ""
            self._one_time_pin_expires = 0.0
            self._one_time_pin_ttl = 0.0

    def _prune_sessions_locked(self) -> bool:
        """만료된 세션을 메모리에서 정리한다(하나라도 지우면 True). 저장소 갱신은 호출자가 한다."""
        now = time.monotonic()
        expired = [k for k, exp in self._session_tokens.items() if exp <= now]
        for k in expired:
            self._session_tokens.pop(k, None)
        return bool(expired)

    def _verify_token(self, provided: str) -> bool:
        if not provided:
            return False
        for primary in self._primary_tokens():
            if primary and _constant_time_token_ok(provided, primary):
                return True
        provided_hash = self._hash_session_token(provided)
        with self._session_lock:
            removed = self._prune_sessions_locked()
            if removed:
                self._save_sessions_locked()
            for valid_hash in list(self._session_tokens.keys()):
                if hmac.compare_digest(provided_hash, valid_hash):
                    return True
        return False

    def _check_pair_rate_limit(self, client_ip: str) -> bool:
        now = time.monotonic()
        with self._session_lock:
            hist = [t for t in self._pair_failures.get(client_ip, []) if (now - t) < PAIR_WINDOW_SEC]
            self._pair_failures[client_ip] = hist
            return len(hist) < PAIR_MAX_FAILURES

    def _record_pair_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        with self._session_lock:
            hist = [t for t in self._pair_failures.get(client_ip, []) if (now - t) < PAIR_WINDOW_SEC]
            hist.append(now)
            self._pair_failures[client_ip] = hist

    def connection_info(self) -> dict[str, Any]:
        return build_remote_connection_info(
            self.cfg,
            actual_port=self.actual_port,
            token=self.resolve_token(),
            pairing_pin=self.resolve_pairing_pin(),
            running=self.is_running,
        )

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

    def _list_approvals(self) -> list[dict[str, Any]]:
        """v1.17.0: 목록 조회가 실패해도 예외로 서버가 죽지 않되, 실패 사유를 `_last_approval_list_error`에 남겨
        `/api/approvals`·`/api/status` 응답에 `list_error`/`approvals_error`로 드러낸다(예전엔 조용히 [] 반환)."""
        self._last_approval_list_error = ""
        items: Any = []
        try:
            if callable(self._approval_list_provider):
                items = self._approval_list_provider()
            else:
                jw_prov = getattr(self.job_watcher, "_approval_list_provider", None)
                if callable(jw_prov):
                    items = jw_prov()
            if not isinstance(items, list):
                raise ValueError("승인 목록 응답 형식이 올바르지 않습니다.")
        except Exception as exc:
            logger.warning("[RemoteAPI] 승인 목록 조회 실패: %s", exc)
            self._last_approval_list_error = f"승인 목록을 읽지 못했어요: {type(exc).__name__}: {exc}"[:240]
            items = []
        if not self._last_approval_list_error and callable(self._approval_list_error_provider):
            try:
                prov_err = str(self._approval_list_error_provider() or "").strip()
            except Exception:
                prov_err = ""
            if prov_err:
                self._last_approval_list_error = prov_err[:240]
        return list(items)

    def _decide_approval(self, action_id: str, decision: str) -> dict[str, Any]:
        decider = self._approval_decider or getattr(self.job_watcher, "_approval_decider", None)
        if not callable(decider):
            return {
                "ok": False,
                "blocked": False,
                "error_code": "approval_unavailable",
                "error": "승인 실행기가 연결되어 있지 않습니다.",
            }
        try:
            try:
                res = decider(action_id, decision, source="remote_api")  # type: ignore[call-arg]
            except TypeError:
                res = decider(action_id, decision)
        except Exception as exc:
            return {
                "ok": False,
                "blocked": False,
                "error_code": str(getattr(exc, "error_code", "") or "approval_error"),
                "error": f"승인 처리 중 오류: {exc}",
            }
        return dict(res) if isinstance(res, dict) else {"ok": False, "error": "올바르지 않은 승인 응답"}

    # --- v1.16.0: 승인 결과 회신 파이프라인 -----------------------------
    def _approval_result_store(self) -> Path:
        from aki_agent.approval_runner import approval_result_store_path

        return approval_result_store_path(self.base_dir)

    def _approval_audio_url(self, text: str) -> str:
        """v1.16.0: 승인 결과 요약을 TTS로 합성(가능 시)해 재생용 `/api/audio/<name>` 경로를 돌려준다."""
        if not callable(self._approval_audio_handler) or not str(text or "").strip():
            return ""
        try:
            produced = self._approval_audio_handler(str(text))
            if not produced:
                return ""
            p = Path(str(produced))
            if p.is_file() and p.suffix.lower() in _ALLOWED_AUDIO_EXTS:
                return f"/api/audio/{p.name}"
        except Exception as exc:  # noqa: BLE001 - 음성 생성 실패가 승인 결과를 막지 않는다
            logger.warning("[RemoteAPI] 승인 결과 음성 생성 실패: %s", exc)
        return ""

    def _finalize_approval_response(self, action_id: str, decision: str, res: Mapping[str, Any]) -> dict[str, Any]:
        """v1.16.0: `/api/approvals/decide` 응답에 success·chat_message·output_excerpt·audio_url·origin을 채우고
        결과 인박스(data/approval_results.json)에 저장한다."""
        from aki_agent.approval_runner import (
            format_chat_message_ko,
            mask_sensitive_text,
            record_approval_result,
            update_approval_result,
        )

        out = dict(res if isinstance(res, Mapping) else {})
        ok = bool(out.get("ok"))
        executed = bool(out.get("executed"))
        success = out.get("success")
        if success is None:
            success = ok and executed and not bool(out.get("blocked"))
        out["ok"] = ok
        out["success"] = bool(success)
        out.setdefault("executed", executed)
        out.setdefault("blocked", False)
        out.setdefault("error_code", "")
        origin = out.get("origin") if isinstance(out.get("origin"), Mapping) else {}
        out["origin"] = dict(origin)
        chat_message = str(out.get("chat_message") or "").strip() or format_chat_message_ko(out)
        out["chat_message"] = mask_sensitive_text(chat_message, 260)
        excerpt = str(out.get("output_excerpt") or "").strip()
        if not excerpt:
            pieces: list[str] = []
            sd = str(out.get("stdout_excerpt") or "").strip()
            se = str(out.get("stderr_excerpt") or "").strip()
            if sd:
                pieces.append(sd)
            if se and se not in sd:
                pieces.append(se)
            excerpt = "\n".join(pieces) or str(out.get("result_text") or out.get("error") or "")
        out["output_excerpt"] = excerpt[:4096]
        audio_url = str(out.get("audio_url") or "").strip()
        if not audio_url:
            audio_url = self._approval_audio_url(out["chat_message"])
        out["audio_url"] = audio_url
        # 결과 인박스 저장(러너가 이미 기록했으면 같은 action_id를 업서트로 갱신)
        try:
            store = self._approval_result_store()
            fields = {
                "kind": str(out.get("kind") or ""),
                "kind_label": str(out.get("kind_label") or ""),
                "decision": str(out.get("decision") or decision),
                "status": str(out.get("status") or ""),
                "ok": ok,
                "success": bool(success),
                "executed": executed,
                "blocked": bool(out.get("blocked")),
                "error_code": str(out.get("error_code") or ""),
                "error": str(out.get("error") or ""),
                "result_text": str(out.get("result_text") or ""),
                "chat_message": out["chat_message"],
                "output_excerpt": out["output_excerpt"],
                "stdout_excerpt": str(out.get("stdout_excerpt") or ""),
                "stderr_excerpt": str(out.get("stderr_excerpt") or ""),
                "origin": dict(origin),
                "audio_url": audio_url,
                "ts": int(time.time()),
            }
            if not update_approval_result(store, action_id, **fields):
                record_approval_result(store, {"action_id": action_id, **fields})
        except Exception as exc:  # noqa: BLE001 - 저장 실패가 응답을 막지 않는다
            logger.warning("[RemoteAPI] 승인 결과 인박스 저장 실패: %s", exc)
        return out

    def _get_approval_result(self, action_id: str) -> dict[str, Any] | None:
        from aki_agent.approval_runner import get_approval_result

        aid = str(action_id or "").strip()
        if not _ACTION_ID_RE.match(aid):
            return None
        return get_approval_result(self._approval_result_store(), aid)

    def _collect_stats(self, extra: Mapping[str, Any]) -> dict[str, Any]:
        if isinstance(extra.get("stats"), Mapping):
            return _normalize_mobile_stats(extra.get("stats"))
        if callable(self._stats_provider):
            try:
                return _normalize_mobile_stats(self._stats_provider())
            except Exception as exc:
                logger.debug("[RemoteAPI] stats_provider 실패: %s", exc)
        try:
            from aki_agent.system_stats import collect_system_stats

            return _normalize_mobile_stats(collect_system_stats())
        except Exception:
            return _normalize_mobile_stats({})

    def _current_model_info(self, extra: Mapping[str, Any]) -> dict[str, Any]:
        model = ""
        if callable(self._model_provider):
            try:
                model = str(self._model_provider() or "").strip()
            except Exception:
                model = ""
        if not model:
            model = str(extra.get("ollama_model") or "").strip()
        if not model:
            badges = extra.get("badges") if isinstance(extra.get("badges"), Mapping) else {}
            model = str(badges.get("ollama_model") or badges.get("primary") or MODEL_PRESET_7B).strip()
        return {
            "current": model,
            "tier": _infer_model_tier(model),
            "preset_7b": MODEL_PRESET_7B,
            "preset_14b": MODEL_PRESET_14B,
        }

    def _discord_status(self, extra: Mapping[str, Any]) -> dict[str, Any]:
        if callable(self._discord_status_provider):
            try:
                dp = self._discord_status_provider()
                if isinstance(dp, Mapping):
                    return dict(dp)
            except Exception:
                pass
        if isinstance(extra.get("discord_proxy"), Mapping):
            return dict(extra["discord_proxy"])
        return {
            "enabled": False,
            "state": "off",
            "state_label": "꺼짐",
            "hint": "디코 대리 모드가 꺼져 있어요.",
        }

    def _pilot_status(self, extra: Mapping[str, Any]) -> dict[str, Any]:
        if isinstance(extra.get("pilot"), Mapping):
            return dict(extra["pilot"])
        jw_pilot = getattr(self.job_watcher, "_pilot_status_provider", None)
        if callable(jw_pilot):
            try:
                p = jw_pilot()
                if isinstance(p, Mapping):
                    return dict(p)
            except Exception:
                pass
        return {"state": "idle", "state_label": "대기", "running": False}

    def _build_status_payload(self) -> dict[str, Any]:
        extra_raw = self._status_provider() if self._status_provider else {}
        extra = extra_raw if isinstance(extra_raw, dict) else {}
        pilot = self._pilot_status(extra)
        discord = self._discord_status(extra)
        stats = self._collect_stats(extra)
        model_info = self._current_model_info(extra)
        approvals = self._list_approvals()
        aki_state = _resolve_aki_state(extra, pilot, discord)

        payload: dict[str, Any] = {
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
            "agent": extra,
            # v1.15.0 모바일 나전칠기 리모컨 확장 필드
            "aki_state": aki_state,
            "stats": stats,
            "model": model_info,
            "discord_proxy": discord,
            "pilot": pilot,
            # v1.19.6: 마이크 수음 상태(폰 리모컨이 15초 폴링으로 동기화)
            "mic": self._build_mic_payload(),
            "approvals_count": len(approvals),
            "pairing_enabled": bool(self.resolve_pairing_pin()),
            "tailscale_guide": TAILSCALE_GUIDE_KO,
        }
        if self._last_approval_list_error:
            payload["approvals_error"] = self._last_approval_list_error
        return payload

    # ------------------------------------------------------------------
    # v1.19.0 「PC 리모컨」 4탭 개편 — 블루프린트 · PC 시스템 · PC 데크
    # ------------------------------------------------------------------
    def _resolve_blueprint(self) -> tuple[RemoteBlueprint, str]:
        """주입된 블루프린트가 있으면 그것을, 없으면 파일·에이전트 설정·기본값 순으로 로드한다."""
        injected = self._blueprint_injected
        if isinstance(injected, RemoteBlueprint):
            return injected.normalized(), "injected"
        if isinstance(injected, Mapping):
            return RemoteBlueprint.from_dict(injected), "injected"
        return load_remote_blueprint(self.base_dir, api_cfg=self.cfg)

    def _build_blueprint_payload(self) -> dict[str, Any]:
        bp, source = self._resolve_blueprint()
        return bp.manifest(source=source)

    def _collect_disk_summary(self) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """디스크 요약(시스템 드라이브 우선) — 읽기 전용, 실패해도 예외 없이 비운다."""
        try:
            from aki_agent.system_stats import collect_disk_stats

            raw_disks = collect_disk_stats()
        except Exception as exc:  # noqa: BLE001
            logger.debug("[RemoteAPI] 디스크 통계 수집 실패: %s", exc)
            raw_disks = []
        disks: list[dict[str, Any]] = []
        if isinstance(raw_disks, list):
            for d in raw_disks[:8]:
                if not isinstance(d, Mapping):
                    continue
                try:
                    disks.append(
                        {
                            "drive": str(d.get("drive") or d.get("mount") or ""),
                            "total_gb": round(float(d.get("total_gb") or 0), 1),
                            "used_gb": round(float(d.get("used_gb") or 0), 1),
                            "free_gb": round(float(d.get("free_gb") or 0), 1),
                            "percent": round(max(0.0, min(100.0, float(d.get("percent") or 0))), 1),
                        }
                    )
                except (TypeError, ValueError):
                    continue
        primary: dict[str, Any] | None = None
        if disks:
            for d in disks:
                drive = str(d.get("drive") or "").upper()
                if drive.startswith("C") or drive == "/":
                    primary = d
                    break
            if primary is None:
                primary = disks[0]
        return primary, disks

    def _build_system_payload(self) -> dict[str, Any]:
        """PC 데크 홈의 CPU·RAM·GPU·VRAM·디스크 요약(`GET /api/system`)."""
        stats = self._collect_stats({})
        disk, disks = self._collect_disk_summary()
        return {
            "ok": True,
            "version": PACKAGE_VERSION,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "platform": sys.platform,
            "stats": stats,
            "disk": disk,
            "disks": disks,
        }

    def _build_deck_payload(self) -> dict[str, Any]:
        bp, _source = self._resolve_blueprint()
        board = self.deck.load_board(bp.default_board)
        return {
            "ok": True,
            "platform": self.deck.platform_name,
            "key_controls_supported": bool(self.deck.key_controls_supported()),
            "actions": self.deck.available_actions(),
            "power_enabled": bool(self.deck.allow_power and bp.deck_power_enabled),
            "board": board,
            "allowed_apps": sorted(self.job_watcher.allowed_apps.keys()),
        }

    def _deck_execute(self, action: Any, body: Mapping[str, Any]) -> dict[str, Any]:
        def _launch_alias(alias: str) -> Mapping[str, Any]:
            return self.job_watcher._handle_app_launch({"alias": alias})

        return self.deck.execute(action, body, app_alias_launcher=_launch_alias)

    def _read_voice_output_volume_from_config(self) -> float:
        """v1.19.2: 콜백이 없을 때 `config/agent.json`(없으면 예시)에서 아키 목소리 음량을 읽는다."""
        for rel in ("config/agent.json", "config/agent.example.json"):
            path = self.base_dir / rel
            try:
                if not path.is_file():
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - 깨진 파일은 다음 후보로
                continue
            voice = data.get("voice") if isinstance(data, Mapping) else None
            return resolve_output_volume(dict(voice) if isinstance(voice, Mapping) else {})
        return OUTPUT_VOLUME_DEFAULT

    def _current_voice_output_volume(self) -> float:
        """v1.19.2: 지금 실행 중인 아키 목소리 음량(0.0~1.5). 실패 시 설정 파일로 폴백."""
        if callable(self._voice_volume_provider):
            try:
                return resolve_output_volume({"output_volume": self._voice_volume_provider()})
            except Exception as exc:  # noqa: BLE001
                logger.warning("[RemoteAPI] 아키 목소리 음량 조회 실패 — 설정 파일로 대체: %s", exc)
        return self._read_voice_output_volume_from_config()

    def _build_voice_volume_payload(self) -> dict[str, Any]:
        vol = self._current_voice_output_volume()
        return {
            "ok": True,
            "output_volume": vol,
            "percent": output_volume_percent(vol),
            "min": OUTPUT_VOLUME_MIN,
            "max": OUTPUT_VOLUME_MAX,
            "default": OUTPUT_VOLUME_DEFAULT,
        }

    def _set_voice_output_volume(self, raw_value: Any) -> float:
        """v1.19.2: 아키 목소리 음량을 검증·클램프해 저장하고 실행 중 엔진에 바로 반영한다.

        잘못된 타입은 ValueError(HTTP 핸들러가 400으로 응답), 범위 밖 숫자는 클램프한다.
        """
        vol = coerce_output_volume(raw_value)
        if callable(self._voice_volume_setter):
            res = self._voice_volume_setter(vol)
            if isinstance(res, Mapping) and res.get("ok") is False:
                raise RuntimeError(str(res.get("message") or res.get("error") or "아키 목소리 음량 저장 실패"))
            return vol
        from aki_agent.config import update_voice_output_volume

        return update_voice_output_volume(base_dir=self.base_dir, value=vol)

    # ------------------------------------------------------------------
    # v1.21.0 🌙 밤 조용 모드 — 폰 PC 데크의 모니터 끄기/켜기 + 시스템 음소거
    # ------------------------------------------------------------------
    def _build_quiet_payload(self) -> dict[str, Any]:
        """`GET /api/quiet` — 읽기 전용 현재 음소거 상태·볼륨 + 마지막 모니터 요청 기록."""
        payload = dict(self.quiet.status())
        payload["enabled"] = bool(self._quiet_api_enabled)
        return payload

    def _quiet_set(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """`POST /api/quiet` — monitor(off/on/keep)·mute(true/false/keep)·volume(0~1) 검증 후 실행."""
        args = parse_quiet_set(body)
        res = self.quiet.set(monitor=args["monitor"], mute=args["mute"], volume=args["volume"])
        res["enabled"] = bool(self._quiet_api_enabled)
        return res

    def _build_mic_payload(self) -> dict[str, Any]:
        """v1.19.6: 마이크 수음 상태(폰 리모컨 ⚙️ 설정·API 공용).

        콜백이 없으면(CLI·테스트) 보수적으로 '수음 중지 아님 · 설정 파일의 wake_word.enabled'만 돌려준다.
        """
        if callable(self._mic_state_provider):
            try:
                st = self._mic_state_provider()
            except Exception as exc:  # noqa: BLE001 - 상태 조회 실패는 500이 아니라 안내 필드로
                logger.warning("[RemoteAPI] 마이크 수음 상태 조회 실패: %s", exc)
                return {
                    "ok": False,
                    "muted": False,
                    "enabled": False,
                    "listening": False,
                    "state": "unknown",
                    "label": "확인 중",
                    "error": f"마이크 상태를 읽지 못했어요: {type(exc).__name__}: {exc}"[:200],
                }
            data = dict(st) if isinstance(st, Mapping) else {}
            return {
                "ok": True,
                "muted": bool(data.get("muted", False)),
                "enabled": bool(data.get("enabled", False)),
                "listening": bool(data.get("listening", False)),
                "state": str(data.get("state") or "unknown"),
                "label": str(data.get("label") or ""),
                "device": str(data.get("device") or ""),
                "mention_guard": bool(data.get("mention_guard", True)),
                "short_phrase_alone": bool(data.get("short_phrase_alone", True)),
            }
        return {
            "ok": True,
            "muted": False,
            "enabled": True,
            "listening": False,
            "state": "unknown",
            "label": "확인 중",
            "device": "",
            "mention_guard": True,
            "short_phrase_alone": True,
        }

    def _set_mic_muted(self, raw_value: Any) -> dict[str, Any]:
        """v1.19.6: 마이크 수음 중지/재개를 적용하고 결과 상태를 돌려준다.

        `muted`는 반드시 true/false(또는 "true"/"false")여야 하며, 그 밖의 값은 ValueError(400).
        """
        if isinstance(raw_value, bool):
            target = raw_value
        elif isinstance(raw_value, str) and raw_value.strip().lower() in ("true", "false", "1", "0", "on", "off"):
            target = raw_value.strip().lower() in ("true", "1", "on")
        else:
            raise ValueError("'muted'는 true 또는 false여야 합니다.")
        if not callable(self._mic_muted_setter):
            raise RemoteAPIError("마이크 수음 전환 기능을 쓸 수 없습니다(트레이 앱이 꺼져 있는 것 같아요).")
        res = self._mic_muted_setter(bool(target))
        data = dict(res) if isinstance(res, Mapping) else {}
        payload = self._build_mic_payload()
        payload["ok"] = bool(data.get("ok", True)) and bool(payload.get("ok", True))
        payload["message"] = str(data.get("message") or ("🔇 마이크 수음을 멈췄어요." if target else "🎙 마이크 수음을 다시 켰어요."))
        return payload

    def _default_capture_screen(self) -> dict[str, Any]:
        """Skydive 우선 → Pillow ImageGrab 폴백으로 현재 화면 1장을 안전하게 캡처한다."""
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        sk_error = ""
        # 1) Skydive 클라이언트 시도
        try:
            from aki_agent.skydive import SkydiveClient, SkydiveConfig

            sk_cfg = SkydiveConfig(screenshot_dir=str(self.screenshot_dir))
            client = SkydiveClient(sk_cfg, base_dir=self.base_dir)
            frame = client.screenshot(monitor=1)
            fpath = Path(frame.image_path).resolve()
            if fpath.is_file() and fpath.stat().st_size > 0:
                self._last_capture_path = fpath
                return {
                    "ok": True,
                    "path": str(fpath),
                    "filename": fpath.name,
                    "width": int(getattr(frame, "width", 0) or 0),
                    "height": int(getattr(frame, "height", 0) or 0),
                    "source": "skydive",
                    "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
            sk_error = "Skydive가 빈 화면 파일을 반환했어요"
        except Exception as exc:  # noqa: BLE001 - 실패 사유를 아래 오류 메시지에 포함한다(삼키지 않음)
            sk_error = f"{type(exc).__name__}: {exc}"
            logger.warning("[RemoteAPI] Skydive 캡처 실패 → Pillow 폴백 시도: %s", sk_error)

        # 2) Pillow ImageGrab 폴백 (Windows / macOS)
        try:
            from PIL import ImageGrab  # type: ignore

            img = ImageGrab.grab()
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")[:19]
            out_path = (self.screenshot_dir / f"remote_capture_{stamp}.png").resolve()
            img.save(out_path, format="PNG")
            w, h = img.size
            self._last_capture_path = out_path
            return {
                "ok": True,
                "path": str(out_path),
                "filename": out_path.name,
                "width": int(w),
                "height": int(h),
                "source": "pil_imagegrab",
                "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        except Exception as exc:
            reasons: list[str] = []
            if sk_error:
                reasons.append(f"Skydive {sk_error[:180]}")
            reasons.append(f"Pillow {type(exc).__name__}: {exc}"[:180])
            return {
                "ok": False,
                "error_code": "capture_unavailable",
                "error": "현재 화면을 캡처하지 못했어요 — " + " / ".join(reasons),
            }

    def _run_capture(self) -> dict[str, Any]:
        if callable(self._capture_handler):
            try:
                out = self._capture_handler()
                if not isinstance(out, dict):
                    return {"ok": False, "error": "캡처 핸들러 응답이 올바르지 않습니다."}
                raw_path = str(out.get("path") or out.get("image_path") or "").strip()
                if raw_path:
                    p = Path(raw_path).resolve()
                    if p.is_file() and p.suffix.lower() in _ALLOWED_IMAGE_EXTS:
                        self._last_capture_path = p
                        out.setdefault("filename", p.name)
                return out
            except Exception as exc:
                return {"ok": False, "error_code": "capture_failed", "error": f"화면 캡처 오류: {exc}"}
        return self._default_capture_screen()

    def _resolve_latest_screenshot(self, requested_name: str = "") -> Path | None:
        shot_root = self.screenshot_dir.resolve()
        if requested_name and requested_name != "latest":
            clean = unquote(requested_name)
            if not clean or Path(clean).name != clean or ".." in clean or "/" in clean or "\\" in clean:
                return None
            if Path(clean).suffix.lower() not in _ALLOWED_IMAGE_EXTS:
                return None
            cand = (shot_root / clean).resolve()
            if shot_root in cand.parents and cand.is_file() and cand.stat().st_size > 0:
                return cand
            return None

        if self._last_capture_path is not None:
            cand = self._last_capture_path.resolve()
            if cand.is_file() and cand.suffix.lower() in _ALLOWED_IMAGE_EXTS and cand.stat().st_size > 0:
                if shot_root in cand.parents or self.base_dir in cand.parents:
                    return cand

        if not shot_root.exists():
            return None
        files = [
            p
            for p in shot_root.iterdir()
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in _ALLOWED_IMAGE_EXTS and p.stat().st_size > 0
        ]
        if not files:
            return None
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return files[0]

    def _make_handler_class(self):
        api_server = self

        class _Handler(BaseHTTPRequestHandler):
            server_version = f"aki-remote/{PACKAGE_VERSION}"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                logger.debug("[RemoteAPI] " + format, *args)

            def _apply_security_headers(self) -> None:
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")

            def _send_json(
                self,
                status_code: int,
                payload: dict[str, Any],
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self._apply_security_headers()
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _send_bytes(
                self,
                status_code: int,
                content_type: str,
                data: bytes,
                cache_control: str = "no-cache",
            ) -> None:
                self.send_response(status_code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", cache_control)
                self._apply_security_headers()
                self.end_headers()
                self.wfile.write(data)

            def _check_host_header(self) -> bool:
                host_hdr = str(self.headers.get("Host") or "").strip()
                if not validate_host_header(
                    host_hdr,
                    bind_host=api_server.host,
                    allow_tailscale=api_server.allow_tailscale,
                    allow_lan=api_server.allow_lan,
                ):
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {
                            "ok": False,
                            "error_code": "invalid_host",
                            "error": "허용되지 않은 Host 헤더입니다(로컬/Tailscale 전용).",
                        },
                    )
                    return False
                return True

            def _check_csrf(self) -> bool:
                host_hdr = str(self.headers.get("Host") or "").strip()
                ok, code, msg = validate_csrf_headers(self.headers, host_header=host_hdr)
                if not ok:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"ok": False, "error_code": code, "error": msg},
                    )
                    return False
                return True

            def _require_auth(self) -> bool:
                provided = _extract_request_token(self.headers)
                if not api_server._verify_token(provided):
                    expected = api_server.resolve_token()
                    msg = (
                        f"서버 인증 토큰({api_server.token_env})이 설정되지 않았습니다."
                        if not expected and not api_server.resolve_pairing_pin()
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
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "Content-Length가 올바르지 않습니다."},
                    )
                    return None
                if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                    self._send_json(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        {"ok": False, "error": "요청 본문이 너무 큽니다."},
                    )
                    return None
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "요청 본문이 유효한 JSON이 아닙니다."},
                    )
                    return None
                if not isinstance(data, dict):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "JSON 객체(dict)가 필요합니다."},
                    )
                    return None
                return data

            def _serve_web_file(self, rel_name: str) -> None:
                name = rel_name.lstrip("/") or "index.html"
                if name == "assets/aki_mini_avatar.png":
                    name = "aki-avatar.png"
                if "/" in name or "\\" in name or name not in _ALLOWED_WEB_FILES:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "파일을 찾을 수 없습니다."})
                    return
                if name == "aki-avatar.png":
                    avatar = resolve_avatar_file(api_server.base_dir, api_server.web_dir)
                    if avatar is None:
                        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "아키 초상 아이콘을 찾을 수 없습니다."})
                        return
                    self._send_bytes(HTTPStatus.OK, "image/png", avatar.read_bytes(), cache_control="public, max-age=3600")
                    return

                target = (api_server.web_dir / name).resolve()
                # manifest.json / manifest.webmanifest 상호 호환
                if not target.is_file() and name == "manifest.json":
                    alt = (api_server.web_dir / "manifest.webmanifest").resolve()
                    if alt.is_file():
                        target = alt
                elif not target.is_file() and name == "manifest.webmanifest":
                    alt = (api_server.web_dir / "manifest.json").resolve()
                    if alt.is_file():
                        target = alt

                if not target.exists() or not target.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"PWA 리소스 없음: {name}"})
                    return
                if name.endswith((".webmanifest", ".json")):
                    ctype = "application/manifest+json; charset=utf-8"
                elif name.endswith(".svg"):
                    ctype = "image/svg+xml"
                elif name.endswith(".png"):
                    ctype = "image/png"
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

            def _serve_screenshot_file(self, name: str) -> None:
                target = api_server._resolve_latest_screenshot(name)
                if target is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "표시할 스크린샷이 아직 없습니다."})
                    return
                ext = target.suffix.lower()
                if ext == ".png":
                    ctype = "image/png"
                elif ext in (".jpg", ".jpeg"):
                    ctype = "image/jpeg"
                elif ext == ".webp":
                    ctype = "image/webp"
                else:
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "허용되지 않은 이미지 형식입니다."})
                    return
                self._send_bytes(HTTPStatus.OK, ctype, target.read_bytes(), cache_control="no-store")

            def do_GET(self) -> None:  # noqa: N802
                if not self._check_host_header():
                    return
                parsed = urlparse(self.path)
                path = parsed.path

                if path == "/" or path == "/assets/aki_mini_avatar.png" or path.lstrip("/") in _ALLOWED_WEB_FILES:
                    self._serve_web_file(path)
                    return

                if path == "/api/health":
                    # v1.17.0: 연결 확인용 경량 엔드포인트 — 인증만 확인하고 통계·승인 목록·status_provider는 건드리지 않는다.
                    if not self._require_auth():
                        return
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "service": "aki-remote",
                            "version": PACKAGE_VERSION,
                            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        },
                    )
                    return

                if path == "/api/status":
                    if not self._require_auth():
                        return
                    self._send_json(HTTPStatus.OK, api_server._build_status_payload())
                    return

                if path == "/api/blueprint":
                    # v1.19.0: 리모컨 UI에 주입할 에이전트 블루프린트(이름·초상·강조색·탭).
                    if not self._require_auth():
                        return
                    self._send_json(HTTPStatus.OK, api_server._build_blueprint_payload())
                    return

                if path == "/api/system":
                    # v1.19.0: PC 데크 홈용 시스템 요약(CPU/RAM/GPU/VRAM + 디스크).
                    if not self._require_auth():
                        return
                    self._send_json(HTTPStatus.OK, api_server._build_system_payload())
                    return

                if path == "/api/deck":
                    # v1.19.0: PC 데크 상태(플랫폼·허용 동작·버튼판·허용 앱 별칭).
                    if not self._require_auth():
                        return
                    self._send_json(HTTPStatus.OK, api_server._build_deck_payload())
                    return

                if path == "/api/voice/volume":
                    # v1.19.2: 아키 목소리 음량(voice.output_volume, 0.0~1.5) 조회.
                    if not self._require_auth():
                        return
                    self._send_json(HTTPStatus.OK, api_server._build_voice_volume_payload())
                    return

                if path == "/api/mic":
                    # v1.19.6: 마이크 수음(음소거) 상태 조회 — 폰 리모컨 ⚙️ 설정.
                    if not self._require_auth():
                        return
                    self._send_json(HTTPStatus.OK, api_server._build_mic_payload())
                    return

                if path == "/api/quiet":
                    # v1.21.0: 🌙 밤 조용 모드 상태 조회(음소거 여부·볼륨·마지막 모니터 요청) — 읽기 전용.
                    if not self._require_auth():
                        return
                    self._send_json(HTTPStatus.OK, api_server._build_quiet_payload())
                    return

                if path == "/api/approvals":
                    if not self._require_auth():
                        return
                    items = api_server._list_approvals()
                    payload: dict[str, Any] = {"ok": True, "count": len(items), "items": items}
                    if api_server._last_approval_list_error:
                        payload["list_error"] = api_server._last_approval_list_error
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if path.startswith("/api/approvals/result/"):
                    if not self._require_auth():
                        return
                    aid = unquote(path[len("/api/approvals/result/"):]).strip()
                    if not _ACTION_ID_RE.match(aid):
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "error_code": "invalid_action_id", "error": "승인 번호(action_id) 형식이 올바르지 않습니다."},
                        )
                        return
                    rec = api_server._get_approval_result(aid)
                    if rec is None:
                        self._send_json(
                            HTTPStatus.NOT_FOUND,
                            {"ok": False, "error_code": "not_found", "error": "저장된 승인 결과가 없습니다."},
                        )
                        return
                    self._send_json(HTTPStatus.OK, {"ok": True, **rec})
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

                if path == "/api/screenshot/latest":
                    if not self._require_auth():
                        return
                    self._serve_screenshot_file("latest")
                    return

                if path.startswith("/api/screenshot/"):
                    if not self._require_auth():
                        return
                    self._serve_screenshot_file(path[len("/api/screenshot/"):])
                    return

                if path.startswith("/api/"):
                    if not self._require_auth():
                        return
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "알 수 없는 경로입니다."})

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_host_header():
                    return
                if not self._check_csrf():
                    return
                parsed = urlparse(self.path)
                path = parsed.path

                # 페어링 PIN 교환(별도 인증 경로 — 실패 횟수 제한 + 상수시간 비교)
                if path == "/api/pair":
                    client_ip = str(self.client_address[0] if self.client_address else "unknown")
                    if not api_server._check_pair_rate_limit(client_ip):
                        self._send_json(
                            HTTPStatus.TOO_MANY_REQUESTS,
                            {
                                "ok": False,
                                "error_code": "rate_limited",
                                "error": "페어링 시도가 너무 많습니다. 1분 뒤 다시 시도해 주세요.",
                            },
                        )
                        return
                    body = self._read_json_body()
                    if body is None:
                        return
                    expected_pin = api_server.resolve_pairing_pin()
                    provided_pin = str(body.get("pin") or "").strip()
                    configured_match = bool(expected_pin) and _constant_time_token_ok(provided_pin, expected_pin)
                    one_time_match = False
                    if not configured_match:
                        # v1.15.2: 5분 1회용 PIN — 성공 시 즉시 소비(재사용 불가)
                        one_time_match = api_server._consume_one_time_pin(provided_pin)
                    if not configured_match and not one_time_match:
                        if not expected_pin and not api_server.has_active_one_time_pin():
                            self._send_json(
                                HTTPStatus.UNAUTHORIZED,
                                {
                                    "ok": False,
                                    "error_code": "pairing_disabled",
                                    "error": "페어링 PIN이 설정되어 있지 않습니다. Bearer 토큰을 사용해 주세요.",
                                },
                            )
                            return
                        api_server._record_pair_failure(client_ip)
                        self._send_json(
                            HTTPStatus.UNAUTHORIZED,
                            {"ok": False, "error_code": "invalid_pin", "error": "페어링 PIN이 일치하지 않습니다."},
                        )
                        return
                    session_token = api_server.issue_session_token()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "token": session_token,
                            "expires_in_sec": SESSION_TOKEN_TTL_SEC,
                        },
                    )
                    return

                if not self._require_auth():
                    return

                body = self._read_json_body()
                if body is None:
                    return

                if path == "/api/deck/action":
                    # v1.19.0: PC 데크 동작(볼륨·음소거·미디어·잠금·절전·URL/앱 열기).
                    try:
                        res = api_server._deck_execute(body.get("action"), body)
                    except DeckActionError as exc:
                        self._send_json(exc.status_code, exc.to_dict())
                        return
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("[RemoteAPI] PC 데크 동작 실패")
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "error_code": "deck_failed", "error": f"PC 데크 동작 오류: {exc}"},
                        )
                        return
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/voice/volume":
                    # v1.19.2: 아키 목소리 음량 저장 + 실행 중 VoiceEngine 즉시 반영(재시작 불필요).
                    if "output_volume" not in body:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {
                                "ok": False,
                                "error_code": "invalid_output_volume",
                                "error": "output_volume(0.0~1.5 숫자)이 필요합니다.",
                            },
                        )
                        return
                    try:
                        vol = api_server._set_voice_output_volume(body.get("output_volume"))
                    except ValueError as exc:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "error_code": "invalid_output_volume", "error": str(exc)},
                        )
                        return
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("[RemoteAPI] 아키 목소리 음량 저장 실패")
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "error_code": "voice_volume_save_failed", "error": f"아키 목소리 음량 저장 오류: {exc}"},
                        )
                        return
                    pct = output_volume_percent(vol)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "output_volume": vol,
                            "percent": pct,
                            "min": OUTPUT_VOLUME_MIN,
                            "max": OUTPUT_VOLUME_MAX,
                            "message": f"아키 목소리 크기를 {pct}%로 바꿨어요. 다음 말부터 바로 적용됩니다.",
                        },
                    )
                    return

                if path == "/api/mic":
                    # v1.19.6: 마이크 수음 중지/재개 — {"muted": true|false}
                    if "muted" not in body:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {
                                "ok": False,
                                "error_code": "invalid_muted",
                                "error": "muted(true/false) 값이 필요합니다.",
                            },
                        )
                        return
                    try:
                        payload = api_server._set_mic_muted(body.get("muted"))
                    except RemoteAPIError as exc:
                        self._send_json(
                            HTTPStatus.SERVICE_UNAVAILABLE,
                            {"ok": False, "error_code": "mic_unavailable", "error": str(exc)},
                        )
                        return
                    except ValueError as exc:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "error_code": "invalid_muted", "error": str(exc)},
                        )
                        return
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("[RemoteAPI] 마이크 수음 전환 실패")
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "error_code": "mic_toggle_failed", "error": f"마이크 수음 전환 오류: {exc}"},
                        )
                        return
                    self._send_json(HTTPStatus.OK, payload)
                    return

                if path == "/api/board":
                    # v1.19.0: 설정 탭의 버튼판 편집 저장(data/remote_deck_board.json).
                    try:
                        saved = api_server.deck.save_board(body.get("items"))
                    except DeckActionError as exc:
                        self._send_json(exc.status_code, exc.to_dict())
                        return
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("[RemoteAPI] 버튼판 저장 실패")
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "error_code": "board_save_failed", "error": f"버튼판 저장 오류: {exc}"},
                        )
                        return
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "board": saved, "count": len(saved), "message": "버튼판을 저장했어요."},
                    )
                    return

                # v1.21.0: 🌙 밤 조용 모드 — 모니터 끄기/켜기 + 시스템 음소거 (읽기→설정→재읽기 검증)
                if path == "/api/quiet":
                    if not api_server._quiet_api_enabled:
                        self._send_json(
                            HTTPStatus.FORBIDDEN,
                            {
                                "ok": False,
                                "error_code": "quiet_disabled",
                                "error": "설정(remote_api.deck_allow_quiet=false)에서 조용 모드 원격 제어가 꺼져 있어요.",
                            },
                        )
                        return
                    try:
                        payload = api_server._quiet_set(body)
                    except QuietValueError as exc:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"ok": False, "error_code": "invalid_quiet_request", "error": str(exc)},
                        )
                        return
                    except QuietActionError as exc:
                        self._send_json(exc.status_code, exc.to_dict())
                        return
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("[RemoteAPI] 조용 모드 실행 실패")
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "error_code": "quiet_failed", "error": f"조용 모드 실행 오류: {exc}"},
                        )
                        return
                    self._send_json(HTTPStatus.OK, payload)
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
                        # v1.17.0: 이 요청 전용 취소 토큰을 등록 — /api/chat/cancel·/api/emergency-stop이 켜면
                        # Brain/tool-loop/Ollama 대기·shell 실행이 즉시 중단된다.
                        with active_cancel_token() as _chat_token:
                            out = api_server._chat_handler(msg, want_speak)
                    except OperationCancelled as exc:
                        out = {
                            "reply": exc.korean_message(),
                            "provider": "cancelled",
                            "model": "",
                            "voice_status": "취소됨",
                            "audio_file": "",
                            "approval_required": False,
                            "approval_id": "",
                            "cancelled": True,
                            "routing_reason": f"cancelled:{exc.reason}",
                        }
                    except Exception as exc:
                        logger.exception("[RemoteAPI] 채팅 처리 실패")
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "error": f"채팅 처리 오류: {exc}"},
                        )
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
                            # v1.16.0: 승인 대기가 생긴 경우 폰이 바로 배지·안내를 갱신할 수 있게 전달
                            "approval_required": bool(out.get("approval_required")),
                            "approval_id": str(out.get("approval_id") or ""),
                            # v1.17.0: 취소 여부·라우팅 이유·tool-loop 오류 안내 표시
                            "cancelled": bool(out.get("cancelled")),
                            "routing_reason": str(out.get("routing_reason") or ""),
                            "tool_loop_error": str(out.get("tool_loop_error") or ""),
                        },
                    )
                    return

                if path == "/api/chat/cancel":
                    # v1.17.0: 진행 중인 채팅·도구 요청에만 취소 신호(파일럿·재생은 건드리지 않음).
                    cancelled = cancel_all_active(CANCEL_REASON_USER)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "cancelled": cancelled,
                            "message": (
                                f"진행 중인 요청 {cancelled}건에 취소 신호를 보냈어요."
                                if cancelled
                                else "취소할 진행 중 요청이 없어요."
                            ),
                        },
                    )
                    return

                if path == "/api/approvals/decide":
                    action_id = str(body.get("action_id") or "").strip()
                    decision = str(body.get("decision") or "").strip().lower()
                    if not action_id or decision not in ("approve", "reject"):
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {
                                "ok": False,
                                "error_code": "invalid_approval_request",
                                "error": "action_id와 decision('approve' 또는 'reject')이 필요합니다.",
                            },
                        )
                        return
                    res = api_server._decide_approval(action_id, decision)
                    res = api_server._finalize_approval_response(action_id, decision, res)
                    if bool(res.get("blocked")):
                        self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, **res})
                        return
                    if not bool(res.get("ok")):
                        code = HTTPStatus.NOT_FOUND if res.get("error_code") == "not_found" else HTTPStatus.BAD_REQUEST
                        self._send_json(code, {"ok": False, **res})
                        return
                    self._send_json(HTTPStatus.OK, {"ok": True, **res})
                    return

                if path == "/api/model/switch":
                    raw_target = str(body.get("model") or body.get("target") or "").strip()
                    low = raw_target.lower()
                    if low == "7b":
                        target_model = MODEL_PRESET_7B
                    elif low == "14b":
                        target_model = MODEL_PRESET_14B
                    elif raw_target:
                        target_model = raw_target
                    else:
                        # 생략 시 7b ↔ 14b 토글
                        cur_tier = api_server._current_model_info({}).get("tier", "7b")
                        target_model = MODEL_PRESET_14B if cur_tier == "7b" else MODEL_PRESET_7B

                    if not callable(api_server._model_switcher):
                        self._send_json(
                            HTTPStatus.SERVICE_UNAVAILABLE,
                            {"ok": False, "error": "모델 전환 핸들러가 연결되어 있지 않습니다."},
                        )
                        return
                    try:
                        out = api_server._model_switcher(target_model)
                    except Exception as exc:
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "error": f"모델 전환 실패: {exc}"},
                        )
                        return
                    ok = bool(out.get("ok")) if isinstance(out, dict) else False
                    msg = str((out or {}).get("message") or "")
                    actual_model = str((out or {}).get("model") or target_model)
                    status_code = HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST
                    self._send_json(
                        status_code,
                        {
                            "ok": ok,
                            "model": actual_model,
                            "tier": _infer_model_tier(actual_model),
                            "message": msg,
                        },
                    )
                    return

                if path == "/api/discord/toggle":
                    if not callable(api_server._discord_toggler):
                        self._send_json(
                            HTTPStatus.SERVICE_UNAVAILABLE,
                            {"ok": False, "error": "디코 대리 모드 핸들러가 연결되어 있지 않습니다."},
                        )
                        return
                    if "enabled" in body and body.get("enabled") is not None:
                        desired = bool(body.get("enabled"))
                    else:
                        cur = api_server._discord_status({})
                        desired = not bool(cur.get("enabled", False))
                    try:
                        dp = api_server._discord_toggler(desired)
                    except Exception as exc:
                        self._send_json(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            {"ok": False, "error": f"디코 대리 모드 전환 실패: {exc}"},
                        )
                        return
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "discord_proxy": dict(dp) if isinstance(dp, Mapping) else {"enabled": desired},
                        },
                    )
                    return

                if path == "/api/emergency-stop":
                    reason = str(body.get("reason") or "mobile_remote_stop").strip()[:80] or "mobile_remote_stop"
                    # v1.17.0: 핸들러 유무와 무관하게 진행 중인 채팅·tool-loop·Ollama 대기·shell 실행에 취소 신호를 보낸다.
                    cancelled_requests = cancel_all_active(CANCEL_REASON_EMERGENCY)
                    summary: dict[str, Any] = {}
                    if callable(api_server._emergency_stop_handler):
                        try:
                            out = api_server._emergency_stop_handler(reason)
                        except Exception as exc:
                            self._send_json(
                                HTTPStatus.INTERNAL_SERVER_ERROR,
                                {"ok": False, "error": f"긴급 정지 실패: {exc}"},
                            )
                            return
                        if isinstance(out, Mapping):
                            summary = dict(out)
                        # 핸들러가 pilot 스냅샷만 돌려준 경우에도 중단 건수·요약을 함께 보고한다.
                        if "pilot" not in summary and ("state" in summary or "state_label" in summary):
                            summary = {"pilot": summary}
                    pilot_snap = dict(summary.get("pilot")) if isinstance(summary.get("pilot"), Mapping) else {}
                    # 핸들러가 이미 취소한 건수를 돌려주면 그 값을 우선 쓰고, 아니면 여기서 보낸 신호 수를 쓴다.
                    try:
                        cancelled_total = int(summary.get("cancelled_requests", cancelled_requests) or 0)
                    except (TypeError, ValueError):
                        cancelled_total = cancelled_requests
                    actions: list[str] = []
                    if bool(summary.get("pilot_stopped")) or pilot_snap.get("state") == "stopped":
                        actions.append("파일럿 중단")
                    if cancelled_total > 0:
                        actions.append(f"진행 중인 대화·도구 요청 {cancelled_total}건 취소")
                    if bool(summary.get("playback_stopped")):
                        actions.append("PC 음성 재생 정지")
                    if bool(summary.get("browser_closed")):
                        actions.append("브라우저 자동화 세션 종료")
                    stopped = bool(actions) or bool(summary.get("stopped"))
                    if actions:
                        message = "긴급 정지를 실행했어요 — " + ", ".join(actions) + "."
                    elif stopped:
                        message = "긴급 정지를 실행했어요. 진행 중인 작업을 중단했습니다."
                    else:
                        message = "긴급 정지 신호를 받았어요. 지금 중단할 진행 작업은 없었어요."
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "stopped": stopped,
                            "signalled": True,
                            "cancelled_requests": cancelled_total,
                            "actions": actions,
                            "reason": reason,
                            "pilot": pilot_snap,
                            "browser_closed": bool(summary.get("browser_closed")),
                            "playback_stopped": bool(summary.get("playback_stopped")),
                            "message": message,
                        },
                    )
                    return

                if path == "/api/capture":
                    cap = api_server._run_capture()
                    if not bool(cap.get("ok")):
                        self._send_json(
                            HTTPStatus.SERVICE_UNAVAILABLE,
                            {
                                "ok": False,
                                "error_code": str(cap.get("error_code") or "capture_failed"),
                                "error": str(cap.get("error") or "현재 화면을 캡처하지 못했습니다."),
                            },
                        )
                        return
                    fname = str(cap.get("filename") or "").strip()
                    ts = int(time.time() * 1000)
                    img_url = f"/api/screenshot/{fname}?t={ts}" if fname else f"/api/screenshot/latest?t={ts}"
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "filename": fname,
                            "image_url": img_url,
                            "width": int(cap.get("width") or 0),
                            "height": int(cap.get("height") or 0),
                            "source": str(cap.get("source") or "capture"),
                            "captured_at": str(
                                cap.get("captured_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")
                            ),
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
        # v1.16.0: 종료 시 최신 세션을 디스크에 확실히 반영한다(재시작 후 24시간 세션 유지).
        try:
            with self._session_lock:
                self._prune_sessions_locked()
                self._save_sessions_locked()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[RemoteAPI] 종료 시 세션 저장 실패: %s", exc)

    def __enter__(self) -> RemoteAPIServer:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()
