"""aki-agent v1.5.0 — Pilot 1: Skydive 기반 안전 화면 제어 엔진 (`pilot_loop.py`).

무엇
- 활성 창의 접근성 요소 목록(`AX`)을 읽고, 이름/참조(ref)로 요소를 찾아 클릭·입력·단축키·스크롤·
  드래그를 수행하는 **제한된 안전 화면 제어 루프**다.
- 주 제어 경로는 기존 `SkydiveClient`(`AX`·`mouse`·`keyboard`)이고, 테스트·시뮬레이션을 위해
  `PilotDriver` 프로토콜로 분리되어 있다(Skydive 미연결 시에도 가짜 드라이버로 검증 가능).
- 오픈울트론 원본 코드는 복사하지 않고, `v1.3.0`의 `RiskPolicy`/`ToolSpec`과 `ApprovalQueue`,
  `v1.4.0`의 `AppearanceBridge`를 그대로 재사용한 자체 클린 구현이다.

안전 가드 (전부 필수 · 실패 폐쇄)
1. **최대 스텝/화면 상한** — 기본 `max_steps=8`(설정 가능). 초과 시 실행하지 않고 `stopped(max_steps)`.
2. **유휴 타임아웃** — 기본 `idle_timeout_sec=300`(5분). 마지막 활동 후 초과 시 `stopped(idle_timeout)`.
3. **긴급 정지(Kill Switch)** — `Esc` 두 번(기본 1초 안) 또는 사용자 마우스 이동 누적 `>= 40px`
   감지 시 즉시 중단. `KillSwitch`(이벤트 주입 가능) / Windows `GetAsyncKeyState`·`GetCursorPos`
   폴링(`WindowsInputKillSwitch`) / `emergency_stop()` 수동 정지.
4. **비밀번호·민감 필드 차단(실패 폐쇄)** — 요소의 이름·역할·타입·라벨·힌트·값 등이 `password`,
   `비밀번호`, `패스워드`, `pin`, `cvc`, `card`, `otp`, `주민번호`, `api_key`, `secret` 등이거나
   `is_password=True`이면 클릭·입력 **무조건 차단**(승인으로도 해제되지 않음). 대상 미확인·화면
   미확인 입력도 차단한다.
5. **RiskPolicy 승인 게이트** — 위험 버튼(삭제/전송/결제/구매/송금/종료/제출/보내기/delete/pay/
   send/submit/uninstall 등), 위험 단축키(`Ctrl+W`, `Alt+F4`, `Shift+Del`, `Delete`, `Ctrl+Q` 등),
   `Enter` 제출(및 줄바꿈 텍스트 입력)은 자동 실행하지 않고 `approval_required=True`로 멈춘 뒤
   `ApprovalQueue`에 `pilot_action` 대기 항목을 만든다. 사용자가 승인(`approve`)한 뒤
   `execute_approved(action_id)`로만 실행된다.

연동
- `AppearanceBridge`: 실행 시작 시 `base="working"`, 종료·중단 시 `base="idle"` 자동 발신.
- 선택적 UIA/OCR 보조 어댑터: `aki_agent.pilot_adapters` (미설치·Linux는 조용히 비활성).
- 원격 우체통 `pilot.status`(읽기 전용)는 `job_watcher.py`에서 제공하고, 트레이/HUD는 `state`
  (`대기 / 실행 중 / 승인 대기 / 중단됨`)와 `긴급 정지`를 표시한다.
"""

from __future__ import annotations

import json
import logging
import math
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from aki_agent.pilot_adapters import (
    NullOcrAdapter,
    NullUiaAdapter,
    OcrAdapter,
    UiaAdapter,
    element_name_search,
)
from aki_agent.tool_registry import (
    DEFAULT_RESTRICTED_PATTERNS,
    RISK_HIGH_RISK,
    RISK_LOCAL_WRITE,
    PolicyDecision,
    RiskPolicy,
    ToolSpec,
)

logger = logging.getLogger("aki_agent.pilot_loop")

# ---------------------------------------------------------------------------
# 기본값·상태 상수
# ---------------------------------------------------------------------------

DEFAULT_MAX_STEPS = 8
MAX_STEPS_LIMIT = 20
DEFAULT_IDLE_TIMEOUT_SEC = 300.0
DEFAULT_ESC_DOUBLE_WINDOW_SEC = 1.0
DEFAULT_MOUSE_MOVE_THRESHOLD_PX = 40.0
DEFAULT_MAX_ELEMENTS = 60
DEFAULT_MAX_WAIT_SEC = 10.0

PILOT_STATE_IDLE = "idle"
PILOT_STATE_RUNNING = "running"
PILOT_STATE_APPROVAL_PENDING = "approval_pending"
PILOT_STATE_STOPPED = "stopped"

PILOT_STATE_LABELS_KO: dict[str, str] = {
    PILOT_STATE_IDLE: "대기",
    PILOT_STATE_RUNNING: "실행 중",
    PILOT_STATE_APPROVAL_PENDING: "승인 대기",
    PILOT_STATE_STOPPED: "중단됨",
}

RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_APPROVAL_REQUIRED = "approval_required"
RUN_STATUS_STOPPED = "stopped"
RUN_STATUS_BLOCKED = "blocked"
RUN_STATUS_FAILED = "failed"

STEP_STATUS_EXECUTED = "executed"
STEP_STATUS_APPROVAL_REQUIRED = "approval_required"
STEP_STATUS_BLOCKED = "blocked"
STEP_STATUS_FAILED = "failed"
STEP_STATUS_DONE = "done"
STEP_STATUS_ABORTED = "aborted"

SUPPORTED_PILOT_ACTIONS: frozenset[str] = frozenset(
    {
        "click",
        "double_click",
        "type",
        "hotkey",
        "scroll",
        "drag",
        "wait",
        "done",
        "abort",
    }
)

_ACTION_ALIASES: dict[str, str] = {
    "click": "click",
    "left_click": "click",
    "double_click": "double_click",
    "doubleclick": "double_click",
    "type": "type",
    "input": "type",
    "write": "type",
    "hotkey": "hotkey",
    "press": "hotkey",
    "keypress": "hotkey",
    "shortcut": "hotkey",
    "scroll": "scroll",
    "drag": "drag",
    "wait": "wait",
    "sleep": "wait",
    "done": "done",
    "finish": "done",
    "abort": "abort",
    "stop": "abort",
}

STOP_REASON_KILL_ESC = "kill_switch_esc"
STOP_REASON_KILL_MOUSE = "kill_switch_mouse"
STOP_REASON_MANUAL = "manual_stop"
STOP_REASON_IDLE_TIMEOUT = "idle_timeout"
STOP_REASON_MAX_STEPS = "max_steps"
STOP_REASON_APPROVAL = "approval_required"
STOP_REASON_SENSITIVE_FIELD = "sensitive_field"
STOP_REASON_SKYDRIVE_UNAVAILABLE = "skydive_unavailable"
STOP_REASON_DRIVER_ERROR = "driver_error"
STOP_REASON_DISABLED = "disabled"
STOP_REASON_DONE = "done"
STOP_REASON_ABORT = "abort"
STOP_REASON_ALREADY_RUNNING = "already_running"

_GUARD_STOP_REASONS: frozenset[str] = frozenset(
    {
        STOP_REASON_KILL_ESC,
        STOP_REASON_KILL_MOUSE,
        STOP_REASON_MANUAL,
        STOP_REASON_IDLE_TIMEOUT,
        STOP_REASON_MAX_STEPS,
    }
)


# ---------------------------------------------------------------------------
# 유틸
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _redact(text: Any) -> str:
    try:
        from aki_agent.remote_task import redact_sensitive_text

        return redact_sensitive_text(text)
    except Exception:  # noqa: BLE001
        return str(text or "")


def _redact_obj(obj: Any) -> Any:
    try:
        from aki_agent.remote_task import redact_sensitive_obj

        return redact_sensitive_obj(obj)
    except Exception:  # noqa: BLE001
        return obj


def _truncate(text: Any, limit: int = 240) -> str:
    s = str(text or "").strip()
    if limit <= 0 or len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


def clamp_pilot_max_steps(value: Any, default: int = DEFAULT_MAX_STEPS) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = int(default)
    return max(1, min(MAX_STEPS_LIMIT, parsed))


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    if isinstance(value, bool):
        return float(default)
    try:
        num = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(num):
        return float(default)
    return max(low, min(high, num))


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    if isinstance(value, bool):
        return int(default)
    try:
        num = int(value)
    except (TypeError, ValueError):
        return int(default)
    return max(low, min(high, num))


# ---------------------------------------------------------------------------
# 민감 필드 패턴 (실패 폐쇄)
# ---------------------------------------------------------------------------

# 주의: 식별자(user_password, userPin, card_number, apiKey)는 잡되 spinner/shipping/discard 같은
# 일반 단어는 오탐하지 않도록 경계는 '_'를 경계로 인정하는 [A-Za-z0-9] 기준을 쓴다.
_SENSITIVE_ASCII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("password", re.compile(r"(?:password|passwd|passcode|pwd)", re.IGNORECASE)),
    ("pin", re.compile(r"(?<![A-Za-z0-9])pin(?![A-Za-z0-9])", re.IGNORECASE)),
    ("cvc", re.compile(r"(?:cvc|cvv)", re.IGNORECASE)),
    (
        "card",
        re.compile(
            r"(?<![A-Za-z0-9])(?:card(?:\s*(?:number|no|num))?|credit\s*card|debit\s*card)(?![A-Za-z0-9])",
            re.IGNORECASE,
        ),
    ),
    ("otp", re.compile(r"(?:otp)", re.IGNORECASE)),
    (
        "secret",
        re.compile(r"(?:api[_\- ]?key|apikey|secret|access[_\- ]?token|private[_\- ]?key)", re.IGNORECASE),
    ),
    (
        "resident",
        re.compile(r"(?<![A-Za-z0-9])(?:ssn|resident\s*(?:registration)?\s*(?:number|no))(?![A-Za-z0-9])", re.IGNORECASE),
    ),
)

_SENSITIVE_KO_PATTERN = re.compile(
    r"비밀\s*번호|패스\s*워드|비번|주민\s*(?:등록\s*)?번호|카드|인증\s*(?:번호|코드)|보안\s*코드"
    r"|일회용\s*비밀번호|핀\s*번호|신용\s*카드"
)

_SENSITIVE_FIELDS: tuple[str, ...] = (
    "name",
    "role",
    "label",
    "hint",
    "type",
    "placeholder",
    "description",
    "automation_id",
    "value",
)


def sensitive_match(text: Any) -> str:
    """문자열이 민감 필드 패턴에 걸리면 매칭 이름을, 아니면 빈 문자열을 돌려준다."""
    s = str(text or "")
    if not s.strip():
        return ""
    ko = _SENSITIVE_KO_PATTERN.search(s)
    if ko:
        return f"ko:{ko.group(0)}"
    for name, pat in _SENSITIVE_ASCII_PATTERNS:
        if pat.search(s):
            return f"ascii:{name}"
    return ""


def is_sensitive_text(text: Any) -> bool:
    return bool(sensitive_match(text))


# ---------------------------------------------------------------------------
# 위험 단축키 분류
# ---------------------------------------------------------------------------

_MODIFIER_ALIASES: dict[str, str] = {
    "CTRL": "CTRL",
    "CONTROL": "CTRL",
    "CTL": "CTRL",
    "SHIFT": "SHIFT",
    "ALT": "ALT",
    "OPTION": "ALT",
    "WIN": "WIN",
    "WINDOWS": "WIN",
    "META": "WIN",
    "SUPER": "WIN",
    "CMD": "WIN",
    "COMMAND": "WIN",
}

_KEY_ALIASES: dict[str, str] = {
    "DEL": "DELETE",
    "ESC": "ESCAPE",
    "RETURN": "ENTER",
    "RET": "ENTER",
    "SPACE": "SPACE",
    "BACKSPACE": "BACKSPACE",
    "BKSP": "BACKSPACE",
}


def normalize_keys(keys: Any) -> list[str]:
    """단축키 문자열/목록을 대문자 표준 키 목록으로 정규화한다(Ctrl/Control→CTRL, Del→DELETE)."""
    parts: list[str] = []
    if isinstance(keys, str):
        parts = [p for p in re.split(r"[+\s,]+", keys) if p.strip()]
    elif isinstance(keys, (list, tuple, set)):
        for item in keys:
            if isinstance(item, str) and item.strip():
                # "Ctrl+W" 같은 합쳐진 문자열도 허용
                parts.extend(p for p in re.split(r"[+\s,]+", item.strip()) if p.strip())
    normalized: list[str] = []
    for raw in parts:
        up = raw.strip().upper()
        if not up:
            continue
        norm = _MODIFIER_ALIASES.get(up) or _KEY_ALIASES.get(up) or up
        normalized.append(norm)
    return normalized


