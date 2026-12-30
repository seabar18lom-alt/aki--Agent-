"""aki-agent v0.8.0 실제 측정 기반 진행률 추적 · 표시 모듈.

원칙 (v0.8.0 요청: "업데이트하거나 뭔가 작업을 진행할 때 퍼센트나 작업 중이라는 걸 시각적으로 표시")
- 퍼센트는 **실제로 셀 수 있는 값**에서만 계산한다.
  * 바이트: 실제 내려받은 바이트 / Content-Length(전체 바이트) → `compute_percent(done, total)`
  * 단계: 단계 총 개수 중 현재 단계(n/N)는 단계 표시로만 보여 주고, 임의의 퍼센트를 만들지 않는다.
- 시계는 주입 가능(`clock`)해 테스트에서 경과 시간을 고정할 수 있다.
- 유휴(idle)일 때는 아무것도 표시하지 않는다. busy만 보이고 done/failed는 UI가 3초 표시 후 숨긴다.
- 설정 `progress.enabled`(기본 true)로 끌 수 있다.
- PySide6 진행 카드(`create_progress_card`)는 함수 안에서만 지연 import한다(헤드리스 테스트 안전).
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

LONG_RUNNING_SEC = 180.0  # 3분 이상이면 "오래 걸리고 있어요..." 문구
STATE_IDLE = "idle"
STATE_BUSY = "busy"
STATE_DONE = "done"
STATE_FAILED = "failed"

DONE_VISIBLE_SEC = 3.0


def compute_percent(done: float, total: float) -> int | None:
    """실제 측정값으로만 퍼센트(0~100 정수)를 계산한다.

    - total이 없거나 0 이하/비정상 값이면 None(퍼센트를 지어내지 않는다).
    - 음수 done은 0으로, total을 넘는 done은 100으로 클램프한다.
    - 아직 덜 끝난 비율은 내림(99.9% → 99)해서 완료 전 100%가 보이지 않게 한다.
    """
    try:
        d = float(done)
        t = float(total)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(d) and math.isfinite(t)) or t <= 0:
        return None
    if d <= 0:
        return 0
    if d >= t:
        return 100
    return max(0, min(100, int((d / t) * 100.0)))


def format_elapsed(seconds: float) -> str:
    """경과 시간을 사람이 읽기 쉬운 한국어로 표시한다('12초', '1분 05초')."""
    try:
        s = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        s = 0
    if s < 60:
        return f"{s}초"
    minutes, sec = divmod(s, 60)
    if minutes < 60:
        return f"{minutes}분 {sec:02d}초"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}시간 {minutes:02d}분"


def format_size_ko(num_bytes: float) -> str:
    """바이트 수를 KB/MB 단위로 표시한다."""
    try:
        v = max(0.0, float(num_bytes))
    except (TypeError, ValueError):
        return "0 B"
    if v < 1024:
        return f"{int(v)} B"
    kb = v / 1024.0
    if kb < 1024:
        return f"{kb:.0f} KB"
    return f"{kb / 1024.0:.1f} MB"


@dataclass(frozen=True, slots=True)
class ProgressSnapshot:
    """특정 시점의 진행 상태 불변 스냅샷(UI·툴팁·테스트 공용)."""

    state: str = STATE_IDLE
    enabled: bool = True
    title: str = ""
    stage_index: int = 0  # 1-based, 0이면 단계 없음
    stage_total: int = 0
    stage_label: str = ""
    percent: int | None = None
    bytes_done: int = 0
    bytes_total: int = 0
    elapsed_sec: float = 0.0
    message: str = ""
    long_running: bool = False

    @property
    def active(self) -> bool:
        """작업 중(busy)인지."""
        return self.state == STATE_BUSY

    @property
    def idle(self) -> bool:
        return self.state == STATE_IDLE

    @property
    def showable(self) -> bool:
        """UI가 보여 줄 상태인지(유휴는 표시 안 함)."""
        return self.enabled and self.state in (STATE_BUSY, STATE_DONE, STATE_FAILED)

    @property
    def stage_text(self) -> str:
        if self.stage_total > 0 and self.stage_index > 0:
            return f"단계 {min(self.stage_index, self.stage_total)}/{self.stage_total}"
        return ""

    def headline(self) -> str:
        """한 줄 상태 문구. 예: '작업 중 42% — 다운로드', '작업 중 단계 2/4 — 서버 켜는 중'."""
        if self.state == STATE_IDLE:
            return ""
        if self.state == STATE_DONE:
            return self.message or f"{self.title or '작업'} 완료"
        if self.state == STATE_FAILED:
            return self.message or f"{self.title or '작업'} 실패"
        label = self.stage_label or self.title or "작업"
        parts: list[str] = ["작업 중"]
        if self.percent is not None:
            parts.append(f"{self.percent}%")
        if self.stage_text:
            parts.append(self.stage_text)
        line = " ".join(parts)
        if label:
            line += f" — {label}"
        if self.elapsed_sec > 0:
            line += f" ({format_elapsed(self.elapsed_sec)})"
        if self.long_running:
            line += " 오래 걸리고 있어요..."
        return line

    def tooltip_line(self) -> str:
        """트레이 툴팁에 넣을 짧은 줄."""
        line = self.headline()
        if not line or self.state == STATE_IDLE:
            return ""
        if self.state == STATE_BUSY:
            return line
        return line


class ProgressTracker:
    """여러 백그라운드 작업(업데이트·서버 기동·PC 조작 등)이 공유하는 진행 상태 추적기."""

    def __init__(
        self,
        enabled: bool = True,
        clock: Callable[[], float] | None = None,
        long_running_sec: float = LONG_RUNNING_SEC,
    ) -> None:
        self._lock = threading.RLock()
        self._enabled = bool(enabled)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._long_running_sec = float(long_running_sec)
        self._state = STATE_IDLE
        self._title = ""
        self._stages: list[str] = []
        self._stage_index = 0
        self._stage_label = ""
        self._percent: int | None = None
        self._bytes_done = 0
        self._bytes_total = 0
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._message = ""
        self._listeners: list[Callable[[ProgressSnapshot], None]] = []

    # -- 설정/구독 ---------------------------------------------------------
    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)
            if not self._enabled and self._state == STATE_BUSY:
                self._state = STATE_IDLE
                self._title = ""
                self._stage_label = ""
                self._percent = None
            snap = self._snapshot_locked()
        self._notify(snap)

    def subscribe(self, listener: Callable[[ProgressSnapshot], None]) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: Callable[[ProgressSnapshot], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _notify(self, snap: ProgressSnapshot) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(snap)
            except Exception:
                pass

    # -- 상태 전이 ---------------------------------------------------------
    def start(self, title: str, stages: list[str] | None = None) -> ProgressSnapshot:
        """새 작업 시작(idle→busy). stages가 있으면 첫 단계(1/N)로 시작한다."""
        with self._lock:
            self._state = STATE_BUSY
            self._title = str(title or "").strip()
            self._stages = [str(s) for s in (stages or []) if str(s).strip()]
            self._stage_index = 1 if self._stages else 0
            self._stage_label = self._stages[0] if self._stages else ""
            self._percent = None
            self._bytes_done = 0
            self._bytes_total = 0
            self._started_at = self._clock()
            self._finished_at = None
            self._message = ""
            snap = self._snapshot_locked()
        self._notify(snap)
        return snap

    def set_stage(self, index: int, label: str | None = None) -> ProgressSnapshot:
        """현재 단계(1-based)와 라벨을 갱신한다. 단계 기반이라 퍼센트는 만들지 않는다."""
        with self._lock:
            if self._state != STATE_BUSY:
                return self._snapshot_locked()
            if label is not None:
                self._stage_label = str(label)
            self._stage_index = max(0, int(index))
            snap = self._snapshot_locked()
        self._notify(snap)
        return snap

    def set_bytes(self, done: float, total: float, label: str | None = None) -> ProgressSnapshot:
        """다운로드 등 실제 바이트 측정값을 반영한다. total<=0이면 퍼센트 없이 바이트만 기록."""
        with self._lock:
            if self._state != STATE_BUSY:
                return self._snapshot_locked()
            try:
                self._bytes_done = max(0, int(done))
            except (TypeError, ValueError):
                self._bytes_done = 0
            try:
                self._bytes_total = max(0, int(total))
            except (TypeError, ValueError):
                self._bytes_total = 0
            self._percent = compute_percent(self._bytes_done, self._bytes_total)
            if label is not None:
                self._stage_label = str(label)
            snap = self._snapshot_locked()
        self._notify(snap)
        return snap

    def bytes_callback(self, label: str | None = None) -> Callable[[int, int], None]:
        """`download_update_zip(progress_cb=...)`에 그대로 넘길 수 있는 콜백."""

        def _cb(done: int, total: int) -> None:
            self.set_bytes(done, total, label=label)

        return _cb

    def update(self, *, label: str | None = None, message: str | None = None) -> ProgressSnapshot:
        with self._lock:
            if self._state != STATE_BUSY:
                return self._snapshot_locked()
            if label is not None:
                self._stage_label = str(label)
            if message is not None:
                self._message = str(message)
            snap = self._snapshot_locked()
        self._notify(snap)
        return snap

    def finish(self, ok: bool = True, message: str = "") -> ProgressSnapshot:
        """작업 종료(busy→done/failed). UI는 이 상태를 3초 보여 준 뒤 숨긴다."""
        with self._lock:
            if self._state == STATE_IDLE:
                return self._snapshot_locked()
            self._state = STATE_DONE if ok else STATE_FAILED
            self._finished_at = self._clock()
            self._message = str(message or "").strip()
            if ok and self._percent is not None:
                self._percent = 100
            snap = self._snapshot_locked()
        self._notify(snap)
        return snap

    def reset(self) -> ProgressSnapshot:
        """완전 유휴로 되돌린다."""
        with self._lock:
            self._state = STATE_IDLE
            self._title = ""
            self._stages = []
            self._stage_index = 0
            self._stage_label = ""
            self._percent = None
            self._bytes_done = 0
            self._bytes_total = 0
            self._started_at = None
            self._finished_at = None
            self._message = ""
            snap = self._snapshot_locked()
        self._notify(snap)
        return snap

    # -- 조회 --------------------------------------------------------------
    def _elapsed_locked(self) -> float:
        if self._started_at is None:
            return 0.0
        end = self._finished_at if self._finished_at is not None else self._clock()
        return max(0.0, float(end - self._started_at))

    def _snapshot_locked(self) -> ProgressSnapshot:
        elapsed = self._elapsed_locked()
        total = len(self._stages)
        return ProgressSnapshot(
            state=self._state,
            enabled=self._enabled,
            title=self._title,
            stage_index=self._stage_index if total else 0,
            stage_total=total,
            stage_label=self._stage_label,
            percent=self._percent,
            bytes_done=self._bytes_done,
            bytes_total=self._bytes_total,
            elapsed_sec=elapsed,
            message=self._message,
            long_running=bool(self._state == STATE_BUSY and elapsed >= self._long_running_sec),
        )

    def snapshot(self) -> ProgressSnapshot:
        with self._lock:
            return self._snapshot_locked()


_GLOBAL_TRACKER: ProgressTracker = ProgressTracker()


def get_progress_tracker() -> ProgressTracker:
    """앱 전역 진행 추적기(업데이터·서버 기동·PC 조작·트레이 UI가 공유)."""
    return _GLOBAL_TRACKER


def set_global_progress_tracker(tracker: ProgressTracker) -> ProgressTracker:
    global _GLOBAL_TRACKER
    _GLOBAL_TRACKER = tracker
    return tracker


# ---------------------------------------------------------------------------
# 미니 진행 카드 UI (PySide6 지연 import, wake_popup과 같은 다크 글래스 스타일)
# ---------------------------------------------------------------------------

# v1.18.1: 진행 카드도 슬림하게 — 320→200px, 막대 14→6px (런타임 기본 표시는 오브 아크+캡슐)
CARD_WIDTH = 200
CARD_BG_RGBA = "rgba(12, 18, 32, 214)"
CARD_BORDER = "rgba(76, 201, 240, 120)"
CARD_ACCENT = "#38BDF8"
CARD_DONE = "#34D399"
CARD_FAIL = "#F87171"


def build_progress_card_stylesheet() -> str:
    return f"""
    * {{
        font-family: "Malgun Gothic", "맑은 고딕", "Noto Sans CJK KR", "Noto Sans KR", "Segoe UI", sans-serif;
    }}
    QFrame#progressCard {{
        background-color: {CARD_BG_RGBA};
        border: 1px solid {CARD_BORDER};
        border-radius: 16px;
    }}
    QLabel#progressTitle {{ color: #F8FAFC; font-size: 11px; font-weight: 700; background: transparent; }}
    QLabel#progressStage {{ color: #CBD5E1; font-size: 10px; background: transparent; }}
    QLabel#progressPercent {{ color: {CARD_ACCENT}; font-size: 11px; font-weight: 700; background: transparent; }}
    QLabel#progressElapsed {{ color: #94A3B8; font-size: 9px; background: transparent; }}
    QProgressBar#progressBar {{
        border: 1px solid rgba(148, 163, 184, 70);
        border-radius: 3px;
        background: rgba(148, 163, 184, 30);
        text-align: center;
        color: #E2E8F0;
        font-size: 9px;
        min-height: 6px;
        max-height: 6px;
    }}
    QProgressBar#progressBar::chunk {{
        background-color: {CARD_ACCENT};
        border-radius: 2px;
    }}
    """


def card_title_text(snap: ProgressSnapshot) -> str:
    base = snap.title or "아키 작업"
    if snap.state == STATE_DONE:
        return f"{base} 완료"
    if snap.state == STATE_FAILED:
        return f"{base} 실패"
    return f"🛠 {base}"


def card_stage_text(snap: ProgressSnapshot) -> str:
    """카드 본문: 현재 단계·라벨·바이트(있을 때만)."""
    if snap.state == STATE_DONE:
        return snap.message or "작업을 마쳤어요."
    if snap.state == STATE_FAILED:
        return snap.message or "작업을 마치지 못했어요."
    parts: list[str] = []
    if snap.stage_text:
        parts.append(snap.stage_text)
    if snap.stage_label:
        parts.append(snap.stage_label)
    line = " · ".join(parts) if parts else (snap.title or "작업 중")
    if snap.bytes_total > 0:
        line += f" ({format_size_ko(snap.bytes_done)} / {format_size_ko(snap.bytes_total)})"
    return line


def card_percent_text(snap: ProgressSnapshot) -> str:
    if snap.state == STATE_DONE:
        return "완료"
    if snap.state == STATE_FAILED:
        return "실패"
    if snap.state == STATE_BUSY:
        if snap.percent is not None:
            return f"{snap.percent}%"
        return "진행 중"
    return ""


# ---------------------------------------------------------------------------
# v1.12.1: 진행 카드(토스트) ↔ 미니 위젯 비중첩 위치 계산 (순수 함수)
# ---------------------------------------------------------------------------

PROGRESS_CARD_MARGIN = 12
PROGRESS_CARD_GAP = 8


def _rect4(rect: Any) -> tuple[int, int, int, int] | None:
    """QRect·dict·(x, y, w, h)를 정수 4쌍으로 바꾼다. 잘못된 값은 None."""
    if rect is None:
        return None
    if isinstance(rect, Mapping):
        try:
            return (
                int(rect.get("x", 0)),
                int(rect.get("y", 0)),
                int(rect.get("width", rect.get("w", 0))),
                int(rect.get("height", rect.get("h", 0))),
            )
        except (TypeError, ValueError, OverflowError):
            return None
    if all(hasattr(rect, attr) for attr in ("x", "y", "width", "height")):
        try:
            x = rect.x() if callable(rect.x) else rect.x
            y = rect.y() if callable(rect.y) else rect.y
            w = rect.width() if callable(rect.width) else rect.width
            h = rect.height() if callable(rect.height) else rect.height
            return (int(x), int(y), int(w), int(h))
        except Exception:  # noqa: BLE001
            return None
    try:
        x, y, w, h = rect
        return (int(x), int(y), int(w), int(h))
    except Exception:  # noqa: BLE001
        return None


def rects_overlap(a: Any, b: Any, gap: int = 0) -> bool:
    """두 사각형이 겹치거나(간격 gap 이내로 붙으면) True. 빈 사각형은 False."""
    ra, rb = _rect4(a), _rect4(b)
    if ra is None or rb is None:
        return False
    ax, ay, aw, ah = ra
    bx, by, bw, bh = rb
    if aw <= 0 or ah <= 0 or bw <= 0 or bh <= 0:
        return False
    g = max(0, int(gap))
    return not (
        ax + aw + g <= bx
        or bx + bw + g <= ax
        or ay + ah + g <= by
        or by + bh + g <= ay
    )


def _geo4(geo: Any) -> tuple[int, int, int, int]:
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
        x, y, w, h = geo
        return (int(x), int(y), int(w), int(h))
    except Exception:  # noqa: BLE001
        return (0, 0, 0, 0)


def compute_progress_card_position(
    geo: Any,
    card_w: int,
    card_h: int,
    avoid_rect: Any = None,
    margin: int = PROGRESS_CARD_MARGIN,
    gap: int = PROGRESS_CARD_GAP,
) -> tuple[int, int]:
    """v1.12.1: 진행 카드(토스트)의 우하단 기본 좌표.

    아키 미니 위젯이 우하단으로 드래그돼 기본 자리와 겹치면(또는 gap 이내로 붙으면)
    카드를 위젯 바로 위 → 위젯 왼쪽 → 화면 위쪽 순으로 최소 이동해 겹침을 피한다.
    """
    gx, gy, gw, gh = _geo4(geo)
    cw, ch = max(0, int(card_w)), max(0, int(card_h))
    m = max(0, int(margin))
    gg = max(0, int(gap))

    def _clamp(px: int, py: int) -> tuple[int, int]:
        max_x = gx + max(0, gw - cw)
        max_y = gy + max(0, gh - ch)
        return max(gx, min(px, max_x)), max(gy, min(py, max_y))

    base_x, base_y = _clamp(gx + gw - cw - m, gy + gh - ch - m)
    avoid = _rect4(avoid_rect)
    if avoid is None or not rects_overlap((base_x, base_y, cw, ch), avoid, gg):
        return base_x, base_y

    ax, ay, _aw, _ah = avoid
    # 1) 위젯 바로 위
    cand_y = ay - ch - gg
    if cand_y >= gy:
        cx, cy = _clamp(base_x, cand_y)
        if not rects_overlap((cx, cy, cw, ch), avoid, gg):
            return cx, cy
    # 2) 위젯 왼쪽
    cand_x = ax - cw - gg
    if cand_x >= gx:
        cx, cy = _clamp(cand_x, base_y)
        if not rects_overlap((cx, cy, cw, ch), avoid, gg):
            return cx, cy
    # 3) 기본 x 유지 + 화면 위쪽 끝
    cx, cy = _clamp(base_x, gy + m)
    if not rects_overlap((cx, cy, cw, ch), avoid, gg):
        return cx, cy
    # 4) 위쪽 끝도 겹치면 왼쪽 끝으로 시도, 그래도 없으면 기본 위치
    cx, cy = _clamp(gx + m, gy + m)
    if not rects_overlap((cx, cy, cw, ch), avoid, gg):
        return cx, cy
    return base_x, base_y


def create_progress_card(parent: Any = None, avoid_rect_provider: Callable[[], Any] | None = None) -> Any:
    """호출 팝업과 같은 모양의 작은 진행 카드 창을 만든다(PySide6 지연 import).

    - `apply_snapshot(snapshot)`으로 갱신한다. 유휴면 숨긴다.
    - busy: 퍼센트를 알면 확정 막대(0~100), 모르면 측정 불가 표시("진행 중", 불확정 막대).
    - done/failed: 3초 보여 주고 자동으로 숨긴다.
    - v1.12.1: `avoid_rect_provider()`가 (x, y, w, h)를 돌려주면(아키 미니 위젯) 그 사각형과
      겹치지 않게 카드 위치를 최소 이동한다(기본 위 가운데 위젯과는 겹치지 않음).
    """
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (
        QApplication,
        QFrame,
        QGraphicsDropShadowEffect,
        QHBoxLayout,
        QLabel,
        QProgressBar,
        QVBoxLayout,
        QWidget,
    )
    from PySide6.QtGui import QColor

    class ProgressCard(QWidget):
        def __init__(self) -> None:
            super().__init__(
                parent,
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool,
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setWindowTitle("아키 작업 진행")
            self.setFixedWidth(CARD_WIDTH)
            self.setStyleSheet(build_progress_card_stylesheet())
            self._last_state = STATE_IDLE
            self._hide_timer = QTimer(self)
            self._hide_timer.setSingleShot(True)
            self._hide_timer.timeout.connect(self.hide)

            outer = QVBoxLayout(self)
            outer.setContentsMargins(8, 8, 8, 8)
            outer.setSpacing(0)
            self.card = QFrame()
            self.card.setObjectName("progressCard")
            shadow = QGraphicsDropShadowEffect(self.card)
            shadow.setBlurRadius(18)
            shadow.setOffset(0, 5)
            shadow.setColor(QColor(0, 0, 0, 160))
            self.card.setGraphicsEffect(shadow)
            outer.addWidget(self.card)

            lay = QVBoxLayout(self.card)
            lay.setContentsMargins(10, 8, 10, 8)
            lay.setSpacing(4)

            top_row = QHBoxLayout()
            self.title_label = QLabel("아키 작업")
            self.title_label.setObjectName("progressTitle")
            self.percent_label = QLabel("")
            self.percent_label.setObjectName("progressPercent")
            top_row.addWidget(self.title_label, 1)
            top_row.addWidget(self.percent_label, 0, Qt.AlignmentFlag.AlignRight)
            lay.addLayout(top_row)

            self.bar = QProgressBar()
            self.bar.setObjectName("progressBar")
            self.bar.setTextVisible(False)
            lay.addWidget(self.bar)

            bottom_row = QHBoxLayout()
            self.stage_label = QLabel("")
            self.stage_label.setObjectName("progressStage")
            self.stage_label.setWordWrap(True)
            self.elapsed_label = QLabel("")
            self.elapsed_label.setObjectName("progressElapsed")
            bottom_row.addWidget(self.stage_label, 1)
            bottom_row.addWidget(self.elapsed_label, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
            lay.addLayout(bottom_row)

        def apply_snapshot(self, snap: ProgressSnapshot) -> None:
            self._last_state = snap.state
            if not snap.showable:
                self._hide_timer.stop()
                self.hide()
                return
            self.title_label.setText(card_title_text(snap))
            self.stage_label.setText(card_stage_text(snap))
            self.percent_label.setText(card_percent_text(snap))
            self.elapsed_label.setText(format_elapsed(snap.elapsed_sec) if snap.state == STATE_BUSY else "")
            if snap.state == STATE_BUSY and snap.percent is None:
                # 측정 불가(단계만 아는 경우) — 퍼센트를 지어내지 않고 불확정 막대로 표시
                self.bar.setRange(0, 0)
            else:
                self.bar.setRange(0, 100)
                self.bar.setValue(int(snap.percent) if snap.percent is not None else (100 if snap.state == STATE_DONE else 0))
            if snap.state == STATE_DONE:
                self.bar.setStyleSheet(f"QProgressBar#progressBar::chunk {{ background-color: {CARD_DONE}; border-radius: 2px; }}")
            elif snap.state == STATE_FAILED:
                self.bar.setStyleSheet(f"QProgressBar#progressBar::chunk {{ background-color: {CARD_FAIL}; border-radius: 2px; }}")
            else:
                self.bar.setStyleSheet(f"QProgressBar#progressBar::chunk {{ background-color: {CARD_ACCENT}; border-radius: 2px; }}")
            self.adjustSize()
            self._position_bottom_right()
            if snap.state in (STATE_DONE, STATE_FAILED):
                self._hide_timer.start(int(DONE_VISIBLE_SEC * 1000))
            else:
                self._hide_timer.stop()
            self.show()
            self.raise_()

        def set_progress(self, percent: int | None, text: str, title: str = "아키 작업") -> None:
            """간단 호출: busy 상태 스냅샷을 만들어 표시한다(테스트·단발 표시용)."""
            snap = ProgressSnapshot(
                state=STATE_BUSY,
                enabled=True,
                title=title,
                stage_label=text,
                percent=percent,
            )
            self.apply_snapshot(snap)

        def _position_bottom_right(self) -> None:
            app = QApplication.instance()
            screen = app.primaryScreen() if app is not None else None
            if screen is None:
                return
            geo = screen.availableGeometry()
            avoid_rect = None
            if callable(avoid_rect_provider):
                try:
                    avoid_rect = avoid_rect_provider()
                except Exception:  # noqa: BLE001
                    avoid_rect = None
            x, y = compute_progress_card_position(
                (int(geo.x()), int(geo.y()), int(geo.width()), int(geo.height())),
                self.width(),
                self.height(),
                avoid_rect,
            )
            self.move(x, y)

    return ProgressCard()


def resolve_progress_enabled(cfg_raw: dict[str, Any] | None) -> bool:
    """설정 `progress.enabled`(기본 True)를 읽는다."""
    if not isinstance(cfg_raw, dict):
        return True
    prog = cfg_raw.get("progress")
    if isinstance(prog, dict):
        return bool(prog.get("enabled", True))
    return True


def progress_dir_for(base_dir: str | Path | None) -> Path:
    root = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent
    return root / "outputs" / "progress"
