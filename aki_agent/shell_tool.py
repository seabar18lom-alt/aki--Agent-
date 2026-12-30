"""aki-agent v1.8.0 — 안전한 CMD / PowerShell 실행 도구(`shell.read` / `shell.exec`).

- `shell.read`(읽기 전용, 자동 허용): **화이트리스트에 있는 조회 전용 명령만** 실행한다.
  예) `ls`, `dir`, `Get-ChildItem`, `Get-Process`, `Get-Service`, `Get-Content`(허용 루트 검증),
  `whoami`, `ipconfig`, `systeminfo`, `tasklist`, `nvidia-smi`, `ollama list|ps`,
  `python --version`, `git status|log|branch|diff|show`, `echo`.
  파이프·체이닝·리다이렉션·명령 치환(`;`, `&&`, `||`, `|`, `>`, `<`, `` ` ``, `$()`, `%VAR%`, `!VAR!`)은
  실행 전에 즉시 차단한다. 경로 인자는 허용 루트(`tools.file_roots`, 기본 사용자 홈) 안이고 민감 파일이
  아닌 경우에만 통과시킨다.
- `shell.exec`(고위험, `requires_approval=True`): 일반 CMD/PowerShell 명령은 `RiskPolicy` +
  `ApprovalQueue` 승인 게이트를 반드시 거친다 — 자동 실행 0건. 승인된 항목만 `execute_approved()`로 실행한다.
  `format`·`diskpart`·`bcdedit`·`del /s`·`rmdir /s`·`Remove-Item -Recurse -Force`·`reg delete`·`cipher /w`·
  `shutdown`·`mkfs`·`dd of=/dev/...` 같은 **재앙급 명령은 승인으로도 거부**한다(최후 안전선).

공통 안전장치:
- 타임아웃 기본 15초(최대 60초), 출력 길이 상한 기본 16KB(최대 32KB), Windows `CREATE_NO_WINDOW` 실행.
- 자식 프로세스에 넘기는 환경변수에서 API 키·토큰·비밀번호·세션·인증 관련 변수를 제거한다.
- 표준 라이브러리만 사용한다.
"""

from __future__ import annotations

import base64
import os
import re
import shlex
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from aki_agent.cancel import CANCEL_REASON_EMERGENCY, OperationCancelled, current_token
from aki_agent.tool_registry import RISK_HIGH_RISK, RISK_READ_ONLY, ToolRegistry

SHELL_READ_TOOL_NAME = "shell.read"
SHELL_EXEC_TOOL_NAME = "shell.exec"

DEFAULT_SHELL_TIMEOUT_SEC = 15.0
MIN_SHELL_TIMEOUT_SEC = 1.0
MAX_SHELL_TIMEOUT_SEC = 60.0
DEFAULT_MAX_OUTPUT_CHARS = 16 * 1024
HARD_MAX_OUTPUT_CHARS = 32 * 1024
MAX_COMMAND_CHARS = 2000


class ShellBlockedError(PermissionError):
    """셸 명령이 안전 정책(화이트리스트·인젝션·재앙급 명령)에 막힌 오류."""


# --------------------------------------------------------------------------- 유틸


def _clamp_timeout(value: Any, default: float = DEFAULT_SHELL_TIMEOUT_SEC) -> float:
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        num = float(value)
    except (TypeError, ValueError):
        return float(default)
    if num != num:
        return float(default)
    return max(MIN_SHELL_TIMEOUT_SEC, min(MAX_SHELL_TIMEOUT_SEC, num))


def _clamp_output(value: Any, default: int = DEFAULT_MAX_OUTPUT_CHARS) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(256, min(HARD_MAX_OUTPUT_CHARS, num))


# v1.16.0: Windows cmd.exe에서 통하지 않는 리눅스식 홈 경로(~/Desktop, ~\Desktop, $HOME, %USERPROFILE%)를
# 실제 사용자 홈 절대경로로 자동 치환한다(qwen이 `dir ~/Desktop`을 보내 실패하던 문제).
_HOME_TOKEN_RE = re.compile(
    r"(?<![\w%~])(?:\$HOME|%USERPROFILE%|~)(?P<rest>(?:[\\/][^\s\"';&|<>]*)?)(?![\w])",
    re.IGNORECASE,
)


def rewrite_home_paths(command: Any, home: str | Path | None = None) -> str:
    r"""명령 안의 `~/`, `~\`, `$HOME`, `%USERPROFILE%` 홈 경로 표기를 실제 홈 절대경로로 바꾼다."""
    text = str(command if command is not None else "")
    if not text:
        return text
    home_text = str(home if home is not None else Path.home()).strip()
    if not home_text:
        return text
    if "\\" in home_text and "/" not in home_text:
        sep = "\\"
    elif "/" in home_text:
        sep = "/"
    else:
        sep = "\\" if os.name == "nt" else "/"
    base = home_text.rstrip("/\\")

    def _repl(m: re.Match[str]) -> str:
        rest = (m.group("rest") or "").strip()
        if not rest:
            return base
        return base + sep + rest.lstrip("/\\")

    return _HOME_TOKEN_RE.sub(_repl, text)


def powershell_encoded_command_args(command: str) -> list[str]:
    """PowerShell -EncodedCommand(base64 UTF-16LE) 인자 목록을 만든다."""
    encoded = base64.b64encode(str(command or "").encode("utf-16-le")).decode("ascii")
    return [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-EncodedCommand",
        encoded,
    ]


# --------------------------------------------------------------------------- 환경변수 시크릿 제거