def classify_hotkey(keys: Any) -> tuple[bool, str]:
    """위험 단축키·Enter 제출을 분류한다. 반환: (위험 여부, 사유 코드)."""
    norm = normalize_keys(keys)
    if not norm:
        return False, ""
    key_set = set(norm)
    if "ENTER" in key_set:
        return True, "enter_submit"
    if key_set & {"DELETE"}:
        return True, "delete_key"
    if (
        ("ALT" in key_set and "F4" in key_set)
        or {"CTRL", "W"} <= key_set
        or {"CTRL", "SHIFT", "W"} <= key_set
        or ("CTRL" in key_set and "F4" in key_set)
        or {"CTRL", "Q"} <= key_set
        or {"CTRL", "ALT", "DELETE"} <= key_set
        or {"CTRL", "SHIFT", "ESCAPE"} <= key_set
    ):
        return True, "close_or_quit_hotkey"
    return False, ""


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class PilotConfig:
    enabled: bool = True
    max_steps: int = DEFAULT_MAX_STEPS
    idle_timeout_sec: float = DEFAULT_IDLE_TIMEOUT_SEC
    esc_double_window_sec: float = DEFAULT_ESC_DOUBLE_WINDOW_SEC
    mouse_move_threshold_px: float = DEFAULT_MOUSE_MOVE_THRESHOLD_PX
    max_elements: int = DEFAULT_MAX_ELEMENTS
    max_wait_sec: float = DEFAULT_MAX_WAIT_SEC
    ocr_enabled: bool = False
    uia_enabled: bool = True

    def __post_init__(self) -> None:
        self.enabled = bool(self.enabled)
        self.max_steps = clamp_pilot_max_steps(self.max_steps, DEFAULT_MAX_STEPS)
        self.idle_timeout_sec = _clamp_float(self.idle_timeout_sec, DEFAULT_IDLE_TIMEOUT_SEC, 1.0, 3600.0)
        self.esc_double_window_sec = _clamp_float(self.esc_double_window_sec, DEFAULT_ESC_DOUBLE_WINDOW_SEC, 0.1, 5.0)
        self.mouse_move_threshold_px = _clamp_float(
            self.mouse_move_threshold_px, DEFAULT_MOUSE_MOVE_THRESHOLD_PX, 5.0, 500.0
        )
        self.max_elements = _clamp_int(self.max_elements, DEFAULT_MAX_ELEMENTS, 5, 200)
        self.max_wait_sec = _clamp_float(self.max_wait_sec, DEFAULT_MAX_WAIT_SEC, 0.0, 30.0)
        self.ocr_enabled = bool(self.ocr_enabled)
        self.uia_enabled = bool(self.uia_enabled)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "PilotConfig":
        d = data if isinstance(data, Mapping) else {}
        return cls(
            enabled=bool(d.get("enabled", True)),
            max_steps=d.get("max_steps", DEFAULT_MAX_STEPS) if d.get("max_steps") is not None else DEFAULT_MAX_STEPS,
            idle_timeout_sec=(
                d.get("idle_timeout_sec", DEFAULT_IDLE_TIMEOUT_SEC)
                if d.get("idle_timeout_sec") is not None
                else DEFAULT_IDLE_TIMEOUT_SEC
            ),
            esc_double_window_sec=(
                d.get("esc_double_window_sec", DEFAULT_ESC_DOUBLE_WINDOW_SEC)
                if d.get("esc_double_window_sec") is not None
                else DEFAULT_ESC_DOUBLE_WINDOW_SEC
            ),
            mouse_move_threshold_px=(
                d.get("mouse_move_threshold_px", DEFAULT_MOUSE_MOVE_THRESHOLD_PX)
                if d.get("mouse_move_threshold_px") is not None
                else DEFAULT_MOUSE_MOVE_THRESHOLD_PX
            ),
            max_elements=(
                d.get("max_elements", DEFAULT_MAX_ELEMENTS) if d.get("max_elements") is not None else DEFAULT_MAX_ELEMENTS
            ),
            max_wait_sec=(
                d.get("max_wait_sec", DEFAULT_MAX_WAIT_SEC) if d.get("max_wait_sec") is not None else DEFAULT_MAX_WAIT_SEC
            ),
            ocr_enabled=bool(d.get("ocr_enabled", False)),
            uia_enabled=bool(d.get("uia_enabled", True)),
        )

    @classmethod
    def from_agent(cls, cfg: Any) -> "PilotConfig":
        raw = getattr(cfg, "raw", None)
        data = raw.get("pilot") if isinstance(raw, Mapping) else None
        return cls.from_dict(data if isinstance(data, Mapping) else None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "max_steps": self.max_steps,
            "idle_timeout_sec": self.idle_timeout_sec,
            "esc_double_window_sec": self.esc_double_window_sec,
            "mouse_move_threshold_px": self.mouse_move_threshold_px,
            "max_elements": self.max_elements,
            "max_wait_sec": self.max_wait_sec,
            "ocr_enabled": self.ocr_enabled,
            "uia_enabled": self.uia_enabled,
        }


# ---------------------------------------------------------------------------
# 화면/요소/명령/결과 데이터 구조
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class PilotElement:
    ref: str = ""
    role: str = ""
    name: str = ""
    value: str = ""
    label: str = ""
    hint: str = ""
    type: str = ""
    placeholder: str = ""
    description: str = ""
    automation_id: str = ""
    is_password: bool = False
    focused: bool = False
    rect: tuple[int, int, int, int] | None = None  # (x, y, width, height)
    source: str = "ax"

    def display(self) -> str:
        ref = f"#{self.ref} " if self.ref else ""
        role = f"{self.role} " if self.role else ""
        name = f'"{_truncate(self.name, 48)}"' if self.name else "(이름 없음)"
        return f"{ref}{role}{name}".strip()

    def haystack(self) -> str:
        parts = [
            self.name,
            self.role,
            self.label,
            self.hint,
            self.type,
            self.placeholder,
            self.description,
            self.automation_id,
        ]
        return " ".join(str(p) for p in parts if str(p or "").strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "role": self.role,
            "name": self.name,
            "label": self.label,
            "hint": self.hint,
            "is_password": self.is_password,
            "rect": list(self.rect) if self.rect else None,
            "source": self.source,
        }


@dataclass(slots=True)
class PilotScreen:
    monitor: int = 1
    title: str = ""
    process: str = ""
    elements: list[PilotElement] = field(default_factory=list)
    captured_at: float = 0.0
    raw_excerpt: str = ""
    width: int = 0
    height: int = 0
    # AX를 실제로 읽었는지(파싱 성공 여부와 무관하게 응답을 받았으면 True)
    verified: bool = False

    @property
    def sensitive_elements(self) -> list[PilotElement]:
        out: list[PilotElement] = []
        for el in self.elements:
            if is_sensitive_element(el)[0]:
                out.append(el)
        return out

    @property
    def has_sensitive_field(self) -> bool:
        return bool(self.sensitive_elements)

    def to_dict(self) -> dict[str, Any]:
        return {
            "monitor": self.monitor,
            "title": _truncate(self.title, 120),
            "process": self.process,
            "verified": self.verified,
            "element_count": len(self.elements),
            "has_sensitive_field": self.has_sensitive_field,
            "elements": [el.to_dict() for el in self.elements[:40]],
        }


def is_sensitive_element(element: Any) -> tuple[bool, str]:
    """요소가 비밀번호/민감 필드인지 판정한다(실패 폐쇄: 하나라도 걸리면 True)."""
    if element is None:
        return False, ""
    if bool(getattr(element, "is_password", False)):
        return True, "is_password"
    for field_name in _SENSITIVE_FIELDS:
        value = getattr(element, field_name, "")
        hit = sensitive_match(value)
        if hit:
            return True, f"{field_name}:{hit}"
    return False, ""


def rect_contains(rect: tuple[int, int, int, int] | None, x: float, y: float) -> bool:
    if not rect or len(rect) != 4:
        return False
    rx, ry, rw, rh = rect
    try:
        return float(rx) <= float(x) <= float(rx) + float(rw) and float(ry) <= float(y) <= float(ry) + float(rh)
    except (TypeError, ValueError):
        return False


@dataclass(slots=True)
class PilotCommand:
    action: str = ""
    target: str = ""
    x: float | None = None
    y: float | None = None
    text: str = ""
    keys: tuple[str, ...] = ()
    button: str = "left"
    double: bool = False
    scroll_x: int = 0
    scroll_y: int = 0
    path: tuple[tuple[float, float], ...] = ()
    wait_sec: float = 0.0
    reason: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | "PilotCommand" | str) -> "PilotCommand":
        if isinstance(data, PilotCommand):
            return data
        if isinstance(data, str):
            parsed = parse_pilot_commands(data)
            if parsed:
                return parsed[0]
            return cls(action="abort", reason="빈 명령")
        if not isinstance(data, Mapping):
            return cls(action="", reason="잘못된 명령 형식")
        raw_action = str(data.get("action") or data.get("type") or "").strip().lower()
        action = _ACTION_ALIASES.get(raw_action, raw_action)
        target = str(
            data.get("target") or data.get("element") or data.get("ref") or data.get("name") or ""
        ).strip()
        if action == "double_click":
            double = True
        else:
            double = bool(data.get("double", False))
        text = data.get("text")
        text_str = "" if text is None else str(text)
        if bool(data.get("press_enter", data.get("enter", False))):
            text_str += "\n"
        keys_raw = data.get("keys", data.get("hotkey", ()))
        keys = tuple(normalize_keys(keys_raw))
        path_raw = data.get("path") or ()
        path: list[tuple[float, float]] = []
        if isinstance(path_raw, (list, tuple)):
            for p in path_raw:
                try:
                    if isinstance(p, Mapping):
                        path.append((float(p.get("x", 0)), float(p.get("y", 0))))
                    elif isinstance(p, (list, tuple)) and len(p) >= 2:
                        path.append((float(p[0]), float(p[1])))
                except (TypeError, ValueError):
                    continue
        wait_raw = data.get("wait_sec", data.get("seconds", data.get("sec", 0.0)))
        try:
            wait_sec = float(wait_raw or 0.0)
        except (TypeError, ValueError):
            wait_sec = 0.0
        x_val = _maybe_float(data.get("x"))
        y_val = _maybe_float(data.get("y"))
        button = str(data.get("button") or "left").strip().lower()
        if button not in ("left", "right", "middle"):
            button = "left"
        try:
            scroll_x = int(data.get("scroll_x", data.get("dx", 0)) or 0)
            scroll_y = int(data.get("scroll_y", data.get("dy", 0)) or 0)
        except (TypeError, ValueError):
            scroll_x, scroll_y = 0, 0
        return cls(
            action=action,
            target=target,
            x=x_val,
            y=y_val,
            text=text_str,
            keys=keys,
            button=button,
            double=double,
            scroll_x=scroll_x,
            scroll_y=scroll_y,
            path=tuple(path),
            wait_sec=wait_sec,
            reason=str(data.get("reason") or "").strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "action": self.action,
            "target": self.target,
            "text": self.text,
            "keys": list(self.keys),
            "button": self.button,
            "double": self.double,
            "scroll_x": self.scroll_x,
            "scroll_y": self.scroll_y,
            "path": [list(p) for p in self.path],
            "wait_sec": self.wait_sec,
            "reason": _redact(self.reason),
        }
        if self.x is not None:
            out["x"] = self.x
        if self.y is not None:
            out["y"] = self.y
        return out

    def summary(self) -> str:
        act = self.action or "?"
        if act in ("click", "double_click", "scroll"):
            if self.target:
                return f"{act} '{_truncate(self.target, 40)}'"
            return f"{act} ({self.x}, {self.y})"
        if act == "type":
            where = f" → '{_truncate(self.target, 30)}'" if self.target else ""
            return f"type {_truncate(_redact(self.text), 40)!r}{where}"
        if act == "hotkey":
            return f"hotkey {'+'.join(self.keys)}"
        if act == "drag":
            return f"drag {len(self.path)}점"
        if act == "wait":
            return f"wait {self.wait_sec:g}s"
        return act


def _maybe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


