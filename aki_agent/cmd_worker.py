"""안전한 로컬 명령 실행 모듈 (aki-agent v0.3).

정책:
- 작업 디렉터리(cwd)는 `file_access.allowed_roots`(기본 `workspace`) 안으로 고정하며 탈출을 차단한다.
- 무해한 조회 명령(`safe_prefixes`: dir, echo, type(민감 파일 제외), python --version, node -v,
  git status, git log -n 등)은 즉시 실행한다.
- 파괴적/원격실행 패턴(format, diskpart, rmdir /s, rd /s, del /s, reg delete, netsh, shutdown,
  powershell -enc, iex, curl|sh, rm -rf 등)은 승인과 무관하게 항상 차단한다.
- 그 외 모든 명령은 `approval.py` 승인 대기(`cmd_execute`)로 등록하고, 승인 후에만 실행한다.
  (기본 자동 실행 금지)
- 타임아웃(기본 30초)과 출력 길이 제한(기본 8000자)을 적용하고,
  자식 프로세스 환경변수에서 API 키/토큰/비밀번호 계열 변수는 제거해 전달한다.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aki_agent.approval import ApprovalQueue
from aki_agent.file_worker import FileAccessError, FileWorker, is_sensitive_name

DEFAULT_SAFE_PREFIXES: tuple[str, ...] = (
    "dir",
    "echo",
    "type",
    "python --version",
    "python -V",
    "python3 --version",
    "py --version",
    "node -v",
    "node --version",
    "npm -v",
    "pip --version",
    "git status",
    "git log -n",
    "git branch",
    "git diff",
    "where",
    "whoami",
    "hostname",
    "ver",
    "vol",
    "date /t",
    "time /t",
)

# 항상 차단(승인과 무관). 소문자 정규화된 명령 문자열에 정규식으로 검사한다.
DEFAULT_BLOCKED_PATTERNS: tuple[tuple[str, str], ...] = (
    ("format", r"(?:^|[;&|]\s*|[a-z]:\\[^ ]*\\\s*)format(?:\.com)?\b"),
    ("diskpart", r"\bdiskpart(?:\.exe)?\b"),
    ("rmdir /s", r"\b(?:rmdir|rd)\b[^\n]*?\s/s\b"),
    ("del /s", r"\b(?:del|erase)\b[^\n]*?\s/s\b"),
    ("reg delete", r"\breg(?:\.exe)?\s+delete\b"),
    ("netsh", r"\bnetsh(?:\.exe)?\b"),
    ("shutdown", r"\bshutdown(?:\.exe)?\b"),
    ("restart/stop computer", r"\b(?:restart|stop)-computer\b"),
    ("powershell -enc", r"\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]*?\s-(?:e|en|enc|enco|encod|encode|encodedcommand)\b"),
    ("iex", r"\b(?:iex|invoke-expression)\b"),
    ("curl|sh", r"\b(?:curl|wget|iwr|invoke-webrequest)\b[^\n]*\|\s*(?:sh|bash|zsh|cmd|powershell|pwsh)\b"),
    ("shell pipe remote", r"\b(?:sh|bash|zsh)\s+-c\b[^\n]*\b(?:curl|wget)\b[^\n]*\|"),
    ("rm -rf", r"\brm\s+-(?:[a-z]*r[a-z]*f|[a-z]*f[a-z]*r)[a-z]*\b"),
    ("mkfs", r"\bmkfs(?:\.[a-z0-9]+)?\b"),
    ("dd to disk", r"\bdd\b[^\n]*\bof=/dev/"),
    ("sc delete", r"\bsc(?:\.exe)?\s+delete\b"),
    ("bcdedit", r"\bbcdedit(?:\.exe)?\b"),
    ("vssadmin delete", r"\bvssadmin(?:\.exe)?\b[^\n]*\bdelete\b"),
    ("cipher /w", r"\bcipher(?:\.exe)?\b[^\n]*?\s/w\b"),
    ("taskkill force", r"\btaskkill(?:\.exe)?\b[^\n]*\s/f\b"),
    ("takeown/icacls", r"\b(?:takeown|icacls)(?:\.exe)?\b[^\n]*\s/(?:f|grant|reset|setowner)\b"),
    ("remove-item recurse", r"\bremove-item\b[^\n]*\s-(?:recurse|r)\b"),
    ("shutdown unix", r"\b(?:halt|poweroff|reboot)\b"),
)

_META_CHARS_RE = re.compile(r"[&|;<>`\n\r%]|\$\(")


class CmdAccessError(RuntimeError):
    """명령 실행 정책 오류."""


class CmdBlockedError(CmdAccessError):
    """블랙리스트에 걸려 승인과 무관하게 차단된 명령."""


@dataclass(slots=True)
class CmdResult:
    command: str
    status: str  # executed | needs_approval | timeout | blocked
    cwd: str = ""
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    action_id: str = ""
    reason: str = ""
    truncated: bool = False


def _decode_bytes(data: bytes | None) -> str:
    if not data:
        return ""
    for enc in ("utf-8", "cp949"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _split_args(command: str) -> list[str]:
    try:
        parts = shlex.split(command, posix=False)
    except ValueError:
        parts = command.split()
    out: list[str] = []
    for p in parts:
        s = p.strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
            s = s[1:-1]
        out.append(s)
    return out


class CmdWorker:
    """허용 목록/차단 목록/승인 게이트를 적용하는 로컬 명령 실행 관리자."""

    def __init__(
        self,
        cmd_cfg: dict[str, Any] | None,
        base_dir: str | Path,
        file_worker: FileWorker,
        approval_queue: ApprovalQueue | None = None,
    ) -> None:
        cfg = dict(cmd_cfg or {})
        self.cfg = cfg
        self.base_dir = Path(base_dir).resolve()
        self.file_worker = file_worker
        self.approval_queue = approval_queue
        self.enabled = bool(cfg.get("enabled", True))
        self.allow_auto_safe = bool(cfg.get("allow_auto_safe", True))
        self.timeout_sec = float(cfg.get("timeout_sec", 30))
        self.max_output_chars = int(cfg.get("max_output_chars", 8000))
        self.pass_sensitive_env = bool(cfg.get("pass_sensitive_env", False))

        prefixes = cfg.get("safe_prefixes")
        if not isinstance(prefixes, list) or not prefixes:
            prefixes = list(DEFAULT_SAFE_PREFIXES)
        self.safe_prefixes: list[str] = sorted(
            {str(p).strip().lower() for p in prefixes if str(p).strip()}, key=len, reverse=True
        )
        extra_blocked = cfg.get("blocked_patterns") or []
        self.blocked_patterns: list[tuple[str, str]] = list(DEFAULT_BLOCKED_PATTERNS)
        for pat in extra_blocked:
            self.blocked_patterns.append(("custom_blocked", str(pat)))

    # --- cwd 안전성 ----------------------------------------------------
    def resolve_cwd(self, cwd: str | Path | None = None) -> Path:
        if not self.enabled:
            raise CmdAccessError("명령 실행 기능이 비활성화되어 있습니다(cmd_access.enabled=false).")
        if cwd is None or str(cwd).strip() == "":
            configured = str(self.cfg.get("cwd_root", "") or "").strip()
            if configured:
                try:
                    target, _ = self.file_worker.resolve_path(configured, must_exist=True)
                except FileAccessError as exc:
                    raise CmdAccessError(f"cmd_access.cwd_root 경로 오류: {exc}") from exc
            else:
                target = self.file_worker.default_root
        else:
            try:
                target, _ = self.file_worker.resolve_path(cwd, must_exist=True)
            except FileAccessError as exc:
                raise CmdAccessError(f"허용 폴더 밖 작업 디렉터리는 사용할 수 없습니다: {exc}") from exc
        if not target.exists():
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise CmdAccessError(f"작업 디렉터리를 만들 수 없습니다: {exc}") from exc
        if not target.is_dir():
            raise CmdAccessError(f"작업 디렉터리가 폴더가 아닙니다: {target}")
        return target

    # --- 분류 ----------------------------------------------------------
    def _normalize(self, command: str) -> str:
        cmd = str(command or "").strip()
        cmd = re.sub(r"\s+", " ", cmd)
        return cmd

    def _blocked_reason(self, normalized: str) -> str:
        lowered = normalized.lower()
        # cwd를 바꿔치기하는 드라이브 이동 접두(`d: && ...`)나 cmd /c 래퍼도 그대로 검사 대상에 포함된다.
        for label, pattern in self.blocked_patterns:
            if re.search(pattern, lowered):
                return label
        return ""

    def _validate_safe_args(self, base_cmd: str, command: str) -> None:
        tokens = _split_args(command)
        args = tokens[1:] if tokens else []
        first = (tokens[0] if tokens else "").lower()

        if first == "type":
            for arg in args:
                if arg.startswith("/"):
                    continue
                if any(ch in arg for ch in "*?"):
                    raise CmdBlockedError("type 명령의 와일드카드는 허용되지 않습니다.")
                if os.name != "nt" and (re.match(r"^[A-Za-z]:[\\/]", arg) or arg.startswith("\\\\")):
                    raise CmdBlockedError(f"type 명령이 허용 폴더 밖을 가리킵니다: {arg}")
                try:
                    resolved, _ = self.file_worker.resolve_path(arg, must_exist=False)
                except FileAccessError as exc:
                    raise CmdBlockedError(f"type 명령이 허용되지 않은 파일을 가리킵니다: {exc}") from exc
                if is_sensitive_name(resolved.name):
                    raise CmdBlockedError(f"민감 파일은 type으로 읽을 수 없습니다: {resolved.name}")
            return

        if first == "dir":
            for arg in args:
                if arg.startswith("/") or arg.startswith("-"):
                    continue
                probe = arg.replace("*", "x").replace("?", "x")
                if os.name != "nt" and (re.match(r"^[A-Za-z]:[\\/]", probe) or probe.startswith("\\\\")):
                    raise CmdBlockedError(f"dir 명령이 허용 폴더 밖을 가리킵니다: {arg}")
                p = Path(probe)
                target = p if p.is_absolute() else (self.file_worker.default_root / p)
                try:
                    resolved = target.resolve(strict=False)
                    if not self.file_worker.is_within_roots(resolved):
                        raise CmdBlockedError(f"dir 명령이 허용 폴더 밖을 가리킵니다: {arg}")
                    rel = self.file_worker._relative_to_root(resolved)  # noqa: SLF001
                    if rel is not None:
                        for part in rel.parts:
                            if is_sensitive_name(part):
                                raise CmdBlockedError(f"민감 폴더/파일은 dir로 볼 수 없습니다: {arg}")
                except FileAccessError as exc:
                    raise CmdBlockedError(str(exc)) from exc
            return

        if first == "git":
            for arg in args:
                low = arg.lower()
                if low.startswith("--output") or low in ("-c",) or low.startswith("-c=") or low == "--config":
                    raise CmdBlockedError(f"안전 목록 git 명령에서 허용되지 않는 옵션입니다: {arg}")
                if low in ("--ext-diff", "--textconv", "--no-index"):
                    raise CmdBlockedError(f"안전 목록 git 명령에서 허용되지 않는 옵션입니다: {arg}")
            return

    def classify(self, command: str) -> tuple[str, str]:
        """('blocked'|'safe'|'approval', reason)을 반환한다."""
        if not self.enabled:
            raise CmdAccessError("명령 실행 기능이 비활성화되어 있습니다(cmd_access.enabled=false).")
        raw = str(command or "").strip()
        if not raw:
            raise CmdAccessError("명령이 비어 있습니다.")
        if any(ch in raw for ch in ("\n", "\r", "\x00")):
            return "blocked", "줄바꿈/제어문자가 포함된 명령은 차단합니다."

        normalized = self._normalize(raw)
        blocked = self._blocked_reason(normalized)
        if blocked:
            return "blocked", f"블랙리스트 패턴({blocked})"

        if _META_CHARS_RE.search(raw):
            return "approval", "셸 메타문자(& | ; > < % ` $())가 포함되어 자동 실행하지 않습니다."

        lowered = normalized.lower()
        for prefix in self.safe_prefixes:
            if lowered == prefix or lowered.startswith(prefix + " "):
                try:
                    self._validate_safe_args(prefix, normalized)
                except CmdBlockedError as exc:
                    return "blocked", str(exc)
                return "safe", f"안전 목록({prefix})"
        return "approval", "안전 목록에 없는 명령은 승인이 필요합니다."

    # --- 실행 ----------------------------------------------------------
    def _sanitized_env(self) -> dict[str, str]:
        env = dict(os.environ)
        if not self.pass_sensitive_env:
            sensitive_markers = ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL")
            for name in list(env):
                upper = name.upper()
                if any(marker in upper for marker in sensitive_markers):
                    env.pop(name, None)
        return env

    def _truncate(self, text: str) -> tuple[str, bool]:
        if len(text) <= self.max_output_chars:
            return text, False
        return text[: self.max_output_chars] + "\n... (출력 길이 제한으로 잘림)", True

    def _execute_direct(self, command: str, cwd: Path, timeout_sec: float | None = None) -> CmdResult:
        timeout = float(timeout_sec if timeout_sec is not None else self.timeout_sec)
        env = self._sanitized_env()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env["GIT_CEILING_DIRECTORIES"] = str(cwd.parent)
        try:
            proc = subprocess.run(
                command,
                cwd=str(cwd),
                shell=True,
                capture_output=True,
                timeout=timeout,
                env=env,
                check=False,
            )
            stdout = _decode_bytes(proc.stdout)
            stderr = _decode_bytes(proc.stderr)
            stdout, trunc1 = self._truncate(stdout)
            stderr, trunc2 = self._truncate(stderr)
            return CmdResult(
                command=command,
                status="executed",
                cwd=str(cwd),
                exit_code=proc.returncode,
                stdout=stdout,
                stderr=stderr,
                truncated=trunc1 or trunc2,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = _decode_bytes(exc.stdout if isinstance(exc.stdout, bytes) else None)
            stderr = _decode_bytes(exc.stderr if isinstance(exc.stderr, bytes) else None)
            stdout, trunc1 = self._truncate(stdout)
            stderr, trunc2 = self._truncate(stderr)
            return CmdResult(
                command=command,
                status="timeout",
                cwd=str(cwd),
                exit_code=None,
                stdout=stdout,
                stderr=stderr,
                reason=f"타임아웃({timeout:.0f}초)으로 중단했습니다.",
                truncated=trunc1 or trunc2,
            )
        except OSError as exc:
            return CmdResult(
                command=command,
                status="failed",
                cwd=str(cwd),
                exit_code=None,
                stderr=str(exc),
                reason=f"실행 실패: {exc}",
            )

    def run(
        self,
        command: str,
        cwd: str | Path | None = None,
        timeout_sec: float | None = None,
        approval_queue: ApprovalQueue | None = None,
    ) -> CmdResult:
        decision, reason = self.classify(command)
        if decision == "blocked":
            raise CmdBlockedError(f"차단된 명령입니다({reason}): {command}")
        cwd_path = self.resolve_cwd(cwd)

        if decision == "safe" and self.allow_auto_safe:
            return self._execute_direct(command, cwd_path, timeout_sec)

        queue = approval_queue or self.approval_queue
        if queue is None:
            raise CmdAccessError(
                f"승인이 필요한 명령인데 승인 큐가 연결되어 있지 않습니다({reason})."
            )
        timeout = float(timeout_sec if timeout_sec is not None else self.timeout_sec)
        action = queue.enqueue(
            "cmd_execute",
            f"명령 실행 승인: {self._normalize(command)[:100]}",
            {
                "command": str(command),
                "cwd": str(cwd_path),
                "timeout_sec": timeout,
                "classification": decision,
                "reason": reason,
            },
        )
        return CmdResult(
            command=command,
            status="needs_approval",
            cwd=str(cwd_path),
            action_id=action.action_id,
            reason=reason,
        )

    def execute_approved(self, action: Any) -> dict[str, Any]:
        """승인된 `cmd_execute` 작업을 실행한다. 블랙리스트는 승인돼도 다시 차단한다."""
        if getattr(action, "action_type", "") != "cmd_execute":
            raise CmdAccessError(f"cmd_execute 작업이 아닙니다: {getattr(action, 'action_type', '')}")
        payload = getattr(action, "payload", {}) or {}
        command = str(payload.get("command", ""))
        decision, reason = self.classify(command)
        if decision == "blocked":
            raise CmdBlockedError(f"승인 후에도 차단된 명령은 실행할 수 없습니다({reason}): {command}")
        cwd_raw = payload.get("cwd")
        try:
            cwd_path = self.resolve_cwd(cwd_raw)
        except CmdAccessError:
            raise
        timeout_raw = payload.get("timeout_sec")
        timeout = float(timeout_raw) if timeout_raw is not None else self.timeout_sec
        result = self._execute_direct(command, cwd_path, timeout)
        return {
            "command": result.command,
            "cwd": result.cwd,
            "status": result.status,
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "truncated": result.truncated,
        }