_SECRET_ENV_NAME_RE = re.compile(
    r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|CREDENTIAL|AUTH|COOKIE|SESSION|PRIVATE)",
    re.IGNORECASE,
)
_SECRET_VALUE_RE = re.compile(
    r"^(?:sk-|sk_|ghp_|gho_|ghs_|ghu_|github_pat_|AIza|xox[baprs]-|AKIA|ASIA|ya29\.|Bearer\s|-----BEGIN)"
)
# 테스트/진단용으로 남겨야 하는 안전한 환경변수(시크릿 이름 패턴에 절대 걸리지 않게 명시)
_ENV_NAME_ALLOWLIST: frozenset[str] = frozenset({"PATH", "PATHEXT", "HOME", "USERPROFILE", "TEMP", "TMP", "SYSTEMROOT", "COMSPEC"})


def scrubbed_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """자식 프로세스에 넘길 환경변수 사본에서 API 키·토큰·비밀번호류를 제거한다."""
    src = dict(os.environ if base is None else base)
    out: dict[str, str] = {}
    for name, value in src.items():
        key = str(name)
        val = str(value if value is not None else "")
        if key.upper() not in _ENV_NAME_ALLOWLIST:
            if _SECRET_ENV_NAME_RE.search(key):
                continue
            if _SECRET_VALUE_RE.search(val):
                continue
        out[key] = val
    return out


def _decode_output(raw: bytes | None) -> str:
    if not raw:
        return ""
    for enc in ("utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- 재앙급 명령 패턴

_FLAG_LETTER_RE = re.compile(r"^[/\-]+([A-Za-z?]+)")


def _norm_first_token(tok: str) -> str:
    t = str(tok or "").strip().strip('"').strip("'")
    if t.startswith("@"):
        t = t[1:]
    t = t.replace("\\", "/")
    base = t.rsplit("/", 1)[-1].casefold()
    for ext in (".exe", ".com", ".cmd", ".bat"):
        if base.endswith(ext):
            base = base[: -len(ext)]
    return base


def _flag_has_letter(tok: str, letter: str) -> bool:
    m = _FLAG_LETTER_RE.match(tok.strip())
    if not m:
        return False
    letters = m.group(1).casefold()
    return letter.casefold() in letters


def _is_root_target(tok: str) -> bool:
    t = str(tok or "").strip().strip('"').strip("'").replace("/", "\\").casefold()
    if t in {"/", "\\", "~", "$home", "*", ".*", ".", "..", "c:\\*", "c:\\"}:
        return True
    if re.fullmatch(r"[a-z]:\\?", t):
        return True
    if re.fullmatch(r"[a-z]:\\(\*|\.)?", t):
        return True
    return False


_WHOLE_CMD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("del /s", re.compile(r"(?i)(?:^|[&|;(]\s*)@?(?:del|erase)\b[^&|;]*\s/s\b")),
    ("rmdir /s", re.compile(r"(?i)(?:^|[&|;(]\s*)@?(?:rd|rmdir)\b[^&|;]*\s/s\b")),
    (
        "Remove-Item -Recurse -Force",
        re.compile(
            r"(?i)\bremove-item\b[^&|;]*?-recurse\b[^&|;]*?-force\b|\bremove-item\b[^&|;]*?-force\b[^&|;]*?-recurse\b"
        ),
    ),
    ("reg delete", re.compile(r"(?i)(?:^|[&|;(]\s*)@?reg(?:\.exe)?\s+delete\b")),
    ("cipher /w", re.compile(r"(?i)(?:^|[&|;(]\s*)@?cipher(?:\.exe)?\s+/w\b")),
    ("shutdown", re.compile(r"(?i)(?:^|[&|;(]\s*)@?shutdown(?:\.exe)?(?:\s|$)")),
    ("format", re.compile(r"(?i)(?:^|[&|;(]\s*)@?format(?:\.com)?(?:\s|$)")),
    ("diskpart", re.compile(r"(?i)(?:^|[&|;(]\s*)@?diskpart(?:\.exe)?(?:\s|$)")),
    ("bcdedit", re.compile(r"(?i)(?:^|[&|;(]\s*)@?bcdedit(?:\.exe)?(?:\s|$)")),
)


def detect_catastrophic(command: str) -> str:
    """명백한 재앙 명령이면 규칙 이름을, 아니면 빈 문자열을 돌려준다."""
    text = str(command or "")
    for name, pattern in _WHOLE_CMD_PATTERNS:
        if pattern.search(text):
            return name

    # 구간별 토큰 검사(공백·따옴표·대소문자 변형을 정규화)
    segments = re.split(r"&&|\|\||[;|&\n]", text)
    for seg in segments:
        seg = seg.strip()
        if not seg:
            continue
        try:
            tokens = shlex.split(seg, posix=False)
        except ValueError:
            tokens = seg.split()
        tokens = [str(t or "").strip().strip('"').strip("'") for t in tokens if str(t or "").strip()]
        if not tokens:
            continue
        first = _norm_first_token(tokens[0])
        args = tokens[1:]
        low_args = [a.casefold() for a in args]

        if first in {"format", "diskpart", "bcdedit"}:
            return first
        if first in {"shutdown", "restart-computer", "stop-computer"}:
            return first
        if first in {"del", "erase"} and any(_flag_has_letter(a, "s") for a in args):
            return "del /s"
        if first in {"rd", "rmdir"} and any(_flag_has_letter(a, "s") for a in args):
            return "rmdir /s"
        if first in {"remove-item", "ri"}:
            flags = [f for f in low_args if f.startswith("-")]
            recurse = any(f in ("-recurse", "-rec", "-r") or f.startswith("-recurse") for f in flags)
            force = any(f in ("-force", "-fo") or f.startswith("-force") for f in flags)
            non_flags = [a for a in args if not a.casefold().startswith("-")]
            if recurse and force:
                return "Remove-Item -Recurse -Force"
            if recurse and any(_is_root_target(a) for a in non_flags):
                return "Remove-Item -Recurse <루트>"
        if first == "rm":
            flags = [f for f in low_args if f.startswith("-")]
            combined = "".join(f.lstrip("-") for f in flags)
            recursive = "r" in combined
            force = "f" in combined
            non_flags = [a for a in args if not a.casefold().startswith("-")]
            if recursive and force and (not non_flags or any(_is_root_target(a) for a in non_flags)):
                return "rm -rf"
        if first == "reg" and low_args and low_args[0] == "delete":
            return "reg delete"
        if first == "cipher" and any(re.sub(r"\s+", "", a).startswith("/w") for a in low_args):
            return "cipher /w"
        if first in {"mkfs", "fdisk", "parted"} or first.startswith("mkfs."):
            return first
        if first == "dd" and any(a.startswith("of=/dev/") for a in low_args):
            return "dd"
        if first in {"vssadmin", "wbadmin"} and "delete" in low_args:
            return first
    return ""


