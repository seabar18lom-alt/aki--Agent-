"""aki-agent v1.12.0 — Obscura v0.3.0 초경량 브라우저 백엔드 드라이버.

`Obscura`(https://github.com/h4ckf0r0day/obscura, Apache-2.0) CLI를 서브프로세스로 실행해
`browser.open`·`browser.extract`·`browser.links`·`browser.screenshot`를 읽기 전용으로 수행한다.

v0.3.0에서 실제 확인한 CLI 계약만 사용한다:
- `obscura --version` -> `obscura 0.3.0`
- `obscura fetch <URL> --dump html|text|links|... --timeout <초> --quiet`
- `obscura fetch <URL> --eval <JS> --quiet` (단독 --eval은 평가값만 출력)
- `obscura fetch <URL> --screenshot <FILE> --quiet` (렌더 포함 기본 빌드)

안전:
- 모든 URL은 서브프로세스 실행 전에 `UrlGuard.validate()`로 스킴·SSRF를 검사한다(실패 폐쇄).
- `shell=False` 리스트 인자, Windows `CREATE_NO_WINDOW`, 타임아웃 강제, `scrubbed_env()` 환경변수.
- `OBSCURA_ALLOW_PRIVATE_NETWORK`·프록시 환경변수는 자식 프로세스에서 제거하고
  `--allow-private-network` 플래그를 절대 넘기지 않는다.
- stdout 16KB, 본문 8000자, 링크 50개 상한. 스크린샷은 `outputs/browser/` 안에만 저장한다.
- Obscura는 73MB 바이너리라 저장소·`aki-agent.zip`에 번들하지 않는다. 사용자가 원할 때만
  `aki-agent install-obscura`로 별도 설치한다.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from aki_agent.browser_tools import (
    BrowserError,
    BrowserSecurityError,
    BrowserStateError,
    BrowserUnavailableError,
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_LINKS,
    OPEN_PREVIEW_CHARS,
    UrlGuard,
    clamp_chars,
    clamp_links,
    clamp_timeout,
    parse_html_document,
    validate_selector,
)
from aki_agent.shell_tool import scrubbed_env

OBSCURA_VERSION = "0.3.0"
OBSCURA_REPO = "h4ckf0r0day/obscura"
OBSCURA_WINDOWS_ASSET = "obscura-x86_64-windows.zip"
OBSCURA_SHA256SUMS_ASSET = "SHA256SUMS"
# v0.3.0 releases API 자산 digest 및 다운로드 파일 SHA-256 실측 일치값.
OBSCURA_WINDOWS_ZIP_SHA256 = "953de759aef7839876a03423cd905d64ad79a334be28bce4bc1cec642acea579"

DEFAULT_VERSION_PROBE_TIMEOUT_SEC = 3.0
STDOUT_LIMIT_BYTES = DEFAULT_MAX_BYTES
STDERR_LIMIT_BYTES = 4096
_OPEN_PREVIEW_CHARS = OPEN_PREVIEW_CHARS
_WS_RE = re.compile(r"[ \t\r\f\v\u00a0]+")
_MULTI_NL_RE = re.compile(r"\n\s*\n+")
_VERSION_RE = re.compile(r"\bobscura(?:\s+v)?\s*(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)", re.IGNORECASE)
_SEMVER_RE = re.compile(r"\bv?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)\b")
_BLOCKED_ENV_NAMES = frozenset(
    {
        "OBSCURA_ALLOW_PRIVATE_NETWORK",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
    }
)


def build_obscura_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Obscura 자식 프로세스용 환경변수. 비밀·프록시·사설망 허용 변수를 제거한다."""
    env = scrubbed_env(base)
    out: dict[str, str] = {}
    for key, value in env.items():
        upper = str(key).upper()
        if upper in _BLOCKED_ENV_NAMES:
            continue
        # 상속된 Obscura 전용 설정(프록시·사설망 허용·저장소·CDP 토큰 등)을 원천 차단한다.
        if upper.startswith("OBSCURA_"):
            continue
        out[str(key)] = str(value)
    return out


