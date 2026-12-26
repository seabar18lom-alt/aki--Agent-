"""안전한 로컬 파일 작업 모듈 (aki-agent v0.3).

안전 원칙:
- `config/agent.json`의 `file_access.allowed_roots`(기본: `workspace`) 안만 접근한다.
  `..` 경로 탈출과 허용 폴더 밖으로 향하는 심볼릭 링크는 resolve() 후 포함 여부로 차단한다.
- `.env`, `client_secrets.json`, `token.json`, `*.key`, `*.pem`, `credentials*`, `*secret*`,
  `*password*` 등 민감 파일은 읽기·쓰기 모두 거부한다.
- 읽기 상한(기본 200KB), 쓰기 상한(기본 512KB)을 둔다.
- 기존 파일 덮어쓰기는 기본적으로 `approval.py` 승인 대기(`file_overwrite`)로 등록하고,
  명시적 `overwrite=True`(CLI `--overwrite`)일 때만 바로 덮어쓴다.
- 삭제는 기본 비활성(`allow_delete=false`)이며, 활성화해도 항상 승인(`file_delete`) 후에만 실행한다.
- 이 모듈은 어떤 외부 API(brain)로도 파일 내용을 자동 전송하지 않는다.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aki_agent.approval import ApprovalQueue

SENSITIVE_NAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.env",
    "client_secrets*.json",
    "token.json",
    "tokens.json",
    "agent.json",
    "persona.aki.json",
    "*.key",
    "*.pem",
    "*.p12",
    "*.pfx",
    "credentials*",
    "*secret*",
    "*password*",
    "*passwd*",
    ".netrc",
    ".npmrc",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
)

DEFAULT_ALLOWED_ROOTS = ("workspace",)
DEFAULT_MAX_READ_BYTES = 200 * 1024
DEFAULT_MAX_WRITE_BYTES = 512 * 1024
DEFAULT_MAX_SEARCH_RESULTS = 50
DEFAULT_MAX_LIST_ENTRIES = 500


class FileAccessError(RuntimeError):
    """허용 경로 밖 접근, 민감 파일 차단, 크기 상한 초과 등 파일 작업 오류."""


@dataclass(slots=True)
class FileReadResult:
    path: str
    text: str
    encoding: str
    size_bytes: int

    def __str__(self) -> str:  # CLI에서 바로 print 가능
        return self.text


@dataclass(slots=True)
class FileWriteResult:
    path: str
    status: str  # written | pending_approval | unchanged
    action_id: str = ""
    bytes_written: int = 0
    message: str = ""


@dataclass(slots=True)
class FileDeleteResult:
    path: str
    status: str  # pending_approval | deleted | rejected
    action_id: str = ""
    message: str = ""


@dataclass(slots=True)
class SearchHit:
    path: str
    line_no: int
    line: str


def is_sensitive_name(name: str) -> bool:
    """파일/폴더 이름이 민감 파일 패턴에 해당하는지 검사한다."""
    lowered = name.casefold()
    return any(fnmatch.fnmatch(lowered, pat.casefold()) for pat in SENSITIVE_NAME_PATTERNS)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FileWorker:
    """허용 폴더 화이트리스트 기반 로컬 파일 목록/읽기/검색/쓰기 관리자."""

    def __init__(
        self,
        file_cfg: dict[str, Any] | None,
        base_dir: str | Path,
        approval_queue: ApprovalQueue | None = None,
    ) -> None:
        cfg = dict(file_cfg or {})
        self.cfg = cfg
        self.base_dir = Path(base_dir).resolve()
        self.enabled = bool(cfg.get("enabled", True))
        raw_roots = cfg.get("allowed_roots") or list(DEFAULT_ALLOWED_ROOTS)
        if isinstance(raw_roots, str):
            raw_roots = [raw_roots]
        self.roots: list[Path] = []
        for raw in raw_roots:
            self.roots.append(self._resolve_root(str(raw)))
        if not self.roots:
            raise FileAccessError("file_access.allowed_roots가 비어 있습니다.")
        self.max_read_bytes = int(cfg.get("max_read_bytes", DEFAULT_MAX_READ_BYTES))
        self.max_write_bytes = int(cfg.get("max_write_bytes", DEFAULT_MAX_WRITE_BYTES))
        self.max_search_results = int(cfg.get("max_search_results", DEFAULT_MAX_SEARCH_RESULTS))
        self.max_list_entries = int(cfg.get("max_list_entries", DEFAULT_MAX_LIST_ENTRIES))
        self.allow_delete = bool(cfg.get("allow_delete", False))
        self.overwrite_requires_approval = bool(cfg.get("overwrite_requires_approval", True))
        self.approval_queue = approval_queue

    # --- 경로 안전성 ---------------------------------------------------
    def _resolve_root(self, raw: str) -> Path:
        s = str(raw or "").strip()
        if not s:
            raise FileAccessError("file_access.allowed_roots에 빈 경로가 있습니다.")
        p = Path(os.path.expanduser(s))
        if not p.is_absolute():
            p = self.base_dir / p
        resolved = p.resolve(strict=False)
        # 드라이브/파일시스템 루트 전체를 허용하지 않는다.
        if resolved == Path(resolved.anchor):
            raise FileAccessError(f"파일시스템 루트는 allowed_roots로 지정할 수 없습니다: {raw}")
        return resolved

    @property
    def default_root(self) -> Path:
        return self.roots[0]

    def _relative_to_root(self, path: Path) -> Path | None:
        for root in self.roots:
            try:
                return path.relative_to(root)
            except ValueError:
                continue
        return None

    def is_within_roots(self, resolved_path: Path) -> bool:
        return self._relative_to_root(resolved_path) is not None

    def _assert_not_sensitive(self, resolved: Path, rel: Path) -> None:
        check_parts = list(rel.parts) if rel.parts else [resolved.name]
        for part in check_parts:
            if is_sensitive_name(part):
                raise FileAccessError(f"민감 파일/폴더는 읽기·쓰기가 차단됩니다: {resolved.name}")

    def resolve_path(self, raw_path: str | Path, *, must_exist: bool = False) -> tuple[Path, Path]:
        """경로를 허용 루트 기준으로 해석하고 (절대경로, 루트 상대경로)를 반환한다."""
        if not self.enabled:
            raise FileAccessError("파일 접근 기능이 비활성화되어 있습니다(file_access.enabled=false).")
        raw = str(raw_path or "").strip()
        if not raw or "\x00" in raw:
            raise FileAccessError("경로가 비어 있거나 올바르지 않습니다.")
        if os.name != "nt" and "\\" in raw:
            # Windows식 백슬래시 경로 탈출(예: ..\\outside)을 POSIX 테스트/환경에서도 동일하게 차단한다.
            raw = raw.replace("\\", "/")

        p = Path(os.path.expanduser(raw))
        candidates: list[Path] = []
        if p.is_absolute():
            candidates.append(p)
        else:
            root_name = self.default_root.name.casefold()
            first_part = p.parts[0].casefold() if p.parts else ""
            if first_part == root_name:
                # "workspace\notes\a.txt"처럼 루트 폴더명을 포함해 입력한 경우를 우선 처리
                candidates.append(self.base_dir / p)
                candidates.append(self.default_root / p)
            else:
                # 1) 기본 허용 루트(workspace) 기준 상대경로
                candidates.append(self.default_root / p)
                # 2) 프로젝트 루트 기준 상대경로
                candidates.append(self.base_dir / p)

        chosen: Path | None = None
        for cand in candidates:
            resolved = cand.resolve(strict=False)
            rel = self._relative_to_root(resolved)
            if rel is None:
                continue
            # 두 후보 중 존재하는 쪽을 우선하되, 모두 없으면 첫 후보(기본 루트 기준) 사용
            if resolved.exists():
                chosen = resolved
                break
            if chosen is None:
                chosen = resolved

        if chosen is None:
            raise FileAccessError(
                f"허용된 폴더(allowed_roots) 밖에는 접근할 수 없습니다: {raw_path}"
            )
        rel = self._relative_to_root(chosen)
        if rel is None:  # 안전망
            raise FileAccessError(f"허용된 폴더 밖 경로입니다: {raw_path}")
        self._assert_not_sensitive(chosen, rel)
        if must_exist and not chosen.exists():
            raise FileAccessError(f"파일/폴더를 찾을 수 없습니다: {raw_path}")
        return chosen, rel

    # --- 목록/읽기/검색 ------------------------------------------------
    def list_dir(self, path: str | Path = ".", include_hidden: bool = False) -> list[dict[str, Any]]:
        target, _ = self.resolve_path(path, must_exist=True)
        if not target.is_dir():
            raise FileAccessError(f"폴더가 아닙니다: {path}")
        entries: list[dict[str, Any]] = []
        for child in sorted(target.iterdir(), key=lambda c: (not c.is_dir(), c.name.casefold())):
            if len(entries) >= self.max_list_entries:
                break
            if not include_hidden and child.name.startswith("."):
                continue
            if is_sensitive_name(child.name):
                continue
            try:
                resolved_child = child.resolve(strict=False)
            except OSError:
                continue
            rel_child = self._relative_to_root(resolved_child)
            if rel_child is None:
                # 허용 폴더 밖을 가리키는 심볼릭 링크는 목록에서 제외
                continue
            if child.is_symlink() and not resolved_child.exists():
                continue
            if resolved_child.is_dir():
                kind = "dir"
                size = 0
            elif resolved_child.is_file():
                kind = "file"
                size = resolved_child.stat().st_size
            else:
                kind = "other"
                size = 0
            try:
                mtime = datetime.fromtimestamp(resolved_child.stat().st_mtime, tz=timezone.utc).isoformat(
                    timespec="seconds"
                )
            except OSError:
                mtime = ""
            entries.append(
                {
                    "name": child.name,
                    "type": kind,
                    "size": size,
                    "modified": mtime,
                    "path": str(child),
                }
            )
        return entries

    def _decode_text(self, data: bytes) -> tuple[str, str]:
        if b"\x00" in data[:2048]:
            raise FileAccessError("바이너리 파일로 보여 텍스트로 읽을 수 없습니다.")
        for enc in ("utf-8-sig", "cp949"):
            try:
                return data.decode(enc), enc
            except UnicodeDecodeError:
                continue
        raise FileAccessError("텍스트 인코딩(UTF-8/CP949)을 해석할 수 없습니다.")

    def read_text(self, path: str | Path, max_bytes: int | None = None) -> FileReadResult:
        target, _ = self.resolve_path(path, must_exist=True)
        if target.is_dir():
            raise FileAccessError(f"폴더는 read로 읽을 수 없습니다: {path}")
        limit = int(max_bytes if max_bytes is not None else self.max_read_bytes)
        size = target.stat().st_size
        if size > limit:
            raise FileAccessError(
                f"파일이 읽기 상한({limit:,} bytes)을 넘습니다: {target.name} ({size:,} bytes)"
            )
        data = target.read_bytes()
        text, encoding = self._decode_text(data)
        return FileReadResult(path=str(target), text=text, encoding=encoding, size_bytes=size)

    def search_text(
        self,
        query: str,
        root: str | Path | None = None,
        max_results: int | None = None,
        max_file_bytes: int | None = None,
    ) -> list[SearchHit]:
        q = str(query or "").strip()
        if not q:
            raise FileAccessError("검색어가 비어 있습니다.")
        start, _ = self.resolve_path(root or ".", must_exist=True)
        if start.is_file():
            walk_roots = [(str(start.parent), [], [start.name])]
        else:
            walk_roots = os.walk(start, followlinks=False)
        limit = int(max_results if max_results is not None else self.max_search_results)
        file_limit = int(max_file_bytes if max_file_bytes is not None else self.max_read_bytes)
        q_lower = q.casefold()
        hits: list[SearchHit] = []

        for dirpath, dirnames, filenames in walk_roots:
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and not is_sensitive_name(d)
            )
            for fname in sorted(filenames):
                if len(hits) >= limit:
                    return hits
                if fname.startswith(".") or is_sensitive_name(fname):
                    continue
                fpath = Path(dirpath) / fname
                try:
                    resolved = fpath.resolve(strict=False)
                    if not self.is_within_roots(resolved) or not resolved.is_file():
                        continue
                    if resolved.stat().st_size > file_limit:
                        continue
                    data = resolved.read_bytes()
                    text, _ = self._decode_text(data)
                except (OSError, FileAccessError):
                    continue
                for idx, line in enumerate(text.splitlines(), start=1):
                    if q_lower in line.casefold():
                        hits.append(SearchHit(path=str(fpath), line_no=idx, line=line.strip()[:240]))
                        if len(hits) >= limit:
                            return hits
        return hits

    # --- 쓰기 / 삭제 ---------------------------------------------------
    def write_text(
        self,
        path: str | Path,
        content: str,
        overwrite: bool | None = None,
        approval_queue: ApprovalQueue | None = None,
    ) -> FileWriteResult:
        if not isinstance(content, str):
            raise FileAccessError("쓰기 내용은 문자열이어야 합니다.")
        data = content.encode("utf-8")
        if len(data) > self.max_write_bytes:
            raise FileAccessError(
                f"쓰기 상한({self.max_write_bytes:,} bytes)을 넘습니다: {len(data):,} bytes"
            )
        target, rel = self.resolve_path(path, must_exist=False)
        if target.exists() and target.is_dir():
            raise FileAccessError(f"폴더에는 파일을 쓸 수 없습니다: {path}")

        if target.exists():
            try:
                if target.read_bytes() == data:
                    return FileWriteResult(
                        path=str(target), status="unchanged", message="기존 내용과 같아 변경하지 않았습니다."
                    )
            except OSError:
                pass
            if overwrite is None:
                direct_overwrite = not self.overwrite_requires_approval
            else:
                direct_overwrite = bool(overwrite)
            if not direct_overwrite:
                queue = approval_queue or self.approval_queue
                if queue is None:
                    raise FileAccessError(
                        "기존 파일 덮어쓰기는 승인(--overwrite 또는 approvals approve)이 필요합니다: "
                        f"{target}"
                    )
                digest = _sha256_bytes(data)
                for item in queue.list_actions(status="pending"):
                    if (
                        item.action_type == "file_overwrite"
                        and item.payload.get("path") == str(target)
                        and item.payload.get("sha256") == digest
                    ):
                        return FileWriteResult(
                            path=str(target),
                            status="pending_approval",
                            action_id=item.action_id,
                            message="이미 같은 내용의 덮어쓰기 승인 대기 항목이 있습니다.",
                        )
                action = queue.enqueue(
                    "file_overwrite",
                    f"파일 덮어쓰기 승인: {target.name} ({rel})",
                    {
                        "path": str(target),
                        "content": content,
                        "sha256": digest,
                        "encoding": "utf-8",
                    },
                )
                return FileWriteResult(
                    path=str(target),
                    status="pending_approval",
                    action_id=action.action_id,
                    message=f"기존 파일 덮어쓰기 승인 대기로 등록했습니다. 승인: run.bat approvals approve {action.action_id} --execute",
                )

        self._write_direct(target, content)
        return FileWriteResult(
            path=str(target),
            status="written",
            bytes_written=len(data),
            message="저장했습니다.",
        )

    def _write_direct(self, target: Path, content: str) -> int:
        resolved = target.resolve(strict=False)
        rel = self._relative_to_root(resolved)
        if rel is None:
            raise FileAccessError(f"허용된 폴더 밖에는 쓸 수 없습니다: {target}")
        self._assert_not_sensitive(resolved, rel)
        data = content.encode("utf-8")
        if len(data) > self.max_write_bytes:
            raise FileAccessError(f"쓰기 상한({self.max_write_bytes:,} bytes)을 넘습니다.")
        resolved.parent.mkdir(parents=True, exist_ok=True)
        tmp = resolved.with_name(resolved.name + ".aki_tmp")
        tmp.write_bytes(data)
        tmp.replace(resolved)
        return len(data)

    def execute_approved_overwrite(self, action: Any) -> dict[str, Any]:
        """승인된 `file_overwrite` 작업을 실행한다 (ApprovalQueue.execute_approved용)."""
        if getattr(action, "action_type", "") != "file_overwrite":
            raise FileAccessError(f"file_overwrite 작업이 아닙니다: {getattr(action, 'action_type', '')}")
        payload = getattr(action, "payload", {}) or {}
        target_raw = str(payload.get("path", ""))
        content = payload.get("content", "")
        if not isinstance(content, str):
            raise FileAccessError("승인 payload의 content가 문자열이 아닙니다.")
        resolved, rel = self.resolve_path(target_raw, must_exist=False)
        digest = _sha256_bytes(content.encode("utf-8"))
        expected = str(payload.get("sha256", ""))
        if expected and digest != expected:
            raise FileAccessError("승인 후 내용 해시가 바뀌었습니다. 승인을 취소하고 다시 요청하세요.")
        size = self._write_direct(resolved, content)
        return {"path": str(resolved), "bytes_written": size, "sha256": digest, "rel": str(rel)}

    def delete(self, path: str | Path, approval_queue: ApprovalQueue | None = None) -> FileDeleteResult:
        target, rel = self.resolve_path(path, must_exist=True)
        if not self.allow_delete:
            raise FileAccessError(
                "삭제 기능이 비활성화되어 있습니다(file_access.allow_delete=false). "
                "삭제를 쓰려면 config/agent.json에서 allow_delete를 true로 바꾸세요."
            )
        if target.is_dir():
            raise FileAccessError("폴더 삭제는 지원하지 않습니다(파일 단위 승인 삭제만 가능).")
        queue = approval_queue or self.approval_queue
        if queue is None:
            raise FileAccessError("삭제는 승인 큐(approval_queue)가 필요합니다.")
        action = queue.enqueue(
            "file_delete",
            f"파일 삭제 승인: {target.name} ({rel})",
            {"path": str(target), "rel": str(rel)},
        )
        return FileDeleteResult(
            path=str(target),
            status="pending_approval",
            action_id=action.action_id,
            message=f"삭제 승인 대기로 등록했습니다. 승인: run.bat approvals approve {action.action_id} --execute",
        )

    def execute_approved_delete(self, action: Any) -> dict[str, Any]:
        """승인된 `file_delete` 작업을 실행한다 (삭제 기능이 켜져 있을 때만)."""
        if getattr(action, "action_type", "") != "file_delete":
            raise FileAccessError(f"file_delete 작업이 아닙니다: {getattr(action, 'action_type', '')}")
        if not self.allow_delete:
            raise FileAccessError("삭제 기능이 비활성화되어 있습니다(file_access.allow_delete=false).")
        payload = getattr(action, "payload", {}) or {}
        target, _ = self.resolve_path(str(payload.get("path", "")), must_exist=True)
        if target.is_dir():
            raise FileAccessError("폴더 삭제는 지원하지 않습니다.")
        target.unlink()
        return {"path": str(target), "deleted": True}