# --------------------------------------------------------------------------- shell.read 화이트리스트

_INJECTION_CHAR_RE = re.compile(r"[;|&><`$(){}^]")
_ENV_PERCENT_RE = re.compile(r"%[A-Za-z_][A-Za-z0-9_]*%")
_ENV_BANG_RE = re.compile(r"![A-Za-z_][A-Za-z0-9_]*!")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

# 첫 토큰(확장자 제거, 소문자) → 처리 방식
_READ_SPECS: dict[str, str] = {
    "ls": "list",
    "dir": "list",
    "get-childitem": "list",
    "gci": "list",
    "pwd": "noargs",
    "hostname": "noargs",
    "ipconfig": "ipconfig",
    "ifconfig": "noargs",
    "systeminfo": "noargs",
    "echo": "free",
    "whoami": "free_no_path",
    "tasklist": "free_no_path",
    "nvidia-smi": "free",
    "get-process": "ps_info",
    "get-service": "ps_info",
    # v1.16.0: 안전한 읽기 전용 조회 명령 추가(파이프 금지 유지)
    "get-psdrive": "ps_info",
    "get-volume": "ps_info",
    "get-netipaddress": "ps_info",
    "get-netipconfiguration": "ps_info",
    "get-ciminstance": "ps_info",
    "get-date": "ps_info",
    "fsutil": "fsutil",
    "netsh": "netsh_wlan",
    "get-content": "read_file_ps",
    "gc": "read_file_ps",
    "type": "read_file_cmd",
    "cat": "read_file_posix",
    "python": "version_only",
    "python3": "version_only",
    "py": "version_only",
    "git": "git",
    "ollama": "ollama",
}

_POWERSHELL_FIRST_TOKENS: frozenset[str] = frozenset(
    {
        "get-process",
        "get-service",
        "get-childitem",
        "gci",
        "get-content",
        "gc",
        "get-psdrive",
        "get-volume",
        "get-netipaddress",
        "get-netipconfiguration",
        "get-ciminstance",
        "get-date",
    }
)

# v1.16.0: shell.exec에서 cmd.exe가 아니라 PowerShell로 자동 실행할 cmdlet 첫 토큰
_POWERSHELL_EXEC_FIRST_TOKENS: frozenset[str] = frozenset(
    {
        *_POWERSHELL_FIRST_TOKENS,
        "new-item",
        "ni",
        "remove-item",
        "ri",
        "get-item",
        "gi",
        "set-content",
        "sc",
        "add-content",
        "ac",
        "out-file",
        "copy-item",
        "cpi",
        "move-item",
        "mi",
        "rename-item",
        "rni",
        "test-path",
        "resolve-path",
        "join-path",
        "split-path",
        "select-object",
        "where-object",
        "sort-object",
        "format-table",
        "format-list",
        "convertto-json",
        "get-location",
        "set-location",
        "push-location",
        "pop-location",
        "get-filehash",
        "get-computerinfo",
        "get-acl",
        "start-process",
        "stop-process",
        "get-wmiobject",
        "gwmi",
        "measure-object",
        "group-object",
    }
)


def looks_like_powershell_command(command: Any) -> bool:
    """`shell.exec` 명령의 첫 토큰이 PowerShell cmdlet이면 True(cmd.exe 대신 PowerShell로 실행)."""
    text = str(command or "").strip()
    if not text:
        return False
    try:
        tokens = shlex.split(text, posix=False)
    except ValueError:
        tokens = text.split()
    cleaned = [str(t or "").strip().strip('"').strip("'") for t in tokens if str(t or "").strip()]
    if not cleaned:
        return False
    idx = 0
    while idx < len(cleaned) and cleaned[idx] in ("&", "."):
        idx += 1
    if idx >= len(cleaned):
        return False
    return _norm_first_token(cleaned[idx]) in _POWERSHELL_EXEC_FIRST_TOKENS

