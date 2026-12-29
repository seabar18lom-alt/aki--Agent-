"""aki-agent v1.8.0 — 파일 검색·본문 읽기 도구(`file.search` / `file.read`).

- `file.search`(읽기 전용): 허용 루트(`tools.file_roots`, 비어 있으면 사용자 홈 `Path.home()`) 안에서
  파일 이름(`query`)·확장자(`ext`)·본문 키워드(`content`)를 재귀 검색한다. 결과 상한(기본 50건,
  최대 100건)·탐색 파일 수 상한·시간 제한으로 전체 디스크가 멈추지 않게 막는다.
  `node_modules`·`.git`·`__pycache__`·`.venv`·`AppData` 같은 무거운/시스템 폴더는 자동으로 건너뛴다.
- `file.read`(읽기 전용): 텍스트 파일을 `start_line`부터 `max_lines`(기본 200줄, 최대 500줄)·
  `max_bytes`(기본 32KB, 최대 64KB) 상한 안에서 읽는다. UTF-8(BOM 포함) → CP949 순서로 디코딩하고,
  바이너리 확장자·NUL 바이트가 있는 파일은 명확한 안내와 함께 거부한다.

보안 가드(전부 실패 폐쇄):
- `..` 경로 탈출과 허용 루트 밖(절대경로·심볼릭 링크 포함)을 `resolve()` 후 차단한다.
- 민감 파일(`.env`, `id_rsa*`, `*.pem`, `*.pfx`, `*.kdbx`, `credentials*`, `token.json`,
  `client_secrets*`, `agent.json`, `voice_profile.json`, `pending_actions.json`, `aki_memory.db` 등)과
  민감 폴더(`.ssh`, `.gnupg`, `.aws` 등)는 읽기·목록·본문 검색 모두 차단하며 검색 결과에서도 숨긴다.
- 이 모듈은 파일을 쓰거나 지우지 않는다(순수 읽기 전용). 무거운 외부 패키지 없이 표준 라이브러리만 쓴다.
"""

from __future__ import annotations

import fnmatch
import os
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from aki_agent.tool_registry import RISK_LOCAL_WRITE, RISK_READ_ONLY, ToolRegistry

FILE_SEARCH_TOOL_NAME = "file.search"
FILE_READ_TOOL_NAME = "file.read"
# v1.16.0: 승인 없이 안전하게 폴더를 만드는 로컬 쓰기 도구
FILE_MKDIR_TOOL_NAME = "file.mkdir"

DEFAULT_MAX_RESULTS = 50
HARD_MAX_RESULTS = 100
DEFAULT_READ_MAX_LINES = 200
HARD_READ_MAX_LINES = 500
DEFAULT_READ_MAX_BYTES = 32 * 1024
HARD_READ_MAX_BYTES = 64 * 1024
DEFAULT_SEARCH_TIMEOUT_SEC = 8.0
HARD_SEARCH_TIMEOUT_SEC = 30.0
DEFAULT_SEARCH_MAX_FILES = 20_000
DEFAULT_CONTENT_SCAN_MAX_BYTES = 1024 * 1024  # 본문 검색은 1MB 이하 텍스트 파일만
DEFAULT_MAX_HITS_PER_FILE = 3

# 자동으로 건너뛰는 무거운/시스템 폴더(전체 소문자 비교)
SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        "node_modules",
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".venv",
        "venv",
        ".env",
        "site-packages",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".cache",
        ".npm",
        ".gradle",
        ".cargo",
        ".rustup",
        ".conda",
        ".tox",
        ".eggs",
        ".next",
        ".nuxt",
        "appdata",
        "$recycle.bin",
        "system volume information",
    }
)

# 민감 폴더 이름(경로 어디에 있든 접근 금지)
SENSITIVE_DIR_PARTS: frozenset[str] = frozenset(
    {".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", "secrets"}
)

