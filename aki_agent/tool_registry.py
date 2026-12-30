"""aki-agent v1.6.0 — 도구 메타데이터 레지스트리(ToolRegistry) + 위험 정책(RiskPolicy).

v1.6.0 추가:
- `ToolSpec.parameters`(JSON Schema) — LLM tool-call 루프가 도구 인자 형식을 알 수 있게 `tool_schemas()`에 싣는다.
- `list_directory` 읽기 전용 기본 도구(`SafeDirectoryLister`) — `file_access.allowed_roots` 안에서만 목록을 보여주고
  `..` 탈출·민감 경로·민감 파일 이름은 차단/숨김.

- 모든 도구는 이름·설명·위험등급(`read_only` / `local_write` / `high_risk`)·핸들러·타임아웃을
  메타데이터로 등록한다.
- `RiskPolicy`가 호출 전에 안전한 기본 정책을 평가한다(실패 폐쇄):
  * `read_only`   → 자동 실행 허용. 단, 이름·태그·설명이 외부 연락·삭제·결제·전원 패턴에 걸리면
                     위험등급과 무관하게 승인 필요로 승격한다.
  * `local_write` → 기본 허용(`allow_local_write=False`면 승인 필요).
  * `high_risk`   → 항상 자동 실행 금지. 승인 필요 플래그를 돌려주고, 승인 큐가 있으면
                     `tool_call` 대기 항목을 만든다.
  * 알 수 없는 위험등급 → 안전하게 `high_risk`로 간주한다.
- 시간 초과·예외·비활성·미등록 도구는 크래시 없이 `ToolCallResult(status=...)`로 돌려준다.
- 오픈울트론 원본 코드를 복사하지 않고 자체 설계로 새로 구현했다.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

logger = logging.getLogger("aki_agent.tool_registry")

RISK_READ_ONLY = "read_only"
RISK_LOCAL_WRITE = "local_write"
RISK_HIGH_RISK = "high_risk"
VALID_RISK_LEVELS = frozenset({RISK_READ_ONLY, RISK_LOCAL_WRITE, RISK_HIGH_RISK})

_TOOL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")

# 외부 연락·삭제·결제·전원 등 절대 자동 실행하면 안 되는 패턴(도구 이름/태그/설명 기준)
DEFAULT_RESTRICTED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "external_contact",
        re.compile(
            r"(?:^|[._\-\s/])(?:send|send_?email|send_?mail|email_?send|mail_?send|message_?send|reply|post|publish|upload|comment|sms|telegram)(?:$|[._\-\s/])"
            r"|발송|전송|보내기|보내|답글|댓글\s*(?:등록|작성)|업로드|문자\s*발송",
            re.IGNORECASE,
        ),
    ),
    (
        "destructive",
        re.compile(
            r"(?:^|[._\-\s/])(?:delete|remove|erase|uninstall|purge|wipe|overwrite|truncate|format|drop)(?:$|[._\-\s/])"
            r"|삭제|지우|포맷|덮어쓰기",
            re.IGNORECASE,
        ),
    ),
    (
        "payment",
        re.compile(
            r"(?:^|[._\-\s/])(?:pay|payment|purchase|buy|order|checkout|transfer|refund|withdraw)(?:$|[._\-\s/])"
            r"|결제|구매|주문|송금|이체|환불",
            re.IGNORECASE,
        ),
    ),
    (
        "system_power",
        re.compile(
            r"(?:^|[._\-\s/])(?:shutdown|reboot|restart|power_?off|terminate|kill)(?:$|[._\-\s/])"
            r"|종료|재시작|전원\s*(?:끄|켜)",
            re.IGNORECASE,
        ),
    ),
)


class ToolRegistryError(ValueError):
    """도구 등록·메타데이터 오류."""


@dataclass(slots=True)
class ToolSpec:
    """도구 한 개의 메타데이터."""

    name: str
    description: str = ""
    risk_level: str = RISK_READ_ONLY
    handler: Callable[..., Any] | None = None
    timeout_s: float = 10.0
    requires_approval: bool = False
    tags: tuple[str, ...] = ()
    # v1.6.0: LLM tool-call 스키마용 JSON Schema(parameters). 비어 있으면 빈 object 스키마.
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PolicyDecision:
    """RiskPolicy 평가 결과."""

    action: str  # "allow" | "require_approval"
    risk_level: str
    reason: str = ""
    matched_rule: str = ""

    @property
    def allowed(self) -> bool:
        return self.action == "allow"

    @property
    def approval_required(self) -> bool:
        return self.action != "allow"


@dataclass(slots=True)
class ToolCallResult:
    """도구 호출 결과(실행/승인대기/차단/비활성/미등록/시간초과/오류)."""

    tool: str
    ok: bool
    status: str
    output: Any = None
    error: str = ""
    risk_level: str = ""
    approval_required: bool = False
    approval_id: str = ""
    approval_summary: str = ""
    elapsed_ms: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RiskPolicy:
    """도구 호출 전 안전 정책. 기본값은 '고위험·외부 연락·삭제·결제는 승인 필요'."""

    allow_local_write: bool = True
    escalate_patterns: tuple[tuple[str, re.Pattern[str]], ...] = DEFAULT_RESTRICTED_PATTERNS

    def evaluate(self, spec: ToolSpec, args: Mapping[str, Any] | None = None) -> PolicyDecision:
        risk = str(spec.risk_level or "").strip().lower()
        if risk not in VALID_RISK_LEVELS:
            return PolicyDecision(
                action="require_approval",
                risk_level=RISK_HIGH_RISK,
                reason=f"알 수 없는 위험등급({spec.risk_level!r})이라 안전하게 승인 필요로 처리합니다.",
                matched_rule="unknown_risk_level",
            )

        haystack = " ".join(
            [str(spec.name or ""), str(spec.description or ""), " ".join(str(t) for t in spec.tags)]
        )

        if risk == RISK_HIGH_RISK:
            rule = ""
            for rule_name, pattern in self.escalate_patterns:
                if pattern.search(haystack):
                    rule = rule_name
                    break
            return PolicyDecision(
                action="require_approval",
                risk_level=RISK_HIGH_RISK,
                reason="고위험(high_risk) 도구는 사용자 승인 후에만 실행합니다.",
                matched_rule=rule,
            )

        if bool(spec.requires_approval):
            return PolicyDecision(
                action="require_approval",
                risk_level=risk,
                reason="도구가 requires_approval로 등록되어 자동 실행하지 않습니다.",
                matched_rule="requires_approval_flag",
            )

        for rule_name, pattern in self.escalate_patterns:
            if pattern.search(haystack):
                return PolicyDecision(
                    action="require_approval",
                    risk_level=RISK_HIGH_RISK,
                    reason=f"외부 연락·삭제·결제·전원 등 제한 패턴({rule_name})에 해당해 승인이 필요합니다.",
                    matched_rule=rule_name,
                )

        if risk == RISK_LOCAL_WRITE and not self.allow_local_write:
            return PolicyDecision(
                action="require_approval",
                risk_level=risk,
                reason="정책상 로컬 쓰기(local_write) 도구는 승인이 필요합니다.",
                matched_rule="local_write_requires_approval",
            )

        return PolicyDecision(
            action="allow",
            risk_level=risk,
            reason="안전한 도구로 자동 실행을 허용합니다.",
            matched_rule="",
        )


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 2)


# v1.16.0: 승인 대기 항목 payload에 기록하는 요청 출처(origin) — 민감 값 마스킹·길이 제한.
ORIGIN_USER_TEXT_MAX_CHARS = 200
VALID_ORIGIN_CHANNELS = frozenset({"remote_chat", "pc_chat", "wake_chat", "tray", "hud", "remote_api", "discord"})


def sanitize_origin(origin: Mapping[str, Any] | None) -> dict[str, Any]:
    """origin 딕셔너리를 저장·회신 가능한 안전한 형태로 정리한다(channel·user_text·want_speak만)."""
    if not isinstance(origin, Mapping):
        return {}
    raw_channel = str(origin.get("channel") or "").strip().lower()
    channel = raw_channel if raw_channel in VALID_ORIGIN_CHANNELS else (raw_channel[:32] if raw_channel else "")
    raw_text = origin.get("user_text")
    text = str(raw_text if raw_text is not None else "")
    if text:
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
        # `password=값`처럼 키 이름만 가리고 값이 남는 경우까지 값 부분을 먼저 가린다.
        text = re.sub(
            r"(?i)((?:password|passwd|pwd|secret|token|api[_\s-]?key|access[_\s-]?key|비밀번호|비번|토큰|시크릿)\s*(?:is|=|:|은|는|가)?\s*)[^\s,;]+",
            r"\1[값 가림]",
            text,
        )
        try:
            from aki_agent.remote_task import redact_sensitive_text

            text = redact_sensitive_text(text)
        except Exception:  # noqa: BLE001 - 마스킹 불가 시 원문을 내보이지 않는다
            text = "[민감정보 마스킹 불가]"
        text = " ".join(text.split())
        if len(text) > ORIGIN_USER_TEXT_MAX_CHARS:
            text = text[: ORIGIN_USER_TEXT_MAX_CHARS - 1] + "…"
    out: dict[str, Any] = {}
    if channel:
        out["channel"] = channel
    if text:
        out["user_text"] = text
    if "want_speak" in origin:
        out["want_speak"] = bool(origin.get("want_speak"))
    return out


def _call_with_timeout(handler: Callable[..., Any], kwargs: dict[str, Any], timeout_s: float) -> Any:
    """데몬 스레드로 핸들러를 실행하고 timeout_s 안에 끝나지 않으면 TimeoutError."""
    box: dict[str, Any] = {}
    done = threading.Event()

    def _worker() -> None:
        try:
            box["result"] = handler(**kwargs)
        except BaseException as exc:  # noqa: BLE001 - 호출 쪽에 그대로 전달
            box["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=_worker, name="aki-tool-call", daemon=True)
    thread.start()
    if not done.wait(timeout_s):
        raise TimeoutError(f"도구 실행 시간 초과({timeout_s}초)")
    if "error" in box:
        raise box["error"]
    return box.get("result")


class ToolRegistry:
    """도구 등록·조회·정책 평가·타임아웃 실행을 담당한다."""

    def __init__(
        self,
        *,
        policy: RiskPolicy | None = None,
        disabled: Iterable[str] = (),
    ) -> None:
        self.policy = policy or RiskPolicy()
        self._tools: dict[str, ToolSpec] = {}
        self._disabled: set[str] = {str(n).strip() for n in disabled if str(n).strip()}

    def register(
        self,
        tool: ToolSpec | None = None,
        *,
        name: str | None = None,
        description: str = "",
        risk_level: str = RISK_READ_ONLY,
        handler: Callable[..., Any] | None = None,
        timeout_s: float = 10.0,
        requires_approval: bool = False,
        tags: Iterable[str] = (),
        replace: bool = False,
        parameters: Mapping[str, Any] | None = None,
    ) -> ToolSpec:
        if tool is None:
            if name is None:
                raise ToolRegistryError("도구 이름(name)이 필요합니다.")
            tool = ToolSpec(
                name=name,
                description=description,
                risk_level=risk_level,
                handler=handler,
                timeout_s=timeout_s,
                requires_approval=requires_approval,
                tags=tuple(str(t) for t in tags),
                parameters=dict(parameters) if isinstance(parameters, Mapping) else {},
            )
        elif not isinstance(tool, ToolSpec):
            raise ToolRegistryError("ToolSpec 객체만 등록할 수 있습니다.")

        clean_name = str(tool.name or "").strip()
        if not _TOOL_NAME_RE.match(clean_name):
            raise ToolRegistryError(f"올바르지 않은 도구 이름입니다: {tool.name!r}")
        risk = str(tool.risk_level or "").strip().lower()
        if risk not in VALID_RISK_LEVELS:
            raise ToolRegistryError(
                f"올바르지 않은 위험등급입니다: {tool.risk_level!r} "
                f"(허용: {', '.join(sorted(VALID_RISK_LEVELS))})"
            )
        if tool.handler is not None and not callable(tool.handler):
            raise ToolRegistryError(f"도구 '{clean_name}'의 handler는 호출 가능해야 합니다.")
        try:
            timeout_val = float(tool.timeout_s)
        except (TypeError, ValueError) as exc:
            raise ToolRegistryError(f"도구 '{clean_name}'의 timeout_s가 숫자가 아닙니다: {tool.timeout_s!r}") from exc
        if timeout_val <= 0:
            raise ToolRegistryError(f"도구 '{clean_name}'의 timeout_s는 0보다 커야 합니다.")
        if clean_name in self._tools and not replace:
            raise ToolRegistryError(f"이미 등록된 도구입니다: {clean_name}")

        if parameters is not None and not isinstance(parameters, Mapping):
            raise ToolRegistryError(f"도구 '{clean_name}'의 parameters는 JSON Schema 객체(dict)여야 합니다.")
        params_src = parameters if parameters is not None else getattr(tool, "parameters", None)
        if params_src is not None and not isinstance(params_src, Mapping):
            raise ToolRegistryError(f"도구 '{clean_name}'의 parameters는 JSON Schema 객체(dict)여야 합니다.")
        spec = ToolSpec(
            name=clean_name,
            description=str(tool.description or ""),
            risk_level=risk,
            handler=tool.handler,
            timeout_s=timeout_val,
            requires_approval=bool(tool.requires_approval),
            tags=tuple(str(t) for t in (tool.tags or ())),
            parameters=dict(params_src) if isinstance(params_src, Mapping) else {},
        )
        self._tools[clean_name] = spec
        return spec

    def tool(
        self,
        name: str,
        *,
        description: str = "",
        risk_level: str = RISK_READ_ONLY,
        timeout_s: float = 10.0,
        requires_approval: bool = False,
        tags: Iterable[str] = (),
        parameters: Mapping[str, Any] | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """데코레이터로 핸들러 함수를 도구로 등록한다."""

        def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.register(
                name=name,
                description=description or (fn.__doc__ or "").strip(),
                risk_level=risk_level,
                handler=fn,
                timeout_s=timeout_s,
                requires_approval=requires_approval,
                tags=tags,
                parameters=parameters,
            )
            return fn

        return _decorator

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(str(name or "").strip())

    def list_tools(self, *, include_disabled: bool = True) -> list[ToolSpec]:
        specs = list(self._tools.values())
        if not include_disabled:
            specs = [s for s in specs if s.name not in self._disabled]
        return specs

    def names(self, *, include_disabled: bool = True) -> list[str]:
        return [s.name for s in self.list_tools(include_disabled=include_disabled)]

    def set_disabled(self, names: Iterable[str]) -> None:
        self._disabled = {str(n).strip() for n in names if str(n).strip()}

    def disable(self, name: str) -> None:
        self._disabled.add(str(name or "").strip())

    def enable(self, name: str) -> None:
        self._disabled.discard(str(name or "").strip())

    def is_disabled(self, name: str) -> bool:
        return str(name or "").strip() in self._disabled

    def tool_schemas(self) -> list[dict[str, Any]]:
        """LLM tool-call 스키마용(활성 도구만). 실제 실행은 invoke()를 거친다."""
        schemas: list[dict[str, Any]] = []
        for spec in self.list_tools(include_disabled=False):
            params = dict(spec.parameters) if isinstance(spec.parameters, Mapping) else {}
            if not params:
                params = {"type": "object", "properties": {}}
            elif "type" not in params:
                params = {"type": "object", **params}
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": params,
                    },
                }
            )
        return schemas

    def invoke(
        self,
        name: str,
        args: Mapping[str, Any] | None = None,
        *,
        approval_queue: Any | None = None,
        origin: Mapping[str, Any] | None = None,
    ) -> ToolCallResult:
        """정책을 평가한 뒤 안전한 도구만 실행한다. 승인 필요 시 자동 실행하지 않는다."""
        started = time.perf_counter()
        tool_name = str(name or "").strip()
        spec = self._tools.get(tool_name)
        if spec is None:
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="not_found",
                error=f"등록되지 않은 도구입니다: {tool_name}",
                elapsed_ms=_elapsed_ms(started),
            )
        if tool_name in self._disabled:
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="disabled",
                risk_level=spec.risk_level,
                error=f"설정에서 비활성화된 도구입니다: {tool_name}",
                elapsed_ms=_elapsed_ms(started),
            )
        if args is not None and not isinstance(args, Mapping):
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="error",
                risk_level=spec.risk_level,
                error="도구 인자는 이름-값 매핑(dict)이어야 합니다.",
                elapsed_ms=_elapsed_ms(started),
            )
        kwargs = dict(args) if isinstance(args, Mapping) else {}

        decision = self.policy.evaluate(spec, kwargs)
        if decision.approval_required:
            summary = f"도구 '{tool_name}' 실행 승인 요청 — {decision.reason}"
            approval_id = ""
            if approval_queue is not None:
                try:
                    payload: dict[str, Any] = {
                        "tool": tool_name,
                        "args": kwargs,
                        "risk_level": decision.risk_level,
                        "reason": decision.reason,
                        "matched_rule": decision.matched_rule,
                    }
                    # v1.16.0: 어느 채팅(폰/PC)에서 요청했는지 origin을 함께 기록 → 승인 후 결과 회신.
                    clean_origin = sanitize_origin(origin)
                    if clean_origin:
                        payload["origin"] = clean_origin
                    action = approval_queue.enqueue("tool_call", summary, payload)
                    approval_id = str(getattr(action, "action_id", "") or "")
                except Exception as exc:  # noqa: BLE001 - 승인 큐 실패도 자동 실행으로 이어지면 안 됨
                    logger.warning("[도구] 승인 큐 등록 실패(%s): %s", tool_name, exc)
            logger.info("[도구] 승인 대기: %s (rule=%s)", tool_name, decision.matched_rule or decision.risk_level)
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="approval_required",
                risk_level=decision.risk_level,
                approval_required=True,
                approval_id=approval_id,
                approval_summary=summary,
                error=f"승인이 필요해 자동 실행하지 않았습니다: {decision.reason}",
                elapsed_ms=_elapsed_ms(started),
                meta={"matched_rule": decision.matched_rule, "enqueued": bool(approval_id)},
            )

        if spec.handler is None:
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="error",
                risk_level=spec.risk_level,
                error=f"도구 '{tool_name}'에 실행 핸들러가 등록되어 있지 않습니다.",
                elapsed_ms=_elapsed_ms(started),
            )

        try:
            output = _call_with_timeout(spec.handler, kwargs, spec.timeout_s)
        except TimeoutError as exc:
            logger.warning("[도구] 시간 초과: %s (%s초)", tool_name, spec.timeout_s)
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="timeout",
                risk_level=spec.risk_level,
                error=str(exc),
                elapsed_ms=_elapsed_ms(started),
            )
        except Exception as exc:  # noqa: BLE001 - 도구 예외로 대화가 죽지 않게 결과로 반환
            logger.warning("[도구] 실행 오류(%s): %s", tool_name, exc)
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="error",
                risk_level=spec.risk_level,
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=_elapsed_ms(started),
            )

        logger.info("[도구] 실행 완료: %s", tool_name)
        return ToolCallResult(
            tool=tool_name,
            ok=True,
            status="executed",
            output=output,
            risk_level=spec.risk_level,
            elapsed_ms=_elapsed_ms(started),
        )

    def run_approved(self, name: str, args: Mapping[str, Any] | None = None, *, approval_id: str = "") -> ToolCallResult:
        """사용자가 승인한 도구 호출을 실행한다(정책 게이트 통과 후 호출되는 경로)."""
        started = time.perf_counter()
        tool_name = str(name or "").strip()
        spec = self._tools.get(tool_name)
        if spec is None:
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="not_found",
                error=f"등록되지 않은 도구입니다: {tool_name}",
                elapsed_ms=_elapsed_ms(started),
            )
        if tool_name in self._disabled:
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="disabled",
                risk_level=spec.risk_level,
                error=f"설정에서 비활성화된 도구입니다: {tool_name}",
                elapsed_ms=_elapsed_ms(started),
            )
        if args is not None and not isinstance(args, Mapping):
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="error",
                risk_level=spec.risk_level,
                error="도구 인자는 이름-값 매핑(dict)이어야 합니다.",
                elapsed_ms=_elapsed_ms(started),
            )
        if spec.handler is None:
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="error",
                risk_level=spec.risk_level,
                error=f"도구 '{tool_name}'에 실행 핸들러가 등록되어 있지 않습니다.",
                elapsed_ms=_elapsed_ms(started),
            )
        kwargs = dict(args) if isinstance(args, Mapping) else {}
        try:
            output = _call_with_timeout(spec.handler, kwargs, spec.timeout_s)
        except TimeoutError as exc:
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="timeout",
                risk_level=spec.risk_level,
                error=str(exc),
                elapsed_ms=_elapsed_ms(started),
                meta={"approval_id": approval_id},
            )
        except Exception as exc:  # noqa: BLE001
            return ToolCallResult(
                tool=tool_name,
                ok=False,
                status="error",
                risk_level=spec.risk_level,
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=_elapsed_ms(started),
                meta={"approval_id": approval_id},
            )
        return ToolCallResult(
            tool=tool_name,
            ok=True,
            status="executed",
            output=output,
            risk_level=spec.risk_level,
            elapsed_ms=_elapsed_ms(started),
            meta={"approval_id": approval_id},
        )


def _stats_with_disks(provider: Any) -> Any:
    """v1.16.0: `system.stats` 출력에 디스크 저장공간(`disks`)을 함께 싣는다(읽기 전용)."""
    data = provider.get() if callable(getattr(provider, "get", None)) else {}
    out: dict[str, Any] = dict(data) if isinstance(data, Mapping) else {"value": data}
    if "disks" not in out:
        try:
            from aki_agent.system_stats import collect_disk_stats

            out["disks"] = collect_disk_stats()
        except Exception:  # noqa: BLE001 - 디스크 수집 실패는 다른 상태를 막지 않는다
            out["disks"] = []
    return out


def _tool_now(**_: Any) -> dict[str, str]:
    from aki_agent.brain import format_current_datetime_ko

    now = datetime.now().astimezone()
    return {"iso": now.isoformat(timespec="seconds"), "korean": format_current_datetime_ko(now)}


# v1.6.0: list_directory 읽기 전용 도구에서 추가로 차단할 민감 폴더 이름
_EXTRA_SENSITIVE_PARTS: frozenset[str] = frozenset(
    {".git", ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", "appdata", "secrets"}
)

DEFAULT_LIST_DIRECTORY_MAX_ENTRIES = 200
LIST_DIRECTORY_HARD_LIMIT = 500


class SafeDirectoryLister:
    """`file_access.allowed_roots` 안에서만 폴더 목록을 읽는 안전한 list_directory 핸들러.

    - 허용 루트 밖(절대경로 포함)·`..` 탈출·심볼릭 링크 탈출은 `PermissionError`로 차단한다.
    - 민감 파일/폴더 이름(`.env`, `token.json`, `*.key`, `*secret*`, `.git`, `.ssh` 등)은
      경로 접근을 차단하고 목록에서도 숨긴다.
    - 파일 내용은 읽지 않고 이름·종류·크기만 최대 상한 안에서 반환한다.
    """

    def __init__(
        self,
        file_cfg: Mapping[str, Any] | None,
        base_dir: str | Path,
        *,
        max_entries: int | None = None,
        tools_cfg: Mapping[str, Any] | None = None,
    ) -> None:
        from aki_agent.file_worker import DEFAULT_ALLOWED_ROOTS, is_sensitive_name

        self._is_sensitive_name = is_sensitive_name
        cfg = dict(file_cfg or {}) if isinstance(file_cfg, Mapping) else {}
        tools_data = dict(tools_cfg or {}) if isinstance(tools_cfg, Mapping) else {}
        self.base_dir = Path(base_dir).resolve()
        self.enabled = bool(cfg.get("enabled", True))
        # v1.16.0: tools.file_roots가 있으면 file.search/file.read/shell.read와 같은 허용 루트를 쓴다.
        # 없으면 file_access.allowed_roots, 그것도 없으면 사용자 홈(Path.home())을 기본으로 한다.
        raw_tools_roots = tools_data.get("file_roots")
        if isinstance(raw_tools_roots, (str, Path)):
            raw_tools_roots = [raw_tools_roots]
        if isinstance(raw_tools_roots, (list, tuple)) and any(str(r or "").strip() for r in raw_tools_roots):
            raw_roots: Any = list(raw_tools_roots)
        else:
            raw_roots = cfg.get("allowed_roots") or [str(Path.home())]
        if isinstance(raw_roots, str):
            raw_roots = [raw_roots]
        roots: list[Path] = []
        raw_list = [str(r or "").strip() for r in raw_roots] if isinstance(raw_roots, (list, tuple)) else []
        for s in raw_list:
            if not s:
                continue
            p = Path(os.path.expanduser(s))
            if not p.is_absolute():
                p = self.base_dir / p
            resolved = p.resolve(strict=False)
            if resolved == Path(resolved.anchor):  # 파일시스템/드라이브 루트 전체는 허용하지 않는다
                continue
            roots.append(resolved)
        # v1.16.0: 구버전 기본값 ["workspace"] 하나만 설정된 경우 사용자 홈(Desktop/Downloads/Documents 포함)을
        # 안전하게 함께 허용한다(목록 읽기 전용·민감 파일 숨김 유지). 상대경로는 roots[0]=workspace가 우선이다.
        if len(raw_list) == 1 and raw_list[0].casefold() == "workspace":
            try:
                home = Path(os.path.expanduser(str(Path.home()))).resolve(strict=False)
            except Exception:  # noqa: BLE001
                home = None
            if home is not None and home != Path(home.anchor) and home not in roots:
                roots.append(home)
        if not roots:
            fallback = (self.base_dir / "workspace").resolve(strict=False)
            if fallback != Path(fallback.anchor):
                roots.append(fallback)
        self.roots: list[Path] = roots
        raw_max = max_entries if max_entries is not None else cfg.get("max_list_entries", DEFAULT_LIST_DIRECTORY_MAX_ENTRIES)
        try:
            val = int(raw_max)
        except (TypeError, ValueError):
            val = DEFAULT_LIST_DIRECTORY_MAX_ENTRIES
        self.max_entries = max(1, min(LIST_DIRECTORY_HARD_LIMIT, val))

    def _relative_to_root(self, path: Path) -> Path | None:
        for root in self.roots:
            try:
                return path.relative_to(root)
            except ValueError:
                continue
        return None

    def _bad_part(self, part: str) -> bool:
        name = str(part or "").strip()
        if not name or name in ("/", "\\", "."):
            return False
        if name.casefold() in _EXTRA_SENSITIVE_PARTS:
            return True
        try:
            return bool(self._is_sensitive_name(name))
        except Exception:  # noqa: BLE001 - 실패 폐쇄
            return True

    def _sensitive_part(self, rel: Path) -> str:
        for part in rel.parts if rel.parts else ():
            if part in (".", ".."):
                continue
            if self._bad_part(part):
                return part
        return ""

    def list(self, path: str = "", **_: Any) -> dict[str, Any]:
        """허용 루트 안의 폴더 목록을 반환한다. 차단 시 PermissionError."""
        if not self.enabled:
            raise PermissionError("폴더 목록 기능이 비활성화되어 있어요(file_access.enabled=false).")
        if not self.roots:
            raise PermissionError("허용된 폴더가 설정되어 있지 않아 폴더 목록을 볼 수 없어요.")
        raw = str(path if path is not None else "").strip()
        if "\x00" in raw:
            raise PermissionError("올바르지 않은 경로예요.")
        if os.name != "nt" and "\\" in raw:
            raw = raw.replace("\\", "/")
        p = Path(os.path.expanduser(raw)) if raw else Path("")
        if raw:
            if any(part == ".." for part in p.parts):
                raise PermissionError(f"상위 폴더(..)로 빠져나가는 경로는 차단됩니다: {raw}")

        candidates: list[Path] = []
        if not raw:
            candidates.append(self.roots[0])
        elif p.is_absolute():
            candidates.append(p)
        else:
            root_name = self.roots[0].name.casefold()
            first_part = p.parts[0].casefold() if p.parts else ""
            if first_part == root_name:
                candidates.append(self.base_dir / p)
                candidates.append(self.roots[0] / p)
            else:
                candidates.append(self.roots[0] / p)
                candidates.append(self.base_dir / p)

        chosen: Path | None = None
        chosen_rel: Path | None = None
        sensitive_hit = ""
        for cand in candidates:
            resolved = cand.resolve(strict=False)
            rel = self._relative_to_root(resolved)
            if rel is None:
                continue
            bad = self._sensitive_part(rel)
            if bad:
                if not sensitive_hit:
                    sensitive_hit = bad
                continue
            if chosen is None:
                chosen = resolved
                chosen_rel = rel
            if resolved.exists():
                chosen = resolved
                chosen_rel = rel
                break
        if chosen is None or chosen_rel is None:
            if sensitive_hit:
                raise PermissionError(f"민감한 파일/폴더 경로는 차단됩니다: {sensitive_hit}")
            raise PermissionError(f"허용된 폴더(allowed_roots) 밖에는 접근할 수 없어요: {raw}")
        if not chosen.exists():
            raise FileNotFoundError(f"폴더를 찾지 못했어요: {raw or '.'}")
        if not chosen.is_dir():
            raise NotADirectoryError(f"폴더가 아니에요: {raw}")

        entries: list[dict[str, Any]] = []
        truncated = False
        try:
            children = sorted(chosen.iterdir(), key=lambda q: (not q.is_dir(), q.name.casefold()))
        except OSError as exc:
            raise PermissionError(f"폴더를 읽지 못했어요: {exc}") from exc
        for child in children:
            if self._bad_part(child.name):
                continue
            try:
                if child.is_symlink():
                    target_rel = self._relative_to_root(child.resolve(strict=False))
                    if target_rel is None or self._sensitive_part(target_rel):
                        continue
                is_dir = child.is_dir()
                size = 0 if is_dir else int(child.stat().st_size)
            except OSError:
                continue
            if len(entries) >= self.max_entries:
                truncated = True
                break
            entries.append({"name": child.name, "type": "dir" if is_dir else "file", "size": size})
        rel_text = chosen_rel.as_posix() if chosen_rel.parts else "."
        return {"path": rel_text or ".", "entries": entries, "count": len(entries), "truncated": truncated}


def build_default_tool_registry(
    *,
    stats_provider: Any | None = None,
    now_handler: Callable[[], Any] | None = None,
    ollama_lister: Callable[[], Any] | None = None,
    switch_model: Callable[..., Any] | None = None,
    directory_lister: Callable[..., Any] | None = None,
    disabled: Iterable[str] = (),
    policy: RiskPolicy | None = None,
) -> ToolRegistry:
    """기본 도구(읽기 전용 위주 + 로컬 쓰기 1개)를 등록한 ToolRegistry를 만든다."""
    registry = ToolRegistry(policy=policy, disabled=disabled)
    registry.register(
        name="time.now",
        description="현재 날짜·요일·시각을 반환합니다(읽기 전용).",
        risk_level=RISK_READ_ONLY,
        handler=(lambda **_: now_handler()) if now_handler is not None else _tool_now,
        timeout_s=2.0,
    )
    if stats_provider is not None:
        registry.register(
            name="system.stats",
            description=(
                "CPU·RAM·GPU·VRAM 사용량과 디스크 저장공간(disks: 드라이브별 전체·사용·남은 용량)을 "
                "읽습니다(읽기 전용, 시스템 변경 없음)."
            ),
            risk_level=RISK_READ_ONLY,
            handler=lambda **_: _stats_with_disks(stats_provider),
            timeout_s=6.0,
        )
    if ollama_lister is not None:
        registry.register(
            name="ollama.list_models",
            description="로컬 Ollama에 설치된 모델 목록을 읽습니다(읽기 전용).",
            risk_level=RISK_READ_ONLY,
            handler=lambda **_: ollama_lister(),
            timeout_s=6.0,
        )
    if switch_model is not None:
        registry.register(
            name="ollama.switch_model",
            description="설정의 Ollama 모델을 바꿔 저장합니다(로컬 쓰기, 12GB VRAM 경고 확인).",
            risk_level=RISK_LOCAL_WRITE,
            handler=lambda model=None, **_: switch_model(model),
            timeout_s=6.0,
            parameters={
                "type": "object",
                "properties": {"model": {"type": "string", "description": "바꿀 Ollama 모델 이름(예: qwen2.5:7b)"}},
                "required": ["model"],
            },
        )
    if directory_lister is not None:
        registry.register(
            name="list_directory",
            description=(
                "허용된 폴더(작업공간·사용자 홈 등) 안의 파일·폴더 이름 목록을 읽기 전용으로 보여줍니다. "
                "민감 파일·폴더와 경로 탈출(..)은 차단하며 파일 내용은 읽지 않습니다. "
                "바탕화면·다운로드·문서는 반드시 절대 경로(예: 사용자 홈 아래 Desktop)를 넘기세요."
            ),
            risk_level=RISK_READ_ONLY,
            handler=lambda path="", **_: directory_lister(path),
            timeout_s=5.0,
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "허용된 폴더 기준 상대 경로 또는 허용 폴더 안 절대 경로(예: 사용자 홈 Desktop 절대경로). 비우면 기본 폴더 목록.",
                    }
                },
                "required": [],
            },
        )
    return registry


def build_default_tool_registry_from_config(
    cfg: Mapping[str, Any] | None,
    *,
    base_dir: str | Path | None = None,
    directory_lister: Callable[..., Any] | None = None,
    **kwargs: Any,
) -> ToolRegistry:
    """`config.raw`의 `tools.disabled` 목록을 반영해 기본 레지스트리를 만든다.

    v1.6.0: `base_dir`가 주어지면 `file_access.allowed_roots` 기반 `list_directory` 도구를 자동 등록한다.
    """
    data = cfg if isinstance(cfg, Mapping) else {}
    tools_cfg = data.get("tools") if isinstance(data.get("tools"), Mapping) else {}
    raw_disabled = tools_cfg.get("disabled", []) if isinstance(tools_cfg, Mapping) else []
    disabled: list[str] = []
    if isinstance(raw_disabled, (list, tuple, set)):
        disabled = [str(n).strip() for n in raw_disabled if str(n).strip()]
    if directory_lister is None and base_dir is not None:
        try:
            file_cfg = data.get("file_access") if isinstance(data.get("file_access"), Mapping) else {}
            directory_lister = SafeDirectoryLister(file_cfg, base_dir, tools_cfg=tools_cfg).list
        except Exception:  # noqa: BLE001 - 목록 도구 생성 실패가 기본 도구를 막지 않는다
            directory_lister = None
    return build_default_tool_registry(
        disabled=disabled, directory_lister=directory_lister, **kwargs
    )