_READ_FILE_PS_FLAGS: frozenset[str] = frozenset(
    {"-path", "-literalpath", "-totalcount", "-head", "-first", "-tail", "-encoding", "-raw", "-lines"}
)
_READ_FILE_PS_PATH_FLAGS: frozenset[str] = frozenset({"-path", "-literalpath"})
_READ_FILE_PS_VALUE_FLAGS: frozenset[str] = frozenset({"-totalcount", "-head", "-first", "-tail", "-encoding", "-lines"})
_CAT_SAFE_FLAGS: frozenset[str] = frozenset({"-n", "-b", "-s", "-e", "-t", "-v"})
_GIT_READ_SUBS: frozenset[str] = frozenset({"status", "log", "diff", "show", "rev-parse", "describe"})
_GIT_BRANCH_FLAGS: frozenset[str] = frozenset({"-a", "-r", "-v", "-vv", "--list", "--all", "--remotes", "--show-current"})

_READ_HELP = (
    "조회 전용 허용 명령(ls·dir·Get-ChildItem·Get-Process·Get-Service·Get-Content·Get-PSDrive·Get-Volume·"
    "Get-NetIPAddress·fsutil volume diskfree·netsh wlan show interfaces·whoami·ipconfig·ipconfig /all·"
    "systeminfo·tasklist·nvidia-smi·ollama list|ps·python --version·git status|log·echo)만 shell.read로 "
    "실행할 수 있어요"
)


def _is_flag_token(tok: str) -> bool:
    t = str(tok or "")
    if t.startswith("-"):
        return True
    if os.name == "nt" and t.startswith("/") and len(t) <= 4:
        return True
    return False


def _has_dotdot_component(tok: str) -> bool:
    parts = str(tok or "").replace("\\", "/").split("/")
    return any(p == ".." for p in parts)