@dataclass(slots=True)
class PilotStepResult:
    step: int
    action: str
    status: str = STEP_STATUS_EXECUTED
    ok: bool = False
    executed: bool = False
    approval_required: bool = False
    approval_id: str = ""
    blocked_reason: str = ""
    detail: str = ""
    target: str = ""
    matched_rule: str = ""
    risk_level: str = ""
    elapsed_ms: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "action": self.action,
            "status": self.status,
            "ok": self.ok,
            "executed": self.executed,
            "approval_required": self.approval_required,
            "approval_id": self.approval_id,
            "blocked_reason": self.blocked_reason,
            "detail": _truncate(_redact(self.detail), 300),
            "target": self.target,
            "matched_rule": self.matched_rule,
            "risk_level": self.risk_level,
            "elapsed_ms": self.elapsed_ms,
            "meta": _redact_obj(self.meta),
        }


@dataclass(slots=True)
class PilotRunResult:
    status: str
    stop_reason: str
    message: str
    steps_executed: int = 0
    steps_attempted: int = 0
    trace: list[PilotStepResult] = field(default_factory=list)
    approval_required: bool = False
    approval_id: str = ""
    max_steps: int = DEFAULT_MAX_STEPS
    started_at: str = ""
    finished_at: str = ""
    error: str = ""

    @property
    def stopped(self) -> bool:
        return self.status in (RUN_STATUS_STOPPED, RUN_STATUS_BLOCKED, RUN_STATUS_FAILED)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "stop_reason": self.stop_reason,
            "message": _truncate(_redact(self.message), 400),
            "steps_executed": self.steps_executed,
            "steps_attempted": self.steps_attempted,
            "approval_required": self.approval_required,
            "approval_id": self.approval_id,
            "max_steps": self.max_steps,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": _truncate(_redact(self.error), 300),
            "trace": [s.to_dict() for s in self.trace],
        }


# ---------------------------------------------------------------------------
# Skydive AX 텍스트 파서 (HCU 트리 형식 + JSON 레코드 형식 지원)
# ---------------------------------------------------------------------------

_REF_RE = re.compile(r"\[ref=[\"']?([rwal]\d+)[\"']?\]", re.IGNORECASE)
_TREE_WINDOW_RE = re.compile(r"^\s*(?:window|application)\s*[:=]\s*\"((?:[^\"\\]|\\.)*)\"", re.IGNORECASE)
_PASSWORD_FLAG_RE = re.compile(
    r"(?:is[_\-]?password|password)\s*[:=]\s*(?:true|1|yes)|<password>|role\s*[:=]\s*password",
    re.IGNORECASE,
)
_BOUNDS_RE = re.compile(
    r"(?:bounds|rect|rectangle)\s*[:=]\s*\[?\s*(-?\d+)[,\s]+(-?\d+)[,\s]+(\d+)[,\s]+(\d+)",
    re.IGNORECASE,
)
_DIFF_PREFIX_RE = re.compile(r"^(?:[-•*+>]|<(?:changed|added|removed|same)>)\s*", re.IGNORECASE)


def _unescape_quoted(text: str) -> str:
    return text.replace('\\"', '"').replace("\\\\", "\\")


def parse_ax_window_title(text: Any) -> str:
    """AX 텍스트에서 `window: "제목" [ref=w1]` 같은 창 제목을 뽑는다(없으면 빈 문자열)."""
    for line in str(text or "").splitlines():
        m = _TREE_WINDOW_RE.search(line)
        if m:
            return _unescape_quoted(m.group(1))[:200]
    return ""


def _element_from_mapping(d: Mapping[str, Any], index: int) -> PilotElement | None:
    role = str(d.get("role") or d.get("control_type") or d.get("controlType") or d.get("type") or "").strip()
    name = str(d.get("name") or d.get("title") or d.get("label") or d.get("text") or "").strip()
    ref = str(d.get("ref") or d.get("id") or d.get("element_id") or f"j{index}").strip()
    if not role and not name:
        return None
    is_password = bool(
        d.get("is_password")
        or d.get("isPassword")
        or d.get("password")
        or str(d.get("type") or "").lower() == "password"
        or "password" in role.lower()
    )
    rect: tuple[int, int, int, int] | None = None
    bounds = d.get("bounds") if d.get("bounds") is not None else d.get("rect", d.get("rectangle"))
    try:
        if isinstance(bounds, Mapping):
            if all(k in bounds for k in ("x", "y", "width", "height")):
                rect = (int(bounds["x"]), int(bounds["y"]), int(bounds["width"]), int(bounds["height"]))
        elif isinstance(bounds, (list, tuple)) and len(bounds) >= 4:
            rect = (int(bounds[0]), int(bounds[1]), int(bounds[2]), int(bounds[3]))
    except (TypeError, ValueError):
        rect = None
    return PilotElement(
        ref=ref,
        role=role[:40],
        name=name[:200],
        value=str(d.get("value") or "")[:200],
        label=str(d.get("label") or "")[:200],
        hint=str(d.get("hint") or d.get("help") or d.get("description") or d.get("help_text") or "")[:200],
        type=str(d.get("type") or "")[:40],
        placeholder=str(d.get("placeholder") or "")[:120],
        description=str(d.get("description") or "")[:200],
        automation_id=str(d.get("automation_id") or d.get("automationId") or "")[:80],
        is_password=is_password,
        focused=bool(d.get("focused") or d.get("isFocused") or d.get("has_focus")),
        rect=rect,
        source="json",
    )


def _walk_json_elements(node: Any, out: list[PilotElement], depth: int = 0) -> None:
    if depth > 8 or len(out) >= 400:
        return
    if isinstance(node, Mapping):
        el = _element_from_mapping(node, len(out) + 1)
        if el is not None and (str(node.get("role") or node.get("control_type") or node.get("controlType") or "") or node.get("ref")):
            out.append(el)
        for key in ("elements", "children", "nodes", "tree", "matches"):
            if isinstance(node.get(key), (list, tuple)):
                for child in node[key]:
                    _walk_json_elements(child, out, depth + 1)
    elif isinstance(node, (list, tuple)):
        for child in node:
            _walk_json_elements(child, out, depth + 1)


def parse_ax_elements(text: Any, *, max_elements: int = DEFAULT_MAX_ELEMENTS) -> list[PilotElement]:
    """Skydive AX 응답 텍스트에서 요소 목록을 파싱한다.

    지원 형식:
    - HCU 트리 텍스트: ` - textbox "Search settings" [ref=r15]`, `window: "제목" [ref=w1]`
      (선행 `-`, `<changed>`, 상태 표기, `isPassword=true` 플래그, `bounds=[x,y,w,h]` 허용)
    - JSON 레코드: `{"elements": [{"ref":"r41","role":"button","name":"...","bounds":[...]}]}`
    파싱하지 못한 줄은 조용히 건너뛴다(실패 폐쇄 원칙은 엔진이 담당).
    """
    raw_text = str(text or "").strip()
    if not raw_text:
        return []
    limit = _clamp_int(max_elements, DEFAULT_MAX_ELEMENTS, 5, 200)

    # 1) JSON 레코드 형식 시도
    if raw_text.startswith("{") or raw_text.startswith("["):
        try:
            data = json.loads(raw_text)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, (dict, list)):
            found: list[PilotElement] = []
            _walk_json_elements(data, found)
            if found:
                return found[:limit]

    # 2) HCU 트리 텍스트
    elements: list[PilotElement] = []
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("{"):
            continue
        m_ref = _REF_RE.search(line)
        if not m_ref:
            continue
        ref = m_ref.group(1).strip()
        if ref[:1].lower() in ("w", "a", "l"):
            continue  # 창/앱/레이아웃 참조는 요소가 아니다
        prefix = _DIFF_PREFIX_RE.sub("", line[: m_ref.start()].strip()).strip()
        suffix = line[m_ref.end() :].strip()
        prefix = re.sub(r"^[:\-|]\s*", "", prefix).strip()
        if not prefix:
            continue

        name = ""
        value = ""
        qmatch = re.search(r'"((?:[^"\\]|\\.)*)"', prefix)
        if qmatch:
            name = _unescape_quoted(qmatch.group(1))
            role = prefix[: qmatch.start()].strip().rstrip(":=").strip()
            after = prefix[qmatch.end() :].strip()
            vmatch = re.match(r'^=\s*"((?:[^"\\]|\\.)*)"', after)
            if vmatch:
                value = _unescape_quoted(vmatch.group(1))
        else:
            role = prefix
        if not value:
            # HCU diff/관찰 출력은 값이 [ref=...] 뒤에 `= "값"`으로 붙을 수 있다
            vm2 = re.search(r'=\s*"((?:[^"\\]|\\.)*)"', suffix)
            if vm2:
                value = _unescape_quoted(vm2.group(1))
        role = re.sub(r"\s+", " ", role).strip(" -:>").strip()
        if len(role) > 40:
            role = " ".join(role.split()[:3])[:40]

        is_password = bool(
            "password" in role.lower()
            or _PASSWORD_FLAG_RE.search(suffix)
            or _PASSWORD_FLAG_RE.search(prefix)
        )
        rect: tuple[int, int, int, int] | None = None
        bm = _BOUNDS_RE.search(suffix) or _BOUNDS_RE.search(line)
        if bm:
            try:
                rect = (int(bm.group(1)), int(bm.group(2)), int(bm.group(3)), int(bm.group(4)))
            except (TypeError, ValueError):
                rect = None
        focused = bool(re.search(r"\bfocused\b|has[_\-]?focus\s*[:=]\s*true", f"{prefix} {suffix}", re.IGNORECASE))
        elements.append(
            PilotElement(
                ref=ref,
                role=role[:40],
                name=name[:200],
                value=value[:200],
                label=name[:200],
                is_password=is_password,
                focused=focused,
                rect=rect,
                source="ax",
            )
        )
        if len(elements) >= limit:
            break
    return elements


def _elements_from_ocr_hits(hits: Sequence[Any], *, start_index: int = 1) -> list[PilotElement]:
    out: list[PilotElement] = []
    for i, hit in enumerate(hits):
        text = str(getattr(hit, "text", "") or "").strip()
        if not text:
            continue
        rect = None
        try:
            w = int(getattr(hit, "width", 0) or 0)
            h = int(getattr(hit, "height", 0) or 0)
            x = int(getattr(hit, "x", 0) or 0)
            y = int(getattr(hit, "y", 0) or 0)
            if w > 0 and h > 0:
                rect = (x, y, w, h)
        except (TypeError, ValueError):
            rect = None
        out.append(
            PilotElement(
                ref=f"o{start_index + i}",
                role="text",
                name=text[:200],
                label=text[:200],
                is_password=bool(sensitive_match(text)),
                rect=rect,
                source="ocr",
            )
        )
    return out


# ---------------------------------------------------------------------------
# 긴급 정지(Kill Switch)
# ---------------------------------------------------------------------------


