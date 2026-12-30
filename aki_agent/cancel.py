"""진행 중인 채팅·tool-loop·셸 실행을 협조적으로 취소하는 토큰(v1.17.0).

- HTTP 요청 스레드마다 `active_cancel_token()` 컨텍스트로 토큰을 하나 등록한다.
- `cancel_all_active()`(긴급 정지 `/api/emergency-stop` 또는 채팅 취소 `/api/chat/cancel`)가
  등록된 모든 토큰에 취소 신호를 보내면, `Brain`·`run_tool_loop`·`ShellExecutor`·
  취소 가능한 HTTP 대기(`call_with_cancel`)가 다음 확인 지점에서 즉시 중단한다.
- 토큰은 프로세스 메모리 전용이며 파일·로그·응답에 저장하지 않는다.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator, TypeVar

T = TypeVar("T")

CANCEL_REASON_EMERGENCY = "emergency_stop"
CANCEL_REASON_USER = "user_cancel"
CANCEL_REASON_SHUTDOWN = "shutdown"

CANCEL_MESSAGE_KO = "🛑 요청을 취소했어요. 진행하던 작업을 중단했습니다."
EMERGENCY_CANCEL_MESSAGE_KO = "🛑 긴급 정지로 진행하던 작업을 중단했어요."


class OperationCancelled(RuntimeError):
    """협조적 취소 신호가 감지됐을 때 흐름을 끊는 내부 예외."""

    def __init__(self, reason: str = CANCEL_REASON_EMERGENCY) -> None:
        super().__init__(str(reason or CANCEL_REASON_EMERGENCY))
        self.reason = str(reason or CANCEL_REASON_EMERGENCY)

    def korean_message(self) -> str:
        if self.reason == CANCEL_REASON_USER:
            return CANCEL_MESSAGE_KO
        return EMERGENCY_CANCEL_MESSAGE_KO


class CancelToken:
    """스레드 안전한 1회성 취소 깃발."""

    def __init__(self, reason: str = "") -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self.reason = str(reason or "")

    def set(self, reason: str = CANCEL_REASON_EMERGENCY) -> None:
        with self._lock:
            if reason:
                self.reason = str(reason)
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise OperationCancelled(self.reason or CANCEL_REASON_EMERGENCY)


_ACTIVE_LOCK = threading.Lock()
_ACTIVE_TOKENS: set[CancelToken] = set()
_TLS = threading.local()


def create_token(reason: str = "") -> CancelToken:
    return CancelToken(reason)


@contextmanager
def active_cancel_token(token: CancelToken | None = None) -> Iterator[CancelToken]:
    """현재 스레드의 요청 토큰으로 등록한다(중첩 시 이전 토큰으로 복원)."""
    tok = token if token is not None else CancelToken()
    with _ACTIVE_LOCK:
        _ACTIVE_TOKENS.add(tok)
    previous = getattr(_TLS, "token", None)
    _TLS.token = tok
    try:
        yield tok
    finally:
        _TLS.token = previous
        with _ACTIVE_LOCK:
            _ACTIVE_TOKENS.discard(tok)


def current_token() -> CancelToken | None:
    """현재 스레드에 등록된 취소 토큰(없으면 None)."""
    return getattr(_TLS, "token", None)


def active_token_count() -> int:
    with _ACTIVE_LOCK:
        return len(_ACTIVE_TOKENS)


def cancel_all_active(reason: str = CANCEL_REASON_EMERGENCY) -> int:
    """등록된 모든 토큰에 취소 신호를 보낸다. 취소 신호를 받은 토큰 수를 돌려준다."""
    with _ACTIVE_LOCK:
        tokens = list(_ACTIVE_TOKENS)
    for tok in tokens:
        tok.set(reason)
    return len(tokens)


def call_with_cancel(fn: Callable[[], T], token: CancelToken | None = None, *, poll_s: float = 0.15) -> T:
    """`fn()`을 실행하되 취소 토큰이 켜지면 즉시 `OperationCancelled`로 빠져나온다.

    블로킹 HTTP 호출(Ollama 등)을 데몬 스레드에서 기다리다가 취소 신호가 오면 결과를 버리고
    바로 반환한다. 토큰이 없으면 일반 동기 호출과 같다.
    """
    tok = token if token is not None else current_token()
    if tok is None:
        return fn()
    tok.raise_if_cancelled()
    done = threading.Event()
    box: dict[str, Any] = {}

    def _runner() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - 호출 스레드에 그대로 전달
            box["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=_runner, name="aki-cancellable-call", daemon=True)
    thread.start()
    while not done.wait(max(0.01, float(poll_s))):
        if tok.is_set():
            raise OperationCancelled(tok.reason or CANCEL_REASON_EMERGENCY)
    if "error" in box:
        raise box["error"]
    return box.get("value")  # type: ignore[return-value]


__all__ = [
    "CANCEL_MESSAGE_KO",
    "CANCEL_REASON_EMERGENCY",
    "CANCEL_REASON_SHUTDOWN",
    "CANCEL_REASON_USER",
    "EMERGENCY_CANCEL_MESSAGE_KO",
    "CancelToken",
    "OperationCancelled",
    "active_cancel_token",
    "active_token_count",
    "call_with_cancel",
    "cancel_all_active",
    "create_token",
    "current_token",
]
