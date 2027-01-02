"""aki-agent v0.9.1 원격 작업 워처 (Google Drive 동기화 폴더 inbox/*.json · inbox/*.md 폴링).

보안 원칙:
- 기본 비활성(`remote_jobs.enabled: false`, `remote_jobs_dir: ""`).
- 화이트리스트 16개 action만 1회 실행(기존 6개 + v0.9.0 자유 작업 `agent.task` + v0.9.1 `agent.update` + v1.1.0 `comfy.generate` + v1.4.0 읽기 전용 `wake.status` + v1.5.0 읽기 전용 `pilot.status` + v1.7.0 읽기 전용 `reminder.status` + v1.10.0 `approval.list`·`approval.decide` + v1.15.2 `remote.pair_card` + v1.15.3 `remote.enable`):
  1. `system.status`
  2. `system.shutdown` (`require_confirm=true` 필수)
  3. `agent.say`
  4. `app.launch` (설정의 `allowed_apps` 별칭만 허용, 셸 실행기 차단)
  5. `git.pull_and_build` (설정의 `allowed_repos` 허용 저장소만 허용)
  6. `skydive.task` (`127.0.0.1:8766` 로컬 루프백 경유만 허용)
  7. `agent.task` (자유 형식 prompt를 하이브리드 두뇌로 처리, PC 조작은 Skydive 브리지 경유)
  8. `agent.update` (v0.9.1: 설정된 공식 GitHub `updater.manifest_url`로 최신 버전 확인·SHA-256 검증·자동 핸드오버, payload URL 변경 거부)
  9. `comfy.generate` (v1.1.0: ComfyUI 로컬 API 템플릿 워커)
  10. `wake.status` (v1.4.0: 호출어 리스너 가동 여부·마이크 이름·재시작 횟수·최근 에러 요약 — 읽기 전용 진단, 상태를 바꾸지 않음)
  11. `pilot.status` (v1.5.0: Pilot 안전 화면 제어 상태(대기/실행 중/승인 대기/중단됨)·스텝·마지막 중단 사유 — 읽기 전용 진단, 상태를 바꾸지 않음)
  12. `reminder.status` (v1.7.0: 리마인더 대기 건수·다음 예정 시각만 — 읽기 전용 진단, 원문·민감 내용 비노출, 상태를 바꾸지 않음)
  13. `approval.list` (v1.10.0: 승인 대기 항목 ID·종류·요약(민감값 마스킹)·위험 사유·생성 시각 — 읽기 전용)
  14. `approval.decide` (v1.10.0: `{"action_id": "...", "decision": "approve"|"reject"}` — 통합 실행기로 승인·실행/거부.
      재앙급 `shell.exec`·민감 필드 `browser.type`·이미 처리된 항목은 원격 승인으로도 무조건 차단)
  15. `remote.pair_card` (v1.15.2: 5분 1회용 6자리 PIN 발급 → 나전칠기 페어링 카드 팝업(PC 주소 + 1회용 PIN) →
      카드 단독 PNG 캡처를 results/로 복사. JSON/MD 결과에는 status·expires_in_sec·bind_host·port·tailscale_url·
      screenshot_file만 기록하며 **영구 Bearer 토큰·PIN 평문은 텍스트 결과에 절대 남기지 않는다**)
  16. `remote.enable` (v1.15.3: 폰 리모컨 `remote_api`를 원격에서 켠다 — PC의 Tailscale IPv4(100.64.0.0/10) 자동 감지 →
      감지 시 그 주소에, 미감지 시 `127.0.0.1`에만 안전 바인딩(0.0.0.0·::·공인 IP 절대 금지) → `config/agent.json`의
      `remote_api.enabled/host/port`만 갱신(다른 설정 보존, 토큰이 비어 있으면 랜덤 생성 저장) → 서버 재기동/즉시 기동.
      JSON/MD 결과에는 `status`(ok|tailscale_missing|failed)·`enabled`·`bind_host`·`port`·`tailscale_url`·
      `tailscale_detected`·`server_running`·`restarted`만 기록하며 **토큰 값은 절대 남기지 않는다**)
- Markdown 우체통(`inbox/*.md`)은 상단에 `담당: 아키`/`target: aki`가 적힌 파일만 가져가고,
  다른 담당(제미나이 등) 파일은 건드리지 않는다.
- 임의 cmd/powershell/exec 실행, 결제, 영구 삭제, 비밀번호/시크릿/민감 파일 열람은 절대 거부하고 `failed/`로 이동.
- `request_id` 중복 실행 방지(`processed_ids.json`) 및 결과 JSON을 `done/` 또는 `failed/`에 원자 기록.
- 자유 작업 결과는 사람이 읽는 `.md`와 구조화 `.json`으로 `results/`에도 기록한다.
- v0.9.1: `agent.task`·`skydive.task`가 만든 스크린샷 이미지는 안전 검사를 거쳐 `results/`로 자동 복사한다.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import platform
import re
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

import requests

from aki_agent import __version__ as PACKAGE_VERSION
from aki_agent import updater as _updater
from aki_agent.progress import get_progress_tracker
from aki_agent.quiet_mode import QuietActionError, QuietController, QuietValueError, parse_quiet_set
from aki_agent.remote_task import (
    DEFAULT_MAX_ARTIFACT_BYTES,
    DEFAULT_MAX_PROMPT_CHARS,
    build_markdown_job_dict,
    collect_result_screenshot_paths,
    copy_screenshot_artifacts,
    looks_like_free_form_job,
    normalize_agent_task_payload,
    parse_markdown_mailbox,
    redact_sensitive_obj,
    redact_sensitive_text,
    render_result_markdown,
    resolve_screenshot_dir,
)

logger = logging.getLogger("aki_agent.job_watcher")

CREATE_NO_WINDOW = 0x08000000
DEFAULT_SKYDIVE_URL = "http://127.0.0.1:8766"

ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {
        "system.status",
        "system.shutdown",
        "agent.say",
        "app.launch",
        "git.pull_and_build",
        "skydive.task",
        "agent.task",
        "agent.update",
        "comfy.generate",
        "wake.status",
        "pilot.status",
        "reminder.status",
        "approval.list",
        "approval.decide",
        "remote.pair_card",
        "remote.enable",
        # v1.21.0: 밤 조용 모드 — 현재 음소거 상태·볼륨 읽기(quiet.status) · 모니터 끄기/켜기·음소거(quiet.set).
        # 종료는 system.shutdown만 쓰고, 이 두 액션은 종료·Tapo를 절대 건드리지 않는다.
        "quiet.status",
        "quiet.set",
        # v1.17.0: Drive 원격 우체통 출처에서만 하연님이 직접 적은 PC 명령을 결정적으로 실행한다.
        # (LLM agent.task 경로의 셸 차단은 그대로 유지 — 프롬프트 주입으로 명령을 실행하는 구멍은 열지 않는다.)
        "shell.run",
    }
)

#: v1.17.0: 우체통 명령 실행(shell.run) — Drive 우체통 출처에서만 허용한다.
SHELL_RUN_ACTION = "shell.run"
SHELL_RUN_ALLOWED_SOURCES: frozenset[str] = frozenset({"inbox", "inbox_md"})
SHELL_RUN_ALLOWED_KEYS: frozenset[str] = frozenset({"command", "cwd", "timeout_sec", "title"})
SHELL_RUN_MAX_COMMAND_CHARS = 2000
SHELL_RUN_DEFAULT_TIMEOUT_SEC = 30.0
SHELL_RUN_MAX_TIMEOUT_SEC = 60.0
SHELL_RUN_MAX_OUTPUT_CHARS = 16 * 1024
#: `cmd /c del /s …`처럼 셸을 한 겹 덧씌워 재앙급 검사를 우회하는 길을 막는다.
_SHELL_RUN_BLOCKED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "bash",
        "bash.exe",
        "sh",
        "zsh",
        "wscript",
        "wscript.exe",
        "cscript",
        "cscript.exe",
        "mshta",
        "mshta.exe",
        "rundll32",
        "rundll32.exe",
    }
)

# v1.15.2: remote.pair_card 1회용 PIN 최대 유효 시간(초)
PAIR_CARD_MAX_TTL_SEC = 300

# v1.10.0: approval.decide의 action_id 형식(기존 uuid4 hex[:10] · 영문/숫자/._-만 허용)
_APPROVAL_ACTION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_APPROVAL_DECISIONS: frozenset[str] = frozenset({"approve", "reject"})

# v0.9.1: 원격 업데이트(agent.update)는 공식 저장소의 GitHub 릴리스만 허용한다.
OFFICIAL_UPDATE_REPO = "seabar18lom-alt/aki--Agent-"
_TRUSTED_UPDATE_HOSTS: frozenset[str] = frozenset({"api.github.com", "github.com"})
_TRUSTED_DOWNLOAD_HOST_SUFFIXES: tuple[str, ...] = (".github.com", ".githubusercontent.com")
_UNTRUSTED_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "url",
        "manifest",
        "manifest_url",
        "download",
        "download_url",
        "update_url",
        "source_url",
        "repo_url",
        "repo",
        "host",
        "endpoint",
        "api_url",
        "base_url",
        "mirror",
        "sha256",
        "asset_url",
        "channel",
    }
)


def is_trusted_update_manifest_url(url: str) -> bool:
    """공식 GitHub 저장소(seabar18lom-alt/aki--Agent-)의 릴리스 API/페이지 주소인지 검사한다."""
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _TRUSTED_UPDATE_HOSTS:
        return False
    path = (parsed.path or "").lower()
    repo = OFFICIAL_UPDATE_REPO.lower()
    return path.startswith(f"/repos/{repo}/") or path.startswith(f"/{repo}/")


def is_trusted_update_download_url(url: str) -> bool:
    """업데이트 zip 다운로드 주소가 GitHub(또는 GitHub 자산 CDN) HTTPS 인지 검사한다."""
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return False
    if host in _TRUSTED_UPDATE_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in _TRUSTED_DOWNLOAD_HOST_SUFFIXES)


def _payload_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "y", "on"):
            return True
        if low in ("0", "false", "no", "n", "off", ""):
            return False
    return default

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

_BLOCKED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "bash",
        "bash.exe",
        "sh",
        "zsh",
        "wscript",
        "wscript.exe",
        "cscript",
        "cscript.exe",
        "mshta",
        "mshta.exe",
        "reg",
        "reg.exe",
        "rundll32",
        "rundll32.exe",
    }
)

# 한국어 조사가 영문 키워드에 붙어도 잡히도록 유니코드 \b 대신 ASCII 경계를 쓴다(ex. `cmd로`, `powershell에서`).
_FORBIDDEN_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "forbidden_shell_exec",
        re.compile(
            r"(?:(?<![A-Za-z0-9_])(?:cmd|powershell|pwsh|shell|exec|eval|bash|sh|run_command|system\.exec|os\.system)(?![A-Za-z0-9_])"
            r"|cmd\.exe|powershell\.exe|pwsh\.exe|bash\.exe|명령\s*프롬프트|터미널(?:을|를)?\s*(?:열어|실행|켜))",
            re.IGNORECASE,
        ),
        "임의 cmd/powershell/exec 실행은 보안 정책상 절대 허용되지 않습니다.",
    ),
    (
        "forbidden_payment",
        re.compile(
            r"(?:(?<![A-Za-z0-9_])(?:pay|payment|purchase|checkout|billing|transfer|wire|bank|refund)(?![A-Za-z0-9_])"
            r"|결제|송금|이체|계좌이체|카드결제|환불)",
            re.IGNORECASE,
        ),
        "결제·송금 관련 작업은 원격 실행이 절대 허용되지 않습니다.",
    ),
    (
        "forbidden_delete",
        re.compile(
            r"(?:(?<![A-Za-z0-9_])(?:delete|rm\s+-rf|rmdir|wipe|format|purge|erase|shred|destroy)(?![A-Za-z0-9_])"
            r"|영구\s*삭제|파일\s*삭제|폴더\s*삭제|디스크\s*포맷|포맷\s*(?:해|진행|실행)|휴지통\s*비우|지워\s*버려)",
            re.IGNORECASE,
        ),
        "영구 삭제·포맷 관련 작업은 원격 실행이 절대 허용되지 않습니다.",
    ),
    (
        "forbidden_secret_access",
        re.compile(
            r"(?:(?<![A-Za-z0-9_])(?:password|passwd|secret|credential|api[\s_-]?key|access[\s_-]?token|refresh[\s_-]?token|id[\s_-]?token|dump_env|read_secret|keychain)(?![A-Za-z0-9_])"
            r"|비밀번호|비번\s*(?:열람|알려|보여|읽|출력|줘|뭐)|토큰\s*(?:열람|값|파일|알려|보여|읽|출력)|시크릿\s*(?:열람|값|파일|알려|보여|읽|출력)|키\s*열람|API\s*키"
            r"|\.env(?![A-Za-z0-9_])|tokens?\.json|client_secrets[^\s]*\.json|agent\.json|persona\.aki\.json|credentials?\.[A-Za-z0-9]+|id_rsa|id_ed25519|id_ecdsa|id_dsa|\.netrc|\.npmrc|\.pem(?![A-Za-z0-9_])|\.p12(?![A-Za-z0-9_])|\.pfx(?![A-Za-z0-9_])|[^\s\"'\\/]+\.key(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
        "비밀번호·API 키·토큰·민감 파일 열람 요청은 보안 정책상 절대 거부됩니다.",
    ),
)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class JobWatcherError(RuntimeError):
    """원격 작업 설정·검증·실행 오류."""


@dataclass(slots=True)
class JobResult:
    request_id: str
    action: str
    status: str  # done | failed
    started_at: str
    finished_at: str
    result: dict[str, Any] = field(default_factory=dict)
    error_code: str = ""
    error: str = ""
    record_path: str = ""
    source: str = "inbox"

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "action": self.action,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error_code": self.error_code,
            "error": self.error,
            "source": self.source,
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")


def _atomic_write_json(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))
    return path


def _atomic_write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(str(tmp), str(path))
    return path


def _validate_loopback_url(url: str) -> str:
    clean = str(url or "").strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https"):
        raise JobWatcherError(f"허용되지 않은 URL 스킴입니다: {clean}")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise JobWatcherError(
            f"skydive.task는 로컬 루프백(127.0.0.1) 주소만 허용합니다(거부됨: {host or 'empty'})."
        )
    return clean


def _check_forbidden_text(text: str) -> tuple[str, str] | None:
    if not text:
        return None
    for code, pat, msg in _FORBIDDEN_RULES:
        if pat.search(text):
            return code, msg
    return None


def _flatten_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k))
            out.extend(_flatten_strings(v))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            out.extend(_flatten_strings(item))
    return out


# v1.10.0: approval.decide 결과는 필드 화이트리스트·문자열 상한·민감값 마스킹을 거쳐 돌려준다.
_APPROVAL_OUTCOME_KEYS: tuple[str, ...] = (
    "ok",
    "action_id",
    "kind",
    "kind_label",
    "decision",
    "status",
    "executed",
    "blocked",
    "error_code",
    "error",
    "summary",
    "detail",
    "reason",
    "decided_at",
    "executed_at",
    "result_text",
    "result",
)
_APPROVAL_OUTCOME_TEXT_LIMITS: dict[str, int] = {
    "action_id": 64,
    "kind": 80,
    "kind_label": 60,
    "decision": 16,
    "status": 24,
    "error_code": 64,
    "error": 400,
    "summary": 300,
    "detail": 300,
    "reason": 300,
    "decided_at": 64,
    "executed_at": 64,
    "result_text": 500,
}
_APPROVAL_RESULT_MAX_CHARS = 1200
_APPROVAL_RESULT_MAX_ITEMS = 20


def _cap_redacted(obj: Any, *, depth: int = 0) -> Any:
    """승인 실행 결과를 재귀적으로 마스킹·길이/개수 상한한다."""
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        text = redact_sensitive_text(obj)
        if len(text) > _APPROVAL_RESULT_MAX_CHARS:
            text = text[: _APPROVAL_RESULT_MAX_CHARS - 1] + "…"
        return text
    if depth >= 4:
        return redact_sensitive_text(str(obj))[:200]
    if isinstance(obj, dict):
        out_d: dict[str, Any] = {}
        for idx, (k, v) in enumerate(obj.items()):
            if idx >= _APPROVAL_RESULT_MAX_ITEMS:
                out_d["_truncated"] = True
                break
            out_d[redact_sensitive_text(str(k))[:80]] = _cap_redacted(v, depth=depth + 1)
        return out_d
    if isinstance(obj, (list, tuple, set)):
        items = list(obj)
        out_l = [_cap_redacted(v, depth=depth + 1) for v in items[:_APPROVAL_RESULT_MAX_ITEMS]]
        if len(items) > _APPROVAL_RESULT_MAX_ITEMS:
            out_l.append("…(이하 생략)")
        return out_l
    return redact_sensitive_text(obj)[:_APPROVAL_RESULT_MAX_CHARS]


def _sanitize_approval_outcome(raw: dict[str, Any]) -> dict[str, Any]:
    """`approval.decide` 원격 응답용 결과 정리 — 허용 필드만, 민감값 마스킹·출력 상한 적용."""
    out: dict[str, Any] = {}
    for key in _APPROVAL_OUTCOME_KEYS:
        if key not in raw:
            continue
        val = raw.get(key)
        if key in ("ok", "executed", "blocked"):
            out[key] = bool(val)
        elif key == "result":
            out[key] = _cap_redacted(val if isinstance(val, dict) else {"value": val})
        else:
            limit = _APPROVAL_OUTCOME_TEXT_LIMITS.get(key, 300)
            out[key] = redact_sensitive_text(str(val if val is not None else ""))[:limit]
    out.setdefault("ok", False)
    out.setdefault("executed", False)
    out.setdefault("blocked", False)
    out.setdefault("result", {})
    return out


class ProcessedRequestStore:
    """request_id 1회 실행 보장을 위한 영속 중복 방지 저장소."""

    def __init__(self, store_file: Path) -> None:
        self.store_file = Path(store_file)
        self._lock = threading.Lock()
        self._ids: dict[str, dict[str, str]] = self._load()

    def _load(self) -> dict[str, dict[str, str]]:
        if not self.store_file.exists():
            return {}
        try:
            data = json.loads(self.store_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): v for k, v in data.items() if isinstance(v, dict)}
        except Exception:
            pass
        return {}

    def _save(self) -> None:
        _atomic_write_json(self.store_file, self._ids)

    def has(self, request_id: str) -> bool:
        with self._lock:
            return request_id in self._ids

    def claim(self, request_id: str, action: str) -> bool:
        """아직 처리되지 않은 request_id면 선점 후 True, 중복이면 False를 반환한다."""
        with self._lock:
            if request_id in self._ids:
                return False
            self._ids[request_id] = {
                "action": action,
                "status": "in_progress",
                "ts": _utc_now(),
            }
            self._save()
            return True

    def mark(self, request_id: str, status: str, action: str) -> None:
        with self._lock:
            self._ids[request_id] = {
                "action": action,
                "status": status,
                "ts": _utc_now(),
            }
            self._save()


class JobWatcher:
    """Google Drive 동기화 폴더(inbox/ -> done/ | failed/) 폴링 및 화이트리스트 실행 엔진."""

    def __init__(
        self,
        jobs_cfg: dict[str, Any] | None,
        base_dir: Path | None = None,
        *,
        status_provider: Callable[[], dict[str, Any]] | None = None,
        say_handler: Callable[[str, bool], dict[str, Any]] | None = None,
        shutdown_runner: Callable[[int], dict[str, Any]] | None = None,
        app_launcher: Callable[[list[str]], dict[str, Any]] | None = None,
        subprocess_runner: Callable[..., Any] | None = None,
        http_post: Callable[..., Any] | None = None,
        task_runner: Any | None = None,
        progress: Any | None = None,
        screenshot_dir: str | Path | None = None,
        max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
        updater_cfg: dict[str, Any] | None = None,
        http_get: Callable[..., Any] | None = None,
        update_checker: Callable[..., Any] | None = None,
        update_stager: Callable[..., Any] | None = None,
        update_handover: Callable[..., Any] | None = None,
        restart_handler: Callable[[str], Any] | None = None,
        comfy_cfg: dict[str, Any] | None = None,
        comfy_worker: Any | None = None,
        wake_status_provider: Callable[[], dict[str, Any]] | None = None,
        pilot_status_provider: Callable[[], dict[str, Any]] | None = None,
        reminder_status_provider: Callable[[], dict[str, Any]] | None = None,
        approval_list_provider: Callable[[], list[dict[str, Any]]] | None = None,
        approval_decider: Callable[[str, str], dict[str, Any]] | None = None,
        pair_card_provider: Callable[[], dict[str, Any]] | None = None,
        remote_enable_provider: Callable[[], dict[str, Any]] | None = None,
        shell_executor: Any | None = None,
        quiet_controller: QuietController | None = None,
    ) -> None:
        cfg = dict(jobs_cfg or {})
        self.cfg = cfg
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self.enabled = bool(cfg.get("enabled", False))
        raw_dir = str(cfg.get("remote_jobs_dir") or "").strip()
        if raw_dir:
            p = Path(os.path.expanduser(raw_dir))
            self.jobs_dir: Path | None = p.resolve() if p.is_absolute() else (self.base_dir / p).resolve()
        else:
            self.jobs_dir = None

        self.poll_interval_sec = max(0.5, float(cfg.get("poll_interval_sec", 5.0) or 5.0))
        self.allow_shutdown = bool(cfg.get("allow_shutdown", True))
        self.allow_markdown_mailbox = bool(cfg.get("allow_markdown_mailbox", True))
        try:
            self.max_prompt_chars = max(100, int(cfg.get("max_prompt_chars", DEFAULT_MAX_PROMPT_CHARS) or DEFAULT_MAX_PROMPT_CHARS))
        except (TypeError, ValueError):
            self.max_prompt_chars = DEFAULT_MAX_PROMPT_CHARS
        self.skydive_url = str(cfg.get("skydive_url") or DEFAULT_SKYDIVE_URL).strip().rstrip("/")
        self.skydive_task_path = "/" + str(cfg.get("skydive_task_path") or "/task").lstrip("/")
        self.skydive_timeout_sec = float(cfg.get("skydive_timeout_sec", 30.0) or 30.0)
        self.allowed_apps: dict[str, Any] = dict(cfg.get("allowed_apps") or {})
        self.allowed_repos: dict[str, Any] = dict(cfg.get("allowed_repos") or {})

        self._status_provider = status_provider
        self._say_handler = say_handler
        self._shutdown_runner = shutdown_runner or self._default_shutdown
        self._app_launcher = app_launcher or self._default_launch_app
        self._subprocess_runner = subprocess_runner or subprocess.run
        self._http_post = http_post or requests.post
        self.task_runner = task_runner
        self.progress = progress if progress is not None else get_progress_tracker()

        # v0.9.1: 스크린샷 자동 복사 설정(skydive.screenshot_dir 기준, results/로 복사)
        raw_shot = screenshot_dir if screenshot_dir is not None else cfg.get("screenshot_dir")
        self.screenshot_dir = resolve_screenshot_dir(raw_shot, self.base_dir)
        try:
            self.max_artifact_bytes = max(1, int(max_artifact_bytes or DEFAULT_MAX_ARTIFACT_BYTES))
        except (TypeError, ValueError):
            self.max_artifact_bytes = DEFAULT_MAX_ARTIFACT_BYTES

        # v0.9.1: 원격 업데이트(agent.update) 설정 — payload로 URL을 바꿀 수 없고 설정만 쓴다.
        self._updater_cfg = dict(updater_cfg) if isinstance(updater_cfg, dict) else None
        self._http_get = http_get
        self._update_checker = update_checker or _updater.check_for_update
        self._update_stager = update_stager or _updater.stage_update_for_launcher
        self._update_handover = update_handover or _updater.spawn_update_handover
        self._restart_handler = restart_handler
        self.restart_requested = False

        # v1.1.0: ComfyUI 로컬 API(comfy.generate) 선택형 설정·워커
        self._comfy_cfg = dict(comfy_cfg) if isinstance(comfy_cfg, dict) else None
        self._comfy_worker = comfy_worker

        # v1.4.0: 읽기 전용 호출어 진단(wake.status) 상태 공급자
        self._wake_status_provider = wake_status_provider

        # v1.5.0: 읽기 전용 Pilot 상태(pilot.status) 공급자 — 상태를 바꾸지 않는다
        self._pilot_status_provider = pilot_status_provider

        # v1.7.0: 읽기 전용 리마인더 상태(reminder.status) 공급자 — 대기 건수·다음 예정 시각만
        self._reminder_status_provider = reminder_status_provider

        # v1.10.0: 승인 대기 목록(approval.list) 공급자 · 승인/거부 실행기(approval.decide)
        self._approval_list_provider = approval_list_provider
        self._approval_decider = approval_decider

        # v1.15.2: 5분 1회용 페어링 카드(remote.pair_card) 실행기 — TrayController가 연결
        self._pair_card_provider = pair_card_provider

        # v1.15.3: 폰 리모컨 원격 켜기(remote.enable) 실행기 — TrayController가 연결
        self._remote_enable_provider = remote_enable_provider

        # v1.17.0: 우체통 명령 실행(shell.run)용 셸 실행기 — 테스트 주입 가능, 없으면 지연 생성
        self._shell_executor = shell_executor

        # v1.21.0: 밤 조용 모드(quiet.status·quiet.set) 실행기 — 폰 리모컨(RemoteAPIServer)과 같은 인스턴스를 공유한다.
        self.quiet_controller = quiet_controller or QuietController()

        # 원격 API 단독 실행 시에도 job 감사 로그/중복 방지를 유지하기 위한 기본 저장 경로
        effective_root = self.jobs_dir or (self.base_dir / "outputs" / "remote_jobs")
        self.storage_dir = effective_root
        self.inbox_dir = effective_root / "inbox"
        self.done_dir = effective_root / "done"
        self.failed_dir = effective_root / "failed"
        self.results_dir = effective_root / "results"
        self.store = ProcessedRequestStore(effective_root / "processed_ids.json")

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def ensure_dirs(self) -> None:
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self.done_dir.mkdir(parents=True, exist_ok=True)
        self.failed_dir.mkdir(parents=True, exist_ok=True)
        self.results_dir.mkdir(parents=True, exist_ok=True)

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """설정이 활성(`enabled=true` & `remote_jobs_dir` 지정)일 때만 백그라운드 폴링을 시작한다."""
        if not self.enabled or self.jobs_dir is None:
            return False
        if self.is_running:
            return True
        self.ensure_dirs()
        self._stop_event.clear()

        def _loop() -> None:
            logger.info("[JobWatcher] 원격 작업 폴링 시작: %s (주기 %.1fs)", self.inbox_dir, self.poll_interval_sec)
            while not self._stop_event.is_set():
                try:
                    self.poll_once()
                except Exception:
                    logger.exception("[JobWatcher] 폴링 중 예기치 않은 오류")
                self._stop_event.wait(self.poll_interval_sec)

        self._thread = threading.Thread(target=_loop, daemon=True, name="aki-job-watcher")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None

    # --- 검증 및 정책 --------------------------------------------------
    def _ensure_shell_executor(self) -> Any | None:
        """v1.17.0: 우체통 shell.run용 ShellExecutor를 지연 생성한다(설정 없으면 기본값)."""
        if self._shell_executor is not None:
            return self._shell_executor
        try:
            from aki_agent.shell_tool import ShellExecutor

            tools_cfg = self.cfg.get("tools") if isinstance(self.cfg.get("tools"), dict) else {}
            self._shell_executor = ShellExecutor(dict(tools_cfg or {}), base_dir=self.base_dir)
        except Exception as exc:  # noqa: BLE001 - 실행기 생성 실패는 실패 결과로 돌려준다
            logger.warning("[JobWatcher] shell.run 실행기 생성 실패: %s", exc)
            self._shell_executor = None
        return self._shell_executor

    @staticmethod
    def _shell_run_blocked_executable(command: str) -> str:
        """셸 해석기/스크립트 호스트를 한 겹 덧씌우는 명령이면 그 토큰을 돌려준다(우회 차단)."""
        text = str(command or "")
        for seg in re.split(r"&&|\|\||[;|&\n]", text):
            seg = seg.strip()
            if not seg:
                continue
            try:
                tokens = shlex.split(seg, posix=False)
            except ValueError:
                tokens = seg.split()
            if not tokens:
                continue
            first = str(tokens[0] or "").strip().strip('"').strip("'").replace("\\", "/")
            base = first.rsplit("/", 1)[-1].casefold()
            if base in _SHELL_RUN_BLOCKED_EXECUTABLES:
                return base
        return ""

    def _validate_shell_run(self, payload: dict[str, Any], source: str) -> tuple[str, str] | None:
        """v1.17.0: 우체통 명령 실행(shell.run) 검증 — 출처 제한 + 페이로드 최소화 + 재앙급/우회 차단."""
        if source not in SHELL_RUN_ALLOWED_SOURCES:
            logger.warning("[JobWatcher] shell.run 거부 — 허용되지 않은 출처: %s", source)
            return (
                "shell_run_source_denied",
                f"shell.run은 Drive 원격 우체통에서 온 작업에만 허용됩니다(요청 출처: {source}).",
            )
        extra_keys = sorted(str(k) for k in payload.keys() if k not in SHELL_RUN_ALLOWED_KEYS)
        if extra_keys:
            return (
                "invalid_shell_run_payload",
                "shell.run 페이로드에는 command·cwd·timeout_sec·title만 허용됩니다"
                f"(거부된 필드: {', '.join(extra_keys)}).",
            )
        command = payload.get("command")
        if isinstance(command, (list, tuple)):
            command = " ".join(str(c) for c in command)
        text = str(command or "").strip()
        if not text:
            return "invalid_shell_run_payload", "shell.run에는 실행할 command(한 줄)가 필요합니다."
        if len(text) > SHELL_RUN_MAX_COMMAND_CHARS:
            return (
                "invalid_shell_run_payload",
                f"명령이 너무 깁니다({len(text)}자). 최대 {SHELL_RUN_MAX_COMMAND_CHARS}자까지 허용됩니다.",
            )
        if "\n" in text or "\r" in text or "\x00" in text:
            return "invalid_shell_run_payload", "여러 줄·NUL 문자가 들어간 명령은 실행할 수 없어요(한 줄로 적어 주세요)."
        cwd_raw = payload.get("cwd")
        if cwd_raw not in (None, ""):
            cwd_text = str(cwd_raw).strip()
            if "\x00" in cwd_text or "\n" in cwd_text or "\r" in cwd_text:
                return "invalid_shell_run_payload", "cwd에 허용되지 않는 문자가 들어 있습니다."
            cwd_path = Path(cwd_text)
            if not cwd_path.is_absolute():
                return (
                    "invalid_shell_run_payload",
                    "cwd는 절대경로만 쓸 수 있어요(예: C:\\Users\\... 또는 /home/...).",
                )
            if not cwd_path.is_dir():
                return "invalid_shell_run_payload", f"cwd 폴더가 없어요: {cwd_text}"
        timeout_raw = payload.get("timeout_sec")
        if timeout_raw not in (None, ""):
            if isinstance(timeout_raw, bool):
                return "invalid_shell_run_payload", "timeout_sec는 숫자(초)여야 합니다."
            try:
                tv = float(timeout_raw)
            except (TypeError, ValueError):
                return "invalid_shell_run_payload", "timeout_sec는 숫자(초)여야 합니다."
            if tv != tv or tv <= 0:
                return "invalid_shell_run_payload", "timeout_sec는 0보다 큰 숫자(초)여야 합니다."
        blocked = self._shell_run_blocked_executable(text)
        if blocked:
            return (
                "shell_run_blocked_executable",
                f"'{blocked}'로 셸을 한 겹 덮는 명령은 우체통 실행에서 허용되지 않습니다"
                "(PowerShell cmdlet·내장 명령은 그대로 한 줄로 적어 주세요).",
            )
        try:
            from aki_agent.shell_tool import detect_catastrophic

            bad = detect_catastrophic(text)
        except Exception:  # noqa: BLE001 - 검사기 로드 실패는 실패 폐쇄
            return "shell_run_blocked", "명령 안전 검사를 실행하지 못해 차단했어요."
        if bad:
            return "shell_run_blocked", f"재앙급 명령({bad})은 우체통 실행에서도 허용되지 않습니다."
        return None

    @staticmethod
    def _shell_run_timeout_sec(raw: Any) -> float:
        """v1.17.0: timeout_sec를 1~60초 범위로 정규화한다(기본 30초)."""
        try:
            if raw in (None, ""):
                return SHELL_RUN_DEFAULT_TIMEOUT_SEC
            val = float(raw)
        except (TypeError, ValueError):
            return SHELL_RUN_DEFAULT_TIMEOUT_SEC
        if val != val:  # NaN 방지
            return SHELL_RUN_DEFAULT_TIMEOUT_SEC
        return max(1.0, min(SHELL_RUN_MAX_TIMEOUT_SEC, val))

    @staticmethod
    def _cap_shell_run_output(text: str) -> tuple[str, bool]:
        """v1.17.0: stdout/stderr를 상한(SHELL_RUN_MAX_OUTPUT_CHARS)으로 자르고 잘림 여부를 돌려준다."""
        value = str(text or "")
        if len(value) <= SHELL_RUN_MAX_OUTPUT_CHARS:
            return value, False
        clipped = value[:SHELL_RUN_MAX_OUTPUT_CHARS] + f"\n…(출력 생략 — 최대 {SHELL_RUN_MAX_OUTPUT_CHARS}자)"
        return clipped, True

    def _shell_run_executor_for_cwd(self, cwd_text: str) -> tuple[Any, str]:
        """v1.17.0: cwd(절대경로)가 지정되면 그 폴더를 작업 디렉터리로 쓰는 ShellExecutor 복제본을 돌려준다."""
        base = self._ensure_shell_executor()
        if base is None:
            raise JobWatcherError("shell.run 실행기를 만들지 못했어요(셸 도구 설정을 확인해 주세요).")
        if not cwd_text:
            return base, str(getattr(base, "work_dir", "") or "")
        path = Path(cwd_text)
        if not path.is_absolute():
            raise ValueError("cwd는 절대경로여야 합니다.")
        if not path.is_dir():
            raise FileNotFoundError(f"cwd 폴더가 없습니다: {cwd_text}")
        clone = copy.copy(base)
        clone.work_dir = path.resolve(strict=False)
        return clone, str(clone.work_dir)

    def _shell_run_failure_dict(
        self,
        request_id: str,
        payload: dict[str, Any],
        source: str,
        error_code: str,
        error: str,
        started: str | None = None,
    ) -> dict[str, Any]:
        """v1.17.0: shell.run 검증·중복·예외 실패를 결과 문서 형식으로 만든다."""
        msg = redact_sensitive_text(error)
        command = payload.get("command") if isinstance(payload, Mapping) else ""
        if isinstance(command, (list, tuple)):
            command = " ".join(str(c) for c in command)
        return {
            "request_id": request_id,
            "action": SHELL_RUN_ACTION,
            "status": "failed",
            "title": str((payload or {}).get("title") or "우체통 명령 실행")[:200],
            "source": source,
            "started_at": started or _utc_now(),
            "finished_at": _utc_now(),
            "command": redact_sensitive_text(str(command or "")).strip()[:600],
            "cwd": str((payload or {}).get("cwd") or ""),
            "timeout_sec": SHELL_RUN_DEFAULT_TIMEOUT_SEC,
            "stdout": "",
            "stderr": "",
            "returncode": None,
            "duration_ms": None,
            "truncated": False,
            "response": msg,
            "tool_calls": [],
            "artifacts": [],
            "artifact_warnings": [],
            "error_code": error_code,
            "error": msg,
        }

    def _handle_shell_run(self, request_id: str, payload: dict[str, Any], source: str) -> dict[str, Any]:
        """v1.17.0: Drive 우체통 job에 적힌 명령을 결정적으로 한 번 실행하고 결과를 돌려준다.

        승인 UI 없이 실행하되 출처·재앙급 명령·셸 해석기 우회는 검증 단계에서 걸러낸다.
        stdout/stderr/종료 코드는 결과 .json/.md에 남기고 비밀값은 redact_sensitive_text로 가린다.
        """
        started = _utc_now()
        command = payload.get("command")
        if isinstance(command, (list, tuple)):
            command = " ".join(str(c) for c in command)
        command_text = str(command or "").strip()
        title = str(payload.get("title") or "우체통 명령 실행").strip()[:200]
        timeout_s = self._shell_run_timeout_sec(payload.get("timeout_sec"))
        cwd_text = str(payload.get("cwd") or "").strip()
        base_result: dict[str, Any] = {
            "request_id": request_id,
            "action": SHELL_RUN_ACTION,
            "status": "failed",
            "title": title,
            "source": source,
            "started_at": started,
            "finished_at": "",
            "command": redact_sensitive_text(command_text)[:600],
            "cwd": cwd_text,
            "timeout_sec": timeout_s,
            "stdout": "",
            "stderr": "",
            "returncode": None,
            "duration_ms": None,
            "truncated": False,
            "response": "",
            "tool_calls": [],
            "artifacts": [],
            "artifact_warnings": [],
            "error_code": "",
            "error": "",
        }
        effective_cwd = cwd_text
        try:
            ex, effective_cwd = self._shell_run_executor_for_cwd(cwd_text)
            out = ex.run_exec(command_text, timeout_s=timeout_s)
        except TimeoutError as exc:
            msg = redact_sensitive_text(str(exc))
            base_result.update(
                {
                    "status": "failed",
                    "finished_at": _utc_now(),
                    "error_code": "shell_timeout",
                    "error": msg,
                    "response": f"명령이 {timeout_s:g}초 안에 끝나지 않아 중단했어요.",
                }
            )
            return base_result
        except Exception as exc:  # noqa: BLE001 - 실행 실패는 결과로 돌려준다
            msg = redact_sensitive_text(f"{type(exc).__name__}: {exc}")
            err_code = str(getattr(exc, "error_code", "") or "")
            if not err_code:
                try:
                    from aki_agent.shell_tool import ShellBlockedError

                    if isinstance(exc, ShellBlockedError):
                        err_code = "shell_run_blocked"
                except Exception:  # noqa: BLE001
                    pass
            base_result.update(
                {
                    "status": "failed",
                    "finished_at": _utc_now(),
                    "error_code": err_code or "shell_run_failed",
                    "error": msg,
                    "response": redact_sensitive_text(f"명령을 실행하지 못했어요: {exc}"),
                }
            )
            return base_result
        if not isinstance(out, Mapping):
            base_result.update(
                {
                    "status": "failed",
                    "finished_at": _utc_now(),
                    "error_code": "shell_run_failed",
                    "error": "셸 실행기가 올바른 결과를 돌려주지 않았습니다.",
                    "response": "명령 실행 결과를 해석하지 못했어요.",
                }
            )
            return base_result

        returncode = out.get("returncode")
        try:
            rc_val: int | None = int(returncode)
        except (TypeError, ValueError):
            rc_val = None
        stdout_text, out_truncated = self._cap_shell_run_output(redact_sensitive_text(str(out.get("stdout") or "")))
        stderr_text, err_truncated = self._cap_shell_run_output(redact_sensitive_text(str(out.get("stderr") or "")))
        truncated = bool(out_truncated or err_truncated or out.get("truncated"))
        ok = rc_val == 0
        first_line = ""
        for line in (stdout_text or stderr_text).splitlines():
            if line.strip():
                first_line = line.strip()[:200]
                break
        if ok:
            response = "명령 실행 성공 (종료 코드 0)" + (f" · {first_line}" if first_line else "")
        else:
            rc_label = str(rc_val) if rc_val is not None else "알 수 없음"
            response = f"명령 실패 (종료 코드 {rc_label})" + (f" · {first_line}" if first_line else "")
        err_lines = [ln for ln in stderr_text.strip().splitlines() if ln.strip()][:2]
        base_result.update(
            {
                "status": "ok" if ok else "failed",
                "finished_at": _utc_now(),
                "stdout": stdout_text,
                "stderr": stderr_text,
                "returncode": rc_val,
                "duration_ms": out.get("duration_ms"),
                "truncated": truncated,
                "cwd": str(out.get("cwd") or effective_cwd or cwd_text),
                "response": redact_sensitive_text(response)[:600],
                "error_code": "" if ok else "nonzero_exit",
                "error": "" if ok else ("\n".join(err_lines) or response),
            }
        )
        return base_result

    def _validate_job_security(
        self, action: str, payload: dict[str, Any], source: str = "inbox"
    ) -> tuple[str, str] | None:
        # v1.17.0: shell.run은 출처·페이로드 제약이 다르므로 전용 검증으로 분기한다.
        if action == SHELL_RUN_ACTION:
            return self._validate_shell_run(payload, source)

        # 1) 금지 액션 패턴 검사 (화이트리스트 여부와 무관하게 명확한 거부 사유 기록)
        act_forb = _check_forbidden_text(action)
        if act_forb is not None:
            return act_forb

        # 2) 화이트리스트 엄격 확인
        if action not in ALLOWED_ACTIONS:
            return "action_not_whitelisted", f"허용된 화이트리스트 action이 아닙니다: {action}"

        # 3) 페이로드 내 임의 명령 실행 키 차단
        for bad_key in ("cmd", "command", "powershell", "shell", "exec", "eval", "script", "build_cmd"):
            if bad_key in payload and payload.get(bad_key) not in (None, ""):
                return "forbidden_shell_exec", f"페이로드에 허용되지 않는 실행 필드('{bad_key}')가 포함되어 거부했습니다."

        # 3-b) v1.10.0: 승인 액션(approval.decide) 페이로드는 action_id·decision만 허용한다(임의 필드 주입 차단)
        if action == "approval.decide":
            extra_keys = sorted(str(k) for k in payload.keys() if k not in ("action_id", "decision"))
            if extra_keys:
                return (
                    "invalid_approval_payload",
                    f"approval.decide 페이로드에는 action_id·decision만 허용됩니다(거부된 필드: {', '.join(extra_keys)}).",
                )

        # 4) 페이로드 텍스트의 금지 작업(결제/영구삭제/비밀번호 열람/임의 셸) 검사
        if action != "agent.say":
            joined = " ".join(_flatten_strings(payload))
            forb = _check_forbidden_text(joined)
            if forb is not None:
                return forb
        else:
            # agent.say라도 비밀번호/토큰 열람·결제·임의 실행 지시는 거부
            say_text = str(payload.get("text") or "")
            for code, pat, msg in _FORBIDDEN_RULES:
                if code in ("forbidden_secret_access", "forbidden_shell_exec") and pat.search(say_text):
                    return code, msg

        return None

    # --- 화이트리스트 액션 실행기 ---------------------------------------
    def _handle_system_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        del payload
        extra = self._status_provider() if self._status_provider else {}
        return {
            "version": PACKAGE_VERSION,
            "platform": platform.system(),
            "release": platform.release(),
            "python": platform.python_version(),
            "timestamp": _utc_now(),
            "allowed_apps": sorted(self.allowed_apps.keys()),
            "allowed_repos": sorted(self.allowed_repos.keys()),
            "extra": extra if isinstance(extra, dict) else {},
        }

    def _handle_wake_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        """v1.4.0: 호출어 리스너 읽기 전용 진단 — 상태를 바꾸지 않고 스냅샷만 돌려준다."""
        del payload
        base: dict[str, Any] = {
            "action": "wake.status",
            "readonly": True,
            "version": PACKAGE_VERSION,
            "timestamp": _utc_now(),
            "available": False,
            "listener_running": False,
            "paused": False,
            "state": "unknown",
            "device": "",
            "requested_device": "",
            "stt": "",
            "restart_count": 0,
            "last_restart_reason": "",
            "last_error": "",
            "recent_restarts": [],
            "voice_id_enabled": False,
            "is_virtual_mic": False,
            "mic_warning": "",
        }
        provider = self._wake_status_provider
        if provider is None:
            base["detail"] = "호출어 상태 공급자가 연결되어 있지 않습니다."
            return base
        try:
            snap = provider()
        except Exception as exc:  # noqa: BLE001 - 진단 실패가 우체통을 깨면 안 된다
            base["detail"] = f"호출어 상태 조회 실패: {exc}"
            return base
        if not isinstance(snap, dict):
            base["detail"] = "호출어 상태 공급자가 dict를 반환하지 않았습니다."
            return base
        out = dict(base)
        out["available"] = True
        for key in (
            "listener_running",
            "paused",
            "state",
            "device",
            "requested_device",
            "stt",
            "restart_count",
            "last_restart_reason",
            "last_error",
            "recent_restarts",
            "voice_id_enabled",
            "voice_id_profile",
            "voice_id_threshold",
            "watchdog_enabled",
            "phrase_hits",
            "last_wake_status",
            "is_virtual_mic",
            "mic_warning",
        ):
            if key in snap:
                out[key] = snap[key]
        # v1.12.1: 가상 마이크 경고 필드 타입 보정
        out["is_virtual_mic"] = bool(out.get("is_virtual_mic"))
        out["mic_warning"] = str(out.get("mic_warning") or "")[:240]
        # 최근 에러 요약은 길이를 제한해 결과 JSON이 비대해지지 않게 한다.
        out["last_error"] = str(out.get("last_error") or "")[:200]
        if not isinstance(out.get("recent_restarts"), list):
            out["recent_restarts"] = []
        else:
            out["recent_restarts"] = out["recent_restarts"][-5:]
        return out

    def _handle_pilot_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        """v1.5.0: Pilot 안전 화면 제어 상태 읽기 전용 진단 — 상태를 바꾸지 않고 스냅샷만 돌려준다."""
        del payload
        base: dict[str, Any] = {
            "action": "pilot.status",
            "readonly": True,
            "version": PACKAGE_VERSION,
            "timestamp": _utc_now(),
            "available": False,
            "state": "idle",
            "state_label": "대기",
            "running": False,
            "approval_pending": False,
            "steps_executed": 0,
            "max_steps": 0,
            "idle_timeout_sec": 0,
            "last_stop_reason": "",
            "last_message": "",
            "last_error": "",
        }
        provider = self._pilot_status_provider
        if provider is None:
            base["detail"] = "파일럿 상태 공급자가 연결되어 있지 않습니다."
            return base
        try:
            snap = provider()
        except Exception as exc:  # noqa: BLE001 - 진단 실패가 우체통을 깨면 안 된다
            base["detail"] = f"파일럿 상태 조회 실패: {exc}"
            base["last_error"] = str(exc)[:200]
            return base
        if not isinstance(snap, dict):
            base["detail"] = "파일럿 상태 공급자가 dict를 반환하지 않았습니다."
            return base
        out = dict(base)
        out["available"] = True
        for key in (
            "state",
            "state_label",
            "running",
            "approval_pending",
            "steps_executed",
            "steps_attempted",
            "max_steps",
            "idle_timeout_sec",
            "esc_double_window_sec",
            "mouse_move_threshold_px",
            "last_stop_reason",
            "last_message",
            "approval_id",
            "updated_at",
        ):
            if key in snap:
                out[key] = snap[key]
        out["last_message"] = str(out.get("last_message") or "")[:300]
        return out

    def _handle_reminder_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        """v1.7.0: 리마인더 상태 읽기 전용 진단 — 대기 건수·다음 예정 시각만(원문·민감 내용 비노출)."""
        del payload
        base: dict[str, Any] = {
            "action": "reminder.status",
            "readonly": True,
            "version": PACKAGE_VERSION,
            "timestamp": _utc_now(),
            "available": False,
            "enabled": False,
            "running": False,
            "pending_count": 0,
            "next_due_at": "",
            "next_due_at_epoch": None,
            "next_due_ko": "",
            "detail": "",
        }
        provider = self._reminder_status_provider
        if provider is None:
            base["detail"] = "리마인더 상태 공급자가 연결되어 있지 않습니다."
            return base
        try:
            snap = provider()
        except Exception as exc:  # noqa: BLE001 - 진단 실패가 우체통을 깨면 안 된다
            base["detail"] = f"리마인더 상태 조회 실패: {exc}"
            return base
        if not isinstance(snap, dict):
            base["detail"] = "리마인더 상태 공급자가 dict를 반환하지 않았습니다."
            return base
        out = dict(base)
        out["available"] = True
        out["enabled"] = bool(snap.get("enabled", False))
        out["running"] = bool(snap.get("running", False))
        try:
            out["pending_count"] = max(0, int(snap.get("pending_count", 0) or 0))
        except (TypeError, ValueError):
            out["pending_count"] = 0
        out["next_due_at"] = str(snap.get("next_due_at", "") or "")[:64]
        epoch = snap.get("next_due_at_epoch")
        out["next_due_at_epoch"] = float(epoch) if isinstance(epoch, (int, float)) and not isinstance(epoch, bool) else None
        out["next_due_ko"] = str(snap.get("next_due_ko", "") or "")[:80]
        return out

    def _handle_approval_list(self, payload: dict[str, Any]) -> dict[str, Any]:
        """v1.10.0: 승인 대기 목록 읽기 전용 — ID·종류·요약(민감값 마스킹)·위험 사유·생성 시각."""
        del payload
        base: dict[str, Any] = {
            "action": "approval.list",
            "readonly": True,
            "version": PACKAGE_VERSION,
            "timestamp": _utc_now(),
            "available": False,
            "count": 0,
            "items": [],
            "detail": "",
        }
        provider = self._approval_list_provider
        if provider is None:
            base["detail"] = "승인 목록 공급자가 연결되어 있지 않습니다."
            return base
        try:
            raw_items = provider()
        except Exception as exc:  # noqa: BLE001 - 진단 실패가 우체통을 깨면 안 된다
            base["detail"] = f"승인 목록 조회 실패: {exc}"
            return base
        if not isinstance(raw_items, (list, tuple)):
            base["detail"] = "승인 목록 공급자가 목록을 반환하지 않았습니다."
            return base
        items: list[dict[str, Any]] = []
        for raw in raw_items[:50]:
            if not isinstance(raw, dict):
                continue
            items.append(
                {
                    "action_id": str(raw.get("action_id") or "")[:64],
                    "kind": str(raw.get("kind") or "")[:80],
                    "kind_label": str(raw.get("kind_label") or "")[:60],
                    "summary": redact_sensitive_text(str(raw.get("summary") or ""))[:300],
                    "detail": redact_sensitive_text(str(raw.get("detail") or ""))[:300],
                    "reason": redact_sensitive_text(str(raw.get("reason") or ""))[:300],
                    "risk_level": str(raw.get("risk_level") or "")[:32],
                    "created_at": str(raw.get("created_at") or "")[:64],
                }
            )
        out = dict(base)
        out["available"] = True
        out["count"] = len(items)
        out["items"] = items
        return out

    def _handle_approval_decide(self, payload: dict[str, Any]) -> dict[str, Any]:
        """v1.10.0: 승인 결정(approve/reject) — 통합 실행기(ApprovalRunner.decide)로만 실행한다."""
        decider = self._approval_decider
        if decider is None:
            err = JobWatcherError("승인 결정 실행기가 연결되어 있지 않습니다.")
            err.error_code = "approval_unavailable"  # type: ignore[attr-defined]
            raise err
        action_id = str(payload.get("action_id") or "").strip()
        if not action_id or not _APPROVAL_ACTION_ID_RE.match(action_id):
            err = JobWatcherError("유효한 action_id(영문·숫자·._-, 1~64자)가 필요합니다.")
            err.error_code = "invalid_action_id"  # type: ignore[attr-defined]
            raise err
        decision = str(payload.get("decision") or "").strip().lower()
        if decision not in _APPROVAL_DECISIONS:
            err = JobWatcherError("decision은 'approve' 또는 'reject'만 허용됩니다.")
            err.error_code = "invalid_decision"  # type: ignore[attr-defined]
            raise err
        try:
            raw = decider(action_id, decision)
        except Exception as exc:  # noqa: BLE001 - 실행기 오류는 기록용 실패로 돌린다
            err = JobWatcherError(f"승인 처리 중 오류가 났어요: {exc}")
            err.error_code = str(getattr(exc, "error_code", "") or "approval_failed")  # type: ignore[attr-defined]
            raise err from exc
        if not isinstance(raw, dict):
            err = JobWatcherError("승인 실행기가 올바른 결과를 반환하지 않았습니다.")
            err.error_code = "approval_failed"  # type: ignore[attr-defined]
            raise err
        out = _sanitize_approval_outcome(raw)
        if not out.get("ok"):
            err = JobWatcherError(str(out.get("error") or "승인 처리를 완료하지 못했습니다."))
            err.error_code = str(out.get("error_code") or "approval_failed")  # type: ignore[attr-defined]
            err.approval_result = out  # type: ignore[attr-defined]
            raise err
        out["action"] = "approval.decide"
        out["timestamp"] = _utc_now()
        return out

    def _default_shutdown(self, delay_sec: int) -> dict[str, Any]:
        if sys.platform != "win32":
            raise JobWatcherError("system.shutdown은 Windows 환경에서만 실행할 수 있습니다.")
        proc = self._subprocess_runner(
            ["shutdown", "/s", "/t", str(delay_sec)],
            capture_output=True,
            text=True,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
        if getattr(proc, "returncode", 1) != 0:
            raise JobWatcherError(f"종료 명령 실패(exit={getattr(proc, 'returncode', 1)}): {getattr(proc, 'stderr', '')}")
        return {"scheduled": True, "delay_sec": delay_sec}

    def _handle_system_shutdown(self, payload: dict[str, Any], raw_job: dict[str, Any]) -> dict[str, Any]:
        if not self.allow_shutdown:
            raise JobWatcherError("설정(remote_jobs.allow_shutdown=false)에 의해 종료 명령이 비활성화되어 있습니다.")
        req_confirm = payload.get("require_confirm", raw_job.get("require_confirm"))
        if req_confirm is not True:
            raise JobWatcherError("system.shutdown은 require_confirm=true 확인이 필수입니다.")
        if payload.get("confirm") is False or raw_job.get("confirm") is False:
            raise JobWatcherError("system.shutdown 확인(confirm)이 취소되어 실행하지 않았습니다.")
        delay_raw = payload.get("delay_sec", 30)
        try:
            delay_sec = max(5, min(300, int(delay_raw)))
        except (TypeError, ValueError) as exc:
            raise JobWatcherError("delay_sec는 5~300 사이 정수여야 합니다.") from exc
        return self._shutdown_runner(delay_sec)

    # --- v1.21.0: 밤 조용 모드(quiet.status · quiet.set) -------------------------
    def _handle_quiet_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        """읽기 전용 — 아무것도 바꾸지 않고 현재 시스템 음소거 상태·볼륨만 돌려준다."""
        del payload
        out = dict(self.quiet_controller.status())
        out["action"] = "quiet.status"
        return out

    def _handle_quiet_set(self, payload: dict[str, Any]) -> dict[str, Any]:
        """모니터 끄기/켜기·음소거 켜기/끄기·볼륨 설정. 실패는 QuietActionError(error_code)로 실패 기록이 된다."""
        try:
            args = parse_quiet_set(payload)
        except QuietValueError as exc:
            raise QuietActionError("invalid_quiet_payload", str(exc), status_code=400) from exc
        return self.quiet_controller.set(monitor=args["monitor"], mute=args["mute"], volume=args["volume"])

    def _handle_agent_say(self, payload: dict[str, Any]) -> dict[str, Any]:
        text = str(payload.get("text") or "").strip()
        if not text:
            raise JobWatcherError("agent.say에는 비어 있지 않은 text가 필요합니다.")
        if len(text) > 500:
            raise JobWatcherError("agent.say 텍스트는 500자를 넘길 수 없습니다.")
        play = bool(payload.get("play", True))
        if self._say_handler is None:
            raise JobWatcherError("agent.say 음성 엔진 핸들러가 연결되어 있지 않습니다.")
        return self._say_handler(text, play)

    @staticmethod
    def _default_launch_app(argv: list[str]) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        proc = subprocess.Popen(argv, shell=False, **kwargs)
        return {"launched": True, "pid": getattr(proc, "pid", None), "executable": Path(argv[0]).name}

    def _handle_app_launch(self, payload: dict[str, Any]) -> dict[str, Any]:
        alias = str(payload.get("alias") or payload.get("app") or "").strip()
        if not alias:
            raise JobWatcherError("app.launch에는 허용된 앱 별칭(alias)이 필요합니다.")
        if alias not in self.allowed_apps:
            raise JobWatcherError(f"허용되지 않은 앱 별칭입니다: {alias}")
        target = self.allowed_apps[alias]
        if isinstance(target, str):
            argv = [target]
        elif isinstance(target, list) and target and all(isinstance(x, str) and x.strip() for x in target):
            argv = list(target)
        else:
            raise JobWatcherError(f"allowed_apps['{alias}'] 설정 형식이 올바르지 않습니다.")
        exe_name = Path(argv[0]).name.lower()
        if exe_name in _BLOCKED_EXECUTABLES:
            raise JobWatcherError(f"셸/스크립트 실행기({exe_name})는 app.launch로 실행할 수 없습니다.")
        res = self._app_launcher(argv)
        return {"alias": alias, **(res if isinstance(res, dict) else {"launched": True})}

    def _handle_git_pull_and_build(self, payload: dict[str, Any]) -> dict[str, Any]:
        repo_alias = str(payload.get("repo") or payload.get("alias") or "").strip()
        if not repo_alias:
            raise JobWatcherError("git.pull_and_build에는 허용된 저장소 별칭(repo)이 필요합니다.")
        if repo_alias not in self.allowed_repos:
            raise JobWatcherError(f"허용되지 않은 저장소 별칭입니다: {repo_alias}")

        entry = self.allowed_repos[repo_alias]
        build_argv: list[str] | None = None
        if isinstance(entry, str):
            raw_path = entry
        elif isinstance(entry, dict):
            raw_path = str(entry.get("path") or "").strip()
            raw_build = entry.get("build_cmd")
            if raw_build is not None:
                if not isinstance(raw_build, list) or not raw_build or not all(isinstance(x, str) for x in raw_build):
                    raise JobWatcherError(f"allowed_repos['{repo_alias}'].build_cmd는 문자열 배열이어야 합니다.")
                if Path(raw_build[0]).name.lower() in _BLOCKED_EXECUTABLES:
                    raise JobWatcherError("allowed_repos.build_cmd에 셸 실행기는 지정할 수 없습니다.")
                build_argv = list(raw_build)
        else:
            raise JobWatcherError(f"allowed_repos['{repo_alias}'] 설정 형식이 올바르지 않습니다.")

        if not raw_path or ".." in Path(raw_path).parts:
            raise JobWatcherError(f"허용되지 않은 저장소 경로입니다: {raw_path}")
        repo_path = Path(os.path.expanduser(raw_path))
        if not repo_path.is_absolute():
            repo_path = (self.base_dir / repo_path).resolve()
        if not repo_path.exists() or not (repo_path / ".git").exists():
            raise JobWatcherError(f"Git 저장소를 찾을 수 없습니다: {repo_alias}")

        run_kwargs: dict[str, Any] = {
            "cwd": str(repo_path),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 120,
            "check": False,
        }
        if sys.platform == "win32":
            run_kwargs["creationflags"] = CREATE_NO_WINDOW

        pull_proc = self._subprocess_runner(["git", "pull", "--ff-only"], **run_kwargs)
        pull_rc = int(getattr(pull_proc, "returncode", 1))
        pull_out = str(getattr(pull_proc, "stdout", "") or "").strip()[:1000]
        pull_err = str(getattr(pull_proc, "stderr", "") or "").strip()[:1000]
        if pull_rc != 0:
            raise JobWatcherError(f"git pull 실패(exit={pull_rc}): {pull_err or pull_out}")

        result: dict[str, Any] = {
            "repo": repo_alias,
            "git_pull_ok": True,
            "git_pull_output": pull_out,
        }
        if build_argv is not None:
            build_proc = self._subprocess_runner(build_argv, **run_kwargs)
            build_rc = int(getattr(build_proc, "returncode", 1))
            build_out = str(getattr(build_proc, "stdout", "") or "").strip()[:1000]
            build_err = str(getattr(build_proc, "stderr", "") or "").strip()[:1000]
            if build_rc != 0:
                raise JobWatcherError(f"빌드 명령 실패(exit={build_rc}): {build_err or build_out}")
            result["build_ok"] = True
            result["build_output"] = build_out
        return result

    def _handle_skydive_task(self, request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        task_name = str(payload.get("task") or payload.get("prompt") or "").strip()
        if not task_name:
            raise JobWatcherError("skydive.task에는 비어 있지 않은 task가 필요합니다.")
        base_url = _validate_loopback_url(self.skydive_url)
        endpoint = f"{base_url}{self.skydive_task_path}"
        body = {
            "request_id": request_id,
            "task": task_name,
            "params": payload.get("params") if isinstance(payload.get("params"), dict) else {},
        }
        try:
            resp = self._http_post(endpoint, json=body, timeout=self.skydive_timeout_sec)
            resp.raise_for_status()
            try:
                data = resp.json()
            except Exception:
                data = {"raw": str(getattr(resp, "text", ""))[:500]}
        except Exception as exc:
            raise JobWatcherError(f"skydive 로컬 브리지({endpoint}) 호출 실패: {exc}") from exc
        return {"endpoint": endpoint, "response": data}

    # --- 통합 실행 및 기록 ---------------------------------------------
    def _write_record(self, res: JobResult, stem_hint: str = "") -> Path:
        self.ensure_dirs()
        folder = self.done_dir if res.status == "done" else self.failed_dir
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", res.request_id or stem_hint or "unknown")[:80]
        target = folder / f"{safe_id}_{_utc_stamp()}.json"
        _atomic_write_json(target, res.to_dict())
        res.record_path = str(target)
        return target

    # --- 진행률 표시 ---------------------------------------------------
    def _progress_start(self, action: str, payload: dict[str, Any], request_id: str) -> None:
        tracker = self.progress
        if tracker is None:
            return
        if action == "agent.task":
            label = str(payload.get("title") or "").strip() or request_id
            stage2 = "아키가 처리 중"
        else:
            label = action or request_id
            stage2 = f"{action} 실행 중"
        try:
            tracker.start(f"원격 작업: {label[:40]}", ["요청 확인", stage2, "결과 기록"])
            tracker.set_stage(2, stage2)
        except Exception:
            pass

    def _progress_finish(self, ok: bool, message: str) -> None:
        tracker = self.progress
        if tracker is None:
            return
        try:
            tracker.finish(bool(ok), str(message or "")[:80])
        except Exception:
            pass

    # --- v0.9.1 원격 업데이트(agent.update) -------------------------------
    def _resolve_updater_cfg(self) -> dict[str, Any]:
        if self._updater_cfg is not None:
            return dict(self._updater_cfg)
        for name in ("agent.json", "agent.example.json"):
            path = self.base_dir / "config" / name
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if isinstance(data, dict) and isinstance(data.get("updater"), dict):
                return dict(data["updater"])
        return {}

    @staticmethod
    def _untrusted_update_override_keys(payload: dict[str, Any], raw_job: dict[str, Any] | None = None) -> list[str]:
        bad: list[str] = []
        sources: list[dict[str, Any]] = [payload or {}]
        if isinstance(raw_job, dict):
            sources.append(raw_job)
            nested = raw_job.get("params")
            if isinstance(nested, dict):
                sources.append(nested)
        for src in sources:
            for key, value in src.items():
                k = str(key or "").strip().lower()
                if k in _UNTRUSTED_UPDATE_KEYS and value not in (None, ""):
                    if k not in bad:
                        bad.append(k)
        return bad

    def _handle_agent_update(
        self,
        request_id: str,
        payload: dict[str, Any],
        source: str,
        raw_job: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """v0.9.1: GitHub Releases 최신 릴리스 확인·검증·스테이징(핸드오버는 결과 기록 뒤 실행)."""
        started = _utc_now()
        check_only = _payload_bool(payload.get("check_only"), False)
        current = str(PACKAGE_VERSION)
        base: dict[str, Any] = {
            "request_id": request_id,
            "action": "agent.update",
            "status": "failed",
            "source": source,
            "title": str(payload.get("title") or "원격 업데이트"),
            "started_at": started,
            "finished_at": _utc_now(),
            "check_only": check_only,
            "current_version": current,
            "latest_version": "",
            "target_version": "",
            "updated": False,
            "sha256_verified": False,
            "restarting": False,
            "message": "",
            "response": "",
            "stdout": "",
            "tool_calls": [],
            "artifacts": [],
            "artifact_warnings": [],
            "error_code": "",
            "error": "",
        }

        def _finish_fail(code: str, message: str) -> dict[str, Any]:
            base["status"] = "failed"
            base["error_code"] = code
            base["error"] = redact_sensitive_text(message)
            base["message"] = base["error"]
            base["response"] = base["error"]
            base["finished_at"] = _utc_now()
            return base

        untrusted = self._untrusted_update_override_keys(payload, raw_job)
        if untrusted:
            return _finish_fail(
                "untrusted_update_source",
                "업데이트 주소·해시는 요청 payload로 바꿀 수 없어요(거부된 키: "
                + ", ".join(untrusted)
                + "). 설정된 공식 GitHub 릴리스(updater.manifest_url)만 사용합니다.",
            )

        upd_cfg = self._resolve_updater_cfg()
        manifest_url = str(upd_cfg.get("manifest_url") or "").strip()
        if not bool(upd_cfg.get("enabled", False)) or not manifest_url:
            return _finish_fail(
                "update_disabled",
                "업데이트 채널이 꺼져 있거나 updater.manifest_url이 비어 있어요(config/agent.json의 updater 설정을 확인해 주세요).",
            )
        if not is_trusted_update_manifest_url(manifest_url):
            return _finish_fail(
                "untrusted_update_source",
                f"설정된 updater.manifest_url이 공식 저장소({OFFICIAL_UPDATE_REPO})의 GitHub 주소가 아니어서 업데이트를 거부했어요: {manifest_url}",
            )

        try:
            info = self._update_checker(upd_cfg, current, http_get=self._http_get)
        except Exception as exc:
            return _finish_fail("update_check_failed", f"업데이트 확인 실패: {exc}")
        if info is None:
            return _finish_fail("update_disabled", "업데이트 채널이 꺼져 있어 최신 버전을 확인하지 못했어요.")

        latest = str(getattr(info, "latest_version", "") or "").strip().lstrip("vV")
        base["latest_version"] = latest
        # 릴리스 태그가 v0.9.2 형태여도 결과·예약 파일에는 0.9.2로 통일한다.
        try:
            setattr(info, "latest_version", latest)
        except Exception:
            pass
        has_update = bool(getattr(info, "has_update", False)) or (
            bool(latest) and _updater.is_newer_version(current, latest)
        )
        if not has_update:
            base["status"] = "ok"
            msg = f"이미 최신 버전(v{current})입니다."
            base["message"] = msg
            base["response"] = msg
            base["finished_at"] = _utc_now()
            return base
        if check_only:
            base["status"] = "ok"
            msg = f"새 버전 v{latest} 사용 가능 (현재 v{current}). check_only=true라 적용하지 않았어요."
            base["message"] = msg
            base["response"] = msg
            base["finished_at"] = _utc_now()
            return base

        download_url = str(getattr(info, "download_url", "") or "").strip()
        if not is_trusted_update_download_url(download_url):
            return _finish_fail(
                "untrusted_update_source",
                f"릴리스 다운로드 주소가 GitHub HTTPS 주소가 아니어서 업데이트를 거부했어요: {download_url or '(비어 있음)'}",
            )
        if not str(getattr(info, "sha256", "") or "").strip():
            return _finish_fail("update_verification_failed", "업데이트 보안 검증 실패: manifest에 SHA-256 해시가 없습니다.")

        try:
            staged = self._update_stager(
                info,
                self.base_dir,
                timeout_sec=float(upd_cfg.get("timeout_sec", 60.0) or 60.0),
                http_get=self._http_get,
                preserve_paths=_updater.DEFAULT_PRESERVE_PATHS,
                progress=self.progress,
            )
        except Exception as exc:
            return _finish_fail("update_apply_failed", f"업데이트 준비(다운로드·SHA-256 검증) 실패: {exc}")
        if not isinstance(staged, dict):
            return _finish_fail("update_apply_failed", "업데이트 준비 결과 형식이 올바르지 않아요.")
        if staged.get("mode") == "up_to_date":
            base["status"] = "ok"
            msg = str(staged.get("message") or f"이미 최신 버전(v{current})입니다.")
            base["message"] = msg
            base["response"] = msg
            base["finished_at"] = _utc_now()
            return base
        if staged.get("mode") != "staged_for_launcher":
            return _finish_fail("update_apply_failed", f"예상하지 못한 업데이트 준비 결과: {staged.get('mode')}")

        base["status"] = "ok"
        base["updated"] = True
        base["target_version"] = latest
        base["sha256_verified"] = True
        base["restarting"] = True
        base["staging_dir"] = str(staged.get("staging_dir") or "")
        base["pending_file"] = str(staged.get("pending_file") or "")
        msg = (
            f"v{latest} 업데이트를 준비했어요(SHA-256 검증 완료). "
            "지금 앱을 종료하고 임시 업데이터로 교체·재실행합니다."
        )
        base["message"] = msg
        base["response"] = msg
        base["finished_at"] = _utc_now()
        base["_handover_pending"] = True
        return base

    def _trigger_update_handover(self, result_dict: dict[str, Any]) -> dict[str, Any]:
        """v0.8.0 임시 업데이터 사본(--apply-pending-and-relaunch)을 detached로 띄운다."""
        try:
            handover = self._update_handover(self.base_dir, os.getpid(), temp_dir=None, popen_fn=None)
        except Exception as exc:
            handover = {"spawned": False, "temp_exe": "", "error": f"임시 업데이터 실행 실패: {exc}"}
        if not isinstance(handover, dict):
            handover = {"spawned": False, "temp_exe": "", "error": "업데이터 핸드오버 결과 형식 오류"}
        clean = {
            "spawned": bool(handover.get("spawned", False)),
            "temp_exe": redact_sensitive_text(str(handover.get("temp_exe") or "")),
            "error": redact_sensitive_text(str(handover.get("error") or "")),
        }
        result_dict["handover"] = clean
        if not clean["spawned"]:
            target = str(result_dict.get("target_version") or result_dict.get("latest_version") or "")
            result_dict["restarting"] = False
            msg = (
                f"v{target} 업데이트 준비·SHA-256 검증은 끝났지만 자동 업데이터를 시작하지 못했어요"
                f"({clean['error'] or '알 수 없는 이유'}). 앱을 다시 켜면 AkiAgentLauncher.exe가 교체합니다."
            )
            result_dict["message"] = msg
            result_dict["response"] = msg
        return clean

    def _request_app_restart(self, message: str) -> None:
        """결과 기록 후 앱 종료(트레이 훅)와 워처 루프 정지를 요청한다. 훅이 없으면 루프만 멈춘다."""
        self.restart_requested = True
        try:
            self._stop_event.set()
        except Exception:
            pass
        handler = self._restart_handler
        if callable(handler):
            try:
                handler(str(message or ""))
            except Exception as exc:
                logger.warning("[JobWatcher] 재시작 핸들러 호출 실패: %s", exc)

    # --- v1.15.2 5분 1회용 페어링 카드(remote.pair_card) ---------------------
    #: 텍스트 결과(JSON·MD)에 기록해도 되는 비비밀 필드만 허용한다(PIN·영구 토큰 차단)
    _PAIR_CARD_RESULT_KEYS: tuple[str, ...] = (
        "status",
        "expires_in_sec",
        "bind_host",
        "port",
        "tailscale_url",
        "screenshot_file",
    )

    @staticmethod
    def _sanitize_pair_card_result(raw: Any) -> dict[str, Any]:
        """`remote.pair_card` 실행기 응답에서 허용 필드만 뽑는다 — PIN·영구 토큰 필드는 절대 통과되지 않는다."""
        src = raw if isinstance(raw, dict) else {}
        status = str(src.get("status") or "failed").strip().lower()
        if status not in ("ok", "remote_api_off", "unavailable", "failed"):
            status = "failed"
        try:
            expires = int(round(float(src.get("expires_in_sec") or 0)))
        except (TypeError, ValueError):
            expires = 0
        try:
            port = int(src.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        return {
            "status": status,
            "expires_in_sec": max(0, min(PAIR_CARD_MAX_TTL_SEC, expires)),
            "bind_host": str(src.get("bind_host") or "")[:80],
            "port": port,
            "tailscale_url": str(src.get("tailscale_url") or "")[:200],
            "screenshot_file": str(src.get("screenshot_file") or "")[:500],
        }

    def _pair_card_failure_dict(
        self,
        request_id: str,
        payload: dict[str, Any],
        source: str,
        error_code: str,
        error: str,
        started: str | None = None,
    ) -> dict[str, Any]:
        msg = str(error or "")[:400]
        return {
            "request_id": request_id,
            "action": "remote.pair_card",
            "status": "failed",
            "source": source,
            "title": str((payload or {}).get("title") or "폰 리모컨 1회용 연결 카드"),
            "started_at": started or _utc_now(),
            "finished_at": _utc_now(),
            "brain": "",
            "provider": "",
            "model": "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "",
            "tool_calls": [],
            "needs_approval": False,
            "approval_action_id": "",
            "expires_in_sec": 0,
            "bind_host": "",
            "port": 0,
            "tailscale_url": "",
            "screenshot_file": "",
            "response": msg,
            "stdout": msg,
            "prompt": redact_sensitive_text(str((payload or {}).get("prompt") or "")),
            "artifacts": [],
            "artifact_warnings": [],
            "error_code": error_code,
            "error": msg,
        }

    def _handle_remote_pair_card(self, request_id: str, payload: dict[str, Any], source: str) -> dict[str, Any]:
        """v1.15.2: 5분 1회용 PIN + 페어링 카드 팝업 + 카드 단독 캡처(results/ 복사)."""
        started = _utc_now()
        title = str((payload or {}).get("title") or "폰 리모컨 1회용 연결 카드")
        base: dict[str, Any] = {
            "request_id": request_id,
            "action": "remote.pair_card",
            "source": source,
            "title": title,
            "started_at": started,
            "brain": "",
            "provider": "",
            "model": "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "",
            "tool_calls": [],
            "needs_approval": False,
            "approval_action_id": "",
            "prompt": "",
            "artifacts": [],
            "artifact_warnings": [],
        }
        provider = self._pair_card_provider
        if not callable(provider):
            msg = "페어링 카드 실행기가 연결되어 있지 않아요. PC에서 트레이 앱(아키)을 실행한 뒤 다시 요청해 주세요."
            base.update(
                {
                    "status": "unavailable",
                    "expires_in_sec": 0,
                    "bind_host": "",
                    "port": 0,
                    "tailscale_url": "",
                    "screenshot_file": "",
                    "response": msg,
                    "stdout": msg,
                    "error_code": "pair_card_unavailable",
                    "error": msg,
                    "finished_at": _utc_now(),
                }
            )
            return base
        try:
            raw = provider()
        except Exception as exc:  # noqa: BLE001 - 카드 실패도 결과 파일로 남긴다
            msg = f"페어링 카드를 띄우다가 오류가 났어요: {exc}"
            base.update(
                {
                    "status": "failed",
                    "expires_in_sec": 0,
                    "bind_host": "",
                    "port": 0,
                    "tailscale_url": "",
                    "screenshot_file": "",
                    "response": msg,
                    "stdout": msg,
                    "error_code": "pair_card_failed",
                    "error": msg[:400],
                    "finished_at": _utc_now(),
                }
            )
            return base

        clean = self._sanitize_pair_card_result(raw)
        raw_msg = str((raw or {}).get("message") or "").strip() if isinstance(raw, dict) else ""
        base.update(clean)
        base["finished_at"] = _utc_now()
        if clean["status"] == "ok":
            if clean["tailscale_url"]:
                url_line = f"- PC 주소: {clean['tailscale_url']}\n"
            elif clean["bind_host"] and clean["bind_host"] not in ("127.0.0.1", "::1", "localhost"):
                url_line = f"- PC 주소: http://{clean['bind_host']}:{clean['port']}\n"
            else:
                url_line = "- PC 주소: 카드 캡처 이미지의 주소를 확인하세요(Tailscale 주소 미감지)\n"
            base["response"] = (
                "폰 리모컨 1회용 연결 카드를 PC 화면에 띄우고 캡처했어요.\n"
                + url_line
                + f"- 유효 시간: 약 {clean['expires_in_sec']}초(5분 후 자동 닫힘 · 1회 사용 후 즉시 만료)\n"
                "- 1회용 6자리 PIN은 보안상 텍스트로 남기지 않았어요 — results 폴더에 복사된 캡처 이미지에서 확인하세요."
            )
            base["stdout"] = base["response"]
            # 카드 단독 캡처 PNG를 results/로 복사(artifacts·artifact_warnings 기록)
            self._copy_result_artifacts(request_id, base)
            artifacts = [a for a in (base.get("artifacts") or []) if isinstance(a, dict)]
            if artifacts:
                # 결과 JSON의 screenshot_file은 Drive results/에서 바로 찾을 수 있는 복사본 파일명으로 맞춘다.
                base["screenshot_file"] = str(artifacts[0].get("name") or artifacts[0].get("path") or "")
        else:
            msg = raw_msg or "폰 리모컨 1회용 연결 카드를 만들지 못했어요."
            base["response"] = msg
            base["stdout"] = msg
            base["error_code"] = str((raw or {}).get("error_code") or clean["status"] or "pair_card_failed") if isinstance(raw, dict) else "pair_card_failed"
            base["error"] = msg[:400]
        return base

    # --- v1.15.3 폰 리모컨 원격 켜기(remote.enable) ---------------------------
    #: 결과 JSON/MD에 기록해도 되는 비비밀 상태 필드만 허용한다(토큰·시크릿 차단)
    _REMOTE_ENABLE_RESULT_KEYS: tuple[str, ...] = (
        "status",
        "enabled",
        "bind_host",
        "port",
        "tailscale_url",
        "tailscale_detected",
        "server_running",
        "restarted",
    )
    _REMOTE_ENABLE_STATUSES: frozenset[str] = frozenset({"ok", "tailscale_missing", "failed"})

    @classmethod
    def _sanitize_remote_enable_result(cls, raw: Any) -> dict[str, Any]:
        """`remote.enable` 실행기 응답에서 허용 필드만 뽑는다 — 토큰·시크릿 필드는 절대 통과되지 않는다."""
        src = raw if isinstance(raw, dict) else {}
        status = str(src.get("status") or "failed").strip().lower()
        if status not in cls._REMOTE_ENABLE_STATUSES:
            status = "failed"
        try:
            port = int(src.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        return {
            "status": status,
            "enabled": bool(src.get("enabled", False)),
            "bind_host": str(src.get("bind_host") or "")[:80],
            "port": port,
            "tailscale_url": str(src.get("tailscale_url") or "")[:200],
            "tailscale_detected": bool(src.get("tailscale_detected", False)),
            "server_running": bool(src.get("server_running", False)),
            "restarted": bool(src.get("restarted", False)),
        }

    def _remote_enable_failure_dict(
        self,
        request_id: str,
        payload: dict[str, Any],
        source: str,
        error_code: str,
        error: str,
        started: str | None = None,
    ) -> dict[str, Any]:
        msg = str(error or "")[:400]
        return {
            "request_id": request_id,
            "action": "remote.enable",
            "status": "failed",
            "source": source,
            "title": str((payload or {}).get("title") or "폰 리모컨 원격 켜기"),
            "started_at": started or _utc_now(),
            "finished_at": _utc_now(),
            "brain": "",
            "provider": "",
            "model": "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "",
            "tool_calls": [],
            "needs_approval": False,
            "approval_action_id": "",
            "enabled": False,
            "bind_host": "",
            "port": 0,
            "tailscale_url": "",
            "tailscale_detected": False,
            "server_running": False,
            "restarted": False,
            "response": msg,
            "stdout": msg,
            "prompt": redact_sensitive_text(str((payload or {}).get("prompt") or "")),
            "artifacts": [],
            "artifact_warnings": [],
            "error_code": error_code,
            "error": msg,
        }

    def _handle_remote_enable(self, request_id: str, payload: dict[str, Any], source: str) -> dict[str, Any]:
        """v1.15.3: Tailscale IPv4 자동 감지 → remote_api 설정 저장 → 서버 즉시 기동/재기동.

        페이로드의 host/port/token 등은 절대 받지 않는다(공용 인터넷 노출 차단). 결과는 비비밀 필드만.
        """
        started = _utc_now()
        title = str((payload or {}).get("title") or "폰 리모컨 원격 켜기")
        base: dict[str, Any] = {
            "request_id": request_id,
            "action": "remote.enable",
            "source": source,
            "title": title,
            "started_at": started,
            "brain": "",
            "provider": "",
            "model": "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "",
            "tool_calls": [],
            "needs_approval": False,
            "approval_action_id": "",
            "prompt": "",
            "artifacts": [],
            "artifact_warnings": [],
        }
        provider = self._remote_enable_provider
        if not callable(provider):
            msg = "원격 리모컨 켜기 실행기가 연결되어 있지 않아요. PC에서 트레이 앱(아키)을 실행한 뒤 다시 요청해 주세요."
            base.update(
                {
                    "status": "failed",
                    "enabled": False,
                    "bind_host": "",
                    "port": 0,
                    "tailscale_url": "",
                    "tailscale_detected": False,
                    "server_running": False,
                    "restarted": False,
                    "response": msg,
                    "stdout": msg,
                    "error_code": "remote_enable_unavailable",
                    "error": msg,
                    "finished_at": _utc_now(),
                }
            )
            return base
        try:
            raw = provider()
        except Exception as exc:  # noqa: BLE001 - 실패도 결과 파일로 남긴다
            msg = f"폰 리모컨을 켜다가 오류가 났어요: {exc}"
            base.update(
                {
                    "status": "failed",
                    "enabled": False,
                    "bind_host": "",
                    "port": 0,
                    "tailscale_url": "",
                    "tailscale_detected": False,
                    "server_running": False,
                    "restarted": False,
                    "response": msg,
                    "stdout": msg,
                    "error_code": "remote_enable_failed",
                    "error": msg[:400],
                    "finished_at": _utc_now(),
                }
            )
            return base

        clean = self._sanitize_remote_enable_result(raw)
        raw_msg = str((raw or {}).get("message") or "").strip() if isinstance(raw, dict) else ""
        base.update(clean)
        base["finished_at"] = _utc_now()
        if clean["status"] == "ok":
            addr = clean["tailscale_url"] or f"http://{clean['bind_host']}:{clean['port']}"
            base["response"] = (
                "폰 리모컨(remote_api)을 켰어요.\n"
                f"- PC 주소: {addr}\n"
                f"- 바인딩: {clean['bind_host']}:{clean['port']}\n"
                f"- 서버 실행 중: {'예' if clean['server_running'] else '아니오'}"
                f" · 재기동: {'예' if clean['restarted'] else '아니오'}\n"
                "- 이제 remote.pair_card를 보내면 Tailscale 주소 + 5분 1회용 PIN 카드를 바로 띄워요."
            )
            base["stdout"] = base["response"]
        elif clean["status"] == "tailscale_missing":
            base["response"] = raw_msg or (
                "PC에 Tailscale이 꺼져 있거나 미설치라 127.0.0.1로만 열렸어요. "
                "Tailscale을 켠 뒤 다시 remote.enable을 보내면 Tailscale 주소(100.x.y.z)로 다시 열려요."
            )
            base["stdout"] = base["response"]
        else:
            msg = raw_msg or "폰 리모컨 서버를 켜지 못했어요."
            base["response"] = msg
            base["stdout"] = msg
            base["error_code"] = str((raw or {}).get("error_code") or "remote_enable_failed") if isinstance(raw, dict) else "remote_enable_failed"
            base["error"] = msg[:400]
        return base

    # --- v0.9.1 캡처 파일 자동 복사 -------------------------------------
    def _copy_result_artifacts(self, request_id: str, result: dict[str, Any]) -> None:
        """작업 결과가 만든 스크린샷을 results/로 복사하고 artifacts/artifact_warnings를 남긴다(실패해도 작업은 유지)."""
        try:
            if isinstance(result, dict) and result.pop("_artifacts_copied", False):
                return
            paths = collect_result_screenshot_paths(result)
            if not paths:
                return
            artifacts, warnings = copy_screenshot_artifacts(
                paths,
                screenshot_dir=self.screenshot_dir,
                results_dir=self.results_dir,
                request_id=request_id,
                base_dir=self.base_dir,
                max_bytes=self.max_artifact_bytes,
            )
            existing = [a for a in (result.get("artifacts") or []) if isinstance(a, dict)]
            result["artifacts"] = existing + artifacts
            if warnings:
                existing_warnings = list(result.get("artifact_warnings") or [])
                result["artifact_warnings"] = existing_warnings + warnings
                for warning in warnings:
                    logger.warning("[JobWatcher] 캡처 파일 복사 경고(%s): %s", request_id, warning)
        except Exception as exc:
            logger.warning("[JobWatcher] 캡처 파일 복사 중 예기치 않은 오류(%s): %s", request_id, exc)
            try:
                result.setdefault("artifact_warnings", [])
                result["artifact_warnings"].append(f"캡처 파일 복사 처리 중 오류: {exc}")
            except Exception:
                pass

    # --- v0.9.0 자유 작업(agent.task) ------------------------------------
    def _handle_agent_task(self, request_id: str, payload: dict[str, Any], source: str) -> dict[str, Any]:
        if self.task_runner is None:
            raise JobWatcherError(
                "자유 작업 실행기(Brain)가 연결되어 있지 않습니다. 트레이 앱 또는 run.bat watch-jobs로 실행해 주세요."
            )
        prompt = str(payload.get("prompt") or "").strip()
        title = str(payload.get("title") or "").strip()
        if len(prompt) > self.max_prompt_chars:
            return self._task_failure_dict(
                request_id,
                payload,
                _utc_now(),
                "prompt_too_long",
                f"작업 본문이 너무 깁니다({len(prompt)}자). 최대 {self.max_prompt_chars}자까지 처리할 수 있어요.",
                source,
            )
        task: dict[str, Any] = {
            "request_id": request_id,
            "prompt": prompt,
            "title": title,
            "source": source,
            "filename": str(payload.get("source_file") or ""),
            "results_dir": str(self.results_dir),
            "screenshot_dir": str(self.screenshot_dir),
        }
        if payload.get("mode") not in (None, ""):
            task["mode"] = str(payload.get("mode"))
        if payload.get("max_steps") not in (None, ""):
            task["max_steps"] = payload.get("max_steps")
        if hasattr(self.task_runner, "run"):
            result = self.task_runner.run(task)
        elif callable(self.task_runner):
            result = self.task_runner(task)
        else:  # pragma: no cover - 방어
            raise JobWatcherError("자유 작업 실행기가 run() 또는 호출 가능한 객체가 아닙니다.")
        if not isinstance(result, dict):
            raise JobWatcherError("자유 작업 실행기가 올바른 결과(dict)를 반환하지 않았습니다.")
        # v0.9.1 / v1.0.0: 작업이 만든 스크린샷을 results/로 자동 복사(이미 복사했으면 중복 방지)
        self._copy_result_artifacts(request_id, result)
        return result

    def _task_failure_dict(
        self,
        request_id: str,
        payload: dict[str, Any],
        started: str,
        error_code: str,
        error: str,
        source: str,
    ) -> dict[str, Any]:
        return {
            "request_id": request_id,
            "status": "failed",
            "title": str(payload.get("title") or ""),
            "prompt": redact_sensitive_text(str(payload.get("prompt") or "")),
            "started_at": started,
            "finished_at": _utc_now(),
            "brain": "",
            "provider": "",
            "model": "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "",
            "tool_calls": [],
            "needs_approval": False,
            "approval_action_id": "",
            "response": "",
            "stdout": "",
            "error_code": error_code,
            "error": redact_sensitive_text(error),
            "source": source,
            "artifacts": [],
            "artifact_warnings": [],
        }

    def _update_failure_dict(
        self,
        request_id: str,
        payload: dict[str, Any],
        source: str,
        error_code: str,
        error: str,
        started: str | None = None,
    ) -> dict[str, Any]:
        msg = redact_sensitive_text(error)
        return {
            "request_id": request_id,
            "action": "agent.update",
            "status": "failed",
            "source": source,
            "title": str((payload or {}).get("title") or "원격 업데이트"),
            "started_at": started or _utc_now(),
            "finished_at": _utc_now(),
            "check_only": _payload_bool((payload or {}).get("check_only"), False),
            "current_version": str(PACKAGE_VERSION),
            "latest_version": "",
            "target_version": "",
            "updated": False,
            "sha256_verified": False,
            "restarting": False,
            "message": msg,
            "response": msg,
            "stdout": msg,
            "tool_calls": [],
            "artifacts": [],
            "artifact_warnings": [],
            "error_code": error_code,
            "error": msg,
        }

    # --- v1.1.0 ComfyUI 로컬 API(comfy.generate) -------------------------
    def _resolve_comfy_cfg(self) -> dict[str, Any]:
        if self._comfy_cfg is not None:
            return dict(self._comfy_cfg)
        for name in ("agent.json", "agent.example.json"):
            path = self.base_dir / "config" / name
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if isinstance(data, dict) and isinstance(data.get("comfyui"), dict):
                return dict(data["comfyui"])
        return {}

    def _get_comfy_worker(self) -> Any:
        if self._comfy_worker is not None:
            return self._comfy_worker
        from aki_agent.comfy_worker import ComfyUIWorker

        cfg = self._resolve_comfy_cfg()
        return ComfyUIWorker(
            cfg,
            base_dir=self.base_dir,
            http_get=self._http_get,
            http_post=self._http_post,
            progress=self.progress,
        )

    def _handle_comfy_generate(self, request_id: str, payload: dict[str, Any], source: str) -> dict[str, Any]:
        worker = self._get_comfy_worker()
        result = worker.generate(payload, request_id=request_id, results_dir=self.results_dir)
        if not isinstance(result, dict):
            raise JobWatcherError("ComfyUI 워커가 올바른 결과(dict)를 반환하지 않았습니다.")
        result.setdefault("source", source)
        result.pop("_artifacts_copied", None)
        return result

    def _comfy_failure_dict(
        self,
        request_id: str,
        payload: dict[str, Any],
        source: str,
        error_code: str,
        error: str,
        started: str | None = None,
    ) -> dict[str, Any]:
        msg = redact_sensitive_text(error)
        return {
            "request_id": request_id,
            "action": "comfy.generate",
            "status": "failed",
            "source": source,
            "title": str((payload or {}).get("title") or "ComfyUI 이미지 생성"),
            "started_at": started or _utc_now(),
            "finished_at": _utc_now(),
            "elapsed_sec": 0.0,
            "brain": "comfyui",
            "provider": "comfyui",
            "model": "",
            "prompt_id": "",
            "template": str((payload or {}).get("template") or ""),
            "applied_params": {},
            "saved_images": [],
            "response": msg,
            "stdout": msg,
            "tool_calls": [],
            "artifacts": [],
            "artifact_warnings": [],
            "error_code": error_code,
            "error": msg,
        }

    def _write_task_result_files(
        self,
        res: JobResult,
        task_result: dict[str, Any],
        source: str,
        *,
        stamp: str | None = None,
    ) -> tuple[Path, Path]:
        """자유 작업·원격 업데이트·ComfyUI 생성 결과를 results/에 JSON과 Markdown으로 원자 기록한다."""
        self.ensure_dirs()
        ok = res.status == "done"
        raw_status = str(task_result.get("status") or "").strip().lower()
        if raw_status == "needs_approval":
            doc_status = "needs_approval"
        elif task_result.get("action") == "remote.enable" and raw_status in ("ok", "tailscale_missing", "failed"):
            # v1.15.3: remote.enable은 tailscale_missing(127.0.0.1 안전 폴백으로 열림)을 결과 문서에 그대로 남긴다.
            doc_status = raw_status
        else:
            doc_status = "ok" if ok else "failed"
        raw_response = task_result.get("response", "")
        if not isinstance(raw_response, str):
            try:
                raw_response = json.dumps(raw_response, ensure_ascii=False, indent=2)
            except Exception:
                raw_response = str(raw_response)
        if not raw_response:
            raw_response = str(task_result.get("message", "") or "")
        raw_stdout = task_result.get("stdout", raw_response)
        if not isinstance(raw_stdout, str):
            raw_stdout = raw_response
        doc: dict[str, Any] = {
            "request_id": res.request_id,
            "action": res.action or "agent.task",
            "status": doc_status,
            "source": source,
            "title": task_result.get("title", ""),
            "started_at": task_result.get("started_at") or res.started_at,
            "finished_at": task_result.get("finished_at") or res.finished_at,
            "brain": task_result.get("brain", ""),
            "provider": task_result.get("provider", ""),
            "model": task_result.get("model", ""),
            "used_fallback": bool(task_result.get("used_fallback", False)),
            "escalated": bool(task_result.get("escalated", False)),
            "routing_reason": task_result.get("routing_reason", ""),
            "tool_calls": task_result.get("tool_calls", []),
            "needs_approval": bool(task_result.get("needs_approval", False)),
            "approval_action_id": task_result.get("approval_action_id", ""),
            "response": raw_response,
            "stdout": raw_stdout,
            "error_code": (
                task_result.get("error_code", "")
                if doc_status == "needs_approval"
                else ("" if ok else (task_result.get("error_code") or res.error_code or "task_failed"))
            ),
            "error": "" if ok else (task_result.get("error") or res.error or "원격 자유 작업 처리에 실패했습니다."),
            "prompt": task_result.get("prompt", ""),
            "artifacts": list(task_result.get("artifacts") or []),
            "artifact_warnings": list(task_result.get("artifact_warnings") or []),
        }
        # v1.0.0: 멀티스텝 에이전트 루프 단계별 로그(step 1..N) 및 메타 필드
        for key in (
            "mode",
            "max_steps",
            "steps_executed",
            "stop_reason",
            "trace",
            "screenshots",
        ):
            if key in task_result:
                doc[key] = task_result.get(key)
        # v1.1.0: ComfyUI 이미지 생성(comfy.generate) 결과 필드
        for key in (
            "prompt_id",
            "elapsed_sec",
            "template",
            "applied_params",
            "saved_images",
        ):
            if key in task_result:
                doc[key] = task_result.get(key)
        # v1.15.2: 폰 리모컨 1회용 페어링 카드(remote.pair_card) 결과 필드 — 비비밀 값만
        for key in (
            "expires_in_sec",
            "bind_host",
            "port",
            "tailscale_url",
            "screenshot_file",
        ):
            if key in task_result:
                doc[key] = task_result.get(key)
        # v1.15.3: 폰 리모컨 원격 켜기(remote.enable) 결과 필드 — 비비밀 상태만(토큰 절대 미포함)
        for key in (
            "enabled",
            "tailscale_detected",
            "server_running",
            "restarted",
        ):
            if key in task_result:
                doc[key] = task_result.get(key)
        # v1.17.0: 우체통 명령 실행(shell.run) 결과 필드 — command/cwd/시간/종료코드/잘림 여부
        for key in (
            "command",
            "cwd",
            "timeout_sec",
            "stderr",
            "returncode",
            "duration_ms",
            "truncated",
        ):
            if key in task_result:
                doc[key] = task_result.get(key)
        # v0.9.1: 원격 업데이트(agent.update) 결과 필드
        for key in (
            "updated",
            "check_only",
            "current_version",
            "latest_version",
            "target_version",
            "sha256_verified",
            "restarting",
            "message",
            "handover",
        ):
            if key in task_result:
                doc[key] = task_result.get(key)
        doc = redact_sensitive_obj(doc)
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", res.request_id or "unknown")[:80] or "unknown"
        stamp = stamp or _utc_stamp()
        json_path = self.results_dir / f"{safe_id}_{stamp}.json"
        md_path = self.results_dir / f"{safe_id}_{stamp}.md"
        _atomic_write_json(json_path, doc)
        _atomic_write_text(md_path, render_result_markdown(doc))
        return json_path, md_path

    def _move_processed_markdown(self, path: Path, res: JobResult) -> None:
        """처리한 inbox/*.md 원본 요청을 done/ 또는 failed/로 이동 보관한다."""
        folder = self.done_dir if res.status == "done" else self.failed_dir
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", res.request_id or path.stem or "unknown")[:80] or "unknown"
        target = folder / f"{safe_id}_{_utc_stamp()}_request{path.suffix.lower()}"
        try:
            os.replace(str(path), str(target))
        except OSError:
            try:
                target.write_bytes(path.read_bytes())
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("[JobWatcher] 처리한 markdown 원본 이동 실패: %s", path.name)

    # --- 통합 실행 및 기록 ---------------------------------------------
    def execute_job_dict(self, raw_job: Any, *, source: str = "inbox", stem_hint: str = "") -> JobResult:
        """단일 작업 딕셔너리를 검증·중복차단·1회 실행하고 done/ 또는 failed/에 기록한다."""
        started = _utc_now()
        if not isinstance(raw_job, dict):
            res = JobResult(
                request_id="",
                action="",
                status="failed",
                started_at=started,
                finished_at=_utc_now(),
                error_code="invalid_job_schema",
                error="작업 파일 최상위 구조가 JSON 객체(dict)가 아닙니다.",
                source=source,
            )
            self._write_record(res, stem_hint=stem_hint)
            return res

        request_id = str(raw_job.get("request_id") or "").strip()
        action = str(raw_job.get("action") or "").strip()
        payload = raw_job.get("payload")
        if payload is None and "params" in raw_job:
            # README-작업요청-규격.md 예시는 params를 쓴다 — payload와 동일하게 호환한다.
            payload = raw_job.get("params")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            res = JobResult(
                request_id=request_id,
                action=action,
                status="failed",
                started_at=started,
                finished_at=_utc_now(),
                error_code="invalid_payload",
                error="payload는 JSON 객체(dict)여야 합니다.",
                source=source,
            )
            self._write_record(res, stem_hint=stem_hint)
            return res

        # v0.9.0: action이 없어도 최상위/params에 prompt가 있으면 자유 작업(agent.task)으로 인식한다.
        if not action and looks_like_free_form_job(raw_job, payload):
            action = "agent.task"
        if action == "agent.task":
            payload = normalize_agent_task_payload(raw_job, payload)

        if not request_id or not _REQUEST_ID_RE.match(request_id):
            res = JobResult(
                request_id=request_id,
                action=action,
                status="failed",
                started_at=started,
                finished_at=_utc_now(),
                error_code="invalid_request_id",
                error="유효한 request_id(영문·숫자·._-, 1~128자)가 필요합니다.",
                source=source,
            )
            self._write_record(res, stem_hint=stem_hint)
            return res

        # 중복 request_id 선점 및 차단
        if not self.store.claim(request_id, action):
            res = JobResult(
                request_id=request_id,
                action=action,
                status="failed",
                started_at=started,
                finished_at=_utc_now(),
                error_code="duplicate_request_id",
                error=f"이미 처리된 request_id입니다(중복 실행 차단): {request_id}",
                source=source,
            )
            if action == "agent.task":
                res.result = self._task_failure_dict(
                    request_id, payload, started, "duplicate_request_id", res.error, source
                )
                self._write_task_result_files(res, res.result, source)
            elif action == "agent.update":
                res.result = self._update_failure_dict(
                    request_id, payload, source, "duplicate_request_id", res.error, started
                )
                self._write_task_result_files(res, res.result, source)
            elif action == "comfy.generate":
                res.result = self._comfy_failure_dict(
                    request_id, payload, source, "duplicate_request_id", res.error, started
                )
                self._write_task_result_files(res, res.result, source)
            elif action == "remote.pair_card":
                res.result = self._pair_card_failure_dict(
                    request_id, payload, source, "duplicate_request_id", res.error, started
                )
                self._write_task_result_files(res, res.result, source)
            elif action == "remote.enable":
                res.result = self._remote_enable_failure_dict(
                    request_id, payload, source, "duplicate_request_id", res.error, started
                )
                self._write_task_result_files(res, res.result, source)
            elif action == SHELL_RUN_ACTION:
                res.result = self._shell_run_failure_dict(
                    request_id, payload, source, "duplicate_request_id", res.error, started
                )
                self._write_task_result_files(res, res.result, source)
            self._write_record(res, stem_hint=stem_hint)
            return res

        # 보안·화이트리스트 검사
        violation = self._validate_job_security(action, payload, source=source)
        if violation is not None:
            err_code, err_msg = violation
            self.store.mark(request_id, "failed", action)
            res = JobResult(
                request_id=request_id,
                action=action,
                status="failed",
                started_at=started,
                finished_at=_utc_now(),
                error_code=err_code,
                error=err_msg,
                source=source,
            )
            if action == "agent.task":
                res.result = self._task_failure_dict(request_id, payload, started, err_code, err_msg, source)
                self._write_task_result_files(res, res.result, source)
            elif action == "agent.update":
                res.result = self._update_failure_dict(request_id, payload, source, err_code, err_msg, started)
                self._write_task_result_files(res, res.result, source)
            elif action == "comfy.generate":
                res.result = self._comfy_failure_dict(request_id, payload, source, err_code, err_msg, started)
                self._write_task_result_files(res, res.result, source)
            elif action == "remote.pair_card":
                res.result = self._pair_card_failure_dict(request_id, payload, source, err_code, err_msg, started)
                self._write_task_result_files(res, res.result, source)
            elif action == "remote.enable":
                res.result = self._remote_enable_failure_dict(request_id, payload, source, err_code, err_msg, started)
                self._write_task_result_files(res, res.result, source)
            elif action == SHELL_RUN_ACTION:
                res.result = self._shell_run_failure_dict(request_id, payload, source, err_code, err_msg, started)
                self._write_task_result_files(res, res.result, source)
            self._write_record(res, stem_hint=stem_hint)
            return res

        self._progress_start(action, payload, request_id)

        # 화이트리스트 액션 실행
        try:
            if action == "agent.task":
                result_dict = self._handle_agent_task(request_id, payload, source)
                status_val = str(result_dict.get("status") or "").strip().lower()
                ok = status_val in ("ok", "needs_approval")
                if ok:
                    self.store.mark(request_id, "done", action)
                    res = JobResult(
                        request_id=request_id,
                        action=action,
                        status="done",
                        started_at=started,
                        finished_at=_utc_now(),
                        result=result_dict,
                        source=source,
                    )
                else:
                    self.store.mark(request_id, "failed", action)
                    res = JobResult(
                        request_id=request_id,
                        action=action,
                        status="failed",
                        started_at=started,
                        finished_at=_utc_now(),
                        result=result_dict,
                        error_code=str(result_dict.get("error_code") or "task_failed"),
                        error=str(result_dict.get("error") or "원격 자유 작업 처리에 실패했습니다."),
                        source=source,
                    )
                json_path, md_path = self._write_task_result_files(res, result_dict, source)
                result_dict["result_json"] = str(json_path)
                result_dict["result_md"] = str(md_path)
                self._write_record(res, stem_hint=stem_hint)
                if ok:
                    label = str(result_dict.get("title") or request_id).strip()
                    self._progress_finish(True, f"원격 작업 완료: {label}")
                else:
                    self._progress_finish(False, f"원격 작업 실패: {res.error}")
                return res
            if action == "system.status":
                out = self._handle_system_status(payload)
            elif action == "wake.status":
                out = self._handle_wake_status(payload)
            elif action == "pilot.status":
                out = self._handle_pilot_status(payload)
            elif action == "reminder.status":
                out = self._handle_reminder_status(payload)
            elif action == "approval.list":
                out = self._handle_approval_list(payload)
            elif action == "approval.decide":
                out = self._handle_approval_decide(payload)
            elif action == "quiet.status":
                out = self._handle_quiet_status(payload)
            elif action == "quiet.set":
                out = self._handle_quiet_set(payload)
            elif action == "remote.pair_card":
                result_dict = self._handle_remote_pair_card(request_id, payload, source)
                ok = str(result_dict.get("status") or "").strip().lower() == "ok"
                status = "done" if ok else "failed"
                self.store.mark(request_id, status, action)
                res = JobResult(
                    request_id=request_id,
                    action=action,
                    status=status,
                    started_at=started,
                    finished_at=_utc_now(),
                    result=result_dict,
                    error_code="" if ok else str(result_dict.get("error_code") or "pair_card_failed"),
                    error="" if ok else str(result_dict.get("error") or "폰 리모컨 1회용 연결 카드를 만들지 못했어요."),
                    source=source,
                )
                json_path, md_path = self._write_task_result_files(res, result_dict, source)
                result_dict["result_json"] = str(json_path)
                result_dict["result_md"] = str(md_path)
                self._write_record(res, stem_hint=stem_hint)
                if ok:
                    self._progress_finish(True, "폰 리모컨 1회용 연결 카드 캡처 완료")
                else:
                    self._progress_finish(False, f"페어링 카드 실패: {res.error}")
                return res
            elif action == "remote.enable":
                result_dict = self._handle_remote_enable(request_id, payload, source)
                status_val = str(result_dict.get("status") or "").strip().lower()
                ok = status_val in ("ok", "tailscale_missing") and bool(result_dict.get("server_running"))
                status = "done" if ok else "failed"
                self.store.mark(request_id, status, action)
                res = JobResult(
                    request_id=request_id,
                    action=action,
                    status=status,
                    started_at=started,
                    finished_at=_utc_now(),
                    result=result_dict,
                    error_code="" if ok else str(result_dict.get("error_code") or "remote_enable_failed"),
                    error="" if ok else str(result_dict.get("error") or "폰 리모컨 원격 켜기에 실패했습니다."),
                    source=source,
                )
                json_path, md_path = self._write_task_result_files(res, result_dict, source)
                result_dict["result_json"] = str(json_path)
                result_dict["result_md"] = str(md_path)
                self._write_record(res, stem_hint=stem_hint)
                if ok:
                    self._progress_finish(True, "폰 리모컨 remote_api 켬")
                else:
                    self._progress_finish(False, f"폰 리모컨 원격 켜기 실패: {res.error}")
                return res
            elif action == "system.shutdown":
                out = self._handle_system_shutdown(payload, raw_job)
            elif action == "agent.say":
                out = self._handle_agent_say(payload)
            elif action == "app.launch":
                out = self._handle_app_launch(payload)
            elif action == "git.pull_and_build":
                out = self._handle_git_pull_and_build(payload)
            elif action == "skydive.task":
                out = self._handle_skydive_task(request_id, payload)
                # v0.9.1: skydive.task 응답에 스크린샷 경로가 있으면 results/로 복사
                self._copy_result_artifacts(request_id, out)
            elif action == "agent.update":
                result_dict = self._handle_agent_update(request_id, payload, source, raw_job=raw_job)
                ok = str(result_dict.get("status") or "").strip().lower() == "ok"
                status = "done" if ok else "failed"
                self.store.mark(request_id, status, action)
                res = JobResult(
                    request_id=request_id,
                    action=action,
                    status=status,
                    started_at=started,
                    finished_at=_utc_now(),
                    result=result_dict,
                    error_code="" if ok else str(result_dict.get("error_code") or "update_failed"),
                    error="" if ok else str(result_dict.get("error") or "원격 업데이트 처리에 실패했습니다."),
                    source=source,
                )
                # 1) 핸드오버 실행 전에 results/에 결과를 먼저 기록한다(앱이 곧 종료되므로).
                stamp = _utc_stamp()
                json_path, md_path = self._write_task_result_files(res, result_dict, source, stamp=stamp)
                result_dict["result_json"] = str(json_path)
                result_dict["result_md"] = str(md_path)
                # 2) 준비된 업데이트가 있으면 v0.8.0 임시 업데이터 핸드오버를 detached로 띄운다.
                if ok and result_dict.pop("_handover_pending", False):
                    handover = self._trigger_update_handover(result_dict)
                    # 핸드오버 실패 시 같은 결과 파일을 최종 상태로 다시 쓴다(예약본은 다음 실행 때 적용).
                    json_path, md_path = self._write_task_result_files(res, result_dict, source, stamp=stamp)
                    result_dict["result_json"] = str(json_path)
                    result_dict["result_md"] = str(md_path)
                    if handover.get("spawned"):
                        self._request_app_restart(str(result_dict.get("message") or ""))
                self._write_record(res, stem_hint=stem_hint)
                if ok:
                    self._progress_finish(
                        True,
                        f"원격 업데이트 완료: v{result_dict.get('current_version')} → v{result_dict.get('latest_version') or result_dict.get('current_version')}",
                    )
                else:
                    self._progress_finish(False, f"원격 업데이트 실패: {res.error}")
                return res
            elif action == "comfy.generate":
                result_dict = self._handle_comfy_generate(request_id, payload, source)
                ok = str(result_dict.get("status") or "").strip().lower() == "ok"
                status = "done" if ok else "failed"
                self.store.mark(request_id, status, action)
                res = JobResult(
                    request_id=request_id,
                    action=action,
                    status=status,
                    started_at=started,
                    finished_at=_utc_now(),
                    result=result_dict,
                    error_code="" if ok else str(result_dict.get("error_code") or "comfy_failed"),
                    error="" if ok else str(result_dict.get("error") or "ComfyUI 이미지 생성에 실패했습니다."),
                    source=source,
                )
                json_path, md_path = self._write_task_result_files(res, result_dict, source)
                result_dict["result_json"] = str(json_path)
                result_dict["result_md"] = str(md_path)
                self._write_record(res, stem_hint=stem_hint)
                if ok:
                    pid = str(result_dict.get("prompt_id") or request_id)
                    self._progress_finish(True, f"ComfyUI 생성 완료: {pid}")
                else:
                    self._progress_finish(False, f"ComfyUI 생성 실패: {res.error}")
                return res
            elif action == SHELL_RUN_ACTION:
                result_dict = self._handle_shell_run(request_id, payload, source)
                ok = str(result_dict.get("status") or "").strip().lower() == "ok"
                status = "done" if ok else "failed"
                self.store.mark(request_id, status, action)
                res = JobResult(
                    request_id=request_id,
                    action=action,
                    status=status,
                    started_at=started,
                    finished_at=_utc_now(),
                    result=result_dict,
                    error_code="" if ok else str(result_dict.get("error_code") or "shell_run_failed"),
                    error="" if ok else str(result_dict.get("error") or "우체통 명령 실행에 실패했습니다."),
                    source=source,
                )
                json_path, md_path = self._write_task_result_files(res, result_dict, source)
                result_dict["result_json"] = str(json_path)
                result_dict["result_md"] = str(md_path)
                self._write_record(res, stem_hint=stem_hint)
                if ok:
                    self._progress_finish(True, f"우체통 명령 실행 완료: {result_dict.get('title') or request_id}")
                else:
                    self._progress_finish(False, f"우체통 명령 실행 실패: {res.error}")
                return res
            else:  # 방어적 안전망
                raise JobWatcherError(f"허용되지 않은 action입니다: {action}")
        except Exception as exc:
            self.store.mark(request_id, "failed", action)
            err_code = str(getattr(exc, "error_code", "") or "execution_failed")
            approval_result = getattr(exc, "approval_result", None)
            res = JobResult(
                request_id=request_id,
                action=action,
                status="failed",
                started_at=started,
                finished_at=_utc_now(),
                result=dict(approval_result) if isinstance(approval_result, dict) else {},
                error_code=err_code,
                error=str(exc),
                source=source,
            )
            if action == "agent.task":
                res.result = self._task_failure_dict(request_id, payload, started, err_code, str(exc), source)
                self._write_task_result_files(res, res.result, source)
            elif action == "agent.update":
                res.result = self._update_failure_dict(request_id, payload, source, err_code, str(exc), started)
                self._write_task_result_files(res, res.result, source)
            elif action == "comfy.generate":
                res.result = self._comfy_failure_dict(request_id, payload, source, err_code, str(exc), started)
                self._write_task_result_files(res, res.result, source)
            elif action == "remote.pair_card":
                res.result = self._pair_card_failure_dict(request_id, payload, source, err_code, str(exc), started)
                self._write_task_result_files(res, res.result, source)
            elif action == "remote.enable":
                res.result = self._remote_enable_failure_dict(request_id, payload, source, err_code, str(exc), started)
                self._write_task_result_files(res, res.result, source)
            elif action == SHELL_RUN_ACTION:
                res.result = self._shell_run_failure_dict(request_id, payload, source, err_code, str(exc), started)
                self._write_task_result_files(res, res.result, source)
            self._write_record(res, stem_hint=stem_hint)
            self._progress_finish(False, f"원격 작업 실패: {exc}")
            return res

        self.store.mark(request_id, "done", action)
        res = JobResult(
            request_id=request_id,
            action=action,
            status="done",
            started_at=started,
            finished_at=_utc_now(),
            result=out,
            source=source,
        )
        # v0.9.1: skydive.task가 스크린샷을 복사했으면 results/에도 결과 .json/.md를 남긴다.
        if action == "skydive.task" and isinstance(out, dict) and (out.get("artifacts") or out.get("artifact_warnings")):
            try:
                jp, mp = self._write_task_result_files(res, out, source)
                out["result_json"] = str(jp)
                out["result_md"] = str(mp)
            except Exception as exc:
                logger.warning("[JobWatcher] skydive.task 결과 파일 기록 실패: %s", exc)
        self._write_record(res, stem_hint=stem_hint)
        self._progress_finish(True, f"원격 작업 완료: {action}")
        return res

    def _poll_markdown_inbox(self) -> list[JobResult]:
        """inbox/*.md 중 `담당: 아키`/`target: aki` 파일만 처리한다(다른 담당 파일은 그대로 둔다)."""
        results: list[JobResult] = []
        if not self.allow_markdown_mailbox:
            return results
        for path in sorted(self.inbox_dir.glob("*.md")):
            if not path.is_file():
                continue
            try:
                raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                logger.warning("[JobWatcher] markdown 파일을 읽지 못했습니다: %s", path.name)
                continue
            parsed_md = parse_markdown_mailbox(raw_text, filename=path.name)
            if parsed_md is None:
                # 담당이 아키가 아니거나(예: 제미나이) 담당 표기가 없는 파일은 건드리지 않는다.
                continue
            job = build_markdown_job_dict(parsed_md, filename=path.name)
            res = self.execute_job_dict(job, source="inbox_md", stem_hint=path.stem)
            self._move_processed_markdown(path, res)
            results.append(res)
        return results

    def poll_once(self) -> list[JobResult]:
        """inbox/*.json과 담당이 아키인 inbox/*.md를 스캔해 1회 처리하고 done/ 또는 failed/에 기록한다."""
        if self.jobs_dir is None:
            return []
        self.ensure_dirs()
        results: list[JobResult] = []
        for path in sorted(self.inbox_dir.glob("*.json")):
            if not path.is_file():
                continue
            started = _utc_now()
            try:
                raw_text = path.read_text(encoding="utf-8")
                parsed = json.loads(raw_text)
            except Exception as exc:
                res = JobResult(
                    request_id="",
                    action="",
                    status="failed",
                    started_at=started,
                    finished_at=_utc_now(),
                    error_code="invalid_json",
                    error=f"잘못된 JSON 파일({path.name}): {exc}",
                    source="inbox",
                )
                self._write_record(res, stem_hint=path.stem)
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                results.append(res)
                continue

            res = self.execute_job_dict(parsed, source="inbox", stem_hint=path.stem)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("[JobWatcher] inbox 파일 삭제 실패: %s", path.name)
            results.append(res)
        results.extend(self._poll_markdown_inbox())
        return results

    def recent_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        """done/ 및 failed/에 기록된 최근 원격 작업 로그를 최신순으로 반환한다."""
        cap = max(1, min(200, int(limit)))
        entries: list[tuple[float, dict[str, Any]]] = []
        for folder in (self.done_dir, self.failed_dir):
            if not folder.exists():
                continue
            for fp in folder.glob("*.json"):
                try:
                    mtime = fp.stat().st_mtime
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        data.setdefault("file", fp.name)
                        entries.append((mtime, data))
                except Exception:
                    continue
        entries.sort(key=lambda item: (str(item[1].get("finished_at", "")), item[0]), reverse=True)
        return [item[1] for item in entries[:cap]]
