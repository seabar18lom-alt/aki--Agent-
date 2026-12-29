"""aki-agent v1.3.0 — 도구 메타데이터 레지스트리(ToolRegistry) + 위험 정책(RiskPolicy).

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
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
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

        spec = ToolSpec(
            name=clean_name,
            description=str(tool.description or ""),
            risk_level=risk,
            handler=tool.handler,
            timeout_s=timeout_val,
            requires_approval=bool(tool.requires_approval),
            tags=tuple(str(t) for t in (tool.tags or ())),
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
        """LLM 도구 스키마용(활성 도구만). 실제 실행은 invoke()를 거친다."""
        schemas: list[dict[str, Any]] = []
        for spec in self.list_tools(include_disabled=False):
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": {"type": "object", "properties": {}},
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
                    action = approval_queue.enqueue(
                        "tool_call",
                        summary,
                        {
                            "tool": tool_name,
                            "args": kwargs,
                            "risk_level": decision.risk_level,
                            "reason": decision.reason,
                            "matched_rule": decision.matched_rule,
                        },
                    )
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
                meta={"matched_rule": decision.matched_rule},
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


def _tool_now() -> dict[str, str]:
    from aki_agent.brain import format_current_datetime_ko

    now = datetime.now().astimezone()
    return {"iso": now.isoformat(timespec="seconds"), "korean": format_current_datetime_ko(now)}


def build_default_tool_registry(
    *,
    stats_provider: Any | None = None,
    now_handler: Callable[[], Any] | None = None,
    ollama_lister: Callable[[], Any] | None = None,
    switch_model: Callable[..., Any] | None = None,
    disabled: Iterable[str] = (),
    policy: RiskPolicy | None = None,
) -> ToolRegistry:
    """기본 도구(읽기 전용 위주 + 로컬 쓰기 1개)를 등록한 ToolRegistry를 만든다."""
    registry = ToolRegistry(policy=policy, disabled=disabled)
    registry.register(
        name="time.now",
        description="현재 날짜·요일·시각을 반환합니다(읽기 전용).",
        risk_level=RISK_READ_ONLY,
        handler=now_handler or _tool_now,
        timeout_s=2.0,
    )
    if stats_provider is not None:
        registry.register(
            name="system.stats",
            description="CPU·RAM·GPU·VRAM 사용량을 읽습니다(읽기 전용, 시스템 변경 없음).",
            risk_level=RISK_READ_ONLY,
            handler=lambda: stats_provider.get(),
            timeout_s=6.0,
        )
    if ollama_lister is not None:
        registry.register(
            name="ollama.list_models",
            description="로컬 Ollama에 설치된 모델 목록을 읽습니다(읽기 전용).",
            risk_level=RISK_READ_ONLY,
            handler=lambda: ollama_lister(),
            timeout_s=6.0,
        )
    if switch_model is not None:
        registry.register(
            name="ollama.switch_model",
            description="설정의 Ollama 모델을 바꿔 저장합니다(로컬 쓰기, 12GB VRAM 경고 확인).",
            risk_level=RISK_LOCAL_WRITE,
            handler=lambda model: switch_model(model),
            timeout_s=6.0,
        )
    return registry


def build_default_tool_registry_from_config(
    cfg: Mapping[str, Any] | None,
    **kwargs: Any,
) -> ToolRegistry:
    """`config.raw`의 `tools.disabled` 목록을 반영해 기본 레지스트리를 만든다."""
    data = cfg if isinstance(cfg, Mapping) else {}
    tools_cfg = data.get("tools") if isinstance(data.get("tools"), Mapping) else {}
    raw_disabled = tools_cfg.get("disabled", []) if isinstance(tools_cfg, Mapping) else []
    disabled: list[str] = []
    if isinstance(raw_disabled, (list, tuple, set)):
        disabled = [str(n).strip() for n in raw_disabled if str(n).strip()]
    return build_default_tool_registry(disabled=disabled, **kwargs)