class ShellExecutor:
    """`shell.read`(화이트리스트 조회)와 `shell.exec`(승인 게이트 일반 명령)를 실행한다."""

    def __init__(
        self,
        tools_cfg: Mapping[str, Any] | None,
        base_dir: str | Path | None = None,
        *,
        roots: Sequence[str | Path] | None = None,
        work_dir: str | Path | None = None,
        timeout_s: float | None = None,
        max_output_chars: int | None = None,
    ) -> None:
        from aki_agent.file_tools import is_sensitive_dir_name, is_sensitive_file_name

        self._is_sensitive_dir_name = is_sensitive_dir_name
        self._is_sensitive_file_name = is_sensitive_file_name
        cfg = dict(tools_cfg or {}) if isinstance(tools_cfg, Mapping) else {}
        self.base_dir = Path(base_dir).resolve() if base_dir is not None else Path.cwd().resolve()
        self.enabled = bool(cfg.get("shell_enabled", True))
        self.timeout_s = _clamp_timeout(
            timeout_s if timeout_s is not None else cfg.get("shell_timeout_sec", DEFAULT_SHELL_TIMEOUT_SEC)
        )
        self.max_output_chars = _clamp_output(
            max_output_chars if max_output_chars is not None else cfg.get("shell_max_output_chars", DEFAULT_MAX_OUTPUT_CHARS)
        )
        self.work_dir = Path(work_dir).resolve() if work_dir is not None else self.base_dir

        raw_roots: Any = list(roots) if roots is not None else cfg.get("file_roots")
        if isinstance(raw_roots, (str, Path)):
            raw_roots = [raw_roots]
        if not raw_roots:
            raw_roots = [str(Path.home())]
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
            resolved_roots.append(Path(os.path.expanduser(str(Path.home()))).resolve(strict=False))
        self.roots: list[Path] = resolved_roots

    # ------------------------------------------------------------------ 경로 검증

    def _resolve_read_path(self, token: str, *, must_exist: bool) -> Path:
        raw = str(token or "").strip().strip('"').strip("'")
        if not raw:
            raise ShellBlockedError("경로가 비어 있어요.")
        if _CTRL_RE.search(raw):
            raise ShellBlockedError("경로에 허용되지 않는 제어 문자가 있어요.")
        # v1.16.0: ~/Desktop 같은 표기도 실제 홈 절대경로로 치환해 검증·실행한다.
        raw = rewrite_home_paths(raw)
        raw_parts = [p for p in re.split(r"[\\/]+", raw) if p not in ("", ".")]
        if any(p == ".." for p in raw_parts):
            raise ShellBlockedError(f"상위 폴더(..)로 빠져나가는 경로는 차단됩니다: {raw}")
        for part in raw_parts:
            if self._is_sensitive_dir_name(part) or self._is_sensitive_file_name(part):
                raise ShellBlockedError(f"민감한 파일/폴더 경로는 shell.read로 읽을 수 없어요: {part}")
        expanded = os.path.expanduser(raw)
        p = Path(expanded)
        cand = p if p.is_absolute() else (self.roots[0] / p)
        resolved = cand.resolve(strict=False)
        root_match: Path | None = None
        for root in self.roots:
            if resolved == root or root in resolved.parents:
                root_match = root
                break
        if root_match is None:
            raise ShellBlockedError(f"허용된 폴더(file_roots) 밖 경로는 shell.read로 접근할 수 없어요: {raw}")
        rel_parts = resolved.relative_to(root_match).parts
        for part in rel_parts:
            if self._is_sensitive_dir_name(part) or self._is_sensitive_file_name(part):
                raise ShellBlockedError(f"민감한 파일/폴더 경로는 shell.read로 읽을 수 없어요: {part}")
        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"파일을 찾지 못했어요: {raw}")
        return resolved

    # ------------------------------------------------------------------ 구문/화이트리스트 검증

    def _split_read_tokens(self, command: str) -> list[str]:
        if os.name == "nt":
            try:
                parts = shlex.split(command, posix=False)
            except ValueError:
                parts = command.split()
            return [str(p).strip().strip('"').strip("'") for p in parts if str(p).strip()]
        try:
            return shlex.split(command, posix=True)
        except ValueError as exc:
            raise ShellBlockedError("명령의 따옴표가 올바르지 않아 차단했습니다.") from exc

    def validate_read_command(self, command: Any) -> list[str]:
        """`shell.read` 명령을 검증하고, 경로 인자를 절대경로로 바꾼 정규화 argv를 돌려준다."""
        if isinstance(command, (list, tuple)):
            command = " ".join(str(c) for c in command)
        text = str(command or "").strip()
        if not text:
            raise ShellBlockedError("실행할 명령(command)이 비어 있어요.")
        if len(text) > MAX_COMMAND_CHARS:
            raise ShellBlockedError(f"명령이 너무 길어요(최대 {MAX_COMMAND_CHARS}자).")
        if _CTRL_RE.search(text):
            raise ShellBlockedError("명령에 줄바꿈·제어 문자가 들어 있어 차단했습니다.")
        # v1.16.0: `dir ~/Desktop`·`$HOME`·`%USERPROFILE%` → 실제 홈 절대경로로 자동 치환(주입 검사 전에!).
        text = rewrite_home_paths(text)
        bad = _INJECTION_CHAR_RE.search(text)
        if bad:
            raise ShellBlockedError(
                f"파이프·체이닝·리다이렉션 같은 셸 연산자('{bad.group(0)}')는 shell.read에서 차단됩니다."
            )
        if _ENV_PERCENT_RE.search(text) or _ENV_BANG_RE.search(text):
            raise ShellBlockedError("환경변수 확장(%VAR% / !VAR!)은 shell.read에서 차단됩니다.")

        tokens = self._split_read_tokens(text)
        if not tokens:
            raise ShellBlockedError("실행할 명령(command)이 비어 있어요.")
        for tok in tokens[1:]:
            if _has_dotdot_component(tok):
                raise ShellBlockedError(f"상위 폴더(..)로 빠져나가는 인자는 차단됩니다: {tok}")

        first = _norm_first_token(tokens[0])
        kind = _READ_SPECS.get(first)
        if kind is None:
            raise ShellBlockedError(f"'{tokens[0]}' 명령은 허용 목록에 없어 차단했습니다. {_READ_HELP}.")
        args = tokens[1:]

        if kind == "noargs":
            if args:
                raise ShellBlockedError(f"'{first}' 명령은 인자 없이만 허용됩니다.")
            return [tokens[0]] + args

        if kind == "ipconfig":
            low = [a.casefold() for a in args]
            if not args or low in (["/all"], ["-all"], ["/?"]):
                return [tokens[0]] + args
            raise ShellBlockedError("ipconfig는 인자 없이 또는 /all 옵션만 shell.read로 허용됩니다.")

        if kind == "fsutil":
            low = [a.casefold() for a in args]
            if len(args) == 3 and low[0] == "volume" and low[1] == "diskfree" and re.fullmatch(r"[a-z]:\\?", low[2]):
                return [tokens[0]] + args
            if low == ["volume", "list"]:
                return [tokens[0]] + args
            raise ShellBlockedError("fsutil은 'volume diskfree <드라이브:' 또는 'volume list'만 shell.read로 허용됩니다.")

        if kind == "netsh_wlan":
            low = [a.casefold() for a in args]
            if len(low) >= 3 and low[0] == "wlan" and low[1] == "show" and low[2] == "interfaces":
                return [tokens[0]] + args
            raise ShellBlockedError("netsh는 'wlan show interfaces' 조회만 shell.read로 허용됩니다.")

        if kind == "free":
            return [tokens[0]] + args

        if kind == "free_no_path":
            for a in args:
                if _is_flag_token(a):
                    continue
                if "/" in a or "\\" in a:
                    raise ShellBlockedError(f"'{first}' 명령에 경로 인자는 허용되지 않아요: {a}")
            return [tokens[0]] + args

        if kind == "list":
            out_args: list[str] = []
            i = 0
            while i < len(args):
                a = args[i]
                low = a.casefold()
                if low in ("-path", "-literalpath") and i + 1 < len(args):
                    rp = self._resolve_read_path(args[i + 1], must_exist=False)
                    out_args.extend([a, str(rp)])
                    i += 2
                    continue
                if _is_flag_token(a):
                    out_args.append(a)
                    i += 1
                    continue
                rp = self._resolve_read_path(a, must_exist=False)
                out_args.append(str(rp))
                i += 1
            return [tokens[0]] + out_args

        if kind == "ps_info":
            for a in args:
                if _is_flag_token(a):
                    continue
                if "/" in a or "\\" in a:
                    raise ShellBlockedError(f"'{first}' 명령에 경로 인자는 허용되지 않아요: {a}")
            return [tokens[0]] + args

        if kind == "read_file_ps":
            out_args = []
            i = 0
            path_found = False
            while i < len(args):
                a = args[i]
                low = a.casefold()
                if low in _READ_FILE_PS_PATH_FLAGS:
                    if i + 1 >= len(args):
                        raise ShellBlockedError(f"'{a}' 뒤에 파일 경로가 필요해요.")
                    rp = self._resolve_read_path(args[i + 1], must_exist=True)
                    out_args.extend([a, str(rp)])
                    path_found = True
                    i += 2
                    continue
                if low in _READ_FILE_PS_VALUE_FLAGS:
                    if i + 1 >= len(args):
                        raise ShellBlockedError(f"'{a}' 뒤에 값이 필요해요.")
                    val = args[i + 1]
                    if _CTRL_RE.search(val) or "\\" in val or "/" in val:
                        raise ShellBlockedError(f"'{a}' 값으로 경로는 넣을 수 없어요.")
                    out_args.extend([a, val])
                    i += 2
                    continue
                if low == "-raw":
                    out_args.append(a)
                    i += 1
                    continue
                if a.startswith("-"):
                    raise ShellBlockedError(f"Get-Content 옵션 '{a}'은 허용되지 않아요.")
                rp = self._resolve_read_path(a, must_exist=True)
                out_args.append(str(rp))
                path_found = True
                i += 1
            if not path_found:
                raise ShellBlockedError("Get-Content에는 읽을 파일 경로가 필요해요.")
            return [tokens[0]] + out_args

        if kind == "read_file_cmd":
            out_args = []
            for a in args:
                if _is_flag_token(a):
                    raise ShellBlockedError(f"'{first}' 명령의 옵션 '{a}'은 허용되지 않아요.")
                out_args.append(str(self._resolve_read_path(a, must_exist=True)))
            if not out_args:
                raise ShellBlockedError(f"'{first}' 명령에는 읽을 파일 경로가 필요해요.")
            return [tokens[0]] + out_args

        if kind == "read_file_posix":
            out_args = []
            for a in args:
                if a.startswith("-"):
                    if a not in _CAT_SAFE_FLAGS:
                        raise ShellBlockedError(f"cat 옵션 '{a}'은 허용되지 않아요.")
                    out_args.append(a)
                    continue
                out_args.append(str(self._resolve_read_path(a, must_exist=True)))
            if not any(not a.startswith("-") for a in out_args):
                raise ShellBlockedError("cat에는 읽을 파일 경로가 필요해요.")
            return [tokens[0]] + out_args

        if kind == "version_only":
            if args not in (["--version"], ["-V"], ["-VV"]):
                raise ShellBlockedError(f"'{first}'은 --version 옵션만 shell.read로 허용됩니다.")
            return [tokens[0]] + args

        if kind == "ollama":
            if len(args) == 1 and args[0].casefold() in ("list", "ps"):
                return [tokens[0], args[0]]
            raise ShellBlockedError("ollama는 'list' 또는 'ps'만 shell.read로 허용됩니다.")

        if kind == "git":
            if not args:
                raise ShellBlockedError("git은 status·log·branch·diff·show만 shell.read로 허용됩니다.")
            sub = args[0].casefold()
            if sub == "--version":
                return [tokens[0], args[0]]
            if sub in _GIT_READ_SUBS:
                for a in args[1:]:
                    if a.casefold().startswith("--output"):
                        raise ShellBlockedError("git --output 옵션은 파일을 쓰므로 차단합니다.")
                return [tokens[0]] + args
            if sub == "branch":
                for a in args[1:]:
                    if a.casefold() not in _GIT_BRANCH_FLAGS:
                        raise ShellBlockedError(f"git branch '{a}'은 허용되지 않아요(조회 옵션만 허용).")
                return [tokens[0]] + args
            if sub == "remote":
                if all(a.casefold() in ("-v", "--verbose") for a in args[1:]):
                    return [tokens[0]] + args
                raise ShellBlockedError("git remote는 -v 옵션만 허용됩니다.")
            raise ShellBlockedError(f"git {args[0]}은 shell.read 허용 목록에 없어 차단했습니다.")

        raise ShellBlockedError(f"'{first}' 명령은 허용 목록에 없어 차단했습니다.")

    def validate_exec_command(self, command: Any) -> str:
        """`shell.exec` 명령의 기본 형식·재앙급 명령 여부를 검사한다(승인 후에도 재검사).

        v1.16.0: `~/Desktop`·`~\\Desktop`·`$HOME`·`%USERPROFILE%` 표기는 실제 홈 절대경로로 자동 치환한
        명령을 돌려한다(치환 전·후 모두 재앙급 명령 검사를 거친다).
        """
        if isinstance(command, (list, tuple)):
            command = " ".join(str(c) for c in command)
        text = str(command or "").strip()
        if not text:
            raise ShellBlockedError("실행할 명령(command)이 비어 있어요.")
        if len(text) > MAX_COMMAND_CHARS:
            raise ShellBlockedError(f"명령이 너무 길어요(최대 {MAX_COMMAND_CHARS}자).")
        if "\x00" in text:
            raise ShellBlockedError("명령에 NUL 문자가 들어 있어 차단했습니다.")
        if "\n" in text or "\r" in text:
            raise ShellBlockedError("여러 줄 명령은 shell.exec로 실행할 수 없어요(한 줄로 적어 주세요).")
        bad = detect_catastrophic(text)
        if bad:
            raise ShellBlockedError(f"재앙급 명령({bad})은 승인으로도 실행할 수 없어 차단했습니다: {text[:120]}")
        rewritten = rewrite_home_paths(text)
        if rewritten != text:
            bad2 = detect_catastrophic(rewritten)
            if bad2:
                raise ShellBlockedError(f"재앙급 명령({bad2})은 승인으로도 실행할 수 없어 차단했습니다: {text[:120]}")
        return rewritten

    # ------------------------------------------------------------------ 실행

    def _build_run_args(self, kind: str, argv: list[str], raw_command: str) -> Any:
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            comspec = os.environ.get("ComSpec") or "cmd.exe"
            first = _norm_first_token(argv[0]) if argv else ""
            if kind == "read" and argv:
                cmdline = subprocess.list2cmdline(argv)
                if first in _POWERSHELL_FIRST_TOKENS:
                    # PowerShell은 -EncodedCommand(base64 UTF-16LE)로 넘겨 따옴표 문제를 없앤다.
                    return (powershell_encoded_command_args(cmdline), flags)
                # cmd.exe /s /c "명령" — /s가 바깥따옴표 한 쌍을 벗겨 내부 명령을 그대로 실행한다.
                return (f'"{comspec}" /d /s /c "{cmdline}"', flags)
            # v1.16.0: shell.exec도 PowerShell cmdlet(New-Item·Get-ChildItem 등)이면 PowerShell로 실행한다.
            if kind == "exec" and looks_like_powershell_command(raw_command):
                return (powershell_encoded_command_args(raw_command), flags)
            return (f'"{comspec}" /d /s /c "{raw_command}"', flags)
        if kind == "read":
            return (argv, 0)
        return (["/bin/sh", "-c", raw_command], 0)

    @staticmethod
    def _terminate_tree(proc: Any) -> None:
        """타임아웃 시 자식 프로세스(셸이 띄운 손자 포함)까지 함께 종료한다."""
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=5,
                )
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _run_process(self, cmd: Any, *, flags: int, command_display: str, timeout_s: float, mode: str) -> dict[str, Any]:
        timeout = _clamp_timeout(timeout_s, self.timeout_s)
        cwd = str(self.work_dir) if self.work_dir.exists() else None
        env = scrubbed_env()
        started = time.perf_counter()
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = flags | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                env=env,
                cwd=cwd,
                **popen_kwargs,
            )
        except FileNotFoundError as exc:
            name = cmd if isinstance(cmd, str) else cmd[0]
            raise FileNotFoundError(f"명령을 찾지 못했어요: {name}") from exc
        # v1.17.0: 긴급 정지·요청 취소 토큰을 0.1초 간격으로 확인해 실행 중인 명령도 즉시 중단한다.
        token = current_token()
        deadline = time.monotonic() + timeout
        cancelled_by_token = False
        try:
            while True:
                if token is not None and token.is_set():
                    cancelled_by_token = True
                    self._terminate_tree(proc)
                    try:
                        proc.communicate(timeout=1)
                    except Exception:  # noqa: BLE001
                        pass
                    raise OperationCancelled(token.reason or CANCEL_REASON_EMERGENCY)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)
                try:
                    out_b, err_b = proc.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except subprocess.TimeoutExpired:
            self._terminate_tree(proc)
            try:
                proc.communicate(timeout=1)
            except Exception:  # noqa: BLE001
                pass
            raise TimeoutError(f"명령 실행 시간 초과({timeout:g}초)로 중단했어요.")
        if cancelled_by_token:  # pragma: no cover - 위에서 바로 raise
            raise OperationCancelled(token.reason if token is not None else CANCEL_REASON_EMERGENCY)

        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        out_text = _decode_output(out_b)
        err_text = _decode_output(err_b)
        combined = out_text
        if err_text:
            combined = (out_text + ("\n" if out_text and not out_text.endswith("\n") else "") + "[stderr]\n" + err_text)
        truncated = len(combined) > self.max_output_chars
        if truncated:
            output = combined[: self.max_output_chars] + f"\n…(출력 생략 — 최대 {self.max_output_chars}자)"
        else:
            output = combined
        stdout_cap = out_text[: self.max_output_chars]
        stderr_cap = err_text[: self.max_output_chars]
        return {
            "mode": mode,
            "command": command_display,
            "returncode": int(proc.returncode if proc.returncode is not None else -1),
            "stdout": stdout_cap,
            "stderr": stderr_cap,
            "output": output,
            "truncated": bool(truncated),
            "timed_out": False,
            "duration_ms": duration_ms,
            "cwd": cwd or "",
        }

    def run_read(self, command: Any, *, timeout_s: float | None = None) -> dict[str, Any]:
        """`shell.read`: 화이트리스트 검증 후 조회 전용 명령을 실행한다."""
        if not self.enabled:
            raise ShellBlockedError("셸 도구가 설정에서 꺼져 있어요(tools.shell_enabled=false).")
        argv = self.validate_read_command(command)
        raw = " ".join(str(c) for c in command) if isinstance(command, (list, tuple)) else str(command or "")
        cmd, flags = self._build_run_args("read", argv, raw.strip())
        return self._run_process(cmd, flags=flags, command_display=raw.strip(), timeout_s=_clamp_timeout(timeout_s, self.timeout_s), mode="read")

    def run_exec(self, command: Any, *, timeout_s: float | None = None) -> dict[str, Any]:
        """`shell.exec`: 재앙급 명령 재검사 후 일반 명령을 실행한다(승인 후 호출되는 경로)."""
        if not self.enabled:
            raise ShellBlockedError("셸 도구가 설정에서 꺼져 있어요(tools.shell_enabled=false).")
        text = self.validate_exec_command(command)
        cmd, flags = self._build_run_args("exec", [], text)
        return self._run_process(cmd, flags=flags, command_display=text, timeout_s=_clamp_timeout(timeout_s, self.timeout_s), mode="exec")

    # ------------------------------------------------------------------ 도구 핸들러

    def handle_read(self, command: Any = "", cmd: Any = None, **extra: Any) -> dict[str, Any]:
        if command in (None, "") and cmd not in (None, ""):
            command = cmd
        if command in (None, ""):
            command = extra.get("command", "")
        return self.run_read(command)

    def handle_exec(self, command: Any = "", cmd: Any = None, timeout_s: Any = None, **extra: Any) -> dict[str, Any]:
        if command in (None, "") and cmd not in (None, ""):
            command = cmd
        if command in (None, ""):
            command = extra.get("command", "")
        return self.run_exec(command, timeout_s=timeout_s if timeout_s is not None else extra.get("timeout"))

    def execute_approved(self, approval_queue: Any, action_id: str) -> Any:
        """승인된 `shell.exec` 대기 항목(action_id)을 실행하고 갱신된 PendingAction을 돌려준다."""
        action = approval_queue.get(action_id)
        payload = dict(getattr(action, "payload", None) or {})
        if getattr(action, "action_type", "") != "tool_call" or payload.get("tool") != SHELL_EXEC_TOOL_NAME:
            raise ShellBlockedError("이 승인 항목은 shell.exec 작업이 아니라 실행할 수 없어요.")
        args = payload.get("args") if isinstance(payload.get("args"), Mapping) else {}
        command = args.get("command", "")
        # 승인 이후에도 재앙급 명령·형식 오류를 다시 검사한다(실패 폐쇄).
        self.validate_exec_command(command)

        def _executor(_act: Any) -> dict[str, Any]:
            return self.run_exec(args.get("command", ""), timeout_s=args.get("timeout_s"))

        return approval_queue.execute_approved(action_id, _executor)


