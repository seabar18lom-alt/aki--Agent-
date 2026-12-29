"""aki-agent v1.2.0 '아키야' 호출 시 나타나는 우측 하단 미니 팝업 오버레이 UI (PySide6).

v1.2.0 변경 (보이스 전용):
- 하단 '대화창 열기' 버튼(`chat_btn`)·`open_chat_clicked` 신호·`ghostBtn` QSS 제거.
  남는 버튼은 '📌 핀 고정' 하나뿐이며, 텍스트 대화창 없이 음성으로만 대화한다.
- 듣는 중 부제 문구를 '듣고 있어요 — 말씀해 주세요'로 바꿨다.

v0.7.3 변경:
- 하단 '🎙️ 말하기' 버튼 및 관련 레이아웃·활성/비활성 상태·QSS·`mic_clicked` 신호 제거.
  남는 버튼은 '대화창 열기'·'📌 핀 고정' 두 개.
- 호출어 인사(ack) 문구는 말풍선에 표시하지 않고 실제 응답만 `assistant_bubble`에 보여 준다.
- 듣는 중 부제 문구를 '대화창을 이용하세요' 톤으로 다듬었다.

v0.7.2 변경:
- 카드를 반투명(rgba 알파)으로 바꿔 뒤가 은은히 비치게 함(가독성 유지).
- 텍스트 입력줄·전송 버튼·안내문·사용자 말풍선을 제거하고, 아키가 하는 말(어시스턴트 말풍선)만 표시.
- 가로 파형 막대 대신 아키 아이콘을 동그랗게 감싸는 원형 파동 링(`_RadialPulse`)으로 교체.
- 모든 상태에서 레이아웃이 겹치지 않도록 QScrollArea + 동적 높이(최대 높이 제한)로 재구성.
  (기존에는 말풍선 고정 높이·adjustSize 타이밍이 어긋나 파형과 말풍선이 겹치고 글자가 잘렸다.)

원칙:
- PySide6는 `create_wake_popup()` 안에서만 지연(lazy) import 한다(헤드리스 단위 테스트·CLI에서 안전).
- frameless + Always-on-Top + 반투명 라운드 다크 글래스 카드, 아키 시안/블루 포인트.
- 상태 배지(대기/듣는 중/생각하는 중/말하는 중) + 아이콘 주위 원형 파동 링.
- 아바타는 `assets/aki_avatar.png`가 있으면 원형으로 표시하고, 없으면 원형 '아키' 이니셜 배지로 대체한다.
- × 버튼은 트레이 종료가 아니라 팝업 숨김 신호만 보낸다.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

from aki_agent.topmost import (
    DEFAULT_TOPMOST_REFRESH_MS,
    FULLSCREEN_LIMIT_NOTE_KO,
    apply_win32_topmost,
    clamp_topmost_refresh_ms,
    raise_qt_topmost,
    set_qt_stays_on_top,
)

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
    "listening": "듣고 있어요 — 말씀해 주세요",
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

# v0.7.2: 반투명 다크 글래스 카드 — 뒤 화면이 은은히 비치도록 알파 ~0.73
CARD_BACKGROUND_RGBA = "rgba(12, 18, 32, 186)"
POPUP_WIDTH = 376
POPUP_MIN_HEIGHT = 150
POPUP_MAX_HEIGHT = 460
CHAT_MIN_HEIGHT = 44
CHAT_MAX_HEIGHT = 190
PULSE_SIZE = 78
AVATAR_SIZE = 46

PULSE_COLORS: dict[str, tuple[int, int, int]] = {
    "idle": (148, 163, 184),
    "listening": (56, 189, 248),
    "thinking": (167, 139, 250),
    "speaking": (96, 165, 250),
    "disabled": (100, 116, 139),
}

PULSE_SPEEDS: dict[str, float] = {
    "idle": 0.05,
    "listening": 0.17,
    "thinking": 0.14,
    "speaking": 0.19,
    "disabled": 0.0,
}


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
    """팝업 카드 전체 QSS(반투명 다크 글래스 + 시안 포인트)."""
    return f"""
    * {{
        font-family: "Malgun Gothic", "맑은 고딕", "Noto Sans CJK KR", "Noto Sans KR", "Segoe UI", sans-serif;
    }}
    QFrame#wakeCard {{
        background-color: {CARD_BACKGROUND_RGBA};
        border: 1px solid rgba(76, 201, 240, 120);
        border-radius: 20px;
    }}
    QLabel#nameLabel {{ color: #F8FAFC; font-size: 16px; font-weight: 700; background: transparent; }}
    QLabel#subLabel {{ color: #A5B4C8; font-size: 11px; background: transparent; }}
    QLabel#assistantBubble {{
        background-color: rgba(148, 163, 184, 44);
        border: 1px solid rgba(148, 163, 184, 80);
        border-radius: 12px;
        padding: 7px 10px;
        color: #F1F5F9;
        font-size: 12px;
    }}
    QLabel#progressText {{
        color: #7DD3FC;
        font-size: 11px;
        font-weight: 700;
        background: transparent;
    }}
    QProgressBar#popupProgress {{
        border: 1px solid rgba(148, 163, 184, 90);
        border-radius: 5px;
        background: rgba(148, 163, 184, 36);
        min-height: 10px;
        max-height: 10px;
    }}
    QProgressBar#popupProgress::chunk {{
        background-color: #38BDF8;
        border-radius: 4px;
    }}
    QScrollArea#chatScroll {{
        background: transparent;
        border: none;
    }}
    QScrollArea#chatScroll > QWidget > QWidget {{
        background: transparent;
    }}
    QWidget#chatInner {{ background: transparent; }}
    QPushButton#pinBtn {{
        background-color: rgba(148, 163, 184, 26); color: #CBD5E1;
        border: 1px solid rgba(148, 163, 184, 75);
        border-radius: 12px; padding: 8px 12px; font-size: 12px;
    }}
    QPushButton#pinBtn:hover {{ background-color: rgba(148, 163, 184, 60); }}
    QPushButton#pinBtn:checked {{
        background-color: rgba(76, 201, 240, 60); color: #7DD3FC; border: 1px solid #38BDF8;
    }}
    QToolButton#closeBtn {{
        background-color: rgba(148, 163, 184, 24); color: #CBD5E1;
        border: 1px solid rgba(148, 163, 184, 65);
        border-radius: 12px; font-size: 15px; font-weight: 700;
    }}
    QToolButton#closeBtn:hover {{
        background-color: rgba(239, 68, 68, 170); color: #FFFFFF; border-color: #F87171;
    }}
    """


def popup_topmost_note() -> str:
    """v1.11.0: 호출 팝업 최상단 오버레이의 정직한 한계 안내(문서·툴팁 공용)."""
    return FULLSCREEN_LIMIT_NOTE_KO


def create_wake_popup(base_dir: str | Path | None = None, *, avatar_path: str | Path | None = None) -> Any:
    """PySide6 미니 팝업 위젯 인스턴스를 만든다(지연 import)."""
    from PySide6.QtCore import QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
    from PySide6.QtWidgets import (
        QApplication,
        QFrame,
        QGraphicsDropShadowEffect,
        QHBoxLayout,
        QLabel,
        QProgressBar,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QToolButton,
        QVBoxLayout,
        QWidget,
    )

    class _RadialPulse(QWidget):
        """v0.7.2: 아키 아이콘 둘레를 동그랗게 감싸는 원형 파동 링 위젯.

        - `level`(0.0~1.0): 마이크 입력/목소리 레벨에 따라 링의 크기·불투명도가 출렁인다.
        - 상태별 색·속도: idle은 완만한 숨쉬기, thinking은 회전하는 링, listening/speaking은 리플.
        - 아바타 QLabel은 이 위젯 안에 중앙 배치되며, 링은 그 뒤에 그려진다.
        """

        def __init__(self) -> None:
            super().__init__()
            self.setObjectName("radialPulse")
            self.setFixedSize(PULSE_SIZE, PULSE_SIZE)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self._phase = 0.0
            self._state = "idle"
            self._level = 0.0
            self._timer = QTimer(self)
            self._timer.setInterval(45)
            self._timer.timeout.connect(self._tick)
            self._timer.start()

        # -- 상태 API -------------------------------------------------------
        def set_state(self, state: str) -> None:
            self._state = state if state in BADGE_STYLES else "idle"
            self.update()

        def state(self) -> str:
            return self._state

        def set_level(self, level: float) -> None:
            """0.0~1.0 입력/목소리 레벨(범위 밖은 자동 클램프)."""
            try:
                value = float(level)
            except (TypeError, ValueError):
                value = 0.0
            self._level = max(0.0, min(1.0, value))
            if self.isVisible():
                self.update()

        def level(self) -> float:
            return self._level

        def _tick(self) -> None:
            speed = PULSE_SPEEDS.get(self._state, 0.05)
            self._phase += speed
            if self._phase > 1e6:
                self._phase = 0.0
            if self.isVisible():
                self.update()

        # -- 그리기 ---------------------------------------------------------
        def paintEvent(self, event: Any) -> None:  # noqa: N802
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            cx = self.width() / 2.0
            cy = self.height() / 2.0
            base_r = AVATAR_SIZE / 2.0 + 1.5
            rgb = PULSE_COLORS.get(self._state, PULSE_COLORS["idle"])
            state = self._state
            level = self._level
            phase = self._phase

            def _ring(radius: float, alpha: int, width: float) -> None:
                if radius <= 0 or alpha <= 0:
                    return
                color = QColor(rgb[0], rgb[1], rgb[2], max(0, min(255, int(alpha))))
                pen = QPen(color)
                pen.setWidthF(width)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0))

            if state == "disabled":
                _ring(base_r + 3.0, 70, 1.6)
            elif state == "idle":
                # 정수리에서 심장 박동처럼 완만하게 숨쉬는 기본 링 1겹 + 옅은 바깥 링
                breath = 0.5 + 0.5 * math.sin(phase)
                _ring(base_r + 4.5 + 3.0 * breath + 6.0 * level, int(90 + 70 * breath + 50 * level), 2.2)
                _ring(base_r + 9.0 + 3.0 * breath + 8.0 * level, int(34 + 26 * breath + 30 * level), 1.4)
            elif state == "thinking":
                # 천천히 회전하는 원호 + 숨쉬는 바깥 링
                _ring(base_r + 6.0 + 1.5 * math.sin(phase), 110, 1.8)
                arc_r = base_r + 4.0
                rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2.0, arc_r * 2.0)
                color = QColor(rgb[0], rgb[1], rgb[2], 215)
                pen = QPen(color)
                pen.setWidthF(2.4)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                start_deg = (math.degrees(phase) * 1.6) % 360.0
                painter.drawArc(rect, int((360.0 - start_deg) * 16), int(240 * 16))
            else:
                # listening / speaking: 레벨에 따라 퍼져 나가는 리플 2겹
                t1 = (phase * 0.55) % 1.0
                t2 = (phase * 0.55 + 0.5) % 1.0
                for t in (t1, t2):
                    expand = 3.0 + t * (10.0 + 14.0 * level)
                    alpha = int((1.0 - t) * (150 + 90 * level))
                    _ring(base_r + expand, alpha, 2.0 + 1.0 * (1.0 - t))
                _ring(base_r + 2.5 + 4.0 * level, int(120 + 90 * level), 2.2)
            painter.end()

    class WakePopup(QWidget):
        pin_toggled = Signal(bool)
        close_clicked = Signal()

        AVATAR_SIZE = AVATAR_SIZE

        def __init__(self) -> None:
            super().__init__(
                None,
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool,
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            # v1.11.0: 게임 중 '아키야' 호출 시 포커스(키보드 입력)를 빼앗지 않도록 활성화 없이 표시
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setWindowTitle("아키")
            # v1.11.0: 최상단 재고정(게임·전체창 위) 설정 — 기본 ON, 닫히면 정지
            self._topmost_always = True
            self._topmost_interval_ms = int(DEFAULT_TOPMOST_REFRESH_MS)
            self._topmost_timer = QTimer(self)
            self._topmost_timer.setInterval(self._topmost_interval_ms)
            self._topmost_timer.timeout.connect(self._refresh_topmost)
            self.setFixedWidth(POPUP_WIDTH)
            self.setStyleSheet(build_popup_stylesheet())
            self._state = "idle"
            self._drag_offset = None
            self._user_moved = False
            self._notice_timer: QTimer | None = None
            self._notice_text = ""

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

            # --- 헤더: (원형 파동 + 아바타) · 이름·배지 · 닫기 ---
            header = QHBoxLayout()
            header.setSpacing(10)
            self.pulse = _RadialPulse()
            self.pulse.setToolTip("아키 아이콘 주위 원형 파동 (입력 레벨에 따라 출렁입니다)")
            self.avatar_label = QLabel(self.pulse)
            self.avatar_label.setFixedSize(self.AVATAR_SIZE, self.AVATAR_SIZE)
            self.avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.avatar_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.avatar_label.setStyleSheet("background: transparent; border: none;")
            self.avatar_label.move((PULSE_SIZE - self.AVATAR_SIZE) // 2, (PULSE_SIZE - self.AVATAR_SIZE) // 2)
            self.avatar_label.show()
            header.addWidget(self.pulse, 0, Qt.AlignmentFlag.AlignVCenter)

            name_col = QVBoxLayout()
            name_col.setSpacing(6)
            name_row = QHBoxLayout()
            name_row.setSpacing(8)
            self.name_label = QLabel("아키")
            self.name_label.setObjectName("nameLabel")
            self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            name_row.addWidget(self.name_label, 0, Qt.AlignmentFlag.AlignVCenter)
            self.badge = QLabel(POPUP_STATE_LABELS["idle"])
            self.badge.setObjectName("stateBadge")
            self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.badge.setStyleSheet(
                f"QLabel#stateBadge {{ {badge_style_sheet('idle')} border-radius: 11px; padding: 3px 10px; "
                "font-size: 11px; font-weight: 700; }"
            )
            name_row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
            name_row.addStretch(1)
            name_col.addLayout(name_row)
            header.addLayout(name_col, 1)

            self.close_btn = QToolButton()
            self.close_btn.setObjectName("closeBtn")
            self.close_btn.setText("×")
            self.close_btn.setToolTip("숨기기 (호출어 대기로 복귀)")
            self.close_btn.setFixedSize(28, 28)
            self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.close_btn.clicked.connect(self.close_clicked.emit)
            header.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
            lay.addLayout(header)

            # --- 부제(상태 설명·안내) : 헤더와 분리된 전용 줄, 자동 줄바꿈 ---
            self.sub_label = QLabel(POPUP_SUBTITLES["idle"])
            self.sub_label.setObjectName("subLabel")
            self.sub_label.setWordWrap(True)
            self.sub_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.sub_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.sub_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            lay.addWidget(self.sub_label)

            # --- v0.8.0 진행 표시(작업 중일 때만 보임 · 기본 숨김) ---
            self.progress_text = QLabel("")
            self.progress_text.setObjectName("progressText")
            self.progress_text.setWordWrap(True)
            self.progress_text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.progress_bar = QProgressBar()
            self.progress_bar.setObjectName("popupProgress")
            self.progress_bar.setTextVisible(False)
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self.progress_text.hide()
            self.progress_bar.hide()
            lay.addWidget(self.progress_text)
            lay.addWidget(self.progress_bar)

            # --- 대화: 아키가 하는 말만 (스크롤 영역 + 동적 높이, 최대 높이 제한) ---
            self.chat_scroll = QScrollArea()
            self.chat_scroll.setObjectName("chatScroll")
            self.chat_scroll.setWidgetResizable(True)
            self.chat_scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.chat_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.chat_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.chat_container = QWidget()
            self.chat_container.setObjectName("chatInner")
            chat_box = QVBoxLayout(self.chat_container)
            chat_box.setContentsMargins(0, 0, 0, 0)
            chat_box.setSpacing(0)
            self._chat_layout = chat_box
            self.assistant_bubble = QLabel()
            self.assistant_bubble.setObjectName("assistantBubble")
            self.assistant_bubble.setWordWrap(True)
            self.assistant_bubble.setTextFormat(Qt.TextFormat.PlainText)
            self.assistant_bubble.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self.assistant_bubble.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            chat_box.addWidget(self.assistant_bubble, 0, Qt.AlignmentFlag.AlignLeft)
            self.chat_scroll.setWidget(self.chat_container)
            lay.addWidget(self.chat_scroll)
            self.assistant_bubble.hide()
            self.chat_scroll.hide()

            # --- 하단 버튼: 핀 고정 (v1.2.0: '대화창 열기' 버튼 제거 · 보이스 전용) ---
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            self.pin_btn = QPushButton("📌 핀 고정")
            self.pin_btn.setObjectName("pinBtn")
            self.pin_btn.setCheckable(True)
            self.pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.pin_btn.setToolTip("켜면 자동 숨김을 하지 않고 팝업을 유지합니다")
            self.pin_btn.toggled.connect(self.pin_toggled.emit)
            btn_row.addWidget(self.pin_btn, 1)
            lay.addLayout(btn_row)

            self._apply_avatar()
            self._relayout()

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
            from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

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
            from PySide6.QtCore import QPointF, QRectF
            from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPen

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
            self._relayout()
            self._position_bottom_right()
            self.show()
            # v1.11.0: 호출어 감지·팝업 표시 시 최상단으로(포커스 비탈취 NOACTIVATE)
            self.raise_on_top()

        def hide_popup(self) -> None:
            self._topmost_timer.stop()
            self.hide()

        # -- v1.11.0 최상단 오버레이 ---------------------------------------
        def raise_on_top(self) -> bool:
            """게임·전체창 위 최상단으로 올린다 — `HWND_TOPMOST` + `NOACTIVATE`(포커스 비탈취).

            반환값은 Win32 SetWindowPos 성공 여부(비Windows·실패 시 False). Qt
            `raise_()`만 부르고 `activateWindow()`는 부르지 않는다.
            """
            if not self._topmost_always:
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
            if not self.isVisible() or not self._topmost_always:
                return
            try:
                hwnd = int(self.winId())
            except Exception:  # noqa: BLE001
                return
            apply_win32_topmost(hwnd)

        def set_always_on_top(self, enabled: bool) -> None:
            self._topmost_always = bool(enabled)
            set_qt_stays_on_top(self, self._topmost_always)
            if not self._topmost_always:
                self._topmost_timer.stop()
            elif self.isVisible():
                self.raise_on_top()

        def set_topmost_refresh_ms(self, ms: Any) -> int:
            self._topmost_interval_ms = clamp_topmost_refresh_ms(ms)
            self._topmost_timer.setInterval(int(self._topmost_interval_ms))
            return int(self._topmost_interval_ms)

        def topmost_refresh_interval_ms(self) -> int:
            return int(self._topmost_timer.interval())

        def is_topmost_refresh_active(self) -> bool:
            return bool(self._topmost_timer.isActive())

        def is_always_on_top(self) -> bool:
            return bool(self._topmost_always)

        def hideEvent(self, event: Any) -> None:  # noqa: N802
            self._topmost_timer.stop()
            super().hideEvent(event)

        def showEvent(self, event: Any) -> None:  # noqa: N802
            super().showEvent(event)
            if self._topmost_always and not self._topmost_timer.isActive():
                self._topmost_timer.start()

        def is_popup_visible(self) -> bool:
            return bool(self.isVisible())

        def set_state(self, state: str, label: str | None = None) -> None:
            key = state if state in BADGE_STYLES else "idle"
            self._state = key
            display = label or POPUP_STATE_LABELS.get(key, key)
            self.badge.setText(display)
            self.badge.setStyleSheet(
                f"QLabel#stateBadge {{ {badge_style_sheet(key)} border-radius: 11px; padding: 3px 10px; "
                "font-size: 11px; font-weight: 700; }"
            )
            if not self._notice_text:
                self.sub_label.setText(POPUP_SUBTITLES.get(key, ""))
            self.pulse.set_state(key)
            self._relayout()

        def set_level(self, level: float) -> None:
            """입력/목소리 레벨(0.0~1.0)을 원형 파동 위젯에 전달한다."""
            self.pulse.set_level(level)

        def set_user_text(self, text: str) -> None:  # noqa: ARG002
            """v0.7.2: 사용자 말풍선은 표시하지 않는다(호환용 no-op)."""
            return None

        def set_assistant_text(self, text: str) -> None:
            value = str(text or "").strip()
            self.assistant_bubble.setText(value)
            self.assistant_bubble.setVisible(bool(value))
            self.chat_scroll.setVisible(bool(value))
            self._relayout()
            if value:
                self.chat_scroll.verticalScrollBar().setValue(0)

        def set_notice(self, text: str) -> None:
            msg = str(text or "").strip()
            if not msg:
                return
            self._notice_text = msg
            self.sub_label.setText(msg)
            if self._notice_timer is None:
                self._notice_timer = QTimer(self)
                self._notice_timer.setSingleShot(True)
            else:
                try:
                    self._notice_timer.timeout.disconnect()
                except Exception:
                    pass
            self._notice_timer.timeout.connect(self._clear_notice)
            self._notice_timer.start(4000)
            self._relayout()

        def set_progress(self, percent: int | None, text: str) -> None:
            """v0.8.0: 호출 팝업 상태 영역에 진행률을 보여 준다. percent=None이면 단계만 표시(불확정 막대)."""
            msg = str(text or "").strip()
            if not msg:
                self.clear_progress()
                return
            self.progress_text.setText(msg)
            if percent is None:
                self.progress_bar.setRange(0, 0)
            else:
                self.progress_bar.setRange(0, 100)
                try:
                    val = max(0, min(100, int(percent)))
                except (TypeError, ValueError):
                    val = 0
                self.progress_bar.setValue(val)
            self.progress_text.show()
            self.progress_bar.show()
            self._relayout()

        def clear_progress(self) -> None:
            if not self.progress_text.isVisible() and not self.progress_bar.isVisible():
                return
            self.progress_text.setText("")
            self.progress_text.hide()
            self.progress_bar.hide()
            self._relayout()

        def _clear_notice(self) -> None:
            self._notice_text = ""
            self.sub_label.setText(POPUP_SUBTITLES.get(self._state, ""))
            self._relayout()

        def set_pinned(self, pinned: bool) -> None:
            self.pin_btn.blockSignals(True)
            self.pin_btn.setChecked(bool(pinned))
            self.pin_btn.blockSignals(False)

        def reset_messages(self) -> None:
            self.set_assistant_text("")

        # -- 내부 -----------------------------------------------------------
        @staticmethod
        def _chat_viewport_width() -> int:
            # 창 폭 - 바깥 여백(18*2) - 카드 여백(16*2) - 스크롤바/테두리 여유(10)
            return max(120, POPUP_WIDTH - 36 - 32 - 10)

        def _relayout(self) -> None:
            """모든 상태에서 겹침이 없도록 스크롤 영역 높이 → 창 높이를 순서대로 확정한다."""
            text = self.assistant_bubble.text().strip()
            has_text = bool(text) and not self.assistant_bubble.isHidden()
            if has_text:
                avail_w = self._chat_viewport_width()
                fm = self.assistant_bubble.fontMetrics()
                # 한 줄로 들어가는 폭(패딩 22 + 테두리 2 = 24)을 기준으로 말풍선 폭을 정하고,
                # 그 폭에서의 실제 줄바꿈 높이(heightForWidth)를 그대로 쓴다.
                natural_w = max((fm.horizontalAdvance(line) for line in text.splitlines()), default=0) + 24
                bubble_w = max(60, min(avail_w, int(natural_w)))
                self.assistant_bubble.setFixedWidth(bubble_w)
                self.chat_container.setFixedWidth(avail_w)
                self._chat_layout.invalidate()
                self._chat_layout.activate()
                bubble_h = int(self.assistant_bubble.heightForWidth(bubble_w))
                if bubble_h <= 0:
                    bubble_h = int(self.assistant_bubble.sizeHint().height())
                # QLabel의 sizeHint 캐시는 폭 변경 직후 낡을 수 있으므로 heightForWidth 값으로 높이를 못박는다.
                self.assistant_bubble.setFixedHeight(max(24, bubble_h))
                content_h = max(bubble_h, 24)
                self.chat_scroll.setFixedHeight(max(CHAT_MIN_HEIGHT, min(CHAT_MAX_HEIGHT, content_h)))
                self.chat_scroll.show()
                self.assistant_bubble.show()
            else:
                self.chat_scroll.hide()
                self.assistant_bubble.hide()

            card_lay = self.card.layout()
            if card_lay is not None:
                card_lay.invalidate()
                card_lay.activate()
            lay = self.layout()
            if lay is not None:
                lay.invalidate()
                lay.activate()
                total_h = lay.totalHeightForWidth(POPUP_WIDTH)
                if total_h <= 0:
                    total_h = lay.sizeHint().height()
                total_h = max(POPUP_MIN_HEIGHT, min(POPUP_MAX_HEIGHT, int(total_h)))
                self.setFixedHeight(total_h)
            self.updateGeometry()

        # 이전 이름 호환(테스트·외부 호출)
        def _sync_bubble_sizes(self) -> None:
            self._relayout()

        def _position_bottom_right(self) -> None:
            if self._user_moved:
                return
            app = QApplication.instance()
            screen = app.primaryScreen() if app is not None else None
            if screen is None:
                return
            geo = screen.availableGeometry()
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
