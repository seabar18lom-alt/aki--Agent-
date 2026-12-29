"""aki-agent v1.11.0 — 작업표시줄 시계 위 투명 미니 위젯 (보이스 전용: 텍스트 입력칸 없음).

하연님 확정(2026-12-29): "그래 그거야" + "부르면 제일 위에 뜨게하는 것도 넣자 게임이든 뭐든 젤 위에뜨기"
- 프레임리스 · 투명 배경 · 작업표시줄 미표시(`Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool`).
- 기본 위치: **주 모니터 우하단 작업표시줄 시계 바로 위** — `availableGeometry`(작업표시줄 제외 영역)의
  오른쪽 아래 모서리에서 안쪽으로 `DEFAULT_MARGIN`만큼 띄운 자리. 드래그로 옮기면 위치를 기억한다
  (`config.hud.widget_x` / `widget_y`).
- 표시 내용: `v0.4` 투명 아키 캐릭터 슬롯을 예약한 자리에 `AppearanceBridge` 실시간 구독으로 반응하는
  미니 오브/링 플레이스홀더(`idle`/`talking`/`working` · 감정 색 · RMS 반응) + 작은 이름 라벨 `AKI` +
  현재 상태 표시 점.
- 클릭: `HudWindow` 열기/토글. 우클릭 메뉴: `HUD 상태창`, `승인 대기 (N건)`, `항상 위 유지`,
  `클릭 투과`, `위젯 숨기기`.
- `click_through` 옵션(기본 `False`): 켜면 Qt `WindowTransparentForInput` + Windows `WS_EX_TRANSPARENT`로
  게임 중 마우스 클릭이 위젯을 통과한다.
- 항상 위/최상단 재고정(`raise_on_top`, `topmost_refresh_ms` 기본 1000ms)은 `aki_agent/topmost.py` 공용
  헬퍼를 쓴다 — `HWND_TOPMOST` + `SWP_NOACTIVATE`(포커스 비탈취). 구형 독점 전체화면 게임은 Windows
  OS/DirectX 제약으로 가려질 수 있다(한계 그대로 명시).

원칙:
- PySide6는 `create_mini_widget()` 안에서만 지연(lazy) import 한다(헤드리스 단위 테스트·CLI 안전).
- `QLineEdit`·`QTextEdit`·`QPlainTextEdit` 같은 텍스트 입력 위젯이 전혀 없다(v1.2.0 보이스 전용 규칙).
- 표준 라이브러리 + 기존 모듈만 사용한다(무거운 패키지 추가 없음).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from aki_agent.appearance_bridge import (
    DEFAULT_EMOTION,
    build_state_message,
    clamp_rms,
    safe_base,
    safe_emotion,
)
from aki_agent.hud_window import (
    BASE_LABELS_KO,
    EMOTION_LABELS_KO,
    HUD_BASE_COLORS,
    HUD_EMOTION_COLORS,
)
from aki_agent.topmost import (
    DEFAULT_TOPMOST_REFRESH_MS,
    FULLSCREEN_LIMIT_NOTE_KO,
    MAX_TOPMOST_REFRESH_MS,
    MIN_TOPMOST_REFRESH_MS,
    TOPMOST_SWP_FLAGS,
    apply_win32_topmost,
    clamp_topmost_refresh_ms,
    raise_qt_topmost,
    set_qt_click_through,
    set_qt_stays_on_top,
    set_win32_click_through,
)

DEFAULT_WIDGET_WIDTH = 88
DEFAULT_WIDGET_HEIGHT = 112
DEFAULT_MARGIN = 10

ORB_SIZE = 60
NAME_LABEL_TEXT = "AKI"

WIDGET_BASE_COLORS: dict[str, str] = dict(HUD_BASE_COLORS)
WIDGET_EMOTION_COLORS: dict[str, str] = dict(HUD_EMOTION_COLORS)

__all__ = [
    "DEFAULT_MARGIN",
    "DEFAULT_TOPMOST_REFRESH_MS",
    "DEFAULT_WIDGET_HEIGHT",
    "DEFAULT_WIDGET_WIDTH",
    "FULLSCREEN_LIMIT_NOTE_KO",
    "HudConfig",
    "MINI_WIDGET_CONTEXT_LABELS",
    "NAME_LABEL_TEXT",
    "TOP_LEVEL_HINT_KO",
    "apply_win32_topmost",
    "clamp_to_geometry",
    "compute_default_position",
    "create_mini_widget",
    "format_pending_approvals_label",
    "load_hud_config",
    "resolve_widget_position",
    "set_win32_click_through",
]

MINI_WIDGET_CONTEXT_LABELS: tuple[str, ...] = (
    "📊 HUD 상태창",
    "⏳ 승인 대기",
    "📌 항상 위 유지",
    "🖱️ 클릭 투과",
    "🙈 위젯 숨기기",
)

TOP_LEVEL_HINT_KO = (
    "클릭: HUD 상태창 열기/닫기 · 우클릭: HUD 상태창, 승인 대기, 항상 위 유지, 클릭 투과, 위젯 숨기기 · "
    + FULLSCREEN_LIMIT_NOTE_KO
)


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    return default


def _as_int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num):
        return None
    return int(round(num))


@dataclass(slots=True)
class HudConfig:
    """`config.hud` 설정 (v1.11.0)."""

    mini_widget_enabled: bool = True
    always_on_top: bool = True
    click_through: bool = False
    widget_x: int | None = None
    widget_y: int | None = None
    topmost_refresh_ms: int = DEFAULT_TOPMOST_REFRESH_MS

    @classmethod
    def from_mapping(cls, raw: Any = None) -> "HudConfig":
        if isinstance(raw, HudConfig):
            return HudConfig(
                mini_widget_enabled=raw.mini_widget_enabled,
                always_on_top=raw.always_on_top,
                click_through=raw.click_through,
                widget_x=raw.widget_x,
                widget_y=raw.widget_y,
                topmost_refresh_ms=raw.topmost_refresh_ms,
            )
        if not isinstance(raw, Mapping):
            return cls()
        section: Any = raw
        if isinstance(raw.get("hud"), Mapping):
            section = raw.get("hud")
        return cls(
            mini_widget_enabled=_as_bool(section.get("mini_widget_enabled"), True),
            always_on_top=_as_bool(section.get("always_on_top"), True),
            click_through=_as_bool(section.get("click_through"), False),
            widget_x=_as_int_or_none(section.get("widget_x")),
            widget_y=_as_int_or_none(section.get("widget_y")),
            topmost_refresh_ms=clamp_topmost_refresh_ms(section.get("topmost_refresh_ms")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mini_widget_enabled": bool(self.mini_widget_enabled),
            "always_on_top": bool(self.always_on_top),
            "click_through": bool(self.click_through),
            "widget_x": self.widget_x,
            "widget_y": self.widget_y,
            "topmost_refresh_ms": int(self.topmost_refresh_ms),
        }


def load_hud_config(raw: Any = None) -> HudConfig:
    """`AgentConfig` 또는 `config/agent.json` raw dict에서 `HudConfig`를 읽는다(기본값 병합)."""
    if isinstance(raw, HudConfig):
        return HudConfig.from_mapping(raw)
    if hasattr(raw, "hud") and not isinstance(raw, Mapping):
        try:
            return HudConfig.from_mapping({"hud": getattr(raw, "hud")})
        except Exception:  # noqa: BLE001
            return HudConfig()
    return HudConfig.from_mapping(raw)


def format_pending_approvals_label(count: Any) -> str:
    """우클릭 메뉴용 승인 대기 문구 — `⏳ 승인 대기 (N건)`."""
    try:
        n = int(count)
    except (TypeError, ValueError):
        n = 0
    return f"⏳ 승인 대기 ({max(0, n)}건)"


# ---------------------------------------------------------------------------
# 좌표 계산 (순수 함수 — Qt 없이 단위 테스트 가능)
# ---------------------------------------------------------------------------


def _geo_tuple(geo: Any) -> tuple[int, int, int, int]:
    """QRect·dict·(x, y, w, h) 튜플을 (x, y, w, h) 정수 튜플로 바꾼다."""
    if geo is None:
        return (0, 0, 0, 0)
    if isinstance(geo, Mapping):
        return (
            int(geo.get("x", 0)),
            int(geo.get("y", 0)),
            int(geo.get("width", geo.get("w", 0))),
            int(geo.get("height", geo.get("h", 0))),
        )
    if all(hasattr(geo, attr) for attr in ("x", "y", "width", "height")):
        x = geo.x() if callable(geo.x) else geo.x
        y = geo.y() if callable(geo.y) else geo.y
        w = geo.width() if callable(geo.width) else geo.width
        h = geo.height() if callable(geo.height) else geo.height
        return (int(x), int(y), int(w), int(h))
    try:
        x, y, w, h = geo  # type: ignore[misc]
        return (int(x), int(y), int(w), int(h))
    except Exception:  # noqa: BLE001
        return (0, 0, 0, 0)


def clamp_to_geometry(
    x: Any,
    y: Any,
    widget_w: int,
    widget_h: int,
    geo: Any,
) -> tuple[int, int]:
    """위젯이 화면(가용 영역) 밖으로 완전히 나가지 않도록 좌표를 가둔다."""
    gx, gy, gw, gh = _geo_tuple(geo)
    try:
        px = int(round(float(x)))
        py = int(round(float(y)))
    except (TypeError, ValueError, OverflowError):
        px, py = gx, gy
    max_x = gx + max(0, gw - int(widget_w))
    max_y = gy + max(0, gh - int(widget_h))
    return max(gx, min(px, max_x)), max(gy, min(py, max_y))


def compute_default_position(
    geo: Any,
    widget_w: int = DEFAULT_WIDGET_WIDTH,
    widget_h: int = DEFAULT_WIDGET_HEIGHT,
    margin: int = DEFAULT_MARGIN,
) -> tuple[int, int]:
    """주 모니터 `availableGeometry`(작업표시줄 제외)의 우하단 = 작업표시줄 시계 바로 위 기본 좌표."""
    gx, gy, gw, gh = _geo_tuple(geo)
    x = gx + gw - int(widget_w) - int(margin)
    y = gy + gh - int(widget_h) - int(margin)
    return clamp_to_geometry(x, y, widget_w, widget_h, geo)


def resolve_widget_position(
    config: Any,
    geo: Any,
    widget_w: int = DEFAULT_WIDGET_WIDTH,
    widget_h: int = DEFAULT_WIDGET_HEIGHT,
    margin: int = DEFAULT_MARGIN,
) -> tuple[int, int]:
    """저장된 위치(`widget_x`/`widget_y`)가 있으면 복원(화면 안으로 클램프), 없으면 기본 우하단."""
    cfg = load_hud_config(config)
    if cfg.widget_x is not None and cfg.widget_y is not None:
        return clamp_to_geometry(cfg.widget_x, cfg.widget_y, widget_w, widget_h, geo)
    return compute_default_position(geo, widget_w, widget_h, margin)


def widget_tooltip_text(base: Any = "idle", emotion: Any = DEFAULT_EMOTION) -> str:
    """미니 위젯 툴팁 — `AKI · 대기 · 중립` + 조작/한계 안내."""
    b = safe_base(base)
    e = safe_emotion(emotion)
    return (
        f"{NAME_LABEL_TEXT} · {BASE_LABELS_KO.get(b, b)} · {EMOTION_LABELS_KO.get(e, e)}\n"
        + TOP_LEVEL_HINT_KO
    )


def create_mini_widget(
    *,
    bridge: Any | None = None,
    config: Any | None = None,
    on_click: Callable[[], Any] | None = None,
    on_toggle_hud: Callable[[], Any] | None = None,
    on_open_approvals: Callable[[], Any] | None = None,
    pending_approvals: Callable[[], Any] | None = None,
    on_toggle_always_on_top: Callable[[bool], Any] | None = None,
    on_toggle_click_through: Callable[[bool], Any] | None = None,
    on_hide: Callable[[], Any] | None = None,
    on_position_changed: Callable[[int, int], Any] | None = None,
    parent: Any | None = None,
) -> Any:
    """PySide6 투명 미니 위젯 인스턴스를 만든다(지연 import)."""
    from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QPainter, QPen, QRadialGradient
    from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMenu, QSizePolicy, QVBoxLayout, QWidget

    cfg = load_hud_config(config)

    class _MiniOrb(QWidget):
        """v0.4 투명 아키 캐릭터 슬롯 예약 자리 — 미니 오브/링 플레이스홀더(idle/talking/working·감정 색·RMS)."""

        def __init__(self) -> None:
            super().__init__()
            self.setObjectName("miniOrb")
            self.setFixedSize(ORB_SIZE, ORB_SIZE)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self._base = "idle"
            self._emotion = DEFAULT_EMOTION
            self._rms = 0.0
            self._phase = 0.0
            self._timer = QTimer(self)
            self._timer.setInterval(50)
            self._timer.timeout.connect(self._tick)

        # -- 상태 API -------------------------------------------------------
        def set_appearance(self, base: Any = "idle", emotion: Any = DEFAULT_EMOTION, rms: Any = 0.0) -> None:
            self._base = safe_base(base)
            self._emotion = safe_emotion(emotion)
            self._rms = clamp_rms(rms)
            self.update()

        def set_rms(self, rms: Any) -> None:
            self._rms = clamp_rms(rms)
            self.update()

        def appearance(self) -> dict[str, Any]:
            return {"base": self._base, "emotion": self._emotion, "rms": self._rms}

        def start_animation(self) -> None:
            if not self._timer.isActive():
                self._timer.start()

        def stop_animation(self) -> None:
            if self._timer.isActive():
                self._timer.stop()

        def is_animating(self) -> bool:
            return bool(self._timer.isActive())

        def _tick(self) -> None:
            self._phase = (self._phase + 0.11) % (math.pi * 200.0)
            if self.isVisible():
                self.update()

        def _level(self) -> float:
            if self._base == "talking" and self._rms <= 0.0:
                # TTS RMS가 아직 연결되지 않은 플레이스홀더: 말하는 동안 합성 맥동으로 반응
                return 0.45 + 0.35 * abs(math.sin(self._phase * 1.7))
            return self._rms

        # -- 그리기 ---------------------------------------------------------
        def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt 시그니처
            del event
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w = float(self.width())
            h = float(self.height())
            cx, cy = w / 2.0, h / 2.0
            size = min(w, h)
            base_r = size * 0.30
            level = self._level()
            base_color = QColor(WIDGET_BASE_COLORS.get(self._base, WIDGET_BASE_COLORS["idle"]))
            emo_color = QColor(WIDGET_EMOTION_COLORS.get(self._emotion, WIDGET_EMOTION_COLORS["neutral"]))
            phase = self._phase

            # 1) 외곽 글로우
            glow_r = base_r * (1.7 + 0.35 * level + (0.05 * math.sin(phase) if self._base == "idle" else 0.0))
            grad = QRadialGradient(QPointF(cx, cy), glow_r)
            c0 = QColor(base_color)
            c0.setAlpha(110)
            c1 = QColor(base_color)
            c1.setAlpha(0)
            grad.setColorAt(0.0, c0)
            grad.setColorAt(1.0, c1)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

            # 2) 코어 오브
            core_r = base_r * (0.92 + 0.10 * level)
            core_grad = QRadialGradient(QPointF(cx - core_r * 0.3, cy - core_r * 0.35), core_r * 1.6)
            highlight = QColor(base_color).lighter(155)
            dark = QColor(base_color).darker(320)
            core_grad.setColorAt(0.0, highlight)
            core_grad.setColorAt(0.55, base_color)
            core_grad.setColorAt(1.0, dark)
            p.setBrush(core_grad)
            p.setPen(QPen(QColor(255, 255, 255, 46), 1.0))
            p.drawEllipse(QPointF(cx, cy), core_r, core_r)

            # 3) 감정 오버레이 점
            emo_r = core_r * 0.30
            ecol = QColor(emo_color)
            ecol.setAlpha(215)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ecol)
            p.drawEllipse(QPointF(cx, cy), emo_r, emo_r)

            # 4) 상태별 링
            if self._base == "talking":
                for i in range(2):
                    frac = (phase * 0.22 + i * 0.5) % 1.0
                    rr = base_r * (1.12 + frac * (0.65 + 0.45 * level))
                    alpha = int(max(0, 150 * (1.0 - frac)))
                    pen = QPen(QColor(base_color.red(), base_color.green(), base_color.blue(), alpha))
                    pen.setWidthF(1.8)
                    p.setPen(pen)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawEllipse(QPointF(cx, cy), rr, rr)
            elif self._base == "working":
                pen = QPen(base_color)
                pen.setWidthF(2.4)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                rect = QRectF(cx - base_r * 1.32, cy - base_r * 1.32, base_r * 2.64, base_r * 2.64)
                start_deg = int((phase * 95.0) % 360.0)
                p.drawArc(rect, int(start_deg * 16), int(110 * 16))
            else:
                breathe = 0.5 + 0.5 * math.sin(phase * 0.9)
                rr = base_r * (1.30 + 0.10 * breathe)
                pen = QPen(QColor(base_color.red(), base_color.green(), base_color.blue(), int(70 + 80 * breathe)))
                pen.setWidthF(1.5)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(cx, cy), rr, rr)
            p.end()

    class MiniWidget(QWidget):
        """작업표시줄 시계 위 투명 미니 위젯 (보이스 전용 — 텍스트 입력칸 없음)."""

        clicked = Signal()
        hud_requested = Signal()
        approvals_requested = Signal()
        always_on_top_changed = Signal(bool)
        click_through_changed = Signal(bool)
        hidden_requested = Signal()
        position_changed = Signal(int, int)
        visibility_changed = Signal(bool)

        def __init__(self) -> None:
            flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
            if cfg.always_on_top:
                flags |= Qt.WindowType.WindowStaysOnTopHint
            super().__init__(parent, flags)
            self.setObjectName("akiMiniWidget")
            self.setWindowTitle("아키 미니 위젯")
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setFixedSize(DEFAULT_WIDGET_WIDTH, DEFAULT_WIDGET_HEIGHT)
            self.setToolTip(widget_tooltip_text("idle", DEFAULT_EMOTION))
            self.config: HudConfig = HudConfig.from_mapping(cfg)
            self._on_click = on_click
            self._on_toggle_hud = on_toggle_hud
            self._on_open_approvals = on_open_approvals
            self._pending_approvals = pending_approvals
            self._on_toggle_always_on_top = on_toggle_always_on_top
            self._on_toggle_click_through = on_toggle_click_through
            self._on_hide = on_hide
            self._on_position_changed = on_position_changed
            self._drag_offset: Any | None = None
            self._dragged = False
            self._user_moved = bool(self.config.widget_x is not None and self.config.widget_y is not None)
            self.appearance_state: dict[str, Any] = build_state_message()
            self._menu: Any | None = None
            self._menu_actions: dict[str, Any] = {}

            root = QVBoxLayout(self)
            root.setContentsMargins(4, 4, 4, 4)
            root.setSpacing(0)
            self.orb = _MiniOrb()
            root.addWidget(self.orb, 0, Qt.AlignmentFlag.AlignHCenter)
            root.addStretch(1)

            name_row = QHBoxLayout()
            name_row.setContentsMargins(0, 0, 0, 2)
            name_row.setSpacing(4)
            name_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.status_dot = QLabel("●")
            self.status_dot.setObjectName("miniStatusDot")
            self.status_dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.status_dot.setStyleSheet(
                f"color: {WIDGET_BASE_COLORS['idle']}; background: transparent; border: none; font-size: 10px;"
            )
            self.name_label = QLabel(NAME_LABEL_TEXT)
            self.name_label.setObjectName("miniNameLabel")
            self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.name_label.setStyleSheet(
                "color: #E2E8F0; background: transparent; border: none; "
                "font-family: 'Malgun Gothic', 'Segoe UI', sans-serif; font-size: 10px; font-weight: 700;"
            )
            name_row.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
            name_row.addWidget(self.name_label, 0, Qt.AlignmentFlag.AlignVCenter)
            root.addLayout(name_row)

            # 최상단 재고정 타이머(기본 1000ms · 위젯이 보이는 동안만 동작)
            self._topmost_timer = QTimer(self)
            self._topmost_timer.setInterval(int(self.config.topmost_refresh_ms))
            self._topmost_timer.timeout.connect(self._refresh_topmost)

            self._unsubscribe: Any = None
            if bridge is not None and hasattr(bridge, "subscribe"):
                self._unsubscribe = bridge.subscribe(self.apply_appearance_state)
                last = getattr(bridge, "last_state", None)
                if isinstance(last, Mapping):
                    self.apply_appearance_state(dict(last))

            self._apply_position(save=False)

        # -- 외형 상태 -------------------------------------------------------
        def apply_appearance_state(self, message: Any) -> None:
            """AppearanceBridge가 보낸(또는 검증한) 상태를 미니 오브·상태 점에 반영한다."""
            msg = message if isinstance(message, Mapping) else {}
            normalized = build_state_message(
                base=msg.get("base", "idle"),
                emotion=msg.get("emotion", DEFAULT_EMOTION),
                duration_ms=msg.get("durationMs", 4000),
                rms=msg.get("rms", 0.0),
            )
            self.appearance_state = normalized
            self.orb.set_appearance(normalized["base"], normalized["emotion"], normalized["rms"])
            color = WIDGET_BASE_COLORS.get(normalized["base"], WIDGET_BASE_COLORS["idle"])
            self.status_dot.setStyleSheet(
                f"color: {color}; background: transparent; border: none; font-size: 10px;"
            )
            self.setToolTip(widget_tooltip_text(normalized["base"], normalized["emotion"]))

        def current_appearance(self) -> dict[str, Any]:
            return self.orb.appearance()

        def status_text(self) -> str:
            state = self.appearance_state
            return f"{BASE_LABELS_KO.get(state.get('base', 'idle'), '대기')} · {EMOTION_LABELS_KO.get(state.get('emotion', 'neutral'), '중립')}"

        # -- 위치 -------------------------------------------------------------
        def _screen_geometry(self) -> tuple[int, int, int, int]:
            app = QApplication.instance()
            screen = app.primaryScreen() if app is not None else None
            geo = screen.availableGeometry() if screen is not None else None
            if geo is None:
                return (0, 0, 1920, 1040)
            return (int(geo.x()), int(geo.y()), int(geo.width()), int(geo.height()))

        def _apply_position(self, *, save: bool = True) -> None:
            geo = self._screen_geometry()
            x, y = resolve_widget_position(self.config, geo, self.width(), self.height(), DEFAULT_MARGIN)
            self.move(x, y)
            if save:
                self._notify_position()

        def _notify_position(self) -> None:
            pos = self.pos()
            self.config.widget_x = int(pos.x())
            self.config.widget_y = int(pos.y())
            self.position_changed.emit(int(pos.x()), int(pos.y()))
            if callable(self._on_position_changed):
                try:
                    self._on_position_changed(int(pos.x()), int(pos.y()))
                except Exception:  # noqa: BLE001
                    pass

        def reset_position(self) -> None:
            """저장된 위치를 버리고 기본(우하단 시계 위)으로 되돌린다."""
            self.config.widget_x = None
            self.config.widget_y = None
            self._user_moved = False
            self._apply_position(save=False)

        # -- 최상단 -----------------------------------------------------------
        def raise_on_top(self) -> bool:
            """최상단으로 올린다 — 포커스 비탈취(`NOACTIVATE`). always_on_top=False면 raise_만."""
            if not self.config.always_on_top:
                try:
                    self.raise_()
                except Exception:  # noqa: BLE001
                    pass
                return False
            ok = raise_qt_topmost(self, always_on_top=True)
            if self.isVisible() and not self._topmost_timer.isActive():
                self._topmost_timer.start()
            return bool(ok)

        def _refresh_topmost(self) -> None:
            if not self.isVisible() or not self.config.always_on_top:
                return
            try:
                hwnd = int(self.winId())
            except Exception:  # noqa: BLE001
                return
            apply_win32_topmost(hwnd)

        def is_topmost_refresh_active(self) -> bool:
            return bool(self._topmost_timer.isActive())

        def topmost_refresh_interval_ms(self) -> int:
            return int(self._topmost_timer.interval())

        def set_topmost_refresh_ms(self, ms: Any) -> int:
            interval = clamp_topmost_refresh_ms(ms)
            self.config.topmost_refresh_ms = interval
            self._topmost_timer.setInterval(interval)
            return interval

        # -- 표시 -------------------------------------------------------------
        def show_widget(self) -> None:
            if not self._user_moved and self.config.widget_x is None:
                self._apply_position(save=False)
            self.show()
            self.orb.start_animation()
            self.raise_on_top()
            if self.config.always_on_top and not self._topmost_timer.isActive():
                self._topmost_timer.start()
            self.visibility_changed.emit(True)

        def hide_widget(self) -> None:
            self._topmost_timer.stop()
            self.orb.stop_animation()
            self.hide()
            self.visibility_changed.emit(False)

        def toggle_visible(self) -> bool:
            if self.isVisible():
                self.hide_widget()
                return False
            self.show_widget()
            return True

        def is_widget_visible(self) -> bool:
            return bool(self.isVisible())

        # -- 설정 토글 --------------------------------------------------------
        def set_always_on_top(self, enabled: bool) -> None:
            value = bool(enabled)
            self.config.always_on_top = value
            set_qt_stays_on_top(self, value)
            if value:
                if self.isVisible():
                    self.raise_on_top()
            else:
                self._topmost_timer.stop()
            self.always_on_top_changed.emit(value)
            if callable(self._on_toggle_always_on_top):
                try:
                    self._on_toggle_always_on_top(value)
                except Exception:  # noqa: BLE001
                    pass
            self._sync_menu_checks()

        def is_always_on_top(self) -> bool:
            return bool(self.config.always_on_top)

        def set_click_through(self, enabled: bool) -> None:
            value = bool(enabled)
            self.config.click_through = value
            set_qt_click_through(self, value)
            self.click_through_changed.emit(value)
            if callable(self._on_toggle_click_through):
                try:
                    self._on_toggle_click_through(value)
                except Exception:  # noqa: BLE001
                    pass
            self._sync_menu_checks()

        def is_click_through(self) -> bool:
            return bool(self.config.click_through)

        def apply_config(self, config: Any) -> None:
            """외부에서 바뀐 `config.hud`를 위젯에 반영한다."""
            new_cfg = load_hud_config(config)
            self.set_topmost_refresh_ms(new_cfg.topmost_refresh_ms)
            if bool(new_cfg.always_on_top) != bool(self.config.always_on_top):
                self.set_always_on_top(bool(new_cfg.always_on_top))
            if bool(new_cfg.click_through) != bool(self.config.click_through):
                self.set_click_through(bool(new_cfg.click_through))

        # -- 우클릭 메뉴 ------------------------------------------------------
        def _pending_count(self) -> int:
            fn = self._pending_approvals
            if callable(fn):
                try:
                    return max(0, int(fn() or 0))
                except Exception:  # noqa: BLE001
                    return 0
            return 0

        def build_context_menu(self) -> Any:
            """우클릭 메뉴: HUD 상태창 · 승인 대기 (N건) · 항상 위 유지 · 클릭 투과 · 위젯 숨기기."""
            if self._menu is not None:
                try:
                    self._menu.deleteLater()
                except Exception:  # noqa: BLE001
                    pass
            menu = QMenu(self)
            act_hud = menu.addAction("📊 HUD 상태창")
            act_hud.triggered.connect(lambda *_a: self._request_hud())
            count = self._pending_count()
            act_approvals = menu.addAction(format_pending_approvals_label(count))
            act_approvals.setEnabled(count > 0 or callable(self._on_open_approvals))
            act_approvals.triggered.connect(lambda *_a: self._request_approvals())
            menu.addSeparator()
            act_top = menu.addAction("📌 항상 위 유지")
            act_top.setCheckable(True)
            act_top.setChecked(bool(self.config.always_on_top))
            act_top.toggled.connect(self.set_always_on_top)
            act_click = menu.addAction("🖱️ 클릭 투과")
            act_click.setCheckable(True)
            act_click.setChecked(bool(self.config.click_through))
            act_click.toggled.connect(self.set_click_through)
            menu.addSeparator()
            act_hide = menu.addAction("🙈 위젯 숨기기")
            act_hide.triggered.connect(lambda *_a: self._request_hide())
            self._menu = menu
            self._menu_actions = {
                "hud": act_hud,
                "approvals": act_approvals,
                "always_on_top": act_top,
                "click_through": act_click,
                "hide": act_hide,
            }
            return menu

        def _sync_menu_checks(self) -> None:
            act_top = self._menu_actions.get("always_on_top")
            if act_top is not None:
                try:
                    act_top.blockSignals(True)
                    act_top.setChecked(bool(self.config.always_on_top))
                    act_top.blockSignals(False)
                except Exception:  # noqa: BLE001
                    pass
            act_click = self._menu_actions.get("click_through")
            if act_click is not None:
                try:
                    act_click.blockSignals(True)
                    act_click.setChecked(bool(self.config.click_through))
                    act_click.blockSignals(False)
                except Exception:  # noqa: BLE001
                    pass

        def _request_hud(self) -> None:
            self.clicked.emit()
            if callable(self._on_click):
                try:
                    self._on_click()
                    return
                except Exception:  # noqa: BLE001
                    pass
            if callable(self._on_toggle_hud):
                try:
                    self._on_toggle_hud()
                    return
                except Exception:  # noqa: BLE001
                    pass
            self.hud_requested.emit()

        def _request_approvals(self) -> None:
            self.approvals_requested.emit()
            if callable(self._on_open_approvals):
                try:
                    self._on_open_approvals()
                except Exception:  # noqa: BLE001
                    pass

        def _request_hide(self) -> None:
            self.hidden_requested.emit()
            if callable(self._on_hide):
                try:
                    self._on_hide()
                    return
                except Exception:  # noqa: BLE001
                    pass
            self.hide_widget()

        # -- Qt 이벤트 -------------------------------------------------------
        def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
            menu = self.build_context_menu()
            try:
                menu.exec(event.globalPos())
            except Exception:  # noqa: BLE001
                pass

        def mousePressEvent(self, event: Any) -> None:  # noqa: N802
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                self._dragged = False
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
            if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
                new_pos = event.globalPosition().toPoint() - self._drag_offset
                if new_pos != self.pos():
                    self._dragged = True
                    self._user_moved = True
                    self.move(new_pos)
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
            if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
                was_drag = self._dragged
                self._drag_offset = None
                self._dragged = False
                if was_drag:
                    geo = self._screen_geometry()
                    x, y = clamp_to_geometry(self.x(), self.y(), self.width(), self.height(), geo)
                    self.move(x, y)
                    self._notify_position()
                else:
                    self._request_hud()
                event.accept()
                return
            super().mouseReleaseEvent(event)

        def showEvent(self, event: Any) -> None:  # noqa: N802
            super().showEvent(event)

        def hideEvent(self, event: Any) -> None:  # noqa: N802
            self._topmost_timer.stop()
            self.orb.stop_animation()
            super().hideEvent(event)

        def dispose(self) -> None:
            self._topmost_timer.stop()
            self.orb.stop_animation()
            if callable(self._unsubscribe):
                try:
                    self._unsubscribe()
                except Exception:  # noqa: BLE001
                    pass
                self._unsubscribe = None
            self.close()
            self.deleteLater()

    return MiniWidget()