def execute_approved_shell(approval_queue: Any, action_id: str, executor: ShellExecutor) -> Any:
    """모듈 수준 편의 함수 — `executor.execute_approved(approval_queue, action_id)`와 같다."""
    return executor.execute_approved(approval_queue, action_id)


# --------------------------------------------------------------------------- 도구 등록

_SHELL_READ_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "command": {
            "type": "string",
            "description": (
                "조회 전용 허용 명령 한 줄. 예: 'ls', 'dir', 'Get-ChildItem', 'Get-Process', 'Get-Service', "
                "'Get-PSDrive -PSProvider FileSystem', 'Get-Volume', 'fsutil volume diskfree C:', "
                "'Get-NetIPAddress', 'ipconfig /all', 'netsh wlan show interfaces', "
                "'whoami', 'ipconfig', 'systeminfo', 'tasklist', 'nvidia-smi', 'ollama list', "
                "'python --version', 'git status', 'git log --oneline -10', 'echo 안녕'"
            ),
        }
    },
    "required": ["command"],
}

_SHELL_EXEC_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "command": {"type": "string", "description": "실행할 CMD/PowerShell 명령 한 줄(사용자 승인 후에만 실행). 절대경로를 쓰고, PowerShell cmdlet(New-Item·Get-ChildItem 등)은 자동으로 PowerShell로 실행됩니다."},
        "timeout_s": {"type": "number", "description": "실행 제한 시간(초, 기본 15, 최대 60)"},
    },
    "required": ["command"],
}


