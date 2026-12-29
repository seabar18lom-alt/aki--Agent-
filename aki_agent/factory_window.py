"""aki-agent v1.14.0 — 나전칠기 스타일 5단계 Agent Factory 마법사 UI.

v1.14.0 (2026-12-30, 하연님 확정):
- v1.13.0 나전칠기 반투명 다크 글라스 스타일 토큰(프레임리스 + 우상단 `− / ×` + 좌측 단계 레일)을
  그대로 이어받아, 누구나 클릭 몇 번으로 자기만의 에이전트 패키지를 만드는 5단계 마법사.
  1) 기본 — 에이전트 이름 · 호출어 · 분위기 프리셋(기본/친근/야간) · 성격 한 줄
  2) 외형 — 초상 이미지 선택(실시간 원형 홀로 링 미리보기) · HUD 테마 3종 · 위젯 기본 위치
  3) 목소리 — 기본 TTS(바로 사용) vs GPT-SoVITS 내 목소리(.pth/.ckpt/.wav)
  4) 기능 — Ollama 7b/14b · 브라우저 백엔드 · 디코 대리 모드(기본 OFF) · 간결 답변 모드 · 파일럿
  5) 생성 — 최종 요약 카드 + `📦 패키지 생성` → 완료 경로 · manifest.json SHA-256 · 폴더 열기
- 실제 파일 생성·검증은 `aki_agent/factory_builder.py`(순수 Python · Qt 독립)가 맡는다.
- PySide6는 `create_factory_window()` 안에서만 지연(lazy) import 한다(헤드리스 단위 테스트·CLI 안전).
- 성인/NSFW 모드나 숨은 성인 토글은 없다. v1.2.0 보이스 전용 규칙(HUD에 텍스트 입력칸 없음)은 그대로다.
  (이 창은 에이전트를 '만드는' 별도 마법사 창이며, 만들어진 에이전트의 HUD는 여전히 보이스 전용이다.)
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from aki_agent.factory_builder import (
    AVATAR_EXTENSIONS,
    BROWSER_BACKENDS,
    FACTORY_VERSION,
    HUD_THEMES,
    OLLAMA_MODELS,
    PERSONA_TONE_LABELS_KO,
    PERSONA_TONES,
    THEME_CHOICES,
    TTS_MODE_LABELS_KO,
    TTS_MODES,
    WIDGET_ANCHOR_LABELS_KO,
    WIDGET_ANCHORS,
    AgentBlueprint,
    BlueprintValidationError,
    blueprint_summary_rows,
    build_agent_package,
    safe_slug,
    theme_tokens,
)
from aki_agent.hud_window import (
    HUD_BORDER_WIDTH,
    HUD_CORNER_RADIUS,
    NAJEON_COLORS,
    NAJEON_LATTICE_ALPHA,
    NAJEON_MOTIF_ALPHA,
    NAJEON_SCANLINE_ALPHA,
    NAJEON_STOPS,
)

FACTORY_WINDOW_WIDTH = 960
FACTORY_WINDOW_HEIGHT = 690
DEFAULT_FACTORY_OUTPUT_SUBDIR: tuple[str, ...] = ("outputs", "factory")

#: (step_id, 아이콘, 레일 라벨, 페이지 제목, 부제)
FACTORY_STEPS: tuple[tuple[str, str, str, str, str], ...] = (
    ("basic", "🧾", "1. 기본", "1단계 · 기본 설정", "이름과 호출어, 대화 분위기를 정해요. 언어는 한국어(ko)로 고정됩니다."),
    ("looks", "🖼️", "2. 외형", "2단계 · 외형", "초상은 256×256 RGBA 정사각형으로 중앙 크롭돼요. 고르지 않으면 이름 모노그램이 기본이에요."),
    ("voice", "🎙️", "3. 목소리", "3단계 · 목소리", "기본 TTS는 가중치 없이 바로 말해요. 내 목소리를 쓰려면 GPT-SoVITS 가중치 3개를 골라요."),
    ("features", "🧩", "4. 기능", "4단계 · 기능", "로컬 모델과 도구 스위치를 정해요. 디코 대리 모드는 기본 OFF 안전값이에요."),
    ("create", "📦", "5. 생성", "5단계 · 생성", "아래 요약을 확인하고 📦 패키지 생성을 누르면 폴더와 zip이 만들어져요."),
)
STEP_IDS: tuple[str, ...] = tuple(s[0] for s in FACTORY_STEPS)
STEP_COUNT = len(FACTORY_STEPS)
AVATAR_FILE_FILTER = "초상 이미지 (*.png *.jpg *.jpeg)"
PTH_FILE_FILTER = "SoVITS 가중치 (*.pth)"
CKPT_FILE_FILTER = "GPT 가중치 (*.ckpt)"
WAV_FILE_FILTER = "참조 음성 (*.wav)"


def default_factory_output_dir(base_dir: str | Path | None = None) -> Path:
    root = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent
    return root.joinpath(*DEFAULT_FACTORY_OUTPUT_SUBDIR)


def step_index(step_id: Any) -> int:
    key = str(step_id or "").strip().lower()
    return STEP_IDS.index(key) if key in STEP_IDS else -1


def build_factory_stylesheet() -> str:
    """나전칠기 마법사 스타일시트(v1.13.0 HUD 토큰과 같은 팔레트)."""
    return """
    QWidget#factoryRoot {
        background-color: transparent;
        color: #E5F7FA;
        font-family: "Malgun Gothic", "Segoe UI", "Noto Sans CJK KR", sans-serif;
    }
    QLabel#factoryTitle {
        color: #C8F5F6;
        font-size: 15px;
        font-weight: bold;
        letter-spacing: 1px;
    }
    QLabel#factorySubTitle {
        color: #9BB7C7;
        font-size: 11px;
    }
    QLabel#factoryBadge {
        color: #FDE68A;
        background-color: rgba(92, 225, 230, 30);
        border: 1px solid rgba(182, 146, 246, 120);
        border-radius: 9px;
        padding: 3px 10px;
        font-size: 12px;
        font-weight: bold;
    }
    QLabel#pageTitle {
        color: #C8F5F6;
        font-size: 16px;
        font-weight: bold;
        letter-spacing: 0.5px;
    }
    QLabel#pageSubTitle {
        color: #9BB7C7;
        font-size: 11px;
    }
    QPushButton#railButton {
        color: #A9C7D6;
        background-color: rgba(10, 34, 46, 120);
        border: 1px solid rgba(92, 225, 230, 46);
        border-radius: 14px;
        padding: 8px 4px;
        font-size: 18px;
        text-align: center;
    }
    QPushButton#railButton:hover {
        border: 1px solid rgba(126, 231, 200, 150);
        color: #F4FBFF;
    }
    QPushButton#railButton:checked {
        color: #FFFFFF;
        background-color: rgba(92, 225, 230, 54);
        border: 1px solid rgba(126, 231, 200, 190);
    }
    QLabel#railLabel {
        color: #8FB3C4;
        font-size: 10px;
    }
    QLabel#railLabelActive {
        color: #DDF6FA;
        font-size: 10px;
        font-weight: bold;
    }
    QPushButton#winButton {
        color: #C6DCE8;
        background-color: rgba(10, 30, 42, 110);
        border: 1px solid rgba(92, 225, 230, 60);
        border-radius: 11px;
        min-width: 26px;
        max-width: 26px;
        min-height: 26px;
        max-height: 26px;
        font-size: 13px;
        font-weight: bold;
    }
    QPushButton#winButton:hover {
        background-color: rgba(244, 168, 199, 90);
        color: #FFFFFF;
    }
    QPushButton#factoryButton {
        color: #DDF6FA;
        background-color: rgba(14, 44, 58, 150);
        border: 1px solid rgba(92, 225, 230, 90);
        border-radius: 11px;
        padding: 8px 14px;
        font-size: 12px;
        font-weight: bold;
    }
    QPushButton#openFolderButton {
        color: #E6FBFF;
        background-color: rgba(14, 44, 58, 170);
        border: 1px solid rgba(126, 231, 200, 150);
        border-radius: 11px;
        padding: 9px 16px;
        font-size: 12px;
        font-weight: bold;
    }
    QPushButton#openFolderButton:hover {
        border: 1px solid rgba(244, 168, 199, 200);
        background-color: rgba(20, 60, 78, 190);
    }
    QPushButton#factoryButton:hover {
        border: 1px solid rgba(244, 168, 199, 190);
    }
    QPushButton#factoryButton:checked {
        color: #071820;
        background-color: rgba(126, 231, 200, 225);
        border: 1px solid rgba(244, 255, 252, 220);
    }
    QPushButton#factoryButton:disabled {
        color: #5E7584;
        border: 1px solid rgba(92, 225, 230, 30);
    }
    QPushButton#primaryButton {
        color: #06181F;
        background-color: rgba(92, 225, 230, 235);
        border: 1px solid rgba(244, 255, 252, 230);
        border-radius: 13px;
        padding: 10px 22px;
        font-size: 14px;
        font-weight: bold;
    }
    QPushButton#primaryButton:hover {
        background-color: rgba(126, 231, 200, 245);
    }
    QPushButton#primaryButton:disabled {
        color: #5E7584;
        background-color: rgba(14, 44, 58, 150);
        border: 1px solid rgba(92, 225, 230, 30);
    }
    QFrame#factoryPanel {
        background-color: rgba(9, 30, 42, 130);
        border: 1px solid rgba(92, 225, 230, 60);
        border-radius: 14px;
    }
    QFrame#resultPanel {
        background-color: rgba(12, 44, 46, 165);
        border: 1px solid rgba(126, 231, 200, 150);
        border-radius: 14px;
    }
    QLabel#fieldLabel {
        color: #9EE8EE;
        font-size: 12px;
        font-weight: bold;
    }
    QLabel#fieldValue {
        color: #E8F6FA;
        font-size: 12px;
    }
    QLabel#keyLabel {
        color: #8FB3C4;
        font-size: 11px;
        font-weight: bold;
    }
    QLabel#hintLabel {
        color: #9CB7C6;
        font-size: 11px;
    }
    QLabel#warnLabel {
        color: #FBE38E;
        font-size: 11px;
    }
    QLabel#footerLabel {
        color: #7E9EB0;
        font-size: 10px;
    }
    QLabel#resultTitle {
        color: #B9F7E6;
        font-size: 14px;
        font-weight: bold;
    }
    QLabel#hashLabel {
        color: #FDE68A;
        background-color: rgba(5, 18, 26, 160);
        border: 1px solid rgba(126, 231, 200, 90);
        border-radius: 8px;
        padding: 5px 8px;
        font-family: "Consolas", "DejaVu Sans Mono", "Noto Sans Mono CJK KR", monospace;
        font-size: 10px;
    }
    QLabel#errorLabel {
        color: #FFE4E6;
        background-color: rgba(160, 36, 60, 190);
        border: 1px solid rgba(244, 168, 199, 200);
        border-radius: 10px;
        padding: 7px 12px;
        font-size: 11px;
        font-weight: bold;
    }
    QLineEdit#factoryInput {
        color: #EAF8FB;
        background-color: rgba(6, 22, 32, 190);
        border: 1px solid rgba(92, 225, 230, 80);
        border-radius: 9px;
        padding: 7px 10px;
        font-size: 12px;
        selection-background-color: #1E5A6B;
    }
    QLineEdit#factoryInput:focus {
        border: 1px solid rgba(126, 231, 200, 190);
    }
    QComboBox#factoryCombo {
        color: #E6F7FA;
        background-color: rgba(12, 38, 52, 210);
        border: 1px solid rgba(92, 225, 230, 90);
        border-radius: 9px;
        padding: 5px 10px;
        font-size: 12px;
    }
    QComboBox#factoryCombo QAbstractItemView {
        background-color: #0B2230;
        color: #E6F7FA;
        selection-background-color: #1E5A6B;
    }
    """


def create_factory_window(
    *,
    base_dir: str | Path | None = None,
    output_dir: str | Path | None = None,
    template_dir: str | Path | None = None,
    initial: AgentBlueprint | Mapping[str, Any] | None = None,
    on_created: Callable[[dict[str, Any]], Any] | None = None,
    start_step: int = 0,
    parent: Any = None,
) -> Any:
    """PySide6 나전칠기 5단계 Agent Factory 마법사 창을 만든다(지연 import)."""
    from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
    from PySide6.QtGui import (
        QBrush,
        QColor,
        QDesktopServices,
        QFont,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
        QRadialGradient,
    )
    from PySide6.QtWidgets import (
        QButtonGroup,
        QComboBox,
        QFileDialog,
        QFrame,
        QGridLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPushButton,
        QSizePolicy,
        QStackedWidget,
        QVBoxLayout,
        QWidget,
    )

    root_dir = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent
    out_dir = Path(output_dir) if output_dir else default_factory_output_dir(root_dir)
    tpl_dir = Path(template_dir) if template_dir else None

    if isinstance(initial, AgentBlueprint):
        initial_bp: AgentBlueprint | None = initial
    elif isinstance(initial, Mapping):
        initial_bp = AgentBlueprint.from_dict(initial, validate=False)
    else:
        initial_bp = None

    def _rgba_str(rgba: tuple[int, int, int, int], alpha: int | None = None) -> str:
        r, g, b, a = rgba
        return f"rgba({r}, {g}, {b}, {int(a if alpha is None else alpha)})"

    def _theme_swatch_style(key: str) -> str:
        tok = HUD_THEMES[key]
        g0 = tok["glass_rgba"][0]
        g1 = tok["glass_rgba"][1]
        accent = tok["accent"]
        accent2 = tok["accent2"]
        return f"""
        QPushButton#themeCard {{
            color: {tok['text']};
            background-color: {_rgba_str(g1, 190)};
            border: 1px solid {accent}88;
            border-radius: 12px;
            padding: 9px 10px;
            text-align: left;
            font-size: 12px;
            font-weight: bold;
        }}
        QPushButton#themeCard:hover {{
            border: 1px solid {accent2};
        }}
        QPushButton#themeCard:checked {{
            color: #FFFFFF;
            background-color: {_rgba_str(g0, 235)};
            border: 2px solid {accent};
        }}
        """

    class _AvatarPreview(QWidget):
        """초상 원형 홀로 링 미리보기(이미지 없으면 이름 모노그램)."""

        def __init__(self, size: int = 196) -> None:
            super().__init__()
            self.setObjectName("factoryAvatarPreview")
            self.setFixedSize(int(size), int(size))
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self._size = int(size)
            self._pixmap: Any = None
            self._name = "A"
            self._tokens: dict[str, Any] = theme_tokens("najeon_dark")
            self._phase = 0.0
            self._timer = QTimer(self)
            self._timer.setInterval(60)
            self._timer.timeout.connect(self._tick)

        def set_image(self, pixmap: Any) -> None:
            self._pixmap = pixmap
            self.update()

        def clear_image(self) -> None:
            self._pixmap = None
            self.update()

        def has_image(self) -> bool:
            return bool(self._pixmap is not None and not self._pixmap.isNull())

        def set_name(self, name: Any) -> None:
            text = str(name or "").strip()
            self._name = text[:1] if text else "A"
            self.update()

        def set_theme(self, key: Any) -> None:
            self._tokens = theme_tokens(key)
            self.update()

        def start_animation(self) -> None:
            if not self._timer.isActive():
                self._timer.start()

        def stop_animation(self) -> None:
            if self._timer.isActive():
                self._timer.stop()

        def _tick(self) -> None:
            self._phase = (self._phase + 0.09) % (math.pi * 200.0)
            self.update()

        def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt 시그니처
            del event
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            w = float(self.width())
            h = float(self.height())
            cx, cy = w / 2.0, h / 2.0
            r = min(w, h) / 2.0 - 12.0
            tok = self._tokens
            colors = [QColor(c) for c in tok["colors"]]
            accent = QColor(tok["accent"])

            def _grad(x0: float, y0: float, x1: float, y1: float) -> Any:
                g = QLinearGradient(x0, y0, x1, y1)
                for stop, col in zip(NAJEON_STOPS, colors):
                    g.setColorAt(stop, col)
                return g

            # 1) 홀로 글로우(호흡)
            breathe = 0.5 + 0.5 * math.sin(self._phase * 0.8)
            glow_r = r + 10.0 + 2.0 * breathe
            glow = QRadialGradient(QPointF(cx, cy), glow_r)
            base_a = 105 + int(40 * breathe)
            glow.setColorAt(max(0.0, (r / glow_r) - 0.06), QColor(accent.red(), accent.green(), accent.blue(), base_a))
            glow.setColorAt(min(1.0, (r / glow_r) + 0.05), QColor(accent.red(), accent.green(), accent.blue(), 40))
            glow.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

            # 2) 원형 클립 안쪽
            clip = QPainterPath()
            clip.addEllipse(QRectF(cx - r, cy - r, 2 * r, 2 * r))
            p.save()
            p.setClipPath(clip)
            if self.has_image():
                pm = self._pixmap.scaled(
                    QSize(int(2 * r), int(2 * r)),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                sx = max(0, (pm.width() - int(2 * r)) // 2)
                sy = max(0, (pm.height() - int(2 * r)) // 2)
                p.drawPixmap(int(cx - r), int(cy - r), pm, sx, sy, int(2 * r), int(2 * r))
            else:
                # 모노그램 폴백: 테마 그라데이션 원 + 첫 글자
                glass = tok["glass_rgba"]
                bg = QLinearGradient(cx - r, cy - r, cx + r, cy + r)
                bg.setColorAt(0.0, QColor(glass[0][0], glass[0][1], glass[0][2], 255))
                bg.setColorAt(0.55, QColor(glass[1][0], glass[1][1], glass[1][2], 255))
                bg.setColorAt(1.0, QColor(glass[3][0], glass[3][1], glass[3][2], 255))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(bg)
                p.drawRect(QRectF(cx - r, cy - r, 2 * r, 2 * r))
                # 은은한 자개빛
                blob = QRadialGradient(QPointF(cx - r * 0.4, cy - r * 0.45), r * 1.1)
                c0 = QColor(accent)
                c0.setAlpha(80)
                c1 = QColor(accent)
                c1.setAlpha(0)
                blob.setColorAt(0.0, c0)
                blob.setColorAt(1.0, c1)
                p.setBrush(blob)
                p.drawEllipse(QRectF(cx - r, cy - r, 2 * r, 2 * r))
                p.setPen(QPen(QColor(255, 255, 255, 235)))
                font = QFont("Malgun Gothic", 1)
                font.setPointSizeF(74.0)
                font.setBold(True)
                p.setFont(font)
                p.drawText(QRectF(cx - r, cy - r, 2 * r, 2 * r), Qt.AlignmentFlag.AlignCenter, self._name)
            p.restore()

            # 3) 나전 무지개 홀로 링 + 바깥 얇은 링
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QBrush(_grad(cx - r, cy - r, cx + r, cy + r)), 3.0))
            p.drawEllipse(QPointF(cx, cy), r + 1.0, r + 1.0)
            p.setPen(QPen(QColor(255, 255, 255, 46), 1.0))
            p.drawEllipse(QPointF(cx, cy), r + 7.0, r + 7.0)
            p.end()

    class _FactoryWindow(QWidget):
        visibility_changed = Signal(bool)
        package_created = Signal(object)

        def __init__(self) -> None:
            super().__init__(
                parent,
                Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
            )
            self.setObjectName("factoryRoot")
            self.setWindowTitle(f"🧩 {FACTORY_VERSION} 에이전트 팩토리")
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            self.setStyleSheet(build_factory_stylesheet())
            self.resize(FACTORY_WINDOW_WIDTH, FACTORY_WINDOW_HEIGHT)
            self.setMinimumSize(880, 620)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

            self.base_dir = root_dir
            self.output_dir = out_dir
            self.template_dir = tpl_dir
            self._on_created = on_created
            self._drag_offset: Any = None
            self._syncing = False
            self._avatar_path: str = ""
            self.current_step = max(0, min(STEP_COUNT - 1, int(start_step or 0)))
            self.last_result: dict[str, Any] = {}
            self.last_errors: list[str] = []
            self.package_created_count = 0

            # =================================================================
            # 루트: [좌측 5단계 레일] [본문(헤더 + 스택 + 오류 + 푸터)]
            # =================================================================
            root = QHBoxLayout(self)
            root.setContentsMargins(16, 16, 16, 14)
            root.setSpacing(12)

            self.side_rail = QWidget()
            self.side_rail.setObjectName("sideRail")
            rail_lay = QVBoxLayout(self.side_rail)
            rail_lay.setContentsMargins(0, 4, 0, 2)
            rail_lay.setSpacing(7)
            self.step_group = QButtonGroup(self)
            self.step_group.setExclusive(True)
            self.step_buttons: dict[str, QPushButton] = {}
            self.step_labels: dict[str, QLabel] = {}
            for idx, (sid, icon, rail_label, _title, _sub) in enumerate(FACTORY_STEPS):
                btn = QPushButton(icon)
                btn.setObjectName("railButton")
                btn.setCheckable(True)
                btn.setToolTip(rail_label)
                btn.setFixedSize(62, 44)
                btn.clicked.connect(lambda _checked=False, i=idx: self._on_rail_clicked(i))
                self.step_group.addButton(btn)
                self.step_buttons[sid] = btn
                rail_lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
                cap = QLabel(rail_label)
                cap.setObjectName("railLabel")
                cap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                cap.setFixedWidth(70)
                rail_lay.addWidget(cap, 0, Qt.AlignmentFlag.AlignHCenter)
                self.step_labels[sid] = cap
            rail_lay.addStretch(1)
            root.addWidget(self.side_rail, 0)

            self.main_column = QWidget()
            self.main_column.setObjectName("mainColumn")
            main_lay = QVBoxLayout(self.main_column)
            main_lay.setContentsMargins(0, 0, 0, 0)
            main_lay.setSpacing(8)

            # --- 헤더 (드래그 + 배지 + − / ×) --------------------------------
            self.header_bar = QWidget()
            self.header_bar.setObjectName("headerBar")
            header = QHBoxLayout(self.header_bar)
            header.setContentsMargins(6, 0, 0, 0)
            header.setSpacing(8)
            self.title_label = QLabel("🧩 에이전트 팩토리")
            self.title_label.setObjectName("factoryTitle")
            self.title_sub = QLabel(f"AGENT FACTORY · v{FACTORY_VERSION}")
            self.title_sub.setObjectName("factorySubTitle")
            self.step_badge = QLabel("1 / 5 · 기본")
            self.step_badge.setObjectName("factoryBadge")
            header.addWidget(self.title_label)
            header.addWidget(self.title_sub)
            header.addSpacing(8)
            header.addWidget(self.step_badge)
            header.addStretch(1)
            self.min_button = QPushButton("−")
            self.min_button.setObjectName("winButton")
            self.min_button.setToolTip("최소화")
            self.min_button.clicked.connect(self.showMinimized)
            self.close_button = QPushButton("×")
            self.close_button.setObjectName("winButton")
            self.close_button.setToolTip("팩토리 닫기")
            self.close_button.clicked.connect(self.close)
            header.addWidget(self.min_button)
            header.addWidget(self.close_button)
            main_lay.addWidget(self.header_bar, 0)

            # --- 5단계 스택 ---------------------------------------------------
            self.stack = QStackedWidget()
            self.stack.setObjectName("pageStack")
            self.page_index: dict[str, int] = {}
            self.pages: dict[str, QWidget] = {}
            builders = (
                ("basic", self._build_basic_page),
                ("looks", self._build_looks_page),
                ("voice", self._build_voice_page),
                ("features", self._build_features_page),
                ("create", self._build_create_page),
            )
            for sid, builder in builders:
                page = builder()
                self.pages[sid] = page
                self.page_index[sid] = self.stack.addWidget(page)
            main_lay.addWidget(self.stack, 1)

            # --- 오류 배너 -----------------------------------------------------
            self.error_label = QLabel("")
            self.error_label.setObjectName("errorLabel")
            self.error_label.setWordWrap(True)
            self.error_label.setVisible(False)
            main_lay.addWidget(self.error_label, 0)

            # --- 하단 바 -------------------------------------------------------
            self.footer_bar = QWidget()
            self.footer_bar.setObjectName("footerBar")
            footer = QHBoxLayout(self.footer_bar)
            footer.setContentsMargins(6, 0, 0, 0)
            footer.setSpacing(8)
            self.footer_label = QLabel("각 단계의 입력을 검증한 뒤 다음으로 넘어가요. · Agent Factory v" + FACTORY_VERSION)
            self.footer_label.setObjectName("footerLabel")
            self.btn_prev = QPushButton("← 이전")
            self.btn_prev.setObjectName("factoryButton")
            self.btn_prev.clicked.connect(lambda _checked=False: self.prev_step())
            self.btn_next = QPushButton("다음 →")
            self.btn_next.setObjectName("primaryButton")
            self.btn_next.clicked.connect(lambda _checked=False: self.next_step())
            footer.addWidget(self.footer_label)
            footer.addStretch(1)
            footer.addWidget(self.btn_prev)
            footer.addWidget(self.btn_next)
            main_lay.addWidget(self.footer_bar, 0)

            root.addWidget(self.main_column, 1)

            # 초기 값 반영
            if initial_bp is not None:
                self.apply_blueprint(initial_bp)
            else:
                self._sync_tone_buttons()
                self._sync_theme_buttons()
                self._sync_anchor_buttons()
                self._sync_tts_mode()
            self._refresh_step_ui()

        # =====================================================================
        # 페이지 빌드
        # =====================================================================
        def _panel_frame(self, object_name: str = "factoryPanel") -> Any:
            frame = QFrame()
            frame.setObjectName(object_name)
            return frame

        def _page_header(self, lay: Any, sid: str) -> None:
            _sid, _icon, _rail, title, sub = next(s for s in FACTORY_STEPS if s[0] == sid)
            tl = QLabel(title)
            tl.setObjectName("pageTitle")
            sl = QLabel(sub)
            sl.setObjectName("pageSubTitle")
            sl.setWordWrap(True)
            lay.addWidget(tl)
            lay.addWidget(sl)

        def _build_basic_page(self) -> Any:
            page = QWidget()
            page.setObjectName("basicPage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            self._page_header(lay, "basic")

            panel = self._panel_frame()
            grid = QGridLayout(panel)
            grid.setContentsMargins(18, 16, 18, 16)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(12)

            def _key(text: str) -> Any:
                lbl = QLabel(text)
                lbl.setObjectName("fieldLabel")
                lbl.setFixedWidth(110)
                return lbl

            self.name_edit = QLineEdit()
            self.name_edit.setObjectName("factoryInput")
            self.name_edit.setPlaceholderText("예: 루나, 아키")
            self.name_edit.setMaxLength(40)
            self.name_edit.textChanged.connect(self._on_name_changed)
            self.wake_edit = QLineEdit()
            self.wake_edit.setObjectName("factoryInput")
            self.wake_edit.setPlaceholderText("예: 루나야")
            self.wake_edit.setMaxLength(30)
            self.persona_edit = QLineEdit()
            self.persona_edit.setObjectName("factoryInput")
            self.persona_edit.setPlaceholderText("예: 차분하고 다정한 비서 · 핵심부터 짧게 답해요")
            self.persona_edit.setMaxLength(500)

            grid.addWidget(_key("에이전트 이름 *"), 0, 0)
            grid.addWidget(self.name_edit, 0, 1)
            grid.addWidget(_key("호출어 *"), 1, 0)
            grid.addWidget(self.wake_edit, 1, 1)

            tone_key = _key("분위기 프리셋")
            grid.addWidget(tone_key, 2, 0)
            tone_row = QHBoxLayout()
            tone_row.setSpacing(8)
            self.tone_group = QButtonGroup(self)
            self.tone_group.setExclusive(True)
            self.tone_buttons: dict[str, QPushButton] = {}
            for tone in PERSONA_TONES:
                tb = QPushButton(PERSONA_TONE_LABELS_KO[tone])
                tb.setObjectName("factoryButton")
                tb.setCheckable(True)
                tb.clicked.connect(lambda _checked=False, t=tone: self._on_tone_clicked(t))
                self.tone_group.addButton(tb)
                self.tone_buttons[tone] = tb
                tone_row.addWidget(tb)
            tone_row.addStretch(1)
            grid.addLayout(tone_row, 2, 1)

            grid.addWidget(_key("성격 한 줄"), 3, 0)
            grid.addWidget(self.persona_edit, 3, 1)
            grid.setColumnStretch(1, 1)
            lay.addWidget(panel)

            hint = QLabel(
                "💡 호출어는 공백 없이 짧게(예: 루나야) — 호출어가 들릴 때만 깨어나요.\n"
                "💡 이 마법사는 에이전트를 만드는 별도 창이고, 만들어진 에이전트의 HUD는 v1.2.0 보이스 전용 규칙을 그대로 지킵니다."
            )
            hint.setObjectName("hintLabel")
            hint.setWordWrap(True)
            lay.addWidget(hint)
            lay.addStretch(1)
            return page

        def _build_looks_page(self) -> Any:
            page = QWidget()
            page.setObjectName("looksPage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            self._page_header(lay, "looks")

            top = QHBoxLayout()
            top.setSpacing(16)

            # 왼쪽: 원형 미리보기
            preview_col = QVBoxLayout()
            preview_col.setSpacing(6)
            self.avatar_preview = _AvatarPreview(196)
            preview_col.addWidget(self.avatar_preview, 0, Qt.AlignmentFlag.AlignHCenter)
            self.avatar_info_label = QLabel("선택 안 함 — 이름 모노그램이 기본이에요")
            self.avatar_info_label.setObjectName("hintLabel")
            self.avatar_info_label.setWordWrap(True)
            self.avatar_info_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.avatar_info_label.setFixedWidth(204)
            preview_col.addWidget(self.avatar_info_label, 0, Qt.AlignmentFlag.AlignHCenter)
            avatar_btns = QHBoxLayout()
            avatar_btns.setSpacing(6)
            self.btn_pick_avatar = QPushButton("🖼️ 초상 선택")
            self.btn_pick_avatar.setObjectName("factoryButton")
            self.btn_pick_avatar.clicked.connect(self._on_pick_avatar_clicked)
            self.btn_clear_avatar = QPushButton("지우기")
            self.btn_clear_avatar.setObjectName("factoryButton")
            self.btn_clear_avatar.clicked.connect(lambda _checked=False: self.set_avatar_image(""))
            avatar_btns.addWidget(self.btn_pick_avatar)
            avatar_btns.addWidget(self.btn_clear_avatar)
            preview_col.addLayout(avatar_btns)
            top.addLayout(preview_col, 0)

            # 오른쪽: 테마 3종
            right_col = QVBoxLayout()
            right_col.setSpacing(8)
            theme_title = QLabel("HUD 테마 (3종)")
            theme_title.setObjectName("fieldLabel")
            right_col.addWidget(theme_title)
            theme_row = QHBoxLayout()
            theme_row.setSpacing(8)
            self.theme_group = QButtonGroup(self)
            self.theme_group.setExclusive(True)
            self.theme_buttons: dict[str, QPushButton] = {}
            for key in THEME_CHOICES:
                tok = HUD_THEMES[key]
                tb = QPushButton(f"{tok['label_ko']}\n{tok['description']}")
                tb.setObjectName("themeCard")
                tb.setCheckable(True)
                tb.setMinimumHeight(86)
                tb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                tb.setStyleSheet(_theme_swatch_style(key))
                tb.clicked.connect(lambda _checked=False, k=key: self._on_theme_clicked(k))
                self.theme_group.addButton(tb)
                self.theme_buttons[key] = tb
                theme_row.addWidget(tb, 1)
            right_col.addLayout(theme_row)

            anchor_title = QLabel("위젯 기본 위치")
            anchor_title.setObjectName("fieldLabel")
            right_col.addSpacing(4)
            right_col.addWidget(anchor_title)
            anchor_row = QHBoxLayout()
            anchor_row.setSpacing(8)
            self.anchor_group = QButtonGroup(self)
            self.anchor_group.setExclusive(True)
            self.anchor_buttons: dict[str, QPushButton] = {}
            for anchor in WIDGET_ANCHORS:
                ab = QPushButton(WIDGET_ANCHOR_LABELS_KO[anchor])
                ab.setObjectName("factoryButton")
                ab.setCheckable(True)
                ab.clicked.connect(lambda _checked=False, a=anchor: self._on_anchor_clicked(a))
                self.anchor_group.addButton(ab)
                self.anchor_buttons[anchor] = ab
                anchor_row.addWidget(ab)
            anchor_row.addStretch(1)
            right_col.addLayout(anchor_row)

            theme_hint = QLabel(
                "💡 초상은 256×256 RGBA PNG로 복사하고, 고르지 않으면 이름 첫 글자 모노그램을 만들어요.\n"
                "💡 테마는 HUD 배경·테두리 색과 생성된 설정(hud.theme)에 반영돼요."
            )
            theme_hint.setObjectName("hintLabel")
            theme_hint.setWordWrap(True)
            right_col.addWidget(theme_hint)
            right_col.addStretch(1)
            top.addLayout(right_col, 1)
            lay.addLayout(top)
            lay.addStretch(1)
            return page

        def _build_voice_page(self) -> Any:
            page = QWidget()
            page.setObjectName("voicePage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            self._page_header(lay, "voice")

            modes_row = QHBoxLayout()
            modes_row.setSpacing(10)
            self.tts_group = QButtonGroup(self)
            self.tts_group.setExclusive(True)
            self.tts_buttons: dict[str, QPushButton] = {}
            cards = {
                "edge_tts": "🎙️ 기본 TTS (바로 사용)\nedge-tts 무료 · 추가 파일·GPU 없이 바로 말해요",
                "gpt_sovits": "🧬 GPT-SoVITS 내 목소리\n학습된 .pth + .ckpt + 참조 .wav 가중치 3개를 패키지에 복사",
            }
            for mode in TTS_MODES:
                tb = QPushButton(cards[mode])
                tb.setObjectName("factoryButton")
                tb.setCheckable(True)
                tb.setMinimumHeight(70)
                tb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                tb.clicked.connect(lambda _checked=False, m=mode: self._on_tts_mode_clicked(m))
                self.tts_group.addButton(tb)
                self.tts_buttons[mode] = tb
                modes_row.addWidget(tb, 1)
            lay.addLayout(modes_row)

            self.voice_panel = self._panel_frame()
            vgrid = QGridLayout(self.voice_panel)
            vgrid.setContentsMargins(18, 14, 18, 14)
            vgrid.setHorizontalSpacing(10)
            vgrid.setVerticalSpacing(8)
            self.pth_edit = QLineEdit()
            self.ckpt_edit = QLineEdit()
            self.wav_edit = QLineEdit()
            self.btn_pick_pth = QPushButton("찾아보기…")
            self.btn_pick_ckpt = QPushButton("찾아보기…")
            self.btn_pick_wav = QPushButton("찾아보기…")
            rows = (
                ("SoVITS 가중치 (.pth)", self.pth_edit, self.btn_pick_pth, PTH_FILE_FILTER),
                ("GPT 가중치 (.ckpt)", self.ckpt_edit, self.btn_pick_ckpt, CKPT_FILE_FILTER),
                ("참조 음성 (.wav)", self.wav_edit, self.btn_pick_wav, WAV_FILE_FILTER),
            )
            for r_idx, (label_text, edit, btn, flt) in enumerate(rows):
                lbl = QLabel(label_text)
                lbl.setObjectName("fieldLabel")
                lbl.setFixedWidth(150)
                edit.setObjectName("factoryInput")
                edit.setPlaceholderText("파일 경로를 직접 입력하거나 찾아보기를 누르세요")
                btn.setObjectName("factoryButton")
                btn.clicked.connect(lambda _checked=False, e=edit, f=flt, t=label_text: self._pick_path_into(e, t, f))
                vgrid.addWidget(lbl, r_idx, 0)
                vgrid.addWidget(edit, r_idx, 1)
                vgrid.addWidget(btn, r_idx, 2)
            vgrid.setColumnStretch(1, 1)
            lay.addWidget(self.voice_panel)

            self.voice_hint_label = QLabel(
                "✅ 기본 TTS(edge-tts)는 무료이고 추가 설치가 없어요. 가중치 없이 바로 생성할 수 있어요.\n"
                "ℹ GPT-SoVITS: 로컬 GPT-SoVITS 서버가 필요하고, 목소리 자동 학습은 포함되지 않아요."
            )
            self.voice_hint_label.setObjectName("hintLabel")
            self.voice_hint_label.setWordWrap(True)
            lay.addWidget(self.voice_hint_label)
            lay.addStretch(1)
            return page

        def _build_features_page(self) -> Any:
            page = QWidget()
            page.setObjectName("featuresPage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            self._page_header(lay, "features")

            panel = self._panel_frame()
            grid = QGridLayout(panel)
            grid.setContentsMargins(18, 16, 18, 16)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(12)

            def _key(text: str) -> Any:
                lbl = QLabel(text)
                lbl.setObjectName("fieldLabel")
                lbl.setFixedWidth(130)
                return lbl

            self.model_combo = QComboBox()
            self.model_combo.setObjectName("factoryCombo")
            self.model_combo.addItem("qwen2.5:7b  ·  가볍고 빠름", "qwen2.5:7b")
            self.model_combo.addItem("qwen2.5:14b-instruct-q4_K_M  ·  더 똑똑함", "qwen2.5:14b-instruct-q4_K_M")
            grid.addWidget(_key("Ollama 모델"), 0, 0)
            grid.addWidget(self.model_combo, 0, 1)

            self.browser_combo = QComboBox()
            self.browser_combo.setObjectName("factoryCombo")
            for backend in ("auto", "obscura", "playwright"):
                self.browser_combo.addItem(backend, backend)
            grid.addWidget(_key("브라우저 백엔드"), 1, 0)
            grid.addWidget(self.browser_combo, 1, 1)

            grid.addWidget(_key("기능 스위치"), 2, 0)
            toggle_row = QHBoxLayout()
            toggle_row.setSpacing(8)
            self.discord_toggle = QPushButton("🎧 디코 대리 모드 OFF")
            self.discord_toggle.setObjectName("factoryButton")
            self.discord_toggle.setCheckable(True)
            self.discord_toggle.setChecked(False)
            self.discord_toggle.clicked.connect(self._on_discord_toggled)
            self.concise_toggle = QPushButton("✂️ 간결 답변 모드 OFF")
            self.concise_toggle.setObjectName("factoryButton")
            self.concise_toggle.setCheckable(True)
            self.concise_toggle.setChecked(False)
            self.concise_toggle.clicked.connect(self._on_concise_toggled)
            self.pilot_toggle = QPushButton("🖱️ 파일럿 ON")
            self.pilot_toggle.setObjectName("factoryButton")
            self.pilot_toggle.setCheckable(True)
            self.pilot_toggle.setChecked(True)
            self.pilot_toggle.clicked.connect(self._on_pilot_toggled)
            toggle_row.addWidget(self.discord_toggle)
            toggle_row.addWidget(self.concise_toggle)
            toggle_row.addWidget(self.pilot_toggle)
            toggle_row.addStretch(1)
            grid.addLayout(toggle_row, 2, 1)
            grid.setColumnStretch(1, 1)
            lay.addWidget(panel)

            hint = QLabel(
                "🎧 디코 대리 모드: VB-Cable 가상 마이크가 필요하고, 호출어가 들릴 때만 대답해요(기본 OFF 안전값).\n"
                "🌐 브라우저 obscura: 73MB 바이너리는 zip에 들어 있지 않아요. 필요할 때 aki-agent에서 직접 설치해요.\n"
                "📮 원격 우체통(Drive inbox)은 이번 마법사에서 다루지 않으며 기본 OFF로 생성됩니다."
            )
            hint.setObjectName("hintLabel")
            hint.setWordWrap(True)
            lay.addWidget(hint)
            lay.addStretch(1)
            return page

        def _build_create_page(self) -> Any:
            page = QWidget()
            page.setObjectName("createPage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            self._page_header(lay, "create")

            summary_panel = self._panel_frame()
            sgrid = QGridLayout(summary_panel)
            sgrid.setContentsMargins(16, 10, 16, 10)
            sgrid.setHorizontalSpacing(10)
            sgrid.setVerticalSpacing(5)
            self.summary_labels: dict[str, QLabel] = {}
            self.summary_rows = blueprint_summary_rows(AgentBlueprint())
            for i, (key_text, _val) in enumerate(self.summary_rows):
                col = 0 if i < 7 else 2
                row = i if i < 7 else i - 7
                k = QLabel(key_text)
                k.setObjectName("keyLabel")
                v = QLabel("—")
                v.setObjectName("fieldValue")
                v.setWordWrap(True)
                self.summary_labels[key_text] = v
                sgrid.addWidget(k, row, col)
                sgrid.addWidget(v, row, col + 1)
            sgrid.setColumnStretch(1, 1)
            sgrid.setColumnStretch(3, 1)
            lay.addWidget(summary_panel)

            gen_row = QHBoxLayout()
            gen_row.setSpacing(10)
            self.btn_generate = QPushButton("📦 패키지 생성")
            self.btn_generate.setObjectName("primaryButton")
            self.btn_generate.setMinimumHeight(42)
            self.btn_generate.clicked.connect(lambda _checked=False: self.generate_package())
            self.output_dir_label = QLabel(f"출력 폴더: {self.output_dir}")
            self.output_dir_label.setObjectName("hintLabel")
            self.output_dir_label.setWordWrap(True)
            gen_row.addWidget(self.btn_generate)
            gen_row.addWidget(self.output_dir_label, 1)
            lay.addLayout(gen_row)

            # 완료 카드
            self.result_panel = self._panel_frame("resultPanel")
            rlay = QVBoxLayout(self.result_panel)
            rlay.setContentsMargins(16, 12, 16, 12)
            rlay.setSpacing(5)
            self.result_title_label = QLabel("✅ 패키지가 만들어졌어요!")
            self.result_title_label.setObjectName("resultTitle")
            self.result_path_label = QLabel("")
            self.result_path_label.setObjectName("fieldValue")
            self.result_path_label.setWordWrap(True)
            self.result_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.result_hash_title = QLabel("manifest.json SHA-256")
            self.result_hash_title.setObjectName("keyLabel")
            self.result_hash_label = QLabel("")
            self.result_hash_label.setObjectName("hashLabel")
            self.result_hash_label.setWordWrap(True)
            self.result_hash_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.result_zip_label = QLabel("")
            self.result_zip_label.setObjectName("hintLabel")
            self.result_zip_label.setWordWrap(True)
            row = QHBoxLayout()
            row.setSpacing(8)
            self.btn_open_folder = QPushButton("📂 폴더 열기")
            self.btn_open_folder.setObjectName("openFolderButton")
            # v1.15.1: 결과 카드가 열릴 때 버튼이 21px로 압착돼 글자가 상하로 잘리던 문제 보정.
            # 여유 있는 최소 높이 + 고정 세로 정책으로 글자 위아래 패딩을 항상 보장한다.
            self.btn_open_folder.setMinimumHeight(36)
            self.btn_open_folder.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            self.btn_open_folder.clicked.connect(lambda _checked=False: self.open_output_folder())
            self.result_files_label = QLabel("")
            self.result_files_label.setObjectName("hintLabel")
            row.addWidget(self.btn_open_folder)
            row.addWidget(self.result_files_label, 1)
            rlay.addWidget(self.result_title_label)
            rlay.addWidget(self.result_path_label)
            rlay.addWidget(self.result_hash_title)
            rlay.addWidget(self.result_hash_label)
            rlay.addWidget(self.result_zip_label)
            rlay.addLayout(row)
            self.result_panel.setVisible(False)
            lay.addWidget(self.result_panel)
            lay.addStretch(1)
            return page

        # =====================================================================
        # 내부 동기화 · 이벤트
        # =====================================================================
        def _set_error(self, errors: list[str]) -> None:
            self.last_errors = list(errors)
            if errors:
                text = "⚠ " + "  ·  ".join(str(e) for e in errors[:4])
                if len(errors) > 4:
                    text += f"  (+{len(errors) - 4})"
                self.error_label.setText(text)
                self.error_label.setVisible(True)
            else:
                self.error_label.setText("")
                self.error_label.setVisible(False)

        def clear_errors(self) -> None:
            self._set_error([])

        def _sync_tone_buttons(self) -> None:
            self._syncing = True
            try:
                for tone, btn in self.tone_buttons.items():
                    btn.setChecked(tone == self.persona_tone_value())
            finally:
                self._syncing = False

        def persona_tone_value(self) -> str:
            for tone, btn in self.tone_buttons.items():
                if btn.isChecked():
                    return tone
            return "default"

        def _sync_theme_buttons(self) -> None:
            self._syncing = True
            try:
                for key, btn in self.theme_buttons.items():
                    btn.setChecked(key == self.theme_value())
            finally:
                self._syncing = False
            self.avatar_preview.set_theme(self.theme_value())

        def theme_value(self) -> str:
            for key, btn in self.theme_buttons.items():
                if btn.isChecked():
                    return key
            return "najeon_dark"

        def _sync_anchor_buttons(self) -> None:
            self._syncing = True
            try:
                for key, btn in self.anchor_buttons.items():
                    btn.setChecked(key == self.anchor_value())
            finally:
                self._syncing = False

        def anchor_value(self) -> str:
            for key, btn in self.anchor_buttons.items():
                if btn.isChecked():
                    return key
            return "top_center"

        def current_tts_mode(self) -> str:
            for mode, btn in self.tts_buttons.items():
                if btn.isChecked():
                    return mode
            return "edge_tts"

        def _on_tone_clicked(self, tone: str) -> None:
            self._sync_tone_buttons_from(tone)
            self.clear_errors()

        def _sync_tone_buttons_from(self, tone: str) -> None:
            self._syncing = True
            try:
                for k, btn in self.tone_buttons.items():
                    btn.setChecked(k == tone)
            finally:
                self._syncing = False

        def _on_theme_clicked(self, key: str) -> None:
            self._syncing = True
            try:
                for k, btn in self.theme_buttons.items():
                    btn.setChecked(k == key)
            finally:
                self._syncing = False
            self.avatar_preview.set_theme(key)
            self.update()
            if key == "midnight_cyan":
                self.clear_errors()

        def _on_anchor_clicked(self, anchor: str) -> None:
            self._syncing = True
            try:
                for k, btn in self.anchor_buttons.items():
                    btn.setChecked(k == anchor)
            finally:
                self._syncing = False

        def _on_tts_mode_clicked(self, mode: str) -> None:
            self._syncing = True
            try:
                for k, btn in self.tts_buttons.items():
                    btn.setChecked(k == mode)
            finally:
                self._syncing = False
            self._sync_tts_mode()
            self.clear_errors()

        def _sync_tts_mode(self) -> None:
            mode = self.current_tts_mode()
            self.voice_panel.setVisible(mode == "gpt_sovits")
            if mode == "gpt_sovits":
                self.voice_hint_label.setText(
                    "ℹ GPT-SoVITS: 로컬 GPT-SoVITS 서버가 필요하고, 목소리 자동 학습은 포함되지 않아요.\n"
                    "ℹ 가중치 3개(.pth/.ckpt/.wav)는 assets/voice/에 복사되고, 없거나 확장자가 다르면 생성되지 않아요."
                )
            else:
                self.voice_hint_label.setText(
                    "✅ 기본 TTS(edge-tts)는 무료이고 추가 설치가 없어요. 가중치 없이 바로 생성할 수 있어요.\n"
                    "ℹ GPT-SoVITS를 고르면 .pth/.ckpt/.wav 가중치 3개를 패키지에 복사해요."
                )

        def _on_name_changed(self, text: str) -> None:
            self.avatar_preview.set_name(text)
            self.clear_errors()

        def _on_discord_toggled(self, checked: bool | None = None) -> None:
            on = bool(self.discord_toggle.isChecked() if checked is None else checked)
            self.discord_toggle.setText("🎧 디코 대리 모드 ON" if on else "🎧 디코 대리 모드 OFF")

        def _on_concise_toggled(self, checked: bool | None = None) -> None:
            on = bool(self.concise_toggle.isChecked() if checked is None else checked)
            self.concise_toggle.setText("✂️ 간결 답변 모드 ON" if on else "✂️ 간결 답변 모드 OFF")

        def _on_pilot_toggled(self, checked: bool | None = None) -> None:
            on = bool(self.pilot_toggle.isChecked() if checked is None else checked)
            self.pilot_toggle.setText("🖱️ 파일럿 ON" if on else "🖱️ 파일럿 OFF")

        def _pick_path_into(self, edit: Any, title: str, file_filter: str) -> None:
            start = self.base_dir
            path, _ = QFileDialog.getOpenFileName(self, title, str(start), file_filter)
            if path:
                edit.setText(path)

        def _on_pick_avatar_clicked(self) -> None:
            start = self.base_dir
            path, _ = QFileDialog.getOpenFileName(self, "초상 이미지 선택 (PNG/JPG)", str(start), AVATAR_FILE_FILTER)
            if path:
                self.set_avatar_image(path)

        def set_avatar_image(self, path: Any) -> bool:
            """초상 이미지 경로를 설정하고 원형 미리보기를 갱신한다(빈 문자열이면 모노그램)."""
            text = str(path or "").strip()
            self._avatar_path = text
            if text:
                pm = QPixmap(text)
                if pm.isNull():
                    self.avatar_preview.clear_image()
                    self.avatar_info_label.setText(f"{Path(text).name} · 미리보기를 읽지 못했어요(생성 시 검증)")
                else:
                    self.avatar_preview.set_image(pm)
                    if pm.width() == 256 and pm.height() == 256:
                        self.avatar_info_label.setText(f"{Path(text).name} · 256×256 RGBA 준비됨")
                    else:
                        self.avatar_info_label.setText(
                            f"{Path(text).name} · {pm.width()}×{pm.height()} → 256×256 중앙 크롭"
                        )
                self.btn_clear_avatar.setEnabled(True)
            else:
                self.avatar_preview.clear_image()
                self.avatar_info_label.setText("선택 안 함 — 이름 모노그램이 기본이에요")
                self.btn_clear_avatar.setEnabled(False)
            self.clear_errors()
            return True

        # =====================================================================
        # 블루프린트 수집 · 반영
        # =====================================================================
        def current_blueprint(self) -> AgentBlueprint:
            return AgentBlueprint(
                agent_name=self.name_edit.text().strip(),
                wake_phrase=self.wake_edit.text().strip(),
                persona_tone=self.persona_tone_value(),
                persona_prompt=self.persona_edit.text().strip(),
                language="ko",
                avatar_image_path=self._avatar_path.strip(),
                hud_theme=self.theme_value(),
                widget_anchor=self.anchor_value(),
                tts_mode=self.current_tts_mode(),
                sovits_pth_path=self.pth_edit.text().strip(),
                gpt_ckpt_path=self.ckpt_edit.text().strip(),
                ref_wav_path=self.wav_edit.text().strip(),
                ollama_model=str(self.model_combo.currentData() or "qwen2.5:7b"),
                browser_backend=str(self.browser_combo.currentData() or "auto"),
                discord_proxy_enabled=bool(self.discord_toggle.isChecked()),
                concise_mode=bool(self.concise_toggle.isChecked()),
                pilot_enabled=bool(self.pilot_toggle.isChecked()),
                allow_remote_mailbox=False,
            )

        def apply_blueprint(self, bp: AgentBlueprint) -> None:
            self._syncing = True
            try:
                self.name_edit.setText(bp.agent_name.strip())
                self.wake_edit.setText(bp.wake_phrase.strip())
                self.persona_edit.setText(bp.persona_prompt.strip())
                self._sync_tone_buttons_from(bp.persona_tone.strip().lower() if bp.persona_tone.strip().lower() in PERSONA_TONES else "default")
                for k, btn in self.theme_buttons.items():
                    btn.setChecked(k == (bp.hud_theme if bp.hud_theme in HUD_THEMES else "najeon_dark"))
                for k, btn in self.anchor_buttons.items():
                    btn.setChecked(k == (bp.widget_anchor if bp.widget_anchor in WIDGET_ANCHORS else "top_center"))
                mode = bp.tts_mode if bp.tts_mode in TTS_MODES else "edge_tts"
                for k, btn in self.tts_buttons.items():
                    btn.setChecked(k == mode)
                self.pth_edit.setText(bp.sovits_pth_path)
                self.ckpt_edit.setText(bp.gpt_ckpt_path)
                self.wav_edit.setText(bp.ref_wav_path)
                idx = self.model_combo.findData(bp.ollama_model)
                if idx >= 0:
                    self.model_combo.setCurrentIndex(idx)
                idx2 = self.browser_combo.findData(bp.browser_backend)
                if idx2 >= 0:
                    self.browser_combo.setCurrentIndex(idx2)
                self.discord_toggle.setChecked(bool(bp.discord_proxy_enabled))
                self._on_discord_toggled(None)
                self.concise_toggle.setChecked(bool(bp.concise_mode))
                self._on_concise_toggled(None)
                self.pilot_toggle.setChecked(bool(bp.pilot_enabled))
                self._on_pilot_toggled(None)
            finally:
                self._syncing = False
            self.avatar_preview.set_name(self.name_edit.text())
            self.avatar_preview.set_theme(self.theme_value())
            self.set_avatar_image(bp.avatar_image_path)
            self._sync_tts_mode()
            self.update()

        # =====================================================================
        # 단계 이동 · 검증 · 생성
        # =====================================================================
        def go_to_step(self, index: int) -> bool:
            try:
                idx = int(index)
            except (TypeError, ValueError):
                return False
            if idx < 0 or idx >= STEP_COUNT:
                return False
            self.current_step = idx
            self._refresh_step_ui()
            return True

        def _refresh_step_ui(self) -> None:
            sid, _icon, _rail, _title, _sub = FACTORY_STEPS[self.current_step]
            self.stack.setCurrentIndex(self.page_index[sid])
            for i, (sid_i, *_rest) in enumerate(FACTORY_STEPS):
                btn = self.step_buttons[sid_i]
                btn.setChecked(i == self.current_step)
                lbl = self.step_labels[sid_i]
                lbl.setObjectName("railLabelActive" if i == self.current_step else "railLabel")
                lbl.style().unpolish(lbl)
                lbl.style().polish(lbl)
            short = sid.replace("basic", "기본").replace("looks", "외형").replace("voice", "목소리").replace("features", "기능").replace("create", "생성")
            self.step_badge.setText(f"{self.current_step + 1} / {STEP_COUNT} · {short}")
            self.btn_prev.setEnabled(self.current_step > 0)
            self.btn_next.setVisible(self.current_step < STEP_COUNT - 1)
            self.btn_next.setText("다음 →")
            if self.current_step == STEP_COUNT - 1:
                self._refresh_summary()
            if hasattr(self, "avatar_preview"):
                if self.current_step == 1:
                    self.avatar_preview.start_animation()
                else:
                    self.avatar_preview.stop_animation()

        def _refresh_summary(self) -> None:
            bp = self.current_blueprint()
            for key, val in blueprint_summary_rows(bp):
                lbl = self.summary_labels.get(key)
                if lbl is not None:
                    lbl.setText(val)

        def _on_rail_clicked(self, target: int) -> None:
            if target == self.current_step:
                return
            if target < self.current_step:
                self.clear_errors()
                self.go_to_step(target)
                return
            # 앞으로 이동할 때는 거쳐 가는 단계를 검증한다
            for step in range(self.current_step, target):
                if step == STEP_COUNT - 1:
                    break
                errors = self.current_blueprint().validate_step(step + 1)
                if errors:
                    self._set_error(errors)
                    self.go_to_step(step)
                    return
            self.clear_errors()
            self.go_to_step(target)

        def next_step(self) -> bool:
            if self.current_step >= STEP_COUNT - 1:
                return False
            errors = self.current_blueprint().validate_step(self.current_step + 1)
            if errors:
                self._set_error(errors)
                return False
            self.clear_errors()
            return self.go_to_step(self.current_step + 1)

        def prev_step(self) -> bool:
            if self.current_step <= 0:
                return False
            self.clear_errors()
            return self.go_to_step(self.current_step - 1)

        def generate_package(self) -> dict[str, Any] | None:
            """📦 패키지 생성 — 검증 → build_agent_package → 완료 카드."""
            bp = self.current_blueprint()
            errors = bp.validate()
            if errors:
                self._set_error(errors)
                first = bp.first_error_step()
                if 1 <= first <= 4:
                    self.go_to_step(first - 1)
                return None
            self.clear_errors()
            self.btn_generate.setEnabled(False)
            try:
                result = build_agent_package(bp, self.output_dir, template_dir=self.template_dir, create_zip=True)
            except BlueprintValidationError as exc:
                self._set_error(exc.errors or [str(exc)])
                self.btn_generate.setEnabled(True)
                return None
            except Exception as exc:  # noqa: BLE001
                self._set_error([f"패키지를 만들지 못했습니다: {exc}"])
                self.btn_generate.setEnabled(True)
                return None
            self.btn_generate.setEnabled(True)
            self.last_result = dict(result)
            self.package_created_count += 1
            self._show_result(result)
            self.package_created.emit(dict(result))
            if callable(self._on_created):
                try:
                    self._on_created(dict(result))
                except Exception:
                    pass
            return dict(result)

        def _show_result(self, result: Mapping[str, Any]) -> None:
            self.result_panel.setVisible(True)
            self.result_title_label.setText(f"✅ '{result.get('agent_name', '')}' 패키지가 만들어졌어요!")
            pkg_dir = str(result.get("package_dir", ""))
            self.result_path_label.setText(f"생성 위치: {pkg_dir}")
            self.result_hash_label.setText(str(result.get("manifest_sha256", "")))
            zip_path = str(result.get("zip_path", ""))
            zip_bytes = int(result.get("zip_bytes", 0) or 0)
            zip_sha = str(result.get("zip_sha256", ""))
            if zip_path:
                self.result_zip_label.setText(
                    f"zip: {Path(zip_path).name} ({zip_bytes / 1024.0:.1f} KB) · SHA-256 {zip_sha}\n"
                    "📄 README_START.md의 3줄 안내대로 run_agent.bat을 더블클릭하면 돼요."
                )
            else:
                self.result_zip_label.setText("zip 압축은 만들지 않았어요.")
            files = result.get("files", [])
            self.result_files_label.setText(f"파일 {len(files)}개 · manifest.json SHA-256은 위 해시와 일치해요")
            # v1.15.1: 숨겨져 있던 결과 카드가 텍스트를 받은 뒤 낡은 레이아웃 높이로 남아
            # 하위 버튼이 압착되지 않도록 패널과 상위 페이지 레이아웃을 즉시 다시 계산한다.
            self.result_panel.updateGeometry()
            self.result_panel.adjustSize()
            page_parent = self.result_panel.parentWidget()
            if page_parent is not None and page_parent.layout() is not None:
                page_parent.layout().activate()

        def open_output_folder(self) -> bool:
            target = self.last_result.get("package_dir") if self.last_result else str(self.output_dir)
            if not target:
                target = str(self.output_dir)
            return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))))

        # =====================================================================
        # 창 그리기 · 드래그 · 표시
        # =====================================================================
        def _paint_factory_background(self) -> None:
            tok = theme_tokens(self.theme_value())
            colors = [QColor(c) for c in tok["colors"]]
            glass_rgba = tok["glass_rgba"]
            accent = QColor(tok["accent"])
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w = float(self.width())
            h = float(self.height())
            rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
            path = QPainterPath()
            path.addRoundedRect(rect, HUD_CORNER_RADIUS, HUD_CORNER_RADIUS)

            def _grad(x0: float, y0: float, x1: float, y1: float) -> Any:
                g = QLinearGradient(x0, y0, x1, y1)
                for stop, col in zip(NAJEON_STOPS, colors):
                    g.setColorAt(stop, col)
                return g

            # 1) 테마 옻칠 유리
            glass = QLinearGradient(0.0, 0.0, w * 0.35, h)
            for i, rgba in enumerate(glass_rgba):
                glass.setColorAt(i / (len(glass_rgba) - 1), QColor(*rgba))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glass)
            p.drawPath(path)

            p.save()
            p.setClipPath(path)
            # 2) 전통 창살 격자
            p.setOpacity(NAJEON_LATTICE_ALPHA)
            brush = QBrush(_grad(0.0, 0.0, w, h))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(brush, 1.0))
            step = 34.0
            x = step
            while x < w:
                p.drawLine(QPointF(x, 0.0), QPointF(x, h))
                x += step
            y = step
            while y < h:
                p.drawLine(QPointF(0.0, y), QPointF(w, y))
                y += step
            p.setOpacity(1.0)
            # 3) 모서리 자개 글로우
            for gx, gy, gcolor in (
                (0.0, 0.0, tok["colors"][0]),
                (w, 0.0, tok["colors"][1]),
                (0.0, h, tok["colors"][2]),
                (w, h, tok["colors"][3]),
            ):
                blob = QRadialGradient(QPointF(gx, gy), 200.0)
                c0 = QColor(gcolor)
                c0.setAlpha(40)
                c1 = QColor(gcolor)
                c1.setAlpha(0)
                blob.setColorAt(0.0, c0)
                blob.setColorAt(1.0, c1)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(blob)
                p.drawEllipse(QPointF(gx, gy), 200.0, 200.0)
            # 4) 코너 브래킷(아자살/뇌문)
            p.setOpacity(NAJEON_MOTIF_ALPHA)
            p.setBrush(Qt.BrushStyle.NoBrush)
            motif_pen = QPen(QBrush(_grad(0.0, 0.0, w, h)), 1.6)
            motif_pen.setCapStyle(Qt.PenCapStyle.SquareCap)
            p.setPen(motif_pen)

            def _corner(cx: float, cy: float, size: float, sx: float, sy: float) -> None:
                def pt(dx: float, dy: float) -> Any:
                    return QPointF(cx + sx * dx, cy + sy * dy)

                cpath = QPainterPath()
                cpath.moveTo(pt(6, size))
                cpath.lineTo(pt(6, 6))
                cpath.lineTo(pt(size, 6))
                p.drawPath(cpath)
                inner = QPainterPath()
                inner.moveTo(pt(15, size - 8))
                inner.lineTo(pt(15, 15))
                inner.lineTo(pt(size - 8, 15))
                p.drawPath(inner)

            _corner(14.0, 14.0, 46.0, 1.0, 1.0)
            _corner(w - 14.0, 14.0, 46.0, -1.0, 1.0)
            _corner(14.0, h - 14.0, 46.0, 1.0, -1.0)
            _corner(w - 14.0, h - 14.0, 46.0, -1.0, -1.0)
            p.setOpacity(1.0)
            # 5) 스캔라인
            p.setOpacity(NAJEON_SCANLINE_ALPHA)
            p.setPen(QPen(QColor(190, 245, 250), 1.0))
            y = 2.0
            while y < h:
                p.drawLine(QPointF(0.0, y), QPointF(w, y))
                y += 4.0
            p.setOpacity(1.0)
            # 6) 상단 하이라이트
            sheen = QLinearGradient(0.0, 0.0, 0.0, h * 0.30)
            sheen.setColorAt(0.0, QColor(210, 248, 255, 28))
            sheen.setColorAt(1.0, QColor(210, 248, 255, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(sheen)
            p.drawRect(QRectF(0.0, 0.0, w, h * 0.30))
            p.restore()

            # 7) 테마 그라데이션 테두리
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QBrush(_grad(0.0, 0.0, w, h)), HUD_BORDER_WIDTH))
            p.drawPath(path)
            inner_path = QPainterPath()
            inner_path.addRoundedRect(rect.adjusted(3.5, 3.5, -3.5, -3.5), HUD_CORNER_RADIUS - 3.0, HUD_CORNER_RADIUS - 3.0)
            p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
            p.drawPath(inner_path)
            p.end()

        def mousePressEvent(self, event: Any) -> None:  # noqa: N802
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
            if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
            self._drag_offset = None
            super().mouseReleaseEvent(event)

        def keyPressEvent(self, event: Any) -> None:  # noqa: N802
            if event.key() == Qt.Key.Key_Escape:
                self.close()
                event.accept()
                return
            super().keyPressEvent(event)

        def paintEvent(self, event: Any) -> None:  # noqa: N802
            del event
            self._paint_factory_background()

        def show_and_raise(self) -> None:
            self.show()
            self.raise_()
            self.activateWindow()

        def showEvent(self, event: Any) -> None:  # noqa: N802
            super().showEvent(event)
            if self.current_step == 1:
                self.avatar_preview.start_animation()
            self.visibility_changed.emit(True)

        def closeEvent(self, event: Any) -> None:  # noqa: N802
            self.avatar_preview.stop_animation()
            super().closeEvent(event)
            self.visibility_changed.emit(False)

        def dispose(self) -> None:
            try:
                self.avatar_preview.stop_animation()
            except Exception:
                pass
            self.deleteLater()

    return _FactoryWindow()
