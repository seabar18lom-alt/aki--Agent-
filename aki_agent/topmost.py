"""aki-agent v1.11.0 — 최상단 오버레이(항상 위) · 클릭 투과 공용 헬퍼.

호출어 팝업(`wake_popup.py`)과 시계 위 미니 위젯(`mini_widget.py`)이 함께 쓴다.

핵심 원칙:
- **포커스(게임 키보드 입력)를 빼앗지 않는다**: Windows에서는
  `SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)`
  로 최상단 Z-오더만 다시 올리고 `SetForegroundWindow`/`activateWindow`는 부르지 않는다.
- **정직한 한계**: 창모드·테두리 없는 전체창모드(borderless fullscreen) 위에는 항상 최상단으로 뜨지만,
  구형 독점 전체화면(exclusive fullscreen) 게임은 Windows OS/DirectX 제약으로 가려질 수 있다.
- 표준 라이브러리만 사용한다(ctypes는 Windows에서만 실제 호출). 비Windows·HWND 없음·ctypes 실패는
  예외 없이 `False`를 돌려주는 안전 폴백이다(Linux 테스트·오프스크린 안전).
- PySide6는 `raise_qt_topmost`/`set_qt_click_through` 안에서만 지연 import 한다.
"""

from __future__ import annotations

import ctypes
import sys
from typing import Any

# --- Win32 상수 (user32.SetWindowPos / GetWindowLongPtrW) --------------------
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SWP_NOOWNERZORDER = 0x0200
SWP_NOSENDCHANGING = 0x0400

# v1.11.0 최상단 재고정 플래그: 위치·크기 유지 + 활성화(포커스) 없음 + 표시
TOPMOST_SWP_FLAGS = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW
# 클릭 투과 ex-style 갱신용 플래그
CLICK_THROUGH_SWP_FLAGS = SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

#: 독점 전체화면(exclusive fullscreen) 게임 한계 안내 문구(README·설정 공용)
FULLSCREEN_LIMIT_NOTE_KO = (
    "창모드·테두리 없는 전체창모드(borderless fullscreen) 위에는 항상 최상단으로 뜨지만, "
    "구형 독점 전체화면(exclusive fullscreen) 게임은 Windows OS/DirectX 제약으로 가려질 수 있습니다."
)

#: v1.11.0 최상단 재고정 주기 기본값·허용 범위(ms)
DEFAULT_TOPMOST_REFRESH_MS = 1000
MIN_TOPMOST_REFRESH_MS = 100
MAX_TOPMOST_REFRESH_MS = 10000


def clamp_topmost_refresh_ms(value: Any, default: int = DEFAULT_TOPMOST_REFRESH_MS) -> int:
    """`topmost_refresh_ms`를 100~10000ms로 정리한다. 잘못된 값이면 기본 1000ms."""
    if value is None or isinstance(value, bool):
        return int(default)
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)
    if num != num or num in (float("inf"), float("-inf")):  # NaN/Inf
        return int(default)
    return int(max(MIN_TOPMOST_REFRESH_MS, min(MAX_TOPMOST_REFRESH_MS, int(num))))


def _is_windows(platform_name: str | None = None) -> bool:
    name = sys.platform if platform_name is None else str(platform_name)
    return name.lower().startswith("win")


def _load_user32(ctypes_module: Any | None = None) -> Any | None:
    """user32 핸들을 얻는다. 비Windows·실패 시 None."""
    mod = ctypes_module if ctypes_module is not None else ctypes
    try:
        windll = getattr(mod, "windll", None)
        if windll is not None:
            return windll.user32
        win_dll = getattr(mod, "WinDLL", None)
        if callable(win_dll):
            return win_dll("user32", use_last_error=True)
    except Exception:  # noqa: BLE001 - 로드 실패는 안전 폴백
        return None
    return None


def _is_real_ctypes(mod: Any) -> bool:
    return mod is ctypes or getattr(mod, "__name__", "") == "ctypes"