# 민감 파일 이름 패턴(파일_worker.SENSITIVE_NAME_PATTERNS 를 v1.8.0 요구사항으로 확장)
SENSITIVE_FILE_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.env",
    ".envrc",
    "id_rsa",
    "id_rsa.*",
    "id_dsa",
    "id_dsa.*",
    "id_ecdsa",
    "id_ecdsa.*",
    "id_ed25519",
    "id_ed25519.*",
    "*.pem",
    "*.pfx",
    "*.p12",
    "*.key",
    "*.kdbx",
    "*.kdbx.*",
    "*.keystore",
    "*.jks",
    "*.keychain",
    "credentials*",
    "credential*",
    "token.json",
    "tokens.json",
    "client_secrets*",
    "client_secret*",
    "agent.json",
    "persona.aki.json",
    "voice_profile.json",
    "voice_profile*.json",
    "pending_actions.json",
    "aki_memory.db",
    "aki_memory.db-*",
    "aki_reminders.db",
    "aki_reminders.db-*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".htpasswd",
    "*secret*",
    "*password*",
    "*passwd*",
    "*credential*",
    "*api_key*",
    "*apikey*",
    "*access_key*",
    "*private_key*",
)

# 바이너리로 간주해 `file.read`를 거부할 확장자
BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".obj", ".a", ".lib", ".pyd", ".pyc", ".pyo",
        ".class", ".jar", ".war", ".apk", ".aab", ".ipa", ".msi", ".cab", ".iso", ".img", ".dmg",
        ".zip", ".7z", ".rar", ".gz", ".tgz", ".bz2", ".xz", ".tar", ".zst", ".lz4",
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".tif", ".tiff", ".psd", ".heic",
        ".mp3", ".mp4", ".m4a", ".wav", ".flac", ".ogg", ".avi", ".mkv", ".mov", ".wmv", ".webm",
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".hwp", ".hwpx", ".epub",
        ".ttf", ".otf", ".woff", ".woff2", ".eot",
        ".sqlite", ".sqlite3", ".db", ".mdb", ".accdb", ".pak", ".log.db", ".pyz",
        ".npy", ".npz", ".pt", ".pth", ".ckpt", ".safetensors", ".onnx", ".gguf", ".onnx.data",
        ".psd", ".ai", ".sketch", ".fig", ".blend", ".fbx", ".glb", ".gltf",
    }
)

# 텍스트가 아닌 확장자라도 이름 검색(`file.search`)에는 포함되므로 별도 제외하지 않는다.


class FileToolError(PermissionError):
    """파일 도구의 차단/거부 오류(허용 루트 밖·민감 파일·바이너리 등)."""


def is_sensitive_file_name(name: str) -> bool:
    """파일 이름이 민감 파일 패턴에 해당하는지 검사한다(실패 폐쇄)."""
    try:
        lowered = str(name or "").casefold()
    except Exception:  # noqa: BLE001
        return True
    return any(fnmatch.fnmatch(lowered, pat.casefold()) for pat in SENSITIVE_FILE_PATTERNS)


def is_sensitive_dir_name(name: str) -> bool:
    try:
        return str(name or "").strip().casefold() in SENSITIVE_DIR_PARTS
    except Exception:  # noqa: BLE001
        return True