def _default_command_runner(argv: Sequence[str], timeout_s: float) -> Any:
    """`shell=False` 리스트 인자로 Obscura를 실행한다(테스트에서 주입 가능)."""
    kwargs: dict[str, Any] = {
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": build_obscura_env(),
        "timeout": float(timeout_s),
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run([str(a) for a in argv], **kwargs)


def _decode_output(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
        for enc in ("utf-8-sig", "utf-8", "cp949"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", errors="replace")
    return str(raw)


def _cap_bytes(raw: Any, limit: int) -> tuple[bytes, bool]:
    if raw is None:
        return b"", False
    if isinstance(raw, str):
        data = raw.encode("utf-8", errors="replace")
    elif isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    else:
        data = str(raw).encode("utf-8", errors="replace")
    limit = max(0, int(limit))
    return data[:limit], len(data) > limit


def _collapse_text(text: Any) -> str:
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = _WS_RE.sub(" ", s)
    s = "\n".join(line.strip() for line in s.split("\n"))
    s = _MULTI_NL_RE.sub("\n\n", s)
    return s.strip()


def _resolve_candidate(raw: str | Path, base_dir: Path | None) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(os.path.expanduser(text))
    if not path.is_absolute():
        path = (base_dir if base_dir is not None else Path.cwd()) / path
    try:
        return path.resolve()
    except OSError:
        return path


def find_obscura_binary(
    tools_cfg: Mapping[str, Any] | None = None,
    base_dir: str | Path | None = None,
    *,
    which: Callable[[str], str | None] | None = None,
    platform_name: str | None = None,
) -> Path | None:
    """Obscura 실행 파일을 탐지한다.

    순서: `config.tools.obscura_path` -> `base_dir/tools/obscura/obscura.exe` -> `PATH`의 `obscura`.
    비-Windows에서는 기본 폴더의 `obscura` 확장자 없는 파일도 보조로 확인한다.
    """
    cfg = tools_cfg if isinstance(tools_cfg, Mapping) else {}
    root = Path(base_dir).resolve() if base_dir is not None else Path.cwd().resolve()

    configured = _resolve_candidate(cfg.get("obscura_path", ""), root)
    if configured is not None:
        if configured.is_file():
            return configured
        if configured.is_dir():
            for name in _local_binary_names(platform_name):
                candidate = configured / name
                if candidate.is_file():
                    return candidate.resolve()

    for name in _local_binary_names(platform_name):
        candidate = root / "tools" / "obscura" / name
        if candidate.is_file():
            return candidate.resolve()

    which_fn = which or shutil.which
    found = which_fn("obscura")
    if found:
        candidate = Path(found)
        if candidate.is_file():
            return candidate.resolve()
    return None


def _local_binary_names(platform_name: str | None = None) -> tuple[str, ...]:
    is_windows = (platform_name or ("nt" if os.name == "nt" else "posix")) == "nt"
    if is_windows:
        return ("obscura.exe",)
    return ("obscura.exe", "obscura")


def probe_obscura_version(
    binary: str | Path | None,
    *,
    runner: Callable[..., Any] | None = None,
    timeout_s: float = DEFAULT_VERSION_PROBE_TIMEOUT_SEC,
) -> dict[str, Any]:
    """`obscura --version`으로 버전을 탐지한다. 실패는 예외 대신 상태 dict로 돌려준다."""
    out: dict[str, Any] = {
        "detected": False,
        "version": "",
        "raw": "",
        "error": "",
        "expected_version": OBSCURA_VERSION,
        "matches_expected": False,
    }
    if not binary:
        out["error"] = "Obscura 실행 파일을 찾지 못했어요."
        return out
    path = Path(binary)
    if not path.is_file():
        out["error"] = f"Obscura 실행 파일이 없어요: {path}"
        return out
    run_fn = runner or _default_command_runner
    try:
        proc = run_fn([str(path), "--version"], timeout_s=float(timeout_s))
    except subprocess.TimeoutExpired:
        out["error"] = f"버전 확인 시간 초과({timeout_s:g}초)"
        return out
    except Exception as exc:  # noqa: BLE001 - 상태 조회는 실패해도 크래시하지 않는다
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    rc = getattr(proc, "returncode", None)
    stdout_b, _ = _cap_bytes(getattr(proc, "stdout", b""), 2048)
    stderr_b, _ = _cap_bytes(getattr(proc, "stderr", b""), 1024)
    raw = _decode_output(stdout_b or stderr_b).strip()
    out["raw"] = raw[:500]
    if rc != 0:
        out["error"] = f"버전 확인 비정상 종료(exit {rc})"
        return out
    match = _VERSION_RE.search(raw) or _SEMVER_RE.search(raw)
    if not match:
        out["error"] = "버전 문자열을 해석하지 못했어요."
        return out
    version = match.group(1)
    out["detected"] = True
    out["version"] = version
    out["matches_expected"] = version == OBSCURA_VERSION
    return out


class ObscuraBrowserDriver:
    """Obscura CLI 기반 읽기 전용 브라우저 드라이버.

    `click`·`type`은 CLI만으로는 상호작용 세션을 유지할 수 없어 명확한 한국어 안내를 반환한다.
    (승인 게이트·민감 필드 차단은 `BrowserController`/`ToolRegistry`가 그대로 강제한다.)
    """

    name = "obscura"
    supports_interaction = False

    def __init__(
        self,
        binary: str | Path | bool | None = None,
        *,
        tools_cfg: Mapping[str, Any] | None = None,
        base_dir: str | Path | None = None,
        guard: UrlGuard | None = None,
        timeout_s: float = 20.0,
        max_bytes: int = STDOUT_LIMIT_BYTES,
        max_chars: int = DEFAULT_MAX_CHARS,
        max_links: int = DEFAULT_MAX_LINKS,
        runner: Callable[..., Any] | None = None,
        version_runner: Callable[..., Any] | None = None,
        discover: bool = True,
    ) -> None:
        self.tools_cfg = dict(tools_cfg or {}) if isinstance(tools_cfg, Mapping) else {}
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else Path.cwd().resolve()
        self.guard = guard or UrlGuard()
        self.timeout_s = clamp_timeout(timeout_s)
        self.max_bytes = max(1024, min(STDOUT_LIMIT_BYTES, int(max_bytes)))
        self.max_chars = clamp_chars(max_chars)
        self.max_links = clamp_links(max_links)
        self._runner = runner or _default_command_runner
        self._version_runner = version_runner or self._runner
        if binary is False:
            self.binary: Path | None = None
        elif binary is None and discover:
            self.binary = find_obscura_binary(self.tools_cfg, self.base_dir)
        elif binary is None:
            self.binary = None
        else:
            self.binary = Path(str(binary)).expanduser().resolve()
        self.screenshot_dir = (self.base_dir / "outputs" / "browser").resolve()
        self._page: dict[str, Any] | None = None
        self._closed = False
        self._version_cache: dict[str, Any] | None = None
        self._version_lock = threading.Lock()

    # ---- 내부 ----------------------------------------------------------

    def _effective_timeout(self, timeout_s: Any = None) -> float:
        if timeout_s is None or isinstance(timeout_s, bool):
            return self.timeout_s
        try:
            num = float(timeout_s)
        except (TypeError, ValueError):
            return self.timeout_s
        if not math.isfinite(num):
            return self.timeout_s
        return min(self.timeout_s, max(1.0, num))

    def _require_binary(self) -> Path:
        if self.binary is None or not self.binary.is_file():
            raise BrowserUnavailableError(
                "Obscura 실행 파일을 찾지 못했어요. `run.bat install-obscura`(또는 "
                "`python scripts/install_obscura.py`)로 공식 v0.3.0을 설치하거나 "
                "tools.browser_backend를 \"auto\"·\"playwright\"·\"stdlib\"로 바꿔 주세요."
            )
        return self.binary

    def _cli_timeout(self, timeout_s: Any = None) -> tuple[float, int]:
        timeout = self._effective_timeout(timeout_s)
        return timeout, max(1, int(math.ceil(timeout)))

    def _run_cli(self, args: Sequence[str], *, timeout_s: float) -> tuple[bytes, bool, str]:
        binary = self._require_binary()
        argv = [str(binary), *[str(a) for a in args]]
        proc_timeout = float(timeout_s) + 5.0
        try:
            proc = self._runner(argv, timeout_s=proc_timeout)
        except subprocess.TimeoutExpired as exc:
            raise BrowserError(f"Obscura 실행 시간이 초과됐어요({proc_timeout:.0f}초): {binary}") from exc
        except FileNotFoundError as exc:
            raise BrowserUnavailableError(f"Obscura 실행 파일을 찾지 못했어요: {binary}") from exc
        except PermissionError as exc:
            raise BrowserUnavailableError(f"Obscura 실행 권한이 없어요: {binary}") from exc
        except OSError as exc:
            raise BrowserUnavailableError(f"Obscura를 실행하지 못했어요: {type(exc).__name__}: {exc}") from exc

        rc = getattr(proc, "returncode", None)
        stdout_b, stdout_truncated = _cap_bytes(getattr(proc, "stdout", b""), self.max_bytes)
        stderr_b, _ = _cap_bytes(getattr(proc, "stderr", b""), STDERR_LIMIT_BYTES)
        stderr_text = _decode_output(stderr_b).strip()
        if rc != 0:
            detail = stderr_text or _decode_output(stdout_b).strip()
            detail = detail[:1000]
            raise BrowserError(
                f"Obscura가 비정상 종료했어요(exit {rc}): {detail or '출력 없음'}"
            )
        return stdout_b, stdout_truncated, stderr_text

    def _require_page(self) -> dict[str, Any]:
        if self._page is None:
            raise BrowserStateError("먼저 browser.open으로 페이지를 열어 주세요.")
        return self._page

    def _status_info(self) -> dict[str, Any]:
        with self._version_lock:
            if self._version_cache is not None:
                return dict(self._version_cache)
            exists = bool(self.binary is not None and self.binary.is_file())
            probe = probe_obscura_version(
                self.binary if exists else None,
                runner=self._version_runner,
                timeout_s=min(self.timeout_s, DEFAULT_VERSION_PROBE_TIMEOUT_SEC),
            )
            info = {
                "available": exists,
                "path": str(self.binary) if self.binary is not None else "",
                "version": probe.get("version", ""),
                "version_detected": bool(probe.get("detected", False)),
                "matches_expected": bool(probe.get("matches_expected", False)),
                "expected_version": OBSCURA_VERSION,
                "version_raw": probe.get("raw", ""),
                "version_error": probe.get("error", ""),
            }
            self._version_cache = info
            return dict(info)

    # ---- BrowserDriver 인터페이스 --------------------------------------

    def open(self, url: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        # 1차 보안 검사: 차단 URL이면 Obscura 프로세스를 절대 실행하지 않는다(실행 0건).
        target = self.guard.validate(url)
        timeout, cli_timeout = self._cli_timeout(timeout_s)
        stdout_b, stdout_truncated, _ = self._run_cli(
            ["fetch", target, "--dump", "html", "--quiet", "--timeout", str(cli_timeout)],
            timeout_s=timeout,
        )
        html_text = _decode_output(stdout_b)
        parsed = parse_html_document(
            html_text,
            target,
            max_chars=self.max_chars,
            max_links=self.max_links,
        )
        truncated = bool(stdout_truncated or parsed["truncated_text"] or parsed["links_truncated"])
        page = {
            "url": target,
            "requested_url": target,
            "status": None,
            "title": parsed["title"],
            "text": parsed["text"],
            "total_chars": parsed["total_chars"],
            "text_truncated": bool(parsed["truncated_text"]),
            "links": parsed["links"],
            "links_truncated": bool(parsed["links_truncated"] or stdout_truncated),
            "bytes_read": len(stdout_b),
            "truncated": truncated,
            "redirects": [],
            "is_text": True,
        }
        self._page = page
        self._closed = False
        return {
            "ok": True,
            "driver": self.name,
            "url": target,
            "requested_url": target,
            "status": None,
            "title": page["title"],
            "preview": page["text"][:_OPEN_PREVIEW_CHARS],
            "text_length": len(page["text"]),
            "links_count": len(page["links"]),
            "content_type": "text/html (Obscura DOM dump)",
            "bytes": len(stdout_b),
            "truncated": truncated,
            "redirects": [],
            "is_text": True,
        }

    def _extract_with_selector(self, selector: str, timeout: float, cli_timeout: int) -> str:
        """Obscura `--eval`로 CSS 선택자 요소의 텍스트를 읽는다(v0.3.0 단독 --eval은 값만 출력)."""
        selectors = json.dumps(selector, ensure_ascii=False)
        expr = (
            "(() => { const el = document.querySelector("
            + selectors
            + "); return el ? (el.innerText || el.textContent || '') : ''; })()"
        )
        page = self._require_page()
        target = self.guard.validate(page["url"])
        stdout_b, _, _ = self._run_cli(
            ["fetch", target, "--eval", expr, "--quiet", "--timeout", str(cli_timeout)],
            timeout_s=timeout,
        )
        return _collapse_text(_decode_output(stdout_b))

    def extract(self, *, max_chars: Any = None, selector: Any = None) -> dict[str, Any]:
        page = self._require_page()
        limit = min(clamp_chars(max_chars, self.max_chars), self.max_chars)
        note = ""
        if selector not in (None, ""):
            sel = validate_selector(selector)
            timeout, cli_timeout = self._cli_timeout(None)
            full = self._extract_with_selector(sel, timeout, cli_timeout)
            note = "선택자 추출은 Obscura `fetch --eval`(document.querySelector)로 수행했어요."
        else:
            full = str(page.get("text") or "")
        out = full[:limit]
        result: dict[str, Any] = {
            "ok": True,
            "driver": self.name,
            "url": page["url"],
            "title": page["title"],
            "text": out,
            "char_count": len(out),
            "total_chars": len(full),
            "truncated": len(full) > limit or bool(page.get("text_truncated")),
        }
        if selector not in (None, ""):
            result["selector"] = str(selector).strip()
        if note:
            result["note"] = note
        return result

    def links(self, *, max_links: Any = None) -> dict[str, Any]:
        page = self._require_page()
        limit = min(clamp_links(max_links, self.max_links), self.max_links)
        all_links = list(page.get("links") or [])
        items = [dict(x) for x in all_links[:limit]]
        return {
            "ok": True,
            "driver": self.name,
            "url": page["url"],
            "links": items,
            "count": len(items),
            "total": len(all_links),
            "truncated": len(all_links) > limit or bool(page.get("links_truncated")),
        }

    def _screenshot_path(self, path: Any) -> Path:
        if path in (None, ""):
            raise BrowserError("스크린샷 저장 경로(path)가 비어 있어요.")
        root = self.screenshot_dir
        raw = Path(str(path)).expanduser()
        if not raw.is_absolute():
            raw = root / raw
        try:
            resolved = raw.resolve()
        except OSError as exc:
            raise BrowserSecurityError(f"스크린샷 경로를 확인하지 못했어요: {exc}") from exc
        if resolved.parent != root:
            raise BrowserSecurityError(
                "outputs/browser 폴더 밖에는 스크린샷을 저장할 수 없어요. "
                "(하위 폴더·상위 경로 탈출 차단)"
            )
        if resolved.suffix.lower() != ".png":
            raise BrowserError("스크린샷 파일은 .png 확장자여야 해요.")
        return resolved

    def screenshot(self, path: Any = None, *, full_page: bool = False) -> dict[str, Any]:
        page = self._require_page()
        target = self._screenshot_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.guard.validate(page["url"])
        except BrowserSecurityError:
            raise
        timeout, cli_timeout = self._cli_timeout(None)
        try:
            if target.exists():
                target.unlink()
        except OSError:
            pass
        try:
            self._run_cli(
                [
                    "fetch",
                    page["url"],
                    "--screenshot",
                    str(target),
                    "--quiet",
                    "--timeout",
                    str(cli_timeout),
                ],
                timeout_s=timeout,
            )
        except Exception:
            try:
                if target.exists():
                    target.unlink()
            except OSError:
                pass
            raise
        if not target.is_file():
            raise BrowserError(f"Obscura가 스크린샷 파일을 만들지 못했어요: {target}")
        size = target.stat().st_size
        if size <= 0:
            raise BrowserError(f"Obscura 스크린샷 파일이 비어 있어요: {target}")
        result: dict[str, Any] = {
            "ok": True,
            "status": "saved",
            "driver": self.name,
            "path": str(target),
            "bytes": size,
            "url": page["url"],
            "title": page["title"],
            "full_page": False,
        }
        if full_page:
            result["note"] = (
                "Obscura v0.3.0 CLI의 `--screenshot`은 페이지 전체 캡처 옵션이 없어 "
                "표시 영역(뷰포트)만 저장했어요."
            )
        return result

    def _interaction_unsupported(self, action: str) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "obscura_interaction_unsupported",
            "driver": self.name,
            "action": action,
            "message": (
                f"Obscura CLI 읽기 전용 모드에서는 browser.{action} 자동 조작을 지원하지 않아요. "
                "Obscura CDP(`obscura serve --port 9222`) 세션은 아직 연결돼 있지 않아요. "
                "클릭·입력이 필요하면 tools.browser_backend를 Playwright(playwright)로 바꾸거나 "
                "화면 조작(Skydive)을 사용해 주세요. "
                "이 요청은 승인 게이트를 그대로 거치며 비밀번호·민감 필드는 승인으로도 차단됩니다."
            ),
        }

    def click(self, selector: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        return self._interaction_unsupported("click")

    def type(self, selector: str, text: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        return self._interaction_unsupported("type")

    def inspect_field(self, selector: str) -> dict[str, Any]:
        return {}

    def close(self) -> None:
        self._closed = True
        self._page = None

    def __enter__(self) -> "ObscuraBrowserDriver":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


__all__ = [
    "OBSCURA_REPO",
    "OBSCURA_SHA256SUMS_ASSET",
    "OBSCURA_VERSION",
    "OBSCURA_WINDOWS_ASSET",
    "OBSCURA_WINDOWS_ZIP_SHA256",
    "ObscuraBrowserDriver",
    "build_obscura_env",
    "find_obscura_binary",
    "probe_obscura_version",
]
