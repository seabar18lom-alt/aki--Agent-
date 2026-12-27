"""aki-agent v0.7.0 '아키야' 호출 시 나타나는 우측 하단 미니 팝업 오버레이 UI (PySide6).

원칙:
- PySide6는 `create_wake_popup()` 안에서만 지연(lazy) import 한다(헤드리스 단위 테스트·CLI에서 안전).
- frameless + Always-on-Top + 반투명 라운드 다크 글래스 카드, 아키 시안/블루 포인트.
- 상태 배지(대기/듣는 중/생각하는 중/말하는 중) + 레벨/파형 애니메이션.
- 아바타는 `assets/aki_avatar.png`가 있으면 원형으로 표시하고, 없으면 원형 '아키' 이니셜 배지로 대체한다.
- × 버튼은 트레이 종료가 아니라 팝업 숨김 신호만 보낸다.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

AVATAR_REL_PATH = ("assets", "aki_avatar.png")

POPUP_STATE_LABELS: dict[str, str] = {
    "idle": "대기",
    "listening": "듣는 중",
    "thinking": "생각하는 중",
    "speaking": "말하는 중",
    "disabled": "호출 꺼짐",
}

POPUP_SUBTITLES: dict[str, str] = {
    "idle": "'아키야'를 기다리는 중",
    "listening": "듣고 있어요 — 말하거나 입력하세요",
    "thinking": "아키가 생각하는 중…",
    "speaking": "아키가 말하는 중…",
    "disabled": "음성 호출이 꺼져 있어요",
}

BADGE_STYLES: dict[str, tuple[str, str, str]] = {
    "idle": ("rgba(148, 163, 184, 40)", "#CBD5E1", "rgba(148, 163, 184, 110)"),
    "listening": ("rgba(56, 189, 248, 55)", "#7DD3FC", "#38BDF8"),
    "thinking": ("rgba(167, 139, 250, 55)", "#DDD6FE", "#A78BFA"),
    "speaking": ("rgba(59, 130, 246, 70)", "#BFDBFE", "#60A5FA"),
    "disabled": ("rgba(100, 116, 139, 40)", "#94A3B8", "rgba(100, 116, 139, 100)"),
}

POPUP_WIDTH = 376


def badge_style_sheet(state: str) -> str:
    """상태 배지 색상(배경·글자·테두리)을 QSS 속성 문자열로 반환한다."""
    bg, fg, border = BADGE_STYLES.get(state, BADGE_STYLES["idle"])
    return f"background-color: {bg}; color: {fg}; border: 1px solid {border};"


def find_avatar_path(base_dir: str | Path | None = None, avatar_path: str | Path | None = None) -> Path | None:
    """아바타 이미지 경로를 찾는다(base_dir → 패키지 루트 → PyInstaller _MEIPASS)."""
    candidates: list[Path] = []
    if avatar_path:
        candidates.append(Path(avatar_path).expanduser())
    if base_dir is not None:
        candidates.append(Path(base_dir).joinpath(*AVATAR_REL_PATH))
    pkg_root = Path(__file__).resolve().parent.parent
    candidates.append(pkg_root.joinpath(*AVATAR_REL_PATH))
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass).joinpath(*AVATAR_REL_PATH))
    for cand in candidates:
        try:
            if cand.exists() and cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def build_popup_stylesheet() -> str:
    """팝업 카드 전체 QSS(다크 글래스 + 시안 포인트)."""
    return """
    * {
        font-family: "Malgun Gothic", "맑은 고딕", "Noto Sans CJK KR", "Noto Sans KR", "Segoe UI", sans-serif;
    }
    QFrame#wakeCard {
        background-color: rgba(12, 18, 32, 246);
        border: 1px solid rgba(76, 201, 240, 110);
        border-radius: 20px;
    }
    QLabel#nameLabel { color: #F8FAFC; font-size: 16px; font-weight: 700; }
    QLabel#subLabel { color: #94A3B8; font-size: 11px; }
    QLabel#hintLabel { color: #64748B; font-size: 11px; }
    QLabel#userBubble {
        background-color: rgba(56, 189, 248, 38);
        border: 1px solid rgba(56, 189, 248, 95);
        border-radius: 12px;
        padding: 8px 11px;
        color: #E0F2FE;
        font-size: 12px;
    }
    QLabel#assistantBubble {
        background-color: rgba(148, 163, 184, 30);
        border: 1px solid rgba(148, 163, 184, 70);
        border-radius: 12px;
        padding: 8px 11px;
        color: #F1F5F9;
        font-size: 12px;
    }
    QLineEdit#wakeInput {
        background-color: rgba(30, 41, 59, 232);
        border: 1px solid rgba(71, 85, 105, 210);
        border-radius: 12px;
        padding: 8px 12px;
        color: #E2E8F0;
        font-size: 12px;
        selection-background-color: #0EA5E9;
    }
    QLineEdit#wakeInput:focus { border: 1px solid #38BDF8; }
    QPushButton#sendBtn {
        background-color: #0EA5E9; color: #052E44; border: none; border-radius: 12px;
        padding: 8px 14px; font-weight: 700; font-size: 12px;
    }
    QPushButton#sendBtn:hover { background-color: #38BDF8; }
    QPushButton#micBtn {
        background-color: rgba(14, 165, 233, 235); color: #04263A; border: none; border-radius: 12px;
        padding: 8px 12px; font-weight: 700; font-size: 12px;
    }
    QPushButton#micBtn:hover { background-color: #38BDF8; }
    QPushButton#ghostBtn, QPushButton#pinBtn {
        background-color: rgba(148, 163, 184, 26); color: #CBD5E1;
        border: 1px solid rgba(148, 163, 184, 75);
        border-radius: 12px; padding: 8px 12px; font-size: 12px;
    }
    QPushButton#ghostBtn:hover, QPushButton#pinBtn:hover { background-color: rgba(148, 163, 184, 60); }
    QPushButton#pinBtn:checked {
        background-color: rgba(76, 201, 240, 60); color: #7DD3FC; border: 1px solid #38BDF8;
    }
    QToolButton#closeBtn {
        background-color: rgba(148, 163, 184, 24); color: #CBD5E1;
        border: 1px solid rgba(148, 163, 184, 65);
        border-radius: 12px; font-size: 15px; font-weight: 700;
    }
    QToolButton#closeBtn:hover {
        background-color: rgba(239, 68, 68, 170); color: #FFFFFF; border-color: #F87171;
    }
    """


def create_wake_popup(base_dir: str | Path | None = None, *, avatar_path: str | Path | None = None) -> Any:
    """PySide6 미니 팝업 위젯 인스턴스를 만든다(지연 import)."""
    from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import (
        QColor,
        QFont,
        QIcon,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
    )
    from PySide6.QtWidgets import (
        QApplication,
        QFrame,
        QGraphicsDropShadowEffect,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPushButton,
        QSizePolicy,
        QToolButton,
        QVBoxLayout,
        QWidget,
    )

    class _WaveBars(QWidget):
        """상태에 따라 움직이는 미니 레벨/파형 애니메이션."""

        def __init__(self) -> None:
            super().__init__()
            self.setFixedHeight(22)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self._phase = 0.0
            self._state = "idle"
            self._timer = QTimer(self)
            self._timer.setInterval(45)
            self._timer.timeout.connect(self._tick)
            self._timer.start()

        def set_state(self, state: str) -> None:
            self._state = state if state in BADGE_STYLES else "idle"

        def _tick(self) -> None:
            self._phase += 0.28
            if self.isVisible():
                self.update()

        def paintEvent(self, event: Any) -> None:  # noqa: N802
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w = float(self.width())
            h = float(self.height())
            count = 20
            gap = 3.5
            bw = max(2.0, (w - gap * (count - 1)) / count)
            colors = {
                "idle": QColor(100, 116, 139),
                "listening": QColor(56, 189, 248),
                "thinking": QColor(167, 139, 250),
                "speaking": QColor(96, 165, 250),
                "disabled": QColor(71, 85, 105),
            }
            color = colors.get(self._state, colors["idle"])
            color.setAlpha(215 if self._state not in ("idle", "disabled") else 120)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            import math

            for i in range(count):
                if self._state == "speaking":
                    amp = 0.28 + 0.72 * abs(math.sin(i * 0.55 + self._phase * 1.25))
                elif self._state == "listening":
                    amp = 0.22 + 0.58 * abs(math.sin(i * 0.48 + self._phase))
                elif self._state == "thinking":
                    amp = 0.18 + 0.38 * (0.5 + 0.5 * math.sin(i * 0.42 - self._phase))
                else:
                    amp = 0.16 + 0.06 * math.sin(i * 0.7 + self._phase * 0.4)
                bh = max(3.0, (h - 2.0) * amp)
                x = i * (bw + gap)
                y = (h - bh) / 2.0
                painter.drawRoundedRect(QRectF(x, y, bw, bh), bw / 2.0, bw / 2.0)
            painter.end()

    class WakePopup(QWidget):
        text_submitted = Signal(str)
        mic_clicked = Signal()
        open_chat_clicked = Signal()
        pin_toggled = Signal(bool)
        close_clicked = Signal()

        AVATAR_SIZE = 46

        def __init__(self) -> None:
            super().__init__(
                None,
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool,
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setWindowTitle("아키")
            self.setFixedWidth(POPUP_WIDTH)
            self.setStyleSheet(build_popup_stylesheet())
            self._state = "idle"
            self._drag_offset = None
            self._user_moved = False
            self._notice_timer: QTimer | None = None

            outer = QVBoxLayout(self)
            outer.setContentsMargins(18, 18, 18, 18)
            outer.setSpacing(0)

            self.card = QFrame()
            self.card.setObjectName("wakeCard")
            shadow = QGraphicsDropShadowEffect(self.card)
            shadow.setBlurRadius(36)
            shadow.setOffset(0, 10)
            shadow.setColor(QColor(0, 0, 0, 175))
            self.card.setGraphicsEffect(shadow)
            outer.addWidget(self.card)

            lay = QVBoxLayout(self.card)
            lay.setContentsMargins(16, 14, 16, 14)
            lay.setSpacing(10)

            # --- 헤더: 아바타 · 이름 · 상태 배지 · 닫기 ---
            header = QHBoxLayout()
            header.setSpacing(10)
            self.avatar_label = QLabel()
            self.avatar_label.setFixedSize(self.AVATAR_SIZE, self.AVATAR_SIZE)
            self.avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.avatar_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            header.addWidget(self.avatar_label)

            name_col = QVBoxLayout()
            name_col.setSpacing(1)
            self.name_label = QLabel("아키")
            self.name_label.setObjectName("nameLabel")
            self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.sub_label = QLabel(POPUP_SUBTITLES["idle"])
            self.sub_label.setObjectName("subLabel")
            self.sub_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.sub_label.setWordWrap(False)
            name_col.addWidget(self.name_label)
            name_col.addWidget(self.sub_label)
            header.addLayout(name_col, 1)

            self.badge = QLabel(POPUP_STATE_LABELS["idle"])
            self.badge.setObjectName("stateBadge")
            self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.badge.setStyleSheet(f"QLabel#stateBadge {{ {badge_style_sheet('idle')} border-radius: 11px; padding: 3px 10px; font-size: 11px; font-weight: 700; }}")
            header.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)

            self.close_btn = QToolButton()
            self.close_btn.setObjectName("closeBtn")
            self.close_btn.setText("×")
            self.close_btn.setToolTip("숨기기 (호출어 대기로 복귀)")
            self.close_btn.setFixedSize(28, 28)
            self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.close_btn.clicked.connect(self.close_clicked.emit)
            header.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addLayout(header)

            # --- 파형 ---
            self.wave = _WaveBars()
            lay.addWidget(self.wave)

            # --- 대화 말풍선 ---
            chat_box = QVBoxLayout()
            chat_box.setSpacing(6)
            self.hint_label = QLabel("'아키야'라고 부르거나 아래 입력칸에 바로 물어보세요.")
            self.hint_label.setObjectName("hintLabel")
            self.hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.hint_label.setWordWrap(True)
            chat_box.addWidget(self.hint_label)

            self.user_bubble = QLabel()
            self.user_bubble.setObjectName("userBubble")
            self.user_bubble.setWordWrap(True)
            self.user_bubble.setMaximumWidth(292)
            self.user_bubble.setTextFormat(Qt.TextFormat.PlainText)
            chat_box.addWidget(self.user_bubble, 0, Qt.AlignmentFlag.AlignRight)

            self.assistant_bubble = QLabel()
            self.assistant_bubble.setObjectName("assistantBubble")
            self.assistant_bubble.setWordWrap(True)
            self.assistant_bubble.setMaximumWidth(300)
            self.assistant_bubble.setTextFormat(Qt.TextFormat.PlainText)
            chat_box.addWidget(self.assistant_bubble, 0, Qt.AlignmentFlag.AlignLeft)

            self.chat_container = QWidget()
            self.chat_container.setLayout(chat_box)
            self.chat_container.setMinimumHeight(64)
            lay.addWidget(self.chat_container)
            self.user_bubble.hide()
            self.assistant_bubble.hide()

            # --- 빠른 텍스트 입력 ---
            input_row = QHBoxLayout()
            input_row.setSpacing(8)
            self.input_edit = QLineEdit()
            self.input_edit.setObjectName("wakeInput")
            self.input_edit.setPlaceholderText("아키에게 바로 입력 (Enter 전송)…")
            self.input_edit.setMinimumHeight(36)
            self.input_edit.returnPressed.connect(self._submit_text)
            self.send_btn = QPushButton("전송")
            self.send_btn.setObjectName("sendBtn")
            self.send_btn.setMinimumHeight(36)
            self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.send_btn.clicked.connect(self._submit_text)
            input_row.addWidget(self.input_edit, 1)
            input_row.addWidget(self.send_btn, 0)
            lay.addLayout(input_row)

            # --- 하단 버튼: 말하기 · 대화창 열기 · 핀 고정 ---
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            self.mic_btn = QPushButton("🎙️ 말하기")
            self.mic_btn.setObjectName("micBtn")
            self.mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.mic_btn.setToolTip("듣는 중으로 전환하고 마이크 리스너를 즉시 재개합니다")
            self.mic_btn.clicked.connect(self.mic_clicked.emit)
            self.chat_btn = QPushButton("대화창 열기")
            self.chat_btn.setObjectName("ghostBtn")
            self.chat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.chat_btn.clicked.connect(self.open_chat_clicked.emit)
            self.pin_btn = QPushButton("📌 핀 고정")
            self.pin_btn.setObjectName("pinBtn")
            self.pin_btn.setCheckable(True)
            self.pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.pin_btn.setToolTip("켜면 자동 숨김을 하지 않고 팝업을 유지합니다")
            self.pin_btn.toggled.connect(self.pin_toggled.emit)
            btn_row.addWidget(self.mic_btn, 1)
            btn_row.addWidget(self.chat_btn, 1)
            btn_row.addWidget(self.pin_btn, 1)
            lay.addLayout(btn_row)

            self._apply_avatar()

        # -- 아바타 ---------------------------------------------------------
        def _apply_avatar(self) -> None:
            size = self.AVATAR_SIZE
            path = find_avatar_path(base_dir, avatar_path)
            pix = QPixmap(str(path)) if path is not None else QPixmap()
            if not pix.isNull():
                circular = self._circular_pixmap(pix, size)
            else:
                circular = self._fallback_avatar(size)
            self.avatar_label.setPixmap(circular)
            if not circular.isNull():
                self.setWindowIcon(QIcon(circular))

        @staticmethod
        def _circular_pixmap(source: QPixmap, size: int) -> QPixmap:
            from PySide6.QtGui import QPainter, QPainterPath, QPen
            from PySide6.QtGui import QColor

            dpr = 2
            side = size * dpr
            scaled = source.scaled(
                side,
                side,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = max(0, (scaled.width() - side) // 2)
            y = max(0, (scaled.height() - side) // 2)
            crop = scaled.copy(x, y, side, side)
            out = QPixmap(side, side)
            out.fill(Qt.GlobalColor.transparent)
            painter = QPainter(out)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            clip = QPainterPath()
            clip.addEllipse(0, 0, side, side)
            painter.setClipPath(clip)
            painter.drawPixmap(0, 0, crop)
            painter.setClipping(False)
            pen = QPen(QColor(76, 201, 240, 235))
            pen.setWidthF(2.0 * dpr)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(int(1.5 * dpr), int(1.5 * dpr), side - int(3 * dpr), side - int(3 * dpr))
            painter.end()
            out.setDevicePixelRatio(dpr)
            return out

        @staticmethod
        def _fallback_avatar(size: int) -> QPixmap:
            from PySide6.QtGui import QPainter, QPainterPath, QPen, QColor, QFont, QLinearGradient
            from PySide6.QtGui import QBrush
            from PySide6.QtCore import QPointF, QRectF

            dpr = 2
            side = size * dpr
            out = QPixmap(side, side)
            out.fill(Qt.GlobalColor.transparent)
            painter = QPainter(out)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            grad = QLinearGradient(QPointF(0, 0), QPointF(side, side))
            grad.setColorAt(0.0, QColor("#0EA5E9"))
            grad.setColorAt(1.0, QColor("#1D4ED8"))
            painter.setBrush(QBrush(grad))
            painter.setPen(QPen(QColor(125, 211, 252), 2 * dpr))
            painter.drawEllipse(2 * dpr, 2 * dpr, side - 4 * dpr, side - 4 * dpr)
            painter.setPen(QColor("#F8FAFC"))
            font = QFont("Malgun Gothic", int(size * 0.34))
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(QRectF(0, 0, side, side), Qt.AlignmentFlag.AlignCenter, "아키")
            painter.end()
            out.setDevicePixelRatio(dpr)
            return out

        # -- 공개 API -------------------------------------------------------
        def show_popup(self) -> None:
            self._user_moved = False
            self._position_bottom_right()
            self.show()
            self.raise_()

        def hide_popup(self) -> None:
            self.hide()

        def is_popup_visible(self) -> bool:
            return bool(self.isVisible())

        def set_state(self, state: str, label: str | None = None) -> None:
            key = state if state in BADGE_STYLES else "idle"
            self._state = key
            display = label or POPUP_STATE_LABELS.get(key, key)
            self.badge.setText(display)
            self.badge.setStyleSheet(
                f"QLabel#stateBadge {{ {badge_style_sheet(key)} border-radius: 11px; padding: 3px 10px; font-size: 11px; font-weight: 700; }}"
            )
            self.sub_label.setText(POPUP_SUBTITLES.get(key, ""))
            self.wave.set_state(key)
            if key in ("thinking", "speaking"):
                self.mic_btn.setEnabled(False)
            else:
                self.mic_btn.setEnabled(True)

        def set_user_text(self, text: str) -> None:
            value = str(text or "").strip()
            self.user_bubble.setText(value)
            self.user_bubble.setVisible(bool(value))
            self._sync_bubble_sizes()

        def set_assistant_text(self, text: str) -> None:
            value = str(text or "").strip()
            self.assistant_bubble.setText(value)
            self.assistant_bubble.setVisible(bool(value))
            self._sync_bubble_sizes()

        def set_notice(self, text: str) -> None:
            msg = str(text or "").strip()
            if not msg:
                return
            self.sub_label.setText(msg)
            if self._notice_timer is None:
                self._notice_timer = QTimer(self)
                self._notice_timer.setSingleShot(True)
            else:
                try:
                    self._notice_timer.timeout.disconnect()
                except Exception:
                    pass
            self._notice_timer.timeout.connect(
                lambda: self.sub_label.setText(POPUP_SUBTITLES.get(self._state, ""))
            )
            self._notice_timer.start(4000)

        def set_pinned(self, pinned: bool) -> None:
            self.pin_btn.blockSignals(True)
            self.pin_btn.setChecked(bool(pinned))
            self.pin_btn.blockSignals(False)

        def reset_messages(self) -> None:
            self.set_user_text("")
            self.set_assistant_text("")

        # -- 내부 -----------------------------------------------------------
        def _sync_hint(self) -> None:
            empty = not self.user_bubble.text().strip() and not self.assistant_bubble.text().strip()
            self.hint_label.setVisible(empty)

        def _sync_bubble_sizes(self) -> None:
            """줄바꿈 QLabel 말풍선이 잘리지 않도록 내용 폭에 맞춰 높이를 다시 계산한다."""
            for bubble, max_w in ((self.user_bubble, 292), (self.assistant_bubble, 300)):
                text = bubble.text().strip()
                if not text:
                    bubble.setFixedWidth(0)
                    continue
                fm = bubble.fontMetrics()
                natural_w = fm.horizontalAdvance(text) + 28
                w = min(max_w, max(48, natural_w))
                rect = fm.boundingRect(0, 0, w - 24, 10000, int(Qt.TextFlag.TextWordWrap.value), text)
                bubble.setFixedSize(w, max(26, rect.height() + 20))
            self._sync_hint()
            if self.isVisible():
                self.adjustSize()
                self._position_bottom_right()

        def _submit_text(self) -> None:
            text = self.input_edit.text().strip()
            if not text:
                return
            self.input_edit.clear()
            self.text_submitted.emit(text)

        def _position_bottom_right(self) -> None:
            if self._user_moved:
                return
            app = QApplication.instance()
            screen = app.primaryScreen() if app is not None else None
            if screen is None:
                return
            geo = screen.availableGeometry()
            self.adjustSize()
            w = self.width()
            h = self.height()
            x = geo.x() + geo.width() - w - 12
            y = geo.y() + geo.height() - h - 12
            self.move(max(geo.x(), x), max(geo.y(), y))

        def mousePressEvent(self, event: Any) -> None:  # noqa: N802
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
            if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
                self._user_moved = True
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
            self._drag_offset = None
            super().mouseReleaseEvent(event)

    return WakePopup()