def _as_hwnd(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        hwnd = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return hwnd if hwnd > 0 else 0


def _set_window_pos(
    hwnd_val: int,
    insert_after: int,
    flags: int,
    mod: Any,
    user32: Any,
) -> bool:
    """user32.SetWindowPos 호출 공통부 — 실패 시 예외 없이 False."""
    try:
        set_window_pos = user32.SetWindowPos
        if _is_real_ctypes(mod):
            try:
                wintypes = mod.wintypes
                set_window_pos.argtypes = [
                    wintypes.HWND,
                    wintypes.HWND,
                    mod.c_int,
                    mod.c_int,
                    mod.c_int,
                    mod.c_int,
                    mod.c_uint,
                ]
                set_window_pos.restype = mod.c_int
                res = set_window_pos(
                    wintypes.HWND(hwnd_val), wintypes.HWND(insert_after), 0, 0, 0, 0, flags
                )
            except Exception:  # noqa: BLE001 - 프로토타입 설정 실패 시 기본 변환으로 재시도
                res = set_window_pos(hwnd_val, insert_after, 0, 0, 0, 0, flags)
        else:
            res = set_window_pos(hwnd_val, insert_after, 0, 0, 0, 0, flags)
        return bool(res)
    except Exception:  # noqa: BLE001 - 어떤 실패도 UI 흐름을 막지 않는다
        return False


def apply_win32_topmost(
    hwnd: Any,
    *,
    ctypes_module: Any | None = None,
    platform_name: str | None = None,
) -> bool:
    """Windows에서 `HWND_TOPMOST` + `SWP_NOACTIVATE`로 창을 최상단 Z-오더로 올린다.

    - 포커스를 빼앗지 않는다(`SWP_NOACTIVATE`, `SetForegroundWindow` 미호출).
    - 비Windows(Linux 등)·HWND 없음·ctypes 오류는 예외 없이 `False`.
    - 성공하면 `True`(SetWindowPos가 0이 아닌 값 반환).
    """
    if not _is_windows(platform_name):
        return False
    hwnd_val = _as_hwnd(hwnd)
    if not hwnd_val:
        return False
    mod = ctypes_module if ctypes_module is not None else ctypes
    user32 = _load_user32(mod)
    if user32 is None:
        return False
    return _set_window_pos(hwnd_val, HWND_TOPMOST, TOPMOST_SWP_FLAGS, mod, user32)


def clear_win32_topmost(
    hwnd: Any,
    *,
    ctypes_module: Any | None = None,
    platform_name: str | None = None,
) -> bool:
    """Windows에서 `HWND_NOTOPMOST`로 최상단 고정을 해제한다(포커스 비탈취, 안전 폴백)."""
    if not _is_windows(platform_name):
        return False
    hwnd_val = _as_hwnd(hwnd)
    if not hwnd_val:
        return False
    mod = ctypes_module if ctypes_module is not None else ctypes
    user32 = _load_user32(mod)
    if user32 is None:
        return False
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    return _set_window_pos(hwnd_val, HWND_NOTOPMOST, flags, mod, user32)


def set_win32_click_through(
    hwnd: Any,
    enabled: bool,
    *,
    ctypes_module: Any | None = None,
    platform_name: str | None = None,
) -> bool:
    """Windows ex-style에 `WS_EX_TRANSPARENT`(+`WS_EX_LAYERED`·`WS_EX_NOACTIVATE`)를 켜거나 끈다.

    켜면 게임 중 마우스 클릭이 위젯을 통과한다. 비Windows·실패 시 `False`.
    """
    if not _is_windows(platform_name):
        return False
    hwnd_val = _as_hwnd(hwnd)
    if not hwnd_val:
        return False
    mod = ctypes_module if ctypes_module is not None else ctypes
    user32 = _load_user32(mod)
    if user32 is None:
        return False
    try:
        get_long = getattr(user32, "GetWindowLongPtrW", None) or getattr(user32, "GetWindowLongW", None)
        set_long = getattr(user32, "SetWindowLongPtrW", None) or getattr(user32, "SetWindowLongW", None)
        if get_long is None or set_long is None:
            return False
        current = int(get_long(hwnd_val, GWL_EXSTYLE))
        if isinstance(current, bool):  # pragma: no cover - 방어
            current = 0
        if enabled:
            new_style = current | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE
        else:
            new_style = current & ~(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)
        set_long(hwnd_val, GWL_EXSTYLE, new_style)
        set_window_pos = getattr(user32, "SetWindowPos", None)
        if set_window_pos is not None:
            set_window_pos(hwnd_val, 0, 0, 0, 0, 0, CLICK_THROUGH_SWP_FLAGS)
        return True
    except Exception:  # noqa: BLE001
        return False


def raise_qt_topmost(
    widget: Any,
    *,
    always_on_top: bool = True,
    win32: bool = True,
    ctypes_module: Any | None = None,
    platform_name: str | None = None,
) -> bool:
    """Qt 위젯을 최상단으로 올린다 — 포커스 비탈취(`activateWindow` 미호출).

    1) `always_on_top=True`면 `Qt.WindowStaysOnTopHint`를 보장한다(없으면 설정 후 다시 표시).
    2) `raise_()`만 부르고 `activateWindow()`는 부르지 않는다.
    3) Windows에서는 `apply_win32_topmost(hwnd)`로 `HWND_TOPMOST` + `SWP_NOACTIVATE` 재적용.
    반환값은 Win32 `SetWindowPos` 성공 여부(비Windows·실패 시 `False`).
    """
    try:
        from PySide6.QtCore import Qt

        if always_on_top:
            flags = widget.windowFlags()
            if not (flags & Qt.WindowType.WindowStaysOnTopHint):
                widget.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
                if widget.isVisible():
                    widget.show()
        widget.raise_()
    except Exception:  # noqa: BLE001 - Qt 쪽 실패도 Win32 시도로 이어 간다
        pass
    if not win32:
        return False
    try:
        hwnd = _as_hwnd(widget.winId())
    except Exception:  # noqa: BLE001
        return False
    if not hwnd:
        return False
    return apply_win32_topmost(hwnd, ctypes_module=ctypes_module, platform_name=platform_name)


def set_qt_stays_on_top(widget: Any, enabled: bool) -> None:
    """`Qt.WindowStaysOnTopHint`를 켜고 끈다(표시 중이었다면 다시 표시). Windows에서는 최상단 고정을 해제한다."""
    try:
        from PySide6.QtCore import Qt

        was_visible = bool(widget.isVisible())
        widget.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, bool(enabled))
        if was_visible:
            widget.show()
        if not enabled:
            hwnd = _as_hwnd(widget.winId())
            if hwnd:
                clear_win32_topmost(hwnd)
        elif was_visible:
            raise_qt_topmost(widget, always_on_top=True)
    except Exception:  # noqa: BLE001
        pass


def set_qt_click_through(
    widget: Any,
    enabled: bool,
    *,
    ctypes_module: Any | None = None,
    platform_name: str | None = None,
) -> bool:
    """Qt `WindowTransparentForInput` + Windows `WS_EX_TRANSPARENT`로 클릭 투과를 켜고 끈다."""
    try:
        from PySide6.QtCore import Qt

        was_visible = bool(widget.isVisible())
        widget.setWindowFlag(Qt.WindowType.WindowTransparentForInput, bool(enabled))
        if was_visible:
            widget.show()
            widget.raise_()
    except Exception:  # noqa: BLE001
        pass
    try:
        hwnd = _as_hwnd(widget.winId())
    except Exception:  # noqa: BLE001
        return False
    if not hwnd:
        return False
    return set_win32_click_through(hwnd, bool(enabled), ctypes_module=ctypes_module, platform_name=platform_name)