def _decode_bytes(raw: bytes) -> tuple[str, str]:
    """UTF-8(BOM 포함) → CP949 순서로 디코딩한다. 둘 다 실패하면 CP949 대체 문자로 디코딩."""
    for enc in ("utf-8-sig", "utf-8", "cp949"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("cp949", errors="replace"), "cp949-replace"


def _decode_text_file(raw: bytes) -> tuple[str, str]:
    """엄격 모드: UTF-8 아니면 CP949. 둘 다 실패하면 ValueError(바이너리/알 수 없는 인코딩)."""
    for enc in ("utf-8-sig", "utf-8", "cp949"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise FileToolError(
        "UTF-8/CP949로 디코딩할 수 없는 파일이에요(바이너리이거나 알 수 없는 인코딩). 텍스트 파일만 읽을 수 있어요."
    )


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN
        return default
    return max(low, min(high, num))


def _normalize_ext(ext: Any) -> str:
    s = str(ext or "").strip().casefold()
    if not s:
        return ""
    if s.startswith("*."):
        s = s[2:]
    s = s.lstrip(".")
    return s


def _has_bad_chars(raw: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in raw)


class SafeFileTools:
    """허용 루트 안에서만 파일 검색·텍스트 읽기를 수행하는 읽기 전용 핸들러 모음."""

    def __init__(
        self,
        tools_cfg: Mapping[str, Any] | None,
        base_dir: str | Path | None = None,
        *,
        home_dir: str | Path | None = None,
        roots: list[str | Path] | None = None,
    ) -> None:
        cfg = dict(tools_cfg or {}) if isinstance(tools_cfg, Mapping) else {}
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else Path.cwd().resolve()
        self.enabled = bool(cfg.get("file_tools_enabled", True))
        raw_roots: Any
        if roots is not None:
            raw_roots = list(roots)
        else:
            raw_roots = cfg.get("file_roots")
        if isinstance(raw_roots, (str, Path)):
            raw_roots = [raw_roots]
        if not raw_roots:
            raw_roots = [str(home_dir if home_dir is not None else Path.home())]

        resolved_roots: list[Path] = []
        for raw in raw_roots:
            s = str(raw or "").strip()
            if not s:
                continue
            p = Path(os.path.expanduser(s))
            if not p.is_absolute():
                p = self.base_dir / p
            res = p.resolve(strict=False)
            if res not in resolved_roots:
                resolved_roots.append(res)
        if not resolved_roots:
            resolved_roots.append(
                Path(os.path.expanduser(str(home_dir if home_dir is not None else Path.home()))).resolve(strict=False)
            )
        self.roots: list[Path] = resolved_roots

        self.max_results = _clamp_int(cfg.get("file_max_results"), DEFAULT_MAX_RESULTS, 1, HARD_MAX_RESULTS)
        self.search_timeout_sec = _clamp_float(
            cfg.get("file_search_timeout_sec"), DEFAULT_SEARCH_TIMEOUT_SEC, 0.5, HARD_SEARCH_TIMEOUT_SEC
        )
        self.search_max_files = _clamp_int(cfg.get("file_search_max_files"), DEFAULT_SEARCH_MAX_FILES, 1, 1_000_000)
        self.content_scan_max_bytes = _clamp_int(
            cfg.get("file_content_scan_max_bytes"), DEFAULT_CONTENT_SCAN_MAX_BYTES, 1024, 10 * 1024 * 1024
        )
        self.read_max_lines = _clamp_int(cfg.get("file_read_max_lines"), DEFAULT_READ_MAX_LINES, 1, HARD_READ_MAX_LINES)
        self.read_max_bytes = _clamp_int(
            cfg.get("file_read_max_bytes"), DEFAULT_READ_MAX_BYTES, 256, HARD_READ_MAX_BYTES
        )

    # ------------------------------------------------------------------ 경로 가드

    def _relative_to_roots(self, path: Path) -> tuple[Path, Path] | None:
        for root in self.roots:
            if path == root:
                return root, Path()
            try:
                return root, path.relative_to(root)
            except ValueError:
                continue
        return None

    def _check_sensitive_parts(self, parts: tuple[str, ...] | list[str], *, check_file: bool = True) -> None:
        for part in parts:
            if part in ("", ".", "..", "/", "\\"):
                continue
            if is_sensitive_dir_name(part):
                raise FileToolError(f"민감한 폴더 경로는 접근할 수 없어요: {part}")
            if check_file and is_sensitive_file_name(part):
                raise FileToolError(f"민감한 파일은 읽거나 검색할 수 없어요: {part}")

    def _normalize_raw_path(self, raw: Any) -> str:
        s = str(raw if raw is not None else "").strip()
        if _has_bad_chars(s):
            raise FileToolError("경로에 허용되지 않는 제어 문자가 들어 있어요.")
        if os.name != "nt" and "\\" in s:
            s = s.replace("\\", "/")
        return s

    def _reject_dotdot(self, raw: str) -> None:
        if not raw:
            return
        p = Path(raw)
        if any(part == ".." for part in p.parts):
            raise FileToolError(f"상위 폴더(..)로 빠져나가는 경로는 차단됩니다: {raw}")

    def _resolve_candidates(self, raw: str) -> list[Path]:
        if not raw:
            return []
        p = Path(os.path.expanduser(raw))
        if p.is_absolute():
            return [p]
        return [root / p for root in self.roots]

    def _resolve_existing(self, raw: str) -> tuple[Path, Path, Path]:
        """존재하는 경로를 허용 루트 안에서 찾아 (root, rel, resolved)를 돌려준다.

        허용 루트 밖(절대경로·심볼릭 링크 포함)이면 FileToolError(실패 폐쇄).
        """
        self._reject_dotdot(raw)
        p = Path(os.path.expanduser(raw))
        # 원본 경로 조각에 민감 이름이 있으면 존재 여부와 무관하게 먼저 차단한다.
        if p.parts:
            self._check_sensitive_parts(list(p.parts), check_file=True)

        candidates = self._resolve_candidates(raw)
        outside: Path | None = None
        for cand in candidates:
            resolved = cand.resolve(strict=False)
            rel_info = self._relative_to_roots(resolved)
            if rel_info is None:
                if outside is None:
                    outside = resolved
                continue
            root, rel = rel_info
            if rel.parts:
                self._check_sensitive_parts(list(rel.parts), check_file=True)
            if resolved.exists():
                return root, rel, resolved
        if outside is not None and (p.is_absolute() or len(candidates) == 1):
            raise FileToolError(f"허용된 폴더(file_roots) 밖에는 접근할 수 없어요: {raw}")
        # 상대경로인데 모든 후보가 루트 밖으로 해석된 경우(심볼릭 링크 등)
        for cand in candidates:
            resolved = cand.resolve(strict=False)
            if self._relative_to_roots(resolved) is None:
                raise FileToolError(f"허용된 폴더(file_roots) 밖으로 이어지는 경로(심볼릭 링크 포함)는 차단됩니다: {raw}")
        raise FileNotFoundError(f"파일이나 폴더를 찾지 못했어요: {raw}")

    # ------------------------------------------------------------------ file.read

    def read(
        self,
        path: Any = "",
        start_line: Any = 1,
        max_lines: Any = None,
        max_bytes: Any = None,
        end_line: Any = None,
        **_: Any,
    ) -> dict[str, Any]:
        """허용 루트 안의 텍스트 파일을 지정 범위·상한 안에서 읽는다."""
        if not self.enabled:
            raise FileToolError("파일 도구가 비활성화되어 있어요.")
        raw = self._normalize_raw_path(path)
        if not raw:
            raise FileToolError("읽을 파일 경로(path)가 비어 있어요.")
        root, rel, resolved = self._resolve_existing(raw)
        if resolved.is_dir():
            raise IsADirectoryError(f"폴더는 바로 읽을 수 없어요: {raw} (file.search로 안의 파일을 찾아보세요)")
        if not resolved.is_file():
            raise FileToolError(f"일반 파일이 아니어서 읽을 수 없어요: {raw}")

        suffix = resolved.suffix.casefold()
        if suffix in BINARY_EXTENSIONS:
            raise FileToolError(f"바이너리 파일({suffix})은 읽을 수 없어요. 텍스트 파일만 읽을 수 있어요.")

        max_lines_val = _clamp_int(
            max_lines if max_lines is not None else self.read_max_lines,
            self.read_max_lines,
            1,
            HARD_READ_MAX_LINES,
        )
        if end_line is not None and end_line != "":
            try:
                e_val = int(float(end_line))
            except (TypeError, ValueError):
                e_val = None
            if e_val is not None:
                start_tmp = _clamp_int(start_line, 1, 1, 10_000_000)
                if e_val >= start_tmp:
                    max_lines_val = max(1, min(HARD_READ_MAX_LINES, e_val - start_tmp + 1))
        max_bytes_val = _clamp_int(max_bytes if max_bytes is not None else self.read_max_bytes, self.read_max_bytes, 1, HARD_READ_MAX_BYTES)
        start_line_val = _clamp_int(start_line, 1, 1, 10_000_000)

        try:
            size_bytes = int(resolved.stat().st_size)
        except OSError as exc:
            raise FileToolError(f"파일 정보를 읽지 못했어요: {exc}") from exc

        collected = bytearray()
        lines_raw: list[bytes] = []
        skipped = 0
        truncated_by = ""
        has_more = False
        encoding = "utf-8"
        try:
            with open(resolved, "rb") as fh:
                head = fh.read(8192)
                if b"\x00" in head:
                    raise FileToolError("바이너리 파일(내용에 NUL 바이트 포함)은 읽을 수 없어요. 텍스트 파일만 읽을 수 있어요.")
                fh.seek(0)
                # start_line까지 건너뛴다(폭주 방지를 위해 건너뛰는 줄 수 상한은 start_line_val 자체).
                for _ in range(start_line_val - 1):
                    skipped_line = fh.readline()
                    if not skipped_line:
                        break
                while len(lines_raw) < max_lines_val:
                    line = fh.readline()
                    if not line:
                        break
                    if collected and len(collected) + len(line) > max_bytes_val:
                        truncated_by = "bytes"
                        has_more = True
                        break
                    if not collected and len(line) > max_bytes_val:
                        lines_raw.append(line[:max_bytes_val])
                        collected.extend(line[:max_bytes_val])
                        truncated_by = "bytes"
                        has_more = True
                        break
                    lines_raw.append(line)
                    collected.extend(line)
                if not has_more and truncated_by == "":
                    if len(lines_raw) >= max_lines_val and fh.readline():
                        truncated_by = "lines"
                        has_more = True
        except FileToolError:
            raise
        except OSError as exc:
            raise FileToolError(f"파일을 읽지 못했어요: {exc}") from exc

        try:
            text, encoding = _decode_text_file(bytes(collected))
        except FileToolError:
            if truncated_by != "bytes":
                raise
            # 바이트 상한에서 긴 줄을 중간에서 잘랐을 수 있으므로 대체 문자로 디코딩한다.
            text, encoding = _decode_bytes(bytes(collected))
        # 윈도우(CRLF)·맥(CR) 줄바꿈을 \n으로 정규화해 OS와 무관하게 같은 텍스트를 돌려준다.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = text.splitlines()
        lines_returned = len(lines)
        end_line_val = start_line_val + lines_returned - 1 if lines_returned else start_line_val - 1

        return {
            "path": str(resolved),
            "root": str(root),
            "rel": rel.as_posix() if rel.parts else resolved.name,
            "size_bytes": size_bytes,
            "encoding": encoding,
            "start_line": start_line_val,
            "end_line": end_line_val,
            "max_lines": max_lines_val,
            "max_bytes": max_bytes_val,
            "lines_returned": lines_returned,
            "bytes_returned": len(collected),
            "truncated": bool(truncated_by),
            "truncated_by": truncated_by,
            "has_more": has_more,
            "text": text,
        }

    # ------------------------------------------------------------------ file.mkdir

    def mkdir(self, path: Any = "", **_: Any) -> dict[str, Any]:
        """허용 루트 안에 새 폴더를 만든다(v1.16.0 · local_write). 이미 있으면 exists=True.

        - `..` 탈출·허용 루트 밖(절대경로·심볼릭 링크 포함)·민감 폴더/파일 이름은 차단한다.
        - 파일 쓰기·덮어쓰기·삭제는 하지 않고 폴더만 만든다.
        """
        if not self.enabled:
            raise FileToolError("파일 도구가 비활성화되어 있어요.")
        raw = self._normalize_raw_path(path)
        if not raw:
            raise FileToolError("만들 폴더 경로(path)가 비어 있어요.")
        self._reject_dotdot(raw)
        p = Path(os.path.expanduser(raw))
        if p.parts:
            self._check_sensitive_parts(list(p.parts), check_file=True)
        candidates = self._resolve_candidates(raw)
        root_match: Path | None = None
        rel_match: Path | None = None
        target: Path | None = None
        for cand in candidates:
            resolved = cand.resolve(strict=False)
            rel_info = self._relative_to_roots(resolved)
            if rel_info is None:
                continue
            root, rel = rel_info
            if rel.parts:
                self._check_sensitive_parts(list(rel.parts), check_file=True)
            root_match, rel_match, target = root, rel, resolved
            break
        if target is None or root_match is None or rel_match is None:
            raise FileToolError(f"허용된 폴더(file_roots) 밖에는 폴더를 만들 수 없어요: {raw}")
        if target == Path(target.anchor):
            raise FileToolError("드라이브/파일시스템 루트는 만들 수 없어요.")
        rel_text = rel_match.as_posix() if rel_match.parts else target.name
        if target.exists():
            if target.is_dir():
                return {
                    "path": str(target),
                    "root": str(root_match),
                    "rel": rel_text,
                    "created": False,
                    "exists": True,
                    "message": f"폴더가 이미 있어요: {target}",
                }
            raise FileToolError(f"같은 이름의 파일이 이미 있어서 폴더를 만들 수 없어요: {raw}")
        try:
            target.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            if target.is_dir():
                return {
                    "path": str(target),
                    "root": str(root_match),
                    "rel": rel_text,
                    "created": False,
                    "exists": True,
                    "message": f"폴더가 이미 있어요: {target}",
                }
            raise FileToolError(f"같은 이름의 파일이 이미 있어서 폴더를 만들 수 없어요: {raw}")
        except OSError as exc:
            raise FileToolError(f"폴더를 만들지 못했어요: {exc}") from exc
        return {
            "path": str(target),
            "root": str(root_match),
            "rel": rel_text,
            "created": True,
            "exists": True,
            "message": f"폴더를 만들었어요: {target}",
        }

    # ------------------------------------------------------------------ file.search

    def _match_content(self, resolved: Path, keyword: str) -> list[dict[str, Any]]:
        try:
            size = resolved.stat().st_size
        except OSError:
            return []
        if size <= 0 or size > self.content_scan_max_bytes:
            return []
        with open(resolved, "rb") as fh:
            raw = fh.read()
        if b"\x00" in raw[:4096]:
            return []
        text, _enc = _decode_bytes(raw)
        lowered = keyword.casefold()
        hits: list[dict[str, Any]] = []
        if lowered not in text.casefold():
            return []
        for idx, line in enumerate(text.splitlines(), start=1):
            if lowered in line.casefold():
                hits.append({"line_no": idx, "line": line.strip()[:240]})
                if len(hits) >= DEFAULT_MAX_HITS_PER_FILE:
                    break
        return hits

    def search(
        self,
        query: Any = "",
        ext: Any = "",
        content: Any = "",
        path: Any = "",
        max_results: Any = None,
        name: Any = None,
        keyword: Any = None,
        extension: Any = None,
        **_: Any,
    ) -> dict[str, Any]:
        """허용 루트 안에서 파일 이름·확장자·본문 키워드로 재귀 검색한다."""
        if not self.enabled:
            raise FileToolError("파일 도구가 비활성화되어 있어요.")
        q = str(query if query not in (None, "") else (name or "")).strip()
        ext_val = _normalize_ext(ext if ext not in (None, "") else (extension or ""))
        keyword = str(content if content not in (None, "") else (keyword or "")).strip()
        if not q and not ext_val and not keyword:
            raise ValueError("검색 조건(query·ext·content)을 하나 이상 지정해 주세요.")

        if _has_bad_chars(q) or _has_bad_chars(keyword) or _has_bad_chars(ext_val):
            raise FileToolError("검색어에 허용되지 않는 제어 문자가 들어 있어요.")

        limit = _clamp_int(max_results, self.max_results, 1, HARD_MAX_RESULTS)

        raw_path = self._normalize_raw_path(path)
        start_dirs: list[tuple[Path, Path]] = []
        if raw_path:
            root, rel, resolved = self._resolve_existing(raw_path)
            if not resolved.is_dir():
                raise NotADirectoryError(f"검색 시작 위치가 폴더가 아니에요: {raw_path}")
            start_dirs.append((root, resolved))
        else:
            for root in self.roots:
                if root.exists() and root.is_dir():
                    start_dirs.append((root, root))
        if not start_dirs:
            raise FileNotFoundError("검색할 수 있는 허용 폴더가 존재하지 않아요.")

        started = time.monotonic()
        deadline = started + self.search_timeout_sec
        q_low = q.casefold()
        results: list[dict[str, Any]] = []
        scanned = 0
        skipped_dirs = 0
        truncated = False
        stopped_reason = ""

        for root, start_dir in start_dirs:
            if truncated:
                break
            try:
                walker = os.walk(start_dir, topdown=True, followlinks=False)
                for dirpath, dirnames, filenames in walker:
                    if len(results) >= limit:
                        truncated = True
                        stopped_reason = "max_results"
                        break
                    if time.monotonic() >= deadline:
                        truncated = True
                        stopped_reason = "timeout"
                        break
                    # 건너뛸 폴더: 무거운 폴더·민감 폴더·심볼릭 링크
                    kept: list[str] = []
                    for d in dirnames:
                        low = d.casefold()
                        full_d = Path(dirpath) / d
                        try:
                            if full_d.is_symlink():
                                skipped_dirs += 1
                                continue
                        except OSError:
                            skipped_dirs += 1
                            continue
                        if low in SKIP_DIR_NAMES or is_sensitive_dir_name(d):
                            skipped_dirs += 1
                            continue
                        kept.append(d)
                    dirnames[:] = kept

                    for fname in filenames:
                        if len(results) >= limit:
                            truncated = True
                            stopped_reason = "max_results"
                            break
                        if scanned >= self.search_max_files:
                            truncated = True
                            stopped_reason = "scan_limit"
                            break
                        if (scanned & 63) == 0 and time.monotonic() >= deadline:
                            truncated = True
                            stopped_reason = "timeout"
                            break
                        if is_sensitive_file_name(fname) or is_sensitive_dir_name(fname):
                            continue
                        full = Path(dirpath) / fname
                        try:
                            if full.is_symlink():
                                continue
                            if not full.is_file():
                                continue
                            size = int(full.stat().st_size)
                        except OSError:
                            continue
                        scanned += 1
                        suffix = full.suffix.casefold()
                        name_low = fname.casefold()
                        if q_low and q_low not in name_low:
                            continue
                        if ext_val and suffix != "." + ext_val and not name_low.endswith("." + ext_val):
                            continue
                        hits: list[dict[str, Any]] = []
                        if keyword:
                            try:
                                hits = self._match_content(full, keyword)
                            except OSError:
                                hits = []
                            except FileToolError:
                                hits = []
                            if not hits:
                                continue
                        rel_info = self._relative_to_roots(full.resolve(strict=False))
                        if rel_info is None:
                            continue  # 심볼릭 링크로 루트 밖을 가리키는 파일은 숨긴다
                        entry: dict[str, Any] = {
                            "path": str(full.resolve(strict=False)),
                            "rel": rel_info[1].as_posix() if rel_info[1].parts else fname,
                            "root": str(root),
                            "name": fname,
                            "ext": suffix,
                            "size": size,
                        }
                        if keyword:
                            entry["hits"] = hits
                        results.append(entry)
                    if truncated:
                        break
            except OSError:
                continue

        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        return {
            "query": q,
            "ext": ext_val,
            "content": keyword,
            "roots": [str(r) for r in self.roots],
            "count": len(results),
            "limit": limit,
            "results": results,
            "truncated": truncated,
            "stopped_reason": stopped_reason,
            "scanned_files": scanned,
            "skipped_dirs": skipped_dirs,
            "elapsed_ms": elapsed_ms,
        }


# --------------------------------------------------------------------------- 도구 등록


_FILE_SEARCH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "파일 이름에 포함된 글자(부분 일치, 대소문자 무시). 예: '보고서', 'config'",
        },
        "ext": {"type": "string", "description": "확장자 필터. 예: 'txt', '.md'"},
        "content": {"type": "string", "description": "파일 본문 안에서 찾을 키워드(텍스트 파일만 검사)"},
        "path": {
            "type": "string",
            "description": "검색을 시작할 하위 폴더(허용 루트 기준 상대경로 또는 허용 루트 안 절대경로). 비우면 허용 루트 전체",
        },
        "max_results": {"type": "integer", "description": "최대 결과 수(기본 50, 최대 100)"},
    },
    "required": [],
}