class KillSwitch:
    """긴급 정지 감지기 — Esc 두 번 연속 또는 사용자 마우스 이동 누적 `>= 40px`.

    테스트에서는 `on_key()` / `on_mouse_move()`에 이벤트를 직접 주입하고,
    Windows 실기기에서는 `WindowsInputKillSwitch.poll()`이 `GetAsyncKeyState`·`GetCursorPos`로
    폴링한다. 어느 감지기든 `poll() -> 사유 문자열(""=정상)` 인터페이스로 엔진에 주입할 수 있다.
    """

    def __init__(
        self,
        *,
        esc_window_sec: float = DEFAULT_ESC_DOUBLE_WINDOW_SEC,
        mouse_threshold_px: float = DEFAULT_MOUSE_MOVE_THRESHOLD_PX,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.esc_window_sec = _clamp_float(esc_window_sec, DEFAULT_ESC_DOUBLE_WINDOW_SEC, 0.1, 5.0)
        self.mouse_threshold_px = _clamp_float(mouse_threshold_px, DEFAULT_MOUSE_MOVE_THRESHOLD_PX, 5.0, 500.0)
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._reason = ""
        self._last_esc_at: float | None = None
        self._last_mouse: tuple[float, float] | None = None
        self._mouse_travel = 0.0

    # -- 상태 --------------------------------------------------------------
    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def is_triggered(self) -> bool:
        return bool(self.reason)

    def reset(self) -> None:
        """감지 상태 초기화(새 실행 시작 시)."""
        with self._lock:
            self._reason = ""
            self._last_esc_at = None
            self._last_mouse = None
            self._mouse_travel = 0.0

    def reset_mouse(self) -> None:
        """Pilot 자신의 클릭·스크롤·드래그로 생긴 커서 이동을 사용자 이동으로 오인하지 않게 기준점 초기화."""
        with self._lock:
            self._last_mouse = None
            self._mouse_travel = 0.0

    def trigger(self, reason: str = STOP_REASON_MANUAL) -> str:
        with self._lock:
            if not self._reason:
                self._reason = str(reason or STOP_REASON_MANUAL)
            return self._reason

    # -- 이벤트 주입 -------------------------------------------------------
    def on_key(self, key: str, ts: float | None = None) -> str:
        norm = str(key or "").strip().upper()
        if norm not in ("ESC", "ESCAPE"):
            return self.reason
        now = float(self._clock() if ts is None else ts)
        with self._lock:
            if self._reason:
                return self._reason
            if self._last_esc_at is not None and (now - self._last_esc_at) <= self.esc_window_sec:
                self._reason = STOP_REASON_KILL_ESC
            else:
                self._last_esc_at = now
            return self._reason

    def on_mouse_move(self, x: float, y: float, ts: float | None = None) -> str:
        del ts
        try:
            px, py = float(x), float(y)
        except (TypeError, ValueError):
            return self.reason
        with self._lock:
            if self._reason:
                return self._reason
            if self._last_mouse is None:
                self._last_mouse = (px, py)
                self._mouse_travel = 0.0
                return ""
            lx, ly = self._last_mouse
            self._mouse_travel += math.hypot(px - lx, py - ly)
            self._last_mouse = (px, py)
            if self._mouse_travel >= self.mouse_threshold_px:
                self._reason = STOP_REASON_KILL_MOUSE
            return self._reason

    # -- 폴링 --------------------------------------------------------------
    def poll(self) -> str:
        """현재 감지 사유를 반환한다(기본 클래스는 주입된 이벤트만 반영)."""
        return self.reason


class WindowsInputKillSwitch(KillSwitch):
    """Windows에서 `Esc` 물리 키와 커서 위치를 표준 라이브러리(ctypes)만으로 폴링한다.

    - `pynput` 같은 추가 패키지가 필요 없다. Windows가 아니면 `poll()`은 주입 이벤트만 본다.
    - Pilot 자신의 마우스 동작 직후에는 엔진이 `reset_mouse()`를 호출해 오탐을 막는다.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._esc_down = False
        self._user32: Any | None = None
        if sys.platform == "win32":
            try:
                import ctypes

                self._user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                self._user32 = None

    def poll(self) -> str:
        if self.is_triggered():
            return self.reason
        user32 = self._user32
        if user32 is None:
            return ""
        try:
            vk = int(user32.GetAsyncKeyState(0x1B))  # VK_ESCAPE
            down = bool(vk & 0x8000)
            if down and not self._esc_down:
                self.on_key("ESC", ts=self._clock())
            self._esc_down = down
            if self.is_triggered():
                return self.reason
            try:
                import ctypes

                class _Point(ctypes.Structure):
                    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

                pt = _Point()
                if user32.GetCursorPos(ctypes.byref(pt)):
                    self.on_mouse_move(pt.x, pt.y, ts=self._clock())
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001 - 폴링 실패가 루프를 깨면 안 된다
            return ""
        return self.reason


def create_default_kill_switch(
    *,
    esc_window_sec: float = DEFAULT_ESC_DOUBLE_WINDOW_SEC,
    mouse_threshold_px: float = DEFAULT_MOUSE_MOVE_THRESHOLD_PX,
    clock: Callable[[], float] | None = None,
) -> KillSwitch:
    if sys.platform == "win32":
        return WindowsInputKillSwitch(
            esc_window_sec=esc_window_sec,
            mouse_threshold_px=mouse_threshold_px,
            clock=clock,
        )
    return KillSwitch(esc_window_sec=esc_window_sec, mouse_threshold_px=mouse_threshold_px, clock=clock)


# ---------------------------------------------------------------------------
# 드라이버 인터페이스 + Skydive 구현
# ---------------------------------------------------------------------------


class PilotDriverError(RuntimeError):
    """Pilot 드라이버 실행 오류."""


class PilotUnavailable(PilotDriverError):
    """Skydive 미연결·비활성 등으로 Pilot을 시작할 수 없음(안전 폴백)."""


class PilotDriver(Protocol):
    """화면 제어 드라이버 프로토콜(테스트·시뮬레이션에서 그대로 구현 가능)."""

    def observe(self) -> PilotScreen: ...  # pragma: no cover

    def click_element(self, element: PilotElement, *, button: str = "left", double: bool = False) -> Any: ...  # pragma: no cover

    def click_point(self, x: float, y: float, *, button: str = "left", double: bool = False) -> Any: ...  # pragma: no cover

    def type_text(self, text: str, element: PilotElement | None = None) -> Any: ...  # pragma: no cover

    def press_keys(self, keys: Sequence[str]) -> Any: ...  # pragma: no cover

    def scroll(self, x: float, y: float, dx: int = 0, dy: int = 0) -> Any: ...  # pragma: no cover

    def drag(self, path: Sequence[tuple[float, float]]) -> Any: ...  # pragma: no cover


def _check_tool_result(result: Any) -> Any:
    """Skydive ToolResult의 `is_error`를 확인하고 오류면 PilotDriverError를 던진다."""
    if result is None:
        return result
    if isinstance(result, (list, tuple)):
        for item in result:
            _check_tool_result(item)
        return result
    if getattr(result, "is_error", False):
        text = ""
        try:
            text = str(result.text() or "")
        except Exception:  # noqa: BLE001
            text = str(result)
        raise PilotDriverError(_truncate(text or "Skydive 도구가 오류를 반환했어요.", 300))
    return result


class SkydivePilotDriver:
    """기존 `SkydiveClient`를 Pilot 드라이버로 감싼 기본 구현.

    - 관찰: `AX mode=observe`(HCU 트리) → 파싱 실패/빈 목록이면 `AX mode=focused`(구버전 호환) →
      그래도 없으면 선택적 UIA 어댑터, 마지막으로 선택적 OCR 어댑터 순서로 보조한다.
    - 동작: 이름/참조 요소는 `AX mode=act`의 `click/c`(ref)로 수행하고, 실패 시 사각형 중앙 좌표로
      `mouse` 폴백한다. 텍스트는 `keyboard type`, 단축키는 `keyboard keypress`, 스크롤·드래그는
      `mouse`로 보낸다. 모든 호출 전 `SkydiveClient`가 같은 모니터의 스크린샷 프레임을 확보한다.
    """

    def __init__(
        self,
        client: Any | None = None,
        *,
        enabled: bool = True,
        uia_adapter: UiaAdapter | None = None,
        ocr_adapter: OcrAdapter | None = None,
        max_elements: int = DEFAULT_MAX_ELEMENTS,
    ) -> None:
        self.client = client
        self.enabled = bool(enabled)
        self.uia_adapter = uia_adapter if uia_adapter is not None else NullUiaAdapter()
        self.ocr_adapter = ocr_adapter if ocr_adapter is not None else NullOcrAdapter()
        self.max_elements = _clamp_int(max_elements, DEFAULT_MAX_ELEMENTS, 5, 200)
        self.name = "skydive"

    # -- 관찰 --------------------------------------------------------------
    def _ax_call(self, mode: str, **kwargs: Any) -> Any:
        if not self.enabled:
            raise PilotUnavailable("스카이다이브 PC 제어가 설정에서 꺼져 있어요(skydive.enabled).")
        if self.client is None or not hasattr(self.client, "ax"):
            raise PilotUnavailable("스카이다이브 클라이언트가 연결되어 있지 않아요.")
        return self.client.ax(mode, **kwargs)

    def observe(self) -> PilotScreen:
        from aki_agent.skydive import SkydiveRpcError, SkydiveTokenMissing, SkydiveUnavailable

        if not self.enabled:
            raise PilotUnavailable("스카이다이브 PC 제어가 설정에서 꺼져 있어요(skydive.enabled).")
        if self.client is None or not hasattr(self.client, "ax"):
            raise PilotUnavailable("스카이다이브 클라이언트가 연결되어 있지 않아요.")

        ax_res: Any = None
        ax_text = ""
        last_err = ""
        # 1) HCU 표준: observe(tree) → 2) 구버전 호환: focused → 3) observe()
        for mode, kwargs in (("observe", {"observe": "tree"}), ("focused", {}), ("observe", {})):
            try:
                res = self._ax_call(mode, **kwargs)
            except (SkydiveUnavailable, SkydiveTokenMissing):
                raise
            except SkydiveRpcError as exc:
                last_err = str(exc)
                continue
            except PilotUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                continue
            if res is not None and not getattr(res, "is_error", False):
                ax_res = res
                ax_text = str(res.text() or "") if hasattr(res, "text") else ""
                if ax_text.strip():
                    break
            else:
                last_err = _truncate(getattr(res, "text", lambda: "")() if hasattr(res, "text") else "", 200)

        if ax_res is None or not ax_text.strip():
            if last_err and "unavailable" in last_err.lower():
                raise PilotDriverError(last_err)
            raise PilotUnavailable(
                f"스카이다이브 AX 화면을 읽지 못했어요{': ' + last_err if last_err else ''}"
            )

        elements = parse_ax_elements(ax_text, max_elements=self.max_elements)
        verified = True

        # 4) 선택적 UIA 보조(파싱된 요소가 없을 때만)
        if not elements and self.uia_adapter.available():
            try:
                uia_dicts = self.uia_adapter.list_elements(self.max_elements) or []
            except Exception:  # noqa: BLE001
                uia_dicts = []
            for idx, d in enumerate(uia_dicts[: self.max_elements]):
                if isinstance(d, Mapping):
                    el = _element_from_mapping(d, idx + 1)
                    if el is not None:
                        el.source = "uia"
                        el.ref = el.ref or f"u{idx + 1}"
                        elements.append(el)

        # 5) 선택적 OCR 보조(파싱된 요소가 없을 때만) — 마지막 프레임 이미지가 있으면 시도
        if not elements and self.ocr_adapter.available():
            image_path = self._last_image_path()
            if image_path:
                try:
                    hits = self.ocr_adapter.recognize(image_path) or []
                except Exception:  # noqa: BLE001
                    hits = []
                elements.extend(_elements_from_ocr_hits(hits)[: self.max_elements])

        monitor = 1
        title = parse_ax_window_title(ax_text)
        process = ""
        width = 0
        height = 0
        try:
            frame = self.client.last_frame() if hasattr(self.client, "last_frame") else None
            if frame is not None:
                monitor = int(getattr(frame, "monitor", 1) or 1)
                width = int(getattr(frame, "native_width", 0) or 0)
                height = int(getattr(frame, "native_height", 0) or 0)
                focus = getattr(frame, "focus", None)
                if isinstance(focus, Mapping):
                    title = title or str(focus.get("title") or focus.get("window") or "")
                    process = str(focus.get("process") or focus.get("app") or "")
        except Exception:  # noqa: BLE001
            pass
        if not monitor and hasattr(self.client, "focus_monitor"):
            try:
                monitor = int(self.client.focus_monitor(default=1) or 1)
            except Exception:  # noqa: BLE001
                monitor = 1

        return PilotScreen(
            monitor=monitor,
            title=title[:200],
            process=process[:80],
            elements=elements[: self.max_elements],
            captured_at=time.monotonic(),
            raw_excerpt=_truncate(ax_text, 400),
            width=width,
            height=height,
            verified=verified,
        )

    def _last_image_path(self) -> str:
        try:
            frame = self.client.last_frame() if hasattr(self.client, "last_frame") else None
            return str(getattr(frame, "image_path", "") or "")
        except Exception:  # noqa: BLE001
            return ""

    # -- 동작 --------------------------------------------------------------
    def _rect_center(self, element: PilotElement) -> tuple[float, float] | None:
        if not element.rect or len(element.rect) != 4:
            return None
        x, y, w, h = element.rect
        if w <= 0 or h <= 0:
            return None
        return (float(x) + float(w) / 2.0, float(y) + float(h) / 2.0)

    def click_element(self, element: PilotElement, *, button: str = "left", double: bool = False) -> Any:
        ref = str(element.ref or "").strip()
        # 1) AX act(클릭) — 참조로 바로 클릭(좌표 변환 불필요, 라이브 트리에서 재검증됨)
        if ref and not ref.startswith(("u", "o", "j")) and not double and button == "left":
            try:
                res = self._ax_call("act", actions=[{"type": "click", "ref": ref}])
                _check_tool_result(res)
                return res
            except PilotUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001 - 좌표 폴백 시도
                logger.debug("[Pilot] AX click(%s) 실패 → 좌표 폴백: %s", ref, exc)
        # 2) 사각형 중앙 좌표 폴백(네이티브 픽셀 기준)
        center = self._rect_center(element)
        if center is None:
            raise PilotDriverError(f"요소 {element.display()}를 클릭할 참조/좌표가 없어요.")
        return self.click_point(center[0], center[1], button=button, double=double)

    def click_point(self, x: float, y: float, *, button: str = "left", double: bool = False) -> Any:
        if self.client is None or not hasattr(self.client, "mouse"):
            raise PilotUnavailable("스카이다이브 클라이언트가 연결되어 있지 않아요.")
        action = "double_click" if double else "click"
        res = self.client.mouse(action, x=float(x), y=float(y), button=button, native_coords=True)
        return _check_tool_result(res)

    def type_text(self, text: str, element: PilotElement | None = None) -> Any:
        if self.client is None or not hasattr(self.client, "keyboard"):
            raise PilotUnavailable("스카이다이브 클라이언트가 연결되어 있지 않아요.")
        if element is not None and element.ref and not element.ref.startswith(("u", "o", "j")):
            try:
                res = self._ax_call(
                    "act",
                    actions=[{"type": "click", "ref": element.ref}, {"type": "type", "text": str(text)}],
                )
                _check_tool_result(res)
                return res
            except PilotUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001 - 좌표 포커스 + 키보드 폴백
                logger.debug("[Pilot] AX type(%s) 실패 → 좌표 클릭 후 키보드 폴백: %s", element.ref, exc)
                center = self._rect_center(element)
                if center is None:
                    raise
                self.click_point(center[0], center[1])
        res = self.client.keyboard("type", text=str(text))
        return _check_tool_result(res)

    def press_keys(self, keys: Sequence[str]) -> Any:
        if self.client is None or not hasattr(self.client, "keyboard"):
            raise PilotUnavailable("스카이다이브 클라이언트가 연결되어 있지 않아요.")
        res = self.client.keyboard("keypress", keys=[str(k) for k in keys])
        return _check_tool_result(res)

    def scroll(self, x: float, y: float, dx: int = 0, dy: int = 0) -> Any:
        if self.client is None or not hasattr(self.client, "mouse"):
            raise PilotUnavailable("스카이다이브 클라이언트가 연결되어 있지 않아요.")
        res = self.client.mouse("scroll", x=float(x), y=float(y), scroll_x=int(dx), scroll_y=int(dy), native_coords=True)
        return _check_tool_result(res)

    def drag(self, path: Sequence[tuple[float, float]]) -> Any:
        if self.client is None or not hasattr(self.client, "mouse"):
            raise PilotUnavailable("스카이다이브 클라이언트가 연결되어 있지 않아요.")
        pts = [{"x": float(p[0]), "y": float(p[1])} for p in path]
        res = self.client.mouse("drag", path=pts, native_coords=True)
        return _check_tool_result(res)


# ---------------------------------------------------------------------------
# RiskPolicy (v1.3.0 재사용) — Pilot 위험 규칙 확장
# ---------------------------------------------------------------------------

_PILOT_EXTRA_RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "submit",
        re.compile(
            r"제출|등록\s*완료|(?<![A-Za-z0-9_])(?:submit|apply|confirm)(?![A-Za-z0-9_])",
            re.IGNORECASE,
        ),
    ),
    (
        "logout_or_quit",
        re.compile(
            r"로그\s*아웃|로그아웃|로그\s*인|로그인|탈퇴|해지|(?<![A-Za-z0-9_])(?:quit|exit|log\s*out|logout|sign\s*out|signout|log\s*in|login)(?![A-Za-z0-9_])",
            re.IGNORECASE,
        ),
    ),
    (
        "reset_or_install",
        re.compile(
            r"초기화|제거|(?<![A-Za-z0-9_])(?:reset|uninstall|install)(?![A-Za-z0-9_])",
            re.IGNORECASE,
        ),
    ),
)


def build_pilot_risk_policy() -> RiskPolicy:
    """v1.3.0 `RiskPolicy`에 Pilot 전용 위험 패턴(제출·로그아웃·초기화 등)을 더한 정책."""
    return RiskPolicy(
        allow_local_write=True,
        escalate_patterns=tuple(DEFAULT_RESTRICTED_PATTERNS) + _PILOT_EXTRA_RISK_PATTERNS,
    )


class _PilotApprovalError(RuntimeError):
    def __init__(self, message: str, code: str = "blocked") -> None:
        super().__init__(message)
        self.code = str(code or "blocked")


# ---------------------------------------------------------------------------
# PilotEngine
# ---------------------------------------------------------------------------


class PilotEngine:
    """안전 가드가 강제되는 Pilot 화면 제어 엔진 (한 번에 한 실행만)."""

    def __init__(
        self,
        driver: Any | None = None,
        *,
        config: PilotConfig | Mapping[str, Any] | None = None,
        approvals: Any | None = None,
        appearance_bridge: Any | None = None,
        kill_switch: Any | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        policy: RiskPolicy | None = None,
    ) -> None:
        self.driver = driver
        self.config = config if isinstance(config, PilotConfig) else PilotConfig.from_dict(config)
        self.cfg = self.config  # 별칭
        self.approvals = approvals
        self.appearance_bridge = appearance_bridge
        self._clock = clock or time.monotonic
        self._sleep = sleep_fn or time.sleep
        self.policy = policy or build_pilot_risk_policy()
        self.kill_switch = (
            kill_switch
            if kill_switch is not None
            else create_default_kill_switch(
                esc_window_sec=self.cfg.esc_double_window_sec,
                mouse_threshold_px=self.cfg.mouse_move_threshold_px,
                clock=self._clock,
            )
        )
        self._lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._state = PILOT_STATE_IDLE
        self._last_stop_reason = ""
        self._last_message = ""
        self._last_approval_id = ""
        self._updated_at = _utc_now()
        self._steps_executed = 0
        self._steps_attempted = 0
        self._current_step_limit = self.cfg.max_steps
        self._last_activity_at: float | None = None
        self._pending_commands: dict[str, PilotCommand] = {}
        self._last_run: PilotRunResult | None = None

    # -- 상태 --------------------------------------------------------------
    def _set_state(self, state: str, *, stop_reason: str | None = None, message: str | None = None) -> None:
        with self._lock:
            self._state = state
            if stop_reason is not None:
                self._last_stop_reason = stop_reason
            if message is not None:
                self._last_message = str(message)[:400]
            self._updated_at = _utc_now()

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def last_run(self) -> PilotRunResult | None:
        return self._last_run

    def status_snapshot(self) -> dict[str, Any]:
        """트레이/HUD·원격 `pilot.status`용 읽기 전용 상태 스냅샷."""
        with self._lock:
            state = self._state
            driver_name = ""
            if self.driver is not None:
                driver_name = str(getattr(self.driver, "name", "") or type(self.driver).__name__)
        return {
            "state": state,
            "state_label": PILOT_STATE_LABELS_KO.get(state, "대기"),
            "running": state == PILOT_STATE_RUNNING,
            "approval_pending": state == PILOT_STATE_APPROVAL_PENDING,
            "steps_executed": int(self._steps_executed),
            "steps_attempted": int(self._steps_attempted),
            "max_steps": int(self._current_step_limit),
            "idle_timeout_sec": float(self.cfg.idle_timeout_sec),
            "esc_double_window_sec": float(self.cfg.esc_double_window_sec),
            "mouse_move_threshold_px": float(self.cfg.mouse_move_threshold_px),
            "last_stop_reason": str(self._last_stop_reason),
            "last_message": str(self._last_message),
            "approval_id": str(self._last_approval_id),
            "updated_at": self._updated_at,
        }

    def _emit_appearance(self, base: str) -> None:
        bridge = self.appearance_bridge
        if bridge is None:
            return
        try:
            if base == "working":
                bridge.emit(base="working", duration_ms=0)
            else:
                bridge.emit(base="idle", duration_ms=4000)
        except Exception:  # noqa: BLE001 - 외형 신호 실패가 루프를 깨면 안 된다
            pass

    def emergency_stop(self, reason: str = STOP_REASON_MANUAL) -> dict[str, Any]:
        """긴급 정지(트레이 `긴급 정지`·HUD 버튼) — 실행 중이면 다음 가드 체크에서 즉시 중단."""
        code = self._normalize_kill_reason(reason)
        try:
            trigger = getattr(self.kill_switch, "trigger", None)
            if callable(trigger):
                trigger(reason if reason in ("esc_double", "mouse_move", STOP_REASON_MANUAL) else code)
            elif hasattr(self.kill_switch, "_reason"):
                setattr(self.kill_switch, "_reason", reason)
        except Exception:  # noqa: BLE001
            pass
        if self.state != PILOT_STATE_RUNNING:
            self._set_state(
                PILOT_STATE_STOPPED,
                stop_reason=code,
                message="긴급 정지 요청을 받았어요.",
            )
        return self.status_snapshot()

    @staticmethod
    def _normalize_kill_reason(reason: Any) -> str:
        r = str(reason or "").strip().lower()
        if r in ("esc", "esc_double", "double_esc", STOP_REASON_KILL_ESC):
            return STOP_REASON_KILL_ESC
        if r in ("mouse", "mouse_move", "mouse_movement", STOP_REASON_KILL_MOUSE):
            return STOP_REASON_KILL_MOUSE
        if r in ("manual", "manual_stop", "emergency_stop", "stop_button"):
            return STOP_REASON_MANUAL
        return r or STOP_REASON_MANUAL

    def _check_guards(self, *, check_idle: bool = True) -> tuple[str, str]:
        """킬 스위치와 유휴 타임아웃을 확인한다. 반환: (정규화된 사유, 안내 문구)."""
        reason = ""
        try:
            poll = getattr(self.kill_switch, "poll", None)
            if callable(poll):
                reason = str(poll() or "")
            elif getattr(self.kill_switch, "is_triggered", lambda: False)():
                reason = str(getattr(self.kill_switch, "reason", "") or "kill_switch")
        except Exception:  # noqa: BLE001
            reason = ""
        if reason:
            code = self._normalize_kill_reason(reason)
            if code == STOP_REASON_KILL_ESC:
                msg = "긴급 정지(Esc 두 번)가 감지되어 파일럿을 즉시 중단했어요."
            elif code == STOP_REASON_KILL_MOUSE:
                msg = (
                    f"사용자 마우스 이동({self.cfg.mouse_move_threshold_px:g}px 이상)이 감지되어 "
                    "파일럿을 즉시 중단했어요."
                )
            else:
                msg = "긴급 정지 요청으로 파일럿을 즉시 중단했어요."
            return code, msg
        if check_idle and self._last_activity_at is not None:
            try:
                elapsed = float(self._clock()) - float(self._last_activity_at)
            except Exception:  # noqa: BLE001
                elapsed = 0.0
            if elapsed > self.cfg.idle_timeout_sec:
                return (
                    STOP_REASON_IDLE_TIMEOUT,
                    f"{elapsed:.0f}초 동안 활동이 없어 유휴 타임아웃({self.cfg.idle_timeout_sec:g}초)으로 "
                    "파일럿을 종료했어요.",
                )
        return "", ""

    # -- 요소 해석·검사 -----------------------------------------------------
    @staticmethod
    def _resolve_element(screen: PilotScreen, target: str) -> tuple[PilotElement | None, str]:
        q = str(target or "").strip()
        if not q:
            return None, "empty_target"
        ref_q = q.lstrip("#").strip().casefold()
        for el in screen.elements:
            if str(el.ref or "").strip().casefold() == ref_q:
                return el, ""
        matches = element_name_search(screen.elements, q, limit=20)
        if not matches:
            return None, "target_not_found"
        # 정확 일치가 하나면 그 요소
        exact = [e for e in matches if str(e.name or "").strip().casefold() == q.casefold()]
        pool = exact or matches
        if len(pool) == 1:
            return pool[0], ""
        focused = [e for e in pool if bool(getattr(e, "focused", False))]
        if len(focused) == 1:
            return focused[0], ""
        return None, f"target_ambiguous:{len(pool)}"

    @staticmethod
    def _element_at(screen: PilotScreen, x: float, y: float) -> PilotElement | None:
        for el in screen.elements:
            if rect_contains(el.rect, x, y):
                return el
        return None

    def _evaluate_risk(
        self,
        *,
        action: str,
        element: PilotElement | None = None,
        extra_text: str = "",
        risk_level: str = RISK_LOCAL_WRITE,
    ) -> PolicyDecision:
        parts: list[str] = []
        if element is not None:
            parts.append(element.haystack())
        if extra_text:
            parts.append(str(extra_text))
        desc = " ".join(p for p in parts if p).strip()
        spec = ToolSpec(
            name=f"pilot.{action or 'action'}",
            description=desc,
            risk_level=risk_level,
        )
        return self.policy.evaluate(spec)

    def _enqueue_approval(
        self,
        command: PilotCommand,
        screen: PilotScreen | None,
        decision: PolicyDecision,
        summary: str,
    ) -> str:
        if self.approvals is None:
            return ""
        payload = {
            "command": command.to_dict(),
            "target": _truncate(summary, 120),
            "risk_level": decision.risk_level,
            "reason": decision.reason,
            "matched_rule": decision.matched_rule,
            "screen": (
                {"monitor": screen.monitor, "title": _truncate(screen.title, 120)} if screen is not None else {}
            ),
        }
        try:
            action = self.approvals.enqueue(
                "pilot_action",
                f"파일럿 승인 필요({decision.matched_rule or decision.risk_level}): {summary}",
                _redact_obj(payload),
            )
            return str(getattr(action, "action_id", "") or "")
        except Exception as exc:  # noqa: BLE001 - 승인 큐 실패도 자동 실행으로 이어지면 안 됨
            logger.warning("[Pilot] 승인 큐 등록 실패: %s", exc)
            return ""

    def _reset_kill_mouse(self) -> None:
        fn = getattr(self.kill_switch, "reset_mouse", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    # -- 명령 실행 ---------------------------------------------------------
    @staticmethod
    def _blocked(step_no: int, action: str, reason: str, detail: str, **extra: Any) -> PilotStepResult:
        return PilotStepResult(
            step=step_no,
            action=action,
            status=STEP_STATUS_BLOCKED,
            ok=False,
            executed=False,
            blocked_reason=reason,
            detail=_truncate(detail, 300),
            **extra,
        )

    @staticmethod
    def _approval_step(
        step_no: int,
        action: str,
        approval_id: str,
        detail: str,
        decision: PolicyDecision,
        target: str = "",
    ) -> PilotStepResult:
        return PilotStepResult(
            step=step_no,
            action=action,
            status=STEP_STATUS_APPROVAL_REQUIRED,
            ok=False,
            executed=False,
            approval_required=True,
            approval_id=approval_id,
            detail=_truncate(detail, 300),
            target=target,
            matched_rule=decision.matched_rule,
            risk_level=decision.risk_level,
        )

    def _execute_command(
        self,
        command: PilotCommand,
        screen: PilotScreen,
        *,
        step_no: int = 1,
        approved: bool = False,
    ) -> PilotStepResult:
        """단일 명령을 안전 검사 후 실행한다(승인 여부와 무관하게 민감 필드는 항상 차단)."""
        started = time.perf_counter()
        action = command.action

        def _finish(step: PilotStepResult) -> PilotStepResult:
            step.elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return step

        try:
            if action in ("click", "double_click"):
                double = bool(command.double or action == "double_click")
                target_text = command.target.strip()
                if target_text:
                    el, why = self._resolve_element(screen, target_text)
                    if el is None:
                        if why == "target_not_found":
                            return _finish(
                                self._blocked(
                                    step_no,
                                    action,
                                    "target_not_found",
                                    f"화면에서 '{_truncate(target_text, 40)}' 요소를 찾지 못해 클릭하지 않았어요(실패 폐쇄).",
                                    target=target_text,
                                )
                            )
                        if why.startswith("target_ambiguous"):
                            return _finish(
                                self._blocked(
                                    step_no,
                                    action,
                                    "target_ambiguous",
                                    f"'{_truncate(target_text, 40)}' 이름과 일치하는 요소가 여러 개라 잘못 클릭하지 않도록 멈췄어요.",
                                    target=target_text,
                                )
                            )
                        return _finish(
                            self._blocked(step_no, action, "invalid_command", "클릭 대상이 비어 있어요.", target=target_text)
                        )
                    sensitive, token = is_sensitive_element(el)
                    if sensitive:
                        return _finish(
                            self._blocked(
                                step_no,
                                action,
                                STOP_REASON_SENSITIVE_FIELD,
                                f"비밀번호/민감 요소({token})는 클릭할 수 없어요: {el.display()}",
                                target=el.display(),
                            )
                        )
                    decision = self._evaluate_risk(action=action, element=el, extra_text=command.reason)
                    if decision.approval_required and not approved:
                        aid = self._enqueue_approval(command, screen, decision, f"{el.display()} 클릭")
                        return _finish(
                            self._approval_step(
                                step_no,
                                action,
                                aid,
                                f"위험한 동작이라 자동으로 클릭하지 않았어요: {el.display()} — {decision.reason}"
                                + (f" (승인 ID: {aid})" if aid else ""),
                                decision,
                                target=el.display(),
                            )
                        )
                    self.driver.click_element(el, button=command.button, double=double)
                    self._reset_kill_mouse()
                    return _finish(
                        PilotStepResult(
                            step=step_no,
                            action=action,
                            status=STEP_STATUS_EXECUTED,
                            ok=True,
                            executed=True,
                            detail=f"클릭했어요: {el.display()}",
                            target=el.display(),
                            matched_rule=decision.matched_rule,
                            risk_level=decision.risk_level,
                        )
                    )

                # 좌표 클릭 — 좌표에 해당하는 화면 요소가 확인될 때만 허용(실패 폐쇄)
                if command.x is None or command.y is None:
                    return _finish(
                        self._blocked(step_no, action, "invalid_command", "click에는 대상(target) 또는 좌표(x, y)가 필요해요.")
                    )
                el = self._element_at(screen, command.x, command.y)
                if el is None:
                    return _finish(
                        self._blocked(
                            step_no,
                            action,
                            "unverified_target",
                            f"좌표 ({command.x:g}, {command.y:g})에 해당하는 화면 요소를 확인하지 못해 안전상 클릭하지 않았어요.",
                        )
                    )
                sensitive, token = is_sensitive_element(el)
                if sensitive:
                    return _finish(
                        self._blocked(
                            step_no,
                            action,
                            STOP_REASON_SENSITIVE_FIELD,
                            f"비밀번호/민감 요소({token}) 위 좌표는 클릭할 수 없어요: {el.display()}",
                            target=el.display(),
                        )
                    )
                decision = self._evaluate_risk(action=action, element=el, extra_text=command.reason)
                if decision.approval_required and not approved:
                    aid = self._enqueue_approval(command, screen, decision, f"({command.x:g}, {command.y:g}) 클릭")
                    return _finish(
                        self._approval_step(
                            step_no,
                            action,
                            aid,
                            f"위험한 동작이라 좌표 클릭을 자동 실행하지 않았어요: {el.display()} — {decision.reason}"
                            + (f" (승인 ID: {aid})" if aid else ""),
                            decision,
                            target=el.display(),
                        )
                    )
                self.driver.click_point(command.x, command.y, button=command.button, double=double)
                self._reset_kill_mouse()
                return _finish(
                    PilotStepResult(
                        step=step_no,
                        action=action,
                        status=STEP_STATUS_EXECUTED,
                        ok=True,
                        executed=True,
                        detail=f"({command.x:g}, {command.y:g}) 클릭했어요: {el.display()}",
                        target=el.display(),
                    )
                )

            if action == "type":
                text = str(command.text or "")
                if not text:
                    return _finish(self._blocked(step_no, action, "invalid_command", "입력할 텍스트가 비어 있어요."))
                enter_risk = ("\n" in text) or ("\r" in text)
                target_text = command.target.strip()
                element: PilotElement | None = None
                if target_text:
                    element, why = self._resolve_element(screen, target_text)
                    if element is None:
                        code = "target_not_found" if why == "target_not_found" else (
                            "target_ambiguous" if why.startswith("target_ambiguous") else "invalid_command"
                        )
                        return _finish(
                            self._blocked(
                                step_no,
                                action,
                                code,
                                f"입력 대상 '{_truncate(target_text, 40)}'을(를) 확인하지 못해 입력하지 않았어요(실패 폐쇄).",
                                target=target_text,
                            )
                        )
                    sensitive, token = is_sensitive_element(element)
                    if sensitive:
                        return _finish(
                            self._blocked(
                                step_no,
                                action,
                                STOP_REASON_SENSITIVE_FIELD,
                                f"비밀번호/민감 필드({token})에는 입력할 수 없어요: {element.display()}",
                                target=element.display(),
                            )
                        )
                    decision = self._evaluate_risk(action="type", element=element, extra_text=command.reason)
                    if enter_risk and not decision.approval_required:
                        decision = PolicyDecision(
                            action="require_approval",
                            risk_level=RISK_HIGH_RISK,
                            reason="줄바꿈(Enter 제출) 입력은 사용자 승인이 필요합니다.",
                            matched_rule="enter_submit",
                        )
                    if decision.approval_required and not approved:
                        aid = self._enqueue_approval(command, screen, decision, f"'{element.display()}'에 입력")
                        return _finish(
                            self._approval_step(
                                step_no,
                                action,
                                aid,
                                f"승인이 필요한 입력이라 자동 실행하지 않았어요: {element.display()} — {decision.reason}"
                                + (f" (승인 ID: {aid})" if aid else ""),
                                decision,
                                target=element.display(),
                            )
                        )
                    self.driver.type_text(text, element)
                    self._reset_kill_mouse()
                    return _finish(
                        PilotStepResult(
                            step=step_no,
                            action=action,
                            status=STEP_STATUS_EXECUTED,
                            ok=True,
                            executed=True,
                            detail=f"텍스트 입력 완료: {element.display()}",
                            target=element.display(),
                            matched_rule=decision.matched_rule,
                            risk_level=decision.risk_level,
                        )
                    )

                # 대상 미지정 입력: 화면에 민감 필드가 있거나 화면 요소를 확인 못 하면 차단(실패 폐쇄)
                if screen.has_sensitive_field:
                    return _finish(
                        self._blocked(
                            step_no,
                            action,
                            STOP_REASON_SENSITIVE_FIELD,
                            "화면에 비밀번호/민감 필드가 있어 대상을 지정하지 않은 입력은 차단했어요(실패 폐쇄).",
                        )
                    )
                if not screen.elements:
                    return _finish(
                        self._blocked(
                            step_no,
                            action,
                            "screen_unverified",
                            "화면 요소를 읽지 못해 어디에 입력될지 확인할 수 없어 입력하지 않았어요(실패 폐쇄).",
                        )
                    )
                decision = self._evaluate_risk(action="type", extra_text=command.reason)
                if enter_risk and not decision.approval_required:
                    decision = PolicyDecision(
                        action="require_approval",
                        risk_level=RISK_HIGH_RISK,
                        reason="줄바꿈(Enter 제출) 입력은 사용자 승인이 필요합니다.",
                        matched_rule="enter_submit",
                    )
                if decision.approval_required and not approved:
                    aid = self._enqueue_approval(command, screen, decision, "포커스된 곳에 입력")
                    return _finish(
                        self._approval_step(
                            step_no,
                            action,
                            aid,
                            f"승인이 필요한 입력이라 자동 실행하지 않았어요 — {decision.reason}"
                            + (f" (승인 ID: {aid})" if aid else ""),
                            decision,
                        )
                    )
                self.driver.type_text(text, None)
                self._reset_kill_mouse()
                return _finish(
                    PilotStepResult(
                        step=step_no,
                        action=action,
                        status=STEP_STATUS_EXECUTED,
                        ok=True,
                        executed=True,
                        detail="텍스트 입력 완료(포커스된 곳)",
                        matched_rule=decision.matched_rule,
                        risk_level=decision.risk_level,
                    )
                )

            if action == "hotkey":
                keys = normalize_keys(command.keys)
                if not keys:
                    return _finish(self._blocked(step_no, action, "invalid_command", "단축키(keys)가 비어 있어요."))
                risky, rule = classify_hotkey(keys)
                spec = ToolSpec(
                    name="pilot.hotkey",
                    description=f"{' '.join(keys)} {rule} {command.reason}".strip(),
                    risk_level=RISK_HIGH_RISK if risky else RISK_LOCAL_WRITE,
                )
                decision = self.policy.evaluate(spec)
                if risky and not decision.matched_rule:
                    decision = PolicyDecision(
                        action="require_approval",
                        risk_level=RISK_HIGH_RISK,
                        reason=f"위험 단축키({' + '.join(keys)})는 자동 실행할 수 없어요.",
                        matched_rule=rule,
                    )
                if decision.approval_required and not approved:
                    aid = self._enqueue_approval(command, screen, decision, f"단축키 {'+'.join(keys)}")
                    return _finish(
                        self._approval_step(
                            step_no,
                            action,
                            aid,
                            f"위험 단축키({' + '.join(keys)}) 또는 Enter 제출은 승인 후에만 실행해요 — {decision.reason}"
                            + (f" (승인 ID: {aid})" if aid else ""),
                            decision,
                            target="+".join(keys),
                        )
                    )
                self.driver.press_keys(keys)
                self._reset_kill_mouse()
                return _finish(
                    PilotStepResult(
                        step=step_no,
                        action=action,
                        status=STEP_STATUS_EXECUTED,
                        ok=True,
                        executed=True,
                        detail=f"단축키 실행 완료: {'+'.join(keys)}",
                        target="+".join(keys),
                        matched_rule=decision.matched_rule,
                        risk_level=decision.risk_level,
                    )
                )

            if action == "scroll":
                sx = command.x
                sy = command.y
                el: PilotElement | None = None
                if command.target.strip():
                    el, why = self._resolve_element(screen, command.target)
                    if el is None:
                        return _finish(
                            self._blocked(
                                step_no,
                                action,
                                "target_not_found" if why == "target_not_found" else "invalid_command",
                                f"스크롤 대상 '{_truncate(command.target, 40)}'을(를) 찾지 못했어요.",
                                target=command.target,
                            )
                        )
                    sensitive, token = is_sensitive_element(el)
                    if sensitive:
                        return _finish(
                            self._blocked(
                                step_no,
                                action,
                                STOP_REASON_SENSITIVE_FIELD,
                                f"민감 요소({token}) 위에서는 스크롤하지 않았어요: {el.display()}",
                                target=el.display(),
                            )
                        )
                    if el.rect:
                        sx = float(el.rect[0]) + float(el.rect[2]) / 2.0
                        sy = float(el.rect[1]) + float(el.rect[3]) / 2.0
                if sx is None or sy is None:
                    return _finish(
                        self._blocked(step_no, action, "invalid_command", "scroll에는 대상 또는 좌표(x, y)가 필요해요.")
                    )
                hit = self._element_at(screen, sx, sy)
                if hit is not None and is_sensitive_element(hit)[0]:
                    return _finish(
                        self._blocked(
                            step_no,
                            action,
                            STOP_REASON_SENSITIVE_FIELD,
                            f"민감 요소 위 좌표에서는 스크롤하지 않았어요: {hit.display()}",
                            target=hit.display(),
                        )
                    )
                if command.scroll_x == 0 and command.scroll_y == 0:
                    command = PilotCommand.from_dict({**command.to_dict(), "scroll_y": -1})
                self.driver.scroll(sx, sy, int(command.scroll_x), int(command.scroll_y))
                self._reset_kill_mouse()
                return _finish(
                    PilotStepResult(
                        step=step_no,
                        action=action,
                        status=STEP_STATUS_EXECUTED,
                        ok=True,
                        executed=True,
                        detail=f"스크롤 완료({command.scroll_x}, {command.scroll_y})",
                    )
                )

            if action == "drag":
                if len(command.path) < 2:
                    return _finish(
                        self._blocked(step_no, action, "invalid_command", "drag에는 2점 이상의 path가 필요해요.")
                    )
                for px, py in command.path:
                    hit = self._element_at(screen, px, py)
                    if hit is not None and is_sensitive_element(hit)[0]:
                        return _finish(
                            self._blocked(
                                step_no,
                                action,
                                STOP_REASON_SENSITIVE_FIELD,
                                f"민감 요소 위 좌표가 포함된 드래그는 실행하지 않았어요: {hit.display()}",
                                target=hit.display(),
                            )
                        )
                decision = self._evaluate_risk(action="drag", extra_text=command.reason)
                if decision.approval_required and not approved:
                    aid = self._enqueue_approval(command, screen, decision, "드래그")
                    return _finish(
                        self._approval_step(
                            step_no,
                            action,
                            aid,
                            f"승인이 필요한 드래그라 자동 실행하지 않았어요 — {decision.reason}",
                            decision,
                        )
                    )
                self.driver.drag(command.path)
                self._reset_kill_mouse()
                return _finish(
                    PilotStepResult(
                        step=step_no,
                        action=action,
                        status=STEP_STATUS_EXECUTED,
                        ok=True,
                        executed=True,
                        detail=f"드래그 완료({len(command.path)}점)",
                    )
                )

            if action == "wait":
                wait_sec = _clamp_float(command.wait_sec, 0.0, 0.0, self.cfg.max_wait_sec)
                deadline = self._clock() + wait_sec
                while True:
                    stop_now = self._check_guards(check_idle=False)
                    if stop_now[0]:
                        return _finish(
                            PilotStepResult(
                                step=step_no,
                                action=action,
                                status=STEP_STATUS_BLOCKED,
                                ok=False,
                                blocked_reason=stop_now[0],
                                detail=stop_now[1],
                            )
                        )
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        break
                    self._sleep(min(0.1, remaining))
                return _finish(
                    PilotStepResult(
                        step=step_no,
                        action=action,
                        status=STEP_STATUS_EXECUTED,
                        ok=True,
                        executed=True,
                        detail=f"{wait_sec:g}초 대기 완료",
                    )
                )

            return _finish(
                self._blocked(step_no, action or "?", "invalid_command", f"지원하지 않는 파일럿 명령이에요: {action!r}")
            )
        except (PilotUnavailable,) as exc:
            raise exc
        except Exception as exc:  # noqa: BLE001 - 도구/드라이버 오류는 결과로 반환
            from aki_agent.skydive import SkydiveTokenMissing, SkydiveUnavailable

            if isinstance(exc, (SkydiveUnavailable, SkydiveTokenMissing)):
                # 실행 중 Skydive 연결이 끊긴 경우는 루프가 skydive_unavailable로 처리하도록 올린다
                raise PilotUnavailable(str(exc)) from exc
            return _finish(
                PilotStepResult(
                    step=step_no,
                    action=action or "?",
                    status=STEP_STATUS_FAILED,
                    ok=False,
                    executed=False,
                    detail=_truncate(f"파일럿 명령 실행 오류: {exc}", 300),
                )
            )

    # -- 명령 정규화 ---------------------------------------------------------
    @staticmethod
    def _normalize_commands(commands: Any) -> list[PilotCommand]:
        if isinstance(commands, str):
            return parse_pilot_commands(commands)
        if isinstance(commands, PilotCommand):
            return [commands]
        if isinstance(commands, Mapping):
            return [PilotCommand.from_dict(commands)]
        out: list[PilotCommand] = []
        if isinstance(commands, Iterable):
            for item in commands:
                if isinstance(item, str):
                    out.extend(parse_pilot_commands(item))
                else:
                    out.append(PilotCommand.from_dict(item))
        return out

    # -- 메인 실행 ---------------------------------------------------------
    def run(
        self,
        commands: Any,
        *,
        max_steps: int | None = None,
    ) -> PilotRunResult:
        """명령 목록을 최대 max_steps 안에서 안전 가드를 지키며 실행한다."""
        limit = clamp_pilot_max_steps(self.cfg.max_steps if max_steps is None else max_steps, self.cfg.max_steps)
        started_iso = _utc_now()

        if not self.cfg.enabled:
            msg = "파일럿이 설정에서 꺼져 있어요(config.pilot.enabled)."
            self._set_state(PILOT_STATE_IDLE, stop_reason=STOP_REASON_DISABLED, message=msg)
            return PilotRunResult(
                status=RUN_STATUS_FAILED,
                stop_reason=STOP_REASON_DISABLED,
                message=msg,
                max_steps=limit,
                started_at=started_iso,
                finished_at=_utc_now(),
                error=msg,
            )

        if not self._run_lock.acquire(blocking=False):
            msg = "이미 파일럿이 실행 중이에요. 한 번에 한 실행만 허용합니다."
            return PilotRunResult(
                status=RUN_STATUS_FAILED,
                stop_reason=STOP_REASON_ALREADY_RUNNING,
                message=msg,
                max_steps=limit,
                started_at=started_iso,
                finished_at=_utc_now(),
                error=msg,
            )

        trace: list[PilotStepResult] = []
        status = RUN_STATUS_COMPLETED
        stop_reason = STOP_REASON_DONE
        message = ""
        error = ""
        approval_id = ""
        approval_required = False
        cmds: list[PilotCommand] = []

        try:
            try:
                cmds = self._normalize_commands(commands)
            except Exception as exc:  # noqa: BLE001
                cmds = []
                status = RUN_STATUS_FAILED
                stop_reason = "invalid_command"
                message = f"파일럿 명령을 해석하지 못했어요: {exc}"
                error = message

            with self._lock:
                self._steps_executed = 0
                self._steps_attempted = 0
                self._current_step_limit = limit
                self._last_approval_id = ""
                self._pending_commands.clear()
            self._set_state(PILOT_STATE_RUNNING, stop_reason="", message="파일럿 실행 중")
            self._emit_appearance("working")

            reset = getattr(self.kill_switch, "reset", None)
            if callable(reset):
                try:
                    reset()
                except Exception:  # noqa: BLE001
                    pass
            self._last_activity_at = self._clock()

            if status != RUN_STATUS_FAILED:
                for cmd in cmds:
                    if cmd.action in ("done", "abort"):
                        guard_reason, guard_msg = self._check_guards(check_idle=False)
                        if guard_reason:
                            status, stop_reason, message = RUN_STATUS_STOPPED, guard_reason, guard_msg
                            break
                        step_no = self._steps_attempted + 1
                        if cmd.action == "done":
                            summary_text = cmd.reason or cmd.text or "작업을 완료했어요."
                            step = PilotStepResult(
                                step=step_no,
                                action="done",
                                status=STEP_STATUS_DONE,
                                ok=True,
                                executed=False,
                                detail=summary_text,
                            )
                            trace.append(step)
                            status, stop_reason, message = RUN_STATUS_COMPLETED, STOP_REASON_DONE, summary_text
                        else:
                            summary_text = cmd.reason or cmd.text or "작업을 안전하게 중단했어요."
                            step = PilotStepResult(
                                step=step_no,
                                action="abort",
                                status=STEP_STATUS_ABORTED,
                                ok=True,
                                executed=False,
                                detail=summary_text,
                            )
                            trace.append(step)
                            status, stop_reason, message = RUN_STATUS_STOPPED, STOP_REASON_ABORT, summary_text
                        break

                    guard_reason, guard_msg = self._check_guards(check_idle=True)
                    if guard_reason:
                        status, stop_reason, message = RUN_STATUS_STOPPED, guard_reason, guard_msg
                        break
                    if self._steps_attempted >= limit:
                        status = RUN_STATUS_STOPPED
                        stop_reason = STOP_REASON_MAX_STEPS
                        message = f"최대 스텝({limit}) 상한에 도달해 안전 중단했어요."
                        break

                    if self.driver is None:
                        status = RUN_STATUS_FAILED
                        stop_reason = STOP_REASON_SKYDRIVE_UNAVAILABLE
                        message = "파일럿 화면 제어 드라이버가 연결되어 있지 않아요(스카이다이브 미연결)."
                        error = message
                        break

                    try:
                        screen = self.driver.observe()
                    except (PilotUnavailable,) as exc:
                        status = RUN_STATUS_FAILED
                        stop_reason = STOP_REASON_SKYDRIVE_UNAVAILABLE
                        message = f"스카이다이브에 연결할 수 없어 파일럿을 시작하지 못했어요: {exc}"
                        error = str(exc)
                        break
                    except Exception as exc:  # noqa: BLE001
                        # SkydiveUnavailable/SkydiveTokenMissing 포함
                        from aki_agent.skydive import SkydiveTokenMissing, SkydiveUnavailable

                        if isinstance(exc, (SkydiveUnavailable, SkydiveTokenMissing)):
                            status = RUN_STATUS_FAILED
                            stop_reason = STOP_REASON_SKYDRIVE_UNAVAILABLE
                            message = f"스카이다이브에 연결할 수 없어 파일럿을 시작하지 못했어요: {exc}"
                            error = str(exc)
                        else:
                            status = RUN_STATUS_FAILED
                            stop_reason = STOP_REASON_DRIVER_ERROR
                            message = f"화면을 읽지 못해 안전 중단했어요: {exc}"
                            error = str(exc)
                        break

                    if not isinstance(screen, PilotScreen):
                        status = RUN_STATUS_FAILED
                        stop_reason = STOP_REASON_DRIVER_ERROR
                        message = "드라이버가 올바른 화면 정보(PilotScreen)를 반환하지 않았어요."
                        error = message
                        break

                    guard_reason, guard_msg = self._check_guards(check_idle=True)
                    if guard_reason:
                        status, stop_reason, message = RUN_STATUS_STOPPED, guard_reason, guard_msg
                        break

                    self._steps_attempted += 1
                    step_no = self._steps_attempted
                    try:
                        step = self._execute_command(cmd, screen, step_no=step_no, approved=False)
                    except PilotUnavailable as exc:
                        status = RUN_STATUS_FAILED
                        stop_reason = STOP_REASON_SKYDRIVE_UNAVAILABLE
                        message = f"스카이다이브 연결이 끊겨 안전 중단했어요: {exc}"
                        error = str(exc)
                        break
                    trace.append(step)
                    self._last_activity_at = self._clock()
                    if step.executed:
                        with self._lock:
                            self._steps_executed += 1

                    if step.status == STEP_STATUS_APPROVAL_REQUIRED:
                        status = RUN_STATUS_APPROVAL_REQUIRED
                        stop_reason = STOP_REASON_APPROVAL
                        approval_required = True
                        approval_id = step.approval_id
                        message = step.detail
                        with self._lock:
                            self._last_approval_id = approval_id
                            self._pending_commands[approval_id] = cmd
                        break
                    if step.status == STEP_STATUS_BLOCKED:
                        stop_reason = step.blocked_reason or "blocked"
                        status = RUN_STATUS_STOPPED if stop_reason in _GUARD_STOP_REASONS else RUN_STATUS_BLOCKED
                        message = step.detail
                        break
                    if step.status == STEP_STATUS_FAILED or not step.ok:
                        status = RUN_STATUS_FAILED
                        stop_reason = STOP_REASON_DRIVER_ERROR
                        message = step.detail or "파일럿 명령 실행에 실패했어요."
                        error = step.detail
                        break
                    # executed → 다음 명령
                else:
                    if status != RUN_STATUS_FAILED:
                        status = RUN_STATUS_COMPLETED
                        stop_reason = STOP_REASON_DONE
                        message = "파일럿 명령을 모두 실행했어요." if cmds else "실행할 파일럿 명령이 없어요."
        except PilotUnavailable as exc:
            status = RUN_STATUS_FAILED
            stop_reason = STOP_REASON_SKYDRIVE_UNAVAILABLE
            message = f"스카이다이브 연결이 끊겨 안전 중단했어요: {exc}"
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 - 마지막 안전망
            status = RUN_STATUS_FAILED
            stop_reason = STOP_REASON_DRIVER_ERROR
            message = f"파일럿 실행 중 예기치 않은 오류가 생겨 안전 중단했어요: {exc}"
            error = str(exc)
        finally:
            self._emit_appearance("idle")
            if status == RUN_STATUS_APPROVAL_REQUIRED:
                self._set_state(PILOT_STATE_APPROVAL_PENDING, stop_reason=stop_reason, message=message)
            elif status == RUN_STATUS_COMPLETED:
                self._set_state(PILOT_STATE_IDLE, stop_reason="", message=message)
            else:
                self._set_state(PILOT_STATE_STOPPED, stop_reason=stop_reason, message=message)
            result = PilotRunResult(
                status=status,
                stop_reason=stop_reason,
                message=_truncate(_redact(message), 400),
                steps_executed=int(self._steps_executed),
                steps_attempted=len(trace),
                trace=trace,
                approval_required=approval_required,
                approval_id=approval_id,
                max_steps=limit,
                started_at=started_iso,
                finished_at=_utc_now(),
                error=_truncate(_redact(error), 300),
            )
            self._last_run = result
            self._run_lock.release()
        return result

    # -- 승인 후 실행 --------------------------------------------------------
    def execute_approved(self, action_id: str) -> PilotStepResult:
        """`ApprovalQueue`에서 사용자가 승인(`approved`)한 `pilot_action` 항목만 안전 재검사 후 실행한다."""
        aid = str(action_id or "").strip()
        if self.approvals is None or not aid:
            return PilotStepResult(
                step=0,
                action="approval",
                status=STEP_STATUS_FAILED,
                ok=False,
                detail="승인 큐가 연결되어 있지 않아 승인된 작업을 실행할 수 없어요.",
            )
        try:
            action = self.approvals.get(aid)
        except Exception as exc:  # noqa: BLE001
            return PilotStepResult(
                step=0,
                action="approval",
                status=STEP_STATUS_FAILED,
                ok=False,
                detail=f"승인 항목을 찾지 못했어요: {exc}",
            )
        if str(getattr(action, "action_type", "") or "") != "pilot_action":
            return PilotStepResult(
                step=0,
                action="approval",
                status=STEP_STATUS_FAILED,
                ok=False,
                detail="파일럿(pilot_action) 승인 항목이 아니에요.",
            )
        if str(getattr(action, "status", "") or "") != "approved":
            return PilotStepResult(
                step=0,
                action="approval",
                status=STEP_STATUS_BLOCKED,
                ok=False,
                blocked_reason="not_approved",
                detail=f"승인(approved) 상태가 아니어서 실행하지 않았어요(현재: {getattr(action, 'status', '?')}).",
            )
        payload = dict(getattr(action, "payload", {}) or {})
        cmd_data = payload.get("command")
        if not isinstance(cmd_data, Mapping):
            return PilotStepResult(
                step=0,
                action="approval",
                status=STEP_STATUS_FAILED,
                ok=False,
                detail="승인 항목에 파일럿 명령이 없어요.",
            )
        cmd = PilotCommand.from_dict(cmd_data)

        if not self._run_lock.acquire(blocking=False):
            return PilotStepResult(
                step=0,
                action=cmd.action,
                status=STEP_STATUS_FAILED,
                ok=False,
                detail="이미 파일럿이 실행 중이에요. 한 번에 한 실행만 허용합니다.",
            )

        step_box: dict[str, PilotStepResult] = {}
        self._set_state(PILOT_STATE_RUNNING, stop_reason="", message=f"승인된 파일럿 작업 실행 중 ({aid})")
        self._emit_appearance("working")
        reset = getattr(self.kill_switch, "reset", None)
        if callable(reset):
            try:
                reset()
            except Exception:  # noqa: BLE001
                pass
        self._last_activity_at = self._clock()

        def _executor(act: Any) -> dict[str, Any]:
            del act
            guard_reason, guard_msg = self._check_guards(check_idle=False)
            if guard_reason:
                raise _PilotApprovalError(guard_msg, guard_reason)
            if self.driver is None:
                raise _PilotApprovalError("파일럿 드라이버가 연결되어 있지 않아요.", STOP_REASON_SKYDRIVE_UNAVAILABLE)
            try:
                screen = self.driver.observe()
            except PilotUnavailable as exc:
                raise _PilotApprovalError(str(exc), STOP_REASON_SKYDRIVE_UNAVAILABLE) from exc
            except Exception as exc:  # noqa: BLE001
                from aki_agent.skydive import SkydiveTokenMissing, SkydiveUnavailable

                if isinstance(exc, (SkydiveUnavailable, SkydiveTokenMissing)):
                    raise _PilotApprovalError(str(exc), STOP_REASON_SKYDRIVE_UNAVAILABLE) from exc
                raise _PilotApprovalError(f"화면을 읽지 못했어요: {exc}", STOP_REASON_DRIVER_ERROR) from exc
            try:
                step = self._execute_command(cmd, screen, step_no=1, approved=True)
            except PilotUnavailable as exc:
                raise _PilotApprovalError(str(exc), STOP_REASON_SKYDRIVE_UNAVAILABLE) from exc
            step_box["step"] = step
            if step.status != STEP_STATUS_EXECUTED or not step.ok:
                code = step.blocked_reason or ("driver_error" if step.status == STEP_STATUS_FAILED else "blocked")
                raise _PilotApprovalError(step.detail or "승인된 작업을 실행하지 못했어요.", code)
            return step.to_dict()

        step: PilotStepResult
        try:
            try:
                self.approvals.execute_approved(aid, _executor)
                step = step_box.get("step") or PilotStepResult(
                    step=1,
                    action=cmd.action,
                    status=STEP_STATUS_EXECUTED,
                    ok=True,
                    executed=True,
                    detail="승인된 파일럿 작업을 실행했어요.",
                )
            except _PilotApprovalError as exc:
                is_blocked = exc.code not in (STOP_REASON_DRIVER_ERROR, STOP_REASON_SKYDRIVE_UNAVAILABLE, STOP_REASON_MANUAL)
                step = PilotStepResult(
                    step=1,
                    action=cmd.action,
                    status=STEP_STATUS_BLOCKED if is_blocked else STEP_STATUS_FAILED,
                    ok=False,
                    executed=False,
                    blocked_reason=exc.code if is_blocked else "",
                    detail=str(exc),
                )
            except Exception as exc:  # noqa: BLE001
                step = PilotStepResult(
                    step=1,
                    action=cmd.action,
                    status=STEP_STATUS_FAILED,
                    ok=False,
                    executed=False,
                    detail=f"승인된 파일럿 작업 실행 오류: {exc}",
                )
        finally:
            self._emit_appearance("idle")
            if step.status == STEP_STATUS_EXECUTED and step.ok:
                self._set_state(PILOT_STATE_IDLE, stop_reason="", message=step.detail)
            else:
                self._set_state(
                    PILOT_STATE_STOPPED,
                    stop_reason=step.blocked_reason or "approval_failed",
                    message=step.detail,
                )
            self._run_lock.release()
        return step


# ---------------------------------------------------------------------------
# 한 줄 명령 파서 (LLM/스크립트용 간단 형식)
# ---------------------------------------------------------------------------


def _strip_quotes(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def parse_pilot_commands(text: Any) -> list[PilotCommand]:
    """한 줄에 한 명령인 간단 스크립트(또는 JSON 줄)를 `PilotCommand` 목록으로 바꾼다.

    예:
        click "저장"
        type "김하연" into "이름"
        hotkey Ctrl+S
        wait 1
        done
    """
    out: list[PilotCommand] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(data, Mapping):
                out.append(PilotCommand.from_dict(data))
            continue
        head, _, rest = line.partition(" ")
        action = _ACTION_ALIASES.get(head.strip().lower(), head.strip().lower())
        rest = rest.strip()
        if action in ("click", "double_click"):
            q = _strip_quotes(rest)
            m = re.match(r"^\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?$", rest)
            if m:
                out.append(PilotCommand(action=action, x=float(m.group(1)), y=float(m.group(2))))
            else:
                out.append(PilotCommand(action=action, target=q))
        elif action == "type":
            m = re.match(r'^(?:"([^"]*)"|\'([^\']*)\'|(.+?))(?:\s+into\s+(.+))?$', rest)
            if m:
                text_val = m.group(1) if m.group(1) is not None else (m.group(2) if m.group(2) is not None else (m.group(3) or ""))
                into = _strip_quotes(m.group(4) or "")
                out.append(PilotCommand(action="type", text=text_val, target=into))
            else:
                out.append(PilotCommand(action="type", text=rest))
        elif action == "hotkey":
            out.append(PilotCommand(action="hotkey", keys=tuple(normalize_keys(rest))))
        elif action == "scroll":
            parts = rest.split()
            if len(parts) >= 3 and parts[1].startswith("at"):
                try:
                    x, y = [float(v) for v in parts[2].split(",")[:2]]
                    out.append(PilotCommand(action="scroll", x=x, y=y, scroll_y=int(parts[0])))
                    continue
                except (ValueError, IndexError):
                    pass
            try:
                out.append(PilotCommand(action="scroll", scroll_y=int(parts[0]) if parts else -1))
            except ValueError:
                out.append(PilotCommand(action="scroll", scroll_y=-1))
        elif action == "wait":
            try:
                out.append(PilotCommand(action="wait", wait_sec=float(rest or 0)))
            except ValueError:
                out.append(PilotCommand(action="wait", wait_sec=0.0))
        elif action in ("done", "abort"):
            out.append(PilotCommand(action=action, reason=_strip_quotes(rest)))
        else:
            out.append(PilotCommand(action=action, target=_strip_quotes(rest)))
    return out


__all__ = [
    "DEFAULT_ESC_DOUBLE_WINDOW_SEC",
    "DEFAULT_IDLE_TIMEOUT_SEC",
    "DEFAULT_MAX_ELEMENTS",
    "DEFAULT_MAX_STEPS",
    "DEFAULT_MOUSE_MOVE_THRESHOLD_PX",
    "MAX_STEPS_LIMIT",
    "PILOT_STATE_APPROVAL_PENDING",
    "PILOT_STATE_IDLE",
    "PILOT_STATE_LABELS_KO",
    "PILOT_STATE_RUNNING",
    "PILOT_STATE_STOPPED",
    "KillSwitch",
    "PilotCommand",
    "PilotConfig",
    "PilotDriver",
    "PilotDriverError",
    "PilotElement",
    "PilotEngine",
    "PilotRunResult",
    "PilotScreen",
    "PilotStepResult",
    "PilotUnavailable",
    "SkydivePilotDriver",
    "WindowsInputKillSwitch",
    "build_pilot_risk_policy",
    "classify_hotkey",
    "clamp_pilot_max_steps",
    "create_default_kill_switch",
    "is_sensitive_element",
    "is_sensitive_text",
    "normalize_keys",
    "parse_ax_elements",
    "parse_ax_window_title",
    "parse_pilot_commands",
    "rect_contains",
    "sensitive_match",
]
