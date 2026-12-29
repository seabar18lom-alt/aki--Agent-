"""aki-agent v1.4.0 — 외형(agent-appearance-tool v0.4) 상태 신호 브리지.

2026-12-29 확정 규격(`v0.4 외형 팩 규격 및 아키 HUD 상태 신호 확정`)을 그대로 따른다:

    {"type": "appearance:state", "base": "idle|talking|working",
     "emotion": "neutral|happy|sad|angry|surprised|embarrassed",
     "durationMs": 4000, "rms": 0.0}

원칙:
- 모든 입력은 화이트리스트로 검증하고, 알 수 없는 값·프로토타입 키(`constructor`,
  `__proto__`, `toString` 등)는 절대 그대로 흘리지 않고 안전한 기본값(idle/neutral)으로
  바꾼다. 자바스크립트 쪽 `Object.hasOwn()` 방어와 같은 취지다.
- `rms`는 숫자만 허용하고 0.0~1.0으로 클램프한다(NaN/Inf/bool → 0.0).
- `durationMs`는 유한한 숫자만 허용한다(스펙: `Number.isFinite` 검증 후 자동 복귀,
  `0` 이하일 때만 유지). 숫자가 아니거나 NaN/Inf면 기본 4000ms로 되돌린다.
- 구독자(HUD 창·파일 브리지)에게 검증된 메시지 dict를 전달하고, 선택적으로
  `state_path`에 JSON 한 줄을 원자적으로 기록한다(외형 도구가 읽을 수 있는 파일 브리지).
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

APPEARANCE_STATE_TYPE = "appearance:state"
BASE_STATES: tuple[str, ...] = ("idle", "talking", "working")
EMOTIONS: tuple[str, ...] = ("neutral", "happy", "sad", "angry", "surprised", "embarrassed")
DEFAULT_EMOTION = "neutral"
DEFAULT_BASE = "idle"
DEFAULT_DURATION_MS: float | int = 4000
RMS_MIN = 0.0
RMS_MAX = 1.0

# 자바스크립트 프로토타입 오염에 쓰이는 키들. 값으로 들어와도 절대 통과시키지 않는다.
PROTOTYPE_KEYS: frozenset[str] = frozenset(
    {
        "__proto__",
        "prototype",
        "constructor",
        "__definegetter__",
        "__definesetter__",
        "__lookupgetter__",
        "__lookupsetter__",
        "hasownproperty",
        "isprototypeof",
        "propertyisenumerable",
        "tolocalestring",
        "tostring",
        "valueof",
    }
)

# 호출 팝업/대화 상태(WakeState 값) → v0.4 기본 상태
WAKE_STATE_TO_BASE: dict[str, str] = {
    "idle": "idle",
    "listening": "idle",
    "thinking": "working",
    "speaking": "talking",
    "disabled": "idle",
}


def is_prototype_key(value: Any) -> bool:
    """문자열이 프로토타입 오염 키(`constructor`, `__proto__`, `toString` 등)인지 판별한다."""
    if not isinstance(value, str):
        return False
    return value.strip().lower() in PROTOTYPE_KEYS


def safe_base(value: Any) -> str:
    """기본 상태를 검증한다. 허용 목록에 없거나 프로토타입 키면 `idle`."""
    if isinstance(value, str) and not is_prototype_key(value):
        norm = value.strip().lower()
        if norm in BASE_STATES:
            return norm
    return DEFAULT_BASE


def safe_emotion(value: Any) -> str:
    """감정 오버레이를 검증한다. 허용 목록에 없거나 프로토타입 키면 `neutral`."""
    if isinstance(value, str) and not is_prototype_key(value):
        norm = value.strip().lower()
        if norm in EMOTIONS:
            return norm
    return DEFAULT_EMOTION


def clamp_rms(value: Any) -> float:
    """RMS 레벨(0.0~1.0)을 클램프한다. 숫자가 아니거나 유한하지 않으면 0.0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(num):
        return 0.0
    if num <= RMS_MIN:
        return 0.0
    if num >= RMS_MAX:
        return 1.0
    return round(num, 4)