_FILE_READ_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": "읽을 파일 경로(허용 루트 기준 상대경로 또는 허용 루트 안 절대경로)"},
        "start_line": {"type": "integer", "description": "읽기 시작 줄 번호(1부터, 기본 1)"},
        "max_lines": {"type": "integer", "description": "최대 줄 수(기본 200, 최대 500)"},
        "max_bytes": {"type": "integer", "description": "최대 바이트 수(기본 32768, 최대 65536)"},
    },
    "required": ["path"],
}


_FILE_MKDIR_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": (
                "만들 폴더 경로(허용 루트 기준 상대경로 또는 허용 루트 안 절대경로). "
                "예: 바탕화면에 만들면 사용자 홈 아래 Desktop 절대경로\\게임"
            )
        }
    },
    "required": ["path"],
}


def register_file_tools(
    registry: ToolRegistry,
    file_tools: SafeFileTools,
    *,
    replace: bool = False,
) -> ToolRegistry:
    """v1.8.0: `file.search`·`file.read`(둘 다 읽기 전용)를 도구 레지스트리에 등록한다.

    v1.16.0: `file.mkdir`(local_write, 승인 불필요)도 함께 등록한다.
    """
    registry.register(
        name=FILE_SEARCH_TOOL_NAME,
        description=(
            "허용된 폴더(기본 사용자 홈) 안에서 파일 이름·확장자·본문 키워드로 파일을 찾습니다(읽기 전용). "
            "무거운 폴더는 건너뛰고 민감 파일과 허용 폴더 밖 경로는 숨깁니다. 결과 수·탐색 시간 상한이 있습니다."
        ),
        risk_level=RISK_READ_ONLY,
        handler=file_tools.search,
        timeout_s=15.0,
        tags=("file", "search"),
        parameters=_FILE_SEARCH_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=FILE_READ_TOOL_NAME,
        description=(
            "허용된 폴더 안의 텍스트 파일 내용을 앞부분/지정한 줄 범위에서 읽습니다(읽기 전용, 기본 200줄·32KB 상한). "
            "UTF-8/CP949를 지원하고 바이너리 파일·민감 파일·허용 폴더 밖 경로는 거부합니다."
        ),
        risk_level=RISK_READ_ONLY,
        handler=file_tools.read,
        timeout_s=10.0,
        tags=("file", "read"),
        parameters=_FILE_READ_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=FILE_MKDIR_TOOL_NAME,
        description=(
            "허용된 폴더(작업공간·사용자 홈) 안에 새 폴더를 만듭니다(로컬 쓰기, 승인 불필요). "
            "이미 있으면 exists=true로 알려 주며, 기존 파일 내용은 건드리지 않습니다. "
            "민감한 이름·상위 폴더(..) 탈출·허용 폴더 밖 경로는 차단합니다. "
            "바탕화면에 폴더를 만들 때는 사용자 홈 아래 Desktop 절대경로(예: C:\\Users\\이름\\Desktop\\게임)를 넘기세요."
        ),
        risk_level=RISK_LOCAL_WRITE,
        handler=file_tools.mkdir,
        timeout_s=8.0,
        tags=("file", "mkdir", "folder"),
        parameters=_FILE_MKDIR_PARAMETERS,
        replace=replace,
    )
    return registry


__all__ = [
    "BINARY_EXTENSIONS",
    "FILE_MKDIR_TOOL_NAME",
    "FILE_READ_TOOL_NAME",
    "FILE_SEARCH_TOOL_NAME",
    "FileToolError",
    "SENSITIVE_DIR_PARTS",
    "SENSITIVE_FILE_PATTERNS",
    "SKIP_DIR_NAMES",
    "SafeFileTools",
    "is_sensitive_dir_name",
    "is_sensitive_file_name",
    "register_file_tools",
]