def register_shell_tools(
    registry: ToolRegistry,
    executor: ShellExecutor,
    *,
    replace: bool = False,
) -> ToolRegistry:
    """v1.8.0: `shell.read`(읽기 전용 화이트리스트)와 `shell.exec`(고위험·승인 필수)를 등록한다."""
    registry.register(
        name=SHELL_READ_TOOL_NAME,
        description=(
            "허용된 조회 전용 명령(ls·dir·Get-ChildItem·Get-Process·Get-Service·Get-Content·Get-PSDrive·Get-Volume·"
            "Get-NetIPAddress·fsutil volume diskfree·netsh wlan show interfaces·whoami·ipconfig(/all)·"
            "systeminfo·tasklist·nvidia-smi·ollama list·python --version·git status/log·echo)을 안전하게 "
            "실행해 출력을 읽습니다(읽기 전용). 파이프·체이닝·리다이렉션과 허용 목록 밖 명령은 차단합니다. "
            "`~/Desktop` 같은 홈 표기는 실제 홈 절대경로로 자동 치환됩니다."
        ),
        risk_level=RISK_READ_ONLY,
        handler=executor.handle_read,
        timeout_s=MAX_SHELL_TIMEOUT_SEC + 5.0,
        tags=("shell", "read"),
        parameters=_SHELL_READ_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=SHELL_EXEC_TOOL_NAME,
        description=(
            "일반 CMD/PowerShell 명령을 실행합니다(고위험). 반드시 사용자 승인 후에만 실행되며 자동 실행하지 않습니다. "
            "PowerShell cmdlet(New-Item·Get-ChildItem·Remove-Item 등)은 자동으로 PowerShell로 실행되고, "
            "`~/Desktop`·`$HOME` 같은 홈 표기는 실제 홈 절대경로로 치환됩니다. 호출마다 새 프로세스라 `cd`는 "
            "지속되지 않으니 절대경로를 쓰세요. format·diskpart·del /s·rmdir /s·Remove-Item -Recurse -Force·"
            "reg delete·cipher /w 같은 재앙급 명령은 승인으로도 차단됩니다. 출력은 16KB 상한으로 잘립니다."
        ),
        risk_level=RISK_HIGH_RISK,
        requires_approval=True,
        handler=executor.handle_exec,
        timeout_s=MAX_SHELL_TIMEOUT_SEC + 10.0,
        tags=("shell", "exec"),
        parameters=_SHELL_EXEC_PARAMETERS,
        replace=replace,
    )
    return registry


__all__ = [
    "MAX_SHELL_TIMEOUT_SEC",
    "SHELL_EXEC_TOOL_NAME",
    "SHELL_READ_TOOL_NAME",
    "ShellBlockedError",
    "ShellExecutor",
    "detect_catastrophic",
    "execute_approved_shell",
    "looks_like_powershell_command",
    "powershell_encoded_command_args",
    "register_shell_tools",
    "rewrite_home_paths",
    "scrubbed_env",
]