def normalize_duration_ms(value: Any, default: float | int = DEFAULT_DURATION_MS) -> float | int:
    """`durationMs` 검증. 유한한 숫자만 인정하고, 0 이하는 '유지'(0), 잘못된 값은 기본값."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    if num <= 0:
        return 0
    if float(num).is_integer():
        return int(num)
    return round(num, 1)


def build_state_message(
    base: Any = DEFAULT_BASE,
    emotion: Any = DEFAULT_EMOTION,
    duration_ms: Any = DEFAULT_DURATION_MS,
    rms: Any = 0.0,
) -> dict[str, Any]:
    """v0.4 규격의 `appearance:state` 메시지를 검증·정규화해 새 dict로 만든다."""
    return {
        "type": APPEARANCE_STATE_TYPE,
        "base": safe_base(base),
        "emotion": safe_emotion(emotion),
        "durationMs": normalize_duration_ms(duration_ms),
        "rms": clamp_rms(rms),
    }


def message_from_mapping(data: Any) -> dict[str, Any] | None:
    """외부에서 들어온 JSON/dict 메시지를 검증해 정규화한다. dict가 아니면 None."""
    if not isinstance(data, Mapping):
        return None
    msg_type = data.get("type")
    if msg_type is not None and str(msg_type) != APPEARANCE_STATE_TYPE:
        return None
    return build_state_message(
        base=data.get("base", DEFAULT_BASE),
        emotion=data.get("emotion", DEFAULT_EMOTION),
        duration_ms=data.get("durationMs", DEFAULT_DURATION_MS),
        rms=data.get("rms", 0.0),
    )


def base_from_wake_state(wake_state: Any) -> str:
    """호출 팝업 상태 문자열을 v0.4 기본 상태로 바꾼다(알 수 없으면 idle)."""
    key = str(wake_state or "").strip().lower()
    if key in WAKE_STATE_TO_BASE:
        return WAKE_STATE_TO_BASE[key]
    return DEFAULT_BASE


class AppearanceBridge:
    """검증된 `appearance:state` 신호를 HUD·외형 도구로 중계하는 브리지.

    - `emit()` : 상태를 만들어 구독자 콜백과 선택적 JSON 파일(`state_path`)로 내보낸다.
    - `dispatch(data)` : 외부에서 들어온 메시지 dict/JSON을 검증해 적용한다.
    - `subscribe(cb)` : `cb(message_dict)` 구독. 해제 함수를 돌려준다.
    """

    def __init__(
        self,
        *,
        state_path: str | Path | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._clock = clock or time.monotonic
        self.state_path: Path | None = Path(state_path) if state_path else None
        self._lock = threading.RLock()
        self._subscribers: list[Callable[[dict[str, Any]], None]] = []
        self._last: dict[str, Any] = build_state_message()
        self._last_emitted_at: float | None = None
        self.emit_count = 0

    @property
    def last_state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._last)

    @property
    def last_emitted_at(self) -> float | None:
        return self._last_emitted_at

    def subscribe(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """상태 메시지 구독. 해제용 함수를 반환한다."""
        if not callable(callback):
            raise TypeError("callback must be callable")
        with self._lock:
            self._subscribers.append(callback)

        def _unsubscribe() -> None:
            with self._lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)

        return _unsubscribe

    def emit(
        self,
        *,
        base: Any = DEFAULT_BASE,
        emotion: Any = DEFAULT_EMOTION,
        duration_ms: Any = DEFAULT_DURATION_MS,
        rms: Any = 0.0,
    ) -> dict[str, Any]:
        """상태를 검증해 내보내고 실제 보낸 메시지 dict를 돌려준다."""
        msg = build_state_message(base=base, emotion=emotion, duration_ms=duration_ms, rms=rms)
        with self._lock:
            self._last = msg
            self._last_emitted_at = float(self._clock())
            self.emit_count += 1
            subs = list(self._subscribers)
        self._write_state_file(msg)
        for cb in subs:
            try:
                cb(dict(msg))
            except Exception:  # noqa: BLE001 - 구독자 하나가 죽어도 브리지는 계속
                continue
        return dict(msg)

    def dispatch(self, data: Any) -> dict[str, Any] | None:
        """외부 메시지(dict 또는 JSON 문자열)를 검증해 적용한다. 형식이 틀리면 None."""
        if isinstance(data, (bytes, bytearray)):
            try:
                data = data.decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                return None
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (ValueError, TypeError):
                return None
        msg = message_from_mapping(data)
        if msg is None:
            return None
        return self.emit(
            base=msg["base"],
            emotion=msg["emotion"],
            duration_ms=msg["durationMs"],
            rms=msg["rms"],
        )

    def emit_wake_state(self, wake_state: Any, *, rms: Any = 0.0, emotion: Any = DEFAULT_EMOTION) -> dict[str, Any]:
        """호출 팝업/대화 상태를 v0.4 기본 상태로 바꿔 내보낸다."""
        return self.emit(base=base_from_wake_state(wake_state), emotion=emotion, rms=rms)

    def to_json(self, msg: Mapping[str, Any] | None = None) -> str:
        """메시지를 한 줄 JSON 문자열로 직렬화한다(프로토타입 키 없는 검증본만)."""
        payload = build_state_message(
            base=(msg or self.last_state).get("base"),
            emotion=(msg or self.last_state).get("emotion"),
            duration_ms=(msg or self.last_state).get("durationMs"),
            rms=(msg or self.last_state).get("rms"),
        )
        return json.dumps(payload, ensure_ascii=False)

    def _write_state_file(self, msg: Mapping[str, Any]) -> None:
        path = self.state_path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(self.to_json(msg) + "\n")
                os.replace(str(tmp_path), str(path))
            finally:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            # 상태 파일 기록 실패가 HUD/음성 흐름을 막으면 안 된다.
            pass
