"""aki-agent v1.5.0 — 울트론형 HUD 미니 상태창 (보이스 전용: 텍스트 입력칸·대화창 없음).

v1.5.0: 우측 패널에 **Pilot 상태**(대기 / 실행 중 / 승인 대기 / 중단됨) 행과 하단 **🛑 긴급 정지**
버튼(텍스트 입력 아님)을 추가했다. 긴급 정지는 `HudWindow.trigger_emergency_stop()` -
`create_hud_window(on_emergency_stop=...)` 콜백으로 연결된다.

구성 (2026-12-29 확정 배치):
- **좌/중앙 아키 외형 슬롯** (`APPEARANCE_SLOT_BG = "#00000000"` 투명 배경 예약 영역):
  `agent-appearance-tool v0.4` 외형 팩이 들어오기 전까지 가벼운 미니 오브/링 자리 표시로
  `AppearanceBridge`의 `base`(idle/talking/working)·`emotion`·`rms` 신호에 반응한다.
- **우측 컴팩트 패널**: CPU / RAM / GPU / VRAM / 현재 Ollama 모델(7b·14b) / 호출어 리스너 상태 /
  Voice ID ON·OFF. 1~2초 주기로 **비차단** 갱신(수집은 워커 스레드, 결과는 시그널로 UI 스레드).
- **하단**: 음성 호출 상태 · HANDS-FREE · 보이스 전용 표시.
- 창을 닫으면 갱신·애니메이션 타이머를 모두 정지한다.

원칙:
- PySide6는 `create_hud_window()` 안에서만 지연(lazy) import 한다(헤드리스 단위 테스트·CLI 안전).
- HudWindow·_OrbSlot 어디에도 QLineEdit·QTextEdit·QPlainTextEdit 같은 텍스트 입력 위젯이 없다.
- 패널 문구 계산(`build_panel_rows`)은 순수 함수로 분리해 Qt 없이도 단위 테스트한다.
"""

from __future__ import annotations

import math
import re
import threading
from typing import Any, Callable, Mapping

from aki_agent.appearance_bridge import (
    DEFAULT_EMOTION,
    build_state_message,
    clamp_rms,
    safe_base,
    safe_emotion,
)
from aki_agent.pilot_loop import PILOT_STATE_LABELS_KO

APPEARANCE_SLOT_BG = "#00000000"  # 투명 배경 예약(어두운 HUD 위 합성)
DEFAULT_REFRESH_MS = 1500
DEFAULT_ORB_SIZE = 220

HUD_BASE_COLORS: dict[str, str] = {
    "idle": "#38BDF8",
    "talking": "#F59E0B",
    "working": "#A78BFA",
}
HUD_EMOTION_COLORS: dict[str, str] = {
    "neutral": "#94A3B8",
    "happy": "#FACC15",
    "sad": "#60A5FA",
    "angry": "#F87171",
    "surprised": "#F472B6",
    "embarrassed": "#FB923C",
}
BASE_LABELS_KO: dict[str, str] = {"idle": "대기", "talking": "말하는 중", "working": "작업 중"}
EMOTION_LABELS_KO: dict[str, str] = {
    "neutral": "중립",
    "happy": "기쁨",
    "sad": "슬픔",
    "angry": "화남",
    "surprised": "놀람",
    "embarrassed": "부끄러움",
}
WAKE_STATE_LABELS_KO: dict[str, str] = {
    "running": "대기 중",
    "paused": "일시정지",
    "restarting": "재시작 중",
    "stopped": "꺼짐",
    "unknown": "확인 중",
}
PANEL_LABELS: tuple[str, ...] = ("CPU", "RAM", "GPU", "VRAM", "Ollama 모델", "호출어", "Voice ID", "Pilot")

_PARAM_B_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*b(?![a-z0-9])", re.IGNORECASE)


def format_model_short_label(model_name: Any) -> str:
    """`qwen2.5:14b-instruct-q4_K_M` → `14b`, 파라미터 표기가 없으면 빈 문자열."""
    text = str(model_name or "")
    matches = _PARAM_B_RE.findall(text)
    if not matches:
        return ""
    return f"{matches[-1]}b"


def _fmt_num(value: Any, digits: int = 0, suffix: str = "") -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(num):
        return "—"
    return f"{num:.{digits}f}{suffix}"


def build_pilot_status_text(pilot: Any) -> str:
    """Pilot 상태 dict를 HUD 한 줄 문구로 바꾼다(대기 / 실행 중 / 승인 대기 / 중단됨)."""
    p: Mapping[str, Any] = pilot if isinstance(pilot, Mapping) else {}
    state = str(p.get("state") or "idle").strip().lower()
    if state not in PILOT_STATE_LABELS_KO:
        state = "idle"
    label = PILOT_STATE_LABELS_KO[state]
    if state == "running":
        steps = p.get("steps_executed")
        max_steps = p.get("max_steps")
        if isinstance(steps, int) and isinstance(max_steps, int) and max_steps > 0:
            label += f" ({steps}/{max_steps})"
    elif state in ("approval_pending", "stopped"):
        reason = str(p.get("last_stop_reason") or "").strip()
        if reason:
            label += f" · {reason[:24]}"
    return label


def build_panel_rows(snapshot: Mapping[str, Any] | None) -> list[tuple[str, str]]:
    """HUD 우측 패널에 표시할 (라벨, 값) 행을 만든다(순수 함수)."""
    snap: Mapping[str, Any] = snapshot if isinstance(snapshot, Mapping) else {}
    stats = snap.get("stats") if isinstance(snap.get("stats"), Mapping) else {}
    wake = snap.get("wake") if isinstance(snap.get("wake"), Mapping) else {}
    voice = snap.get("voice_id") if isinstance(snap.get("voice_id"), Mapping) else {}
    pilot = snap.get("pilot") if isinstance(snap.get("pilot"), Mapping) else {}
    pilot_text = build_pilot_status_text(pilot)

    cpu = stats.get("cpu_percent")
    cpu_text = _fmt_num(cpu, 0, "%") if cpu is not None else "—"

    ram_used = stats.get("ram_used_gb")
    ram_total = stats.get("ram_total_gb")
    ram_pct = stats.get("ram_percent")
    if isinstance(ram_used, (int, float)) and isinstance(ram_total, (int, float)):
        ram_text = f"{float(ram_used):.1f} / {float(ram_total):.1f} GB"
        if isinstance(ram_pct, (int, float)):
            ram_text += f" ({float(ram_pct):.0f}%)"
    else:
        ram_text = "—"

    gpu = stats.get("gpu") if isinstance(stats.get("gpu"), Mapping) else None
    if gpu is not None:
        gpu_name = str(gpu.get("name") or "GPU")
        gpu_text = gpu_name
        vram_total = gpu.get("vram_total_mb")
        vram_used = gpu.get("vram_used_mb")
        if isinstance(vram_total, (int, float)) and isinstance(vram_used, (int, float)):
            vram_text = f"{float(vram_used) / 1024:.1f} / {float(vram_total) / 1024:.1f} GB"
        else:
            vram_text = "—"
    else:
        err = str(stats.get("gpu_error") or "").strip()
        gpu_text = f"없음 ({err[:28]})" if err else "—"
        vram_text = "—"

    model = str(snap.get("ollama_model") or "").strip()
    short = format_model_short_label(model)
    if model:
        model_text = f"{short} · {model}" if short else model
    else:
        model_text = "—"

    state = str(wake.get("state") or ("running" if wake.get("running") else "stopped")).lower()
    wake_text = WAKE_STATE_LABELS_KO.get(state, state or "확인 중")
    restarts = wake.get("restart_count")
    if isinstance(restarts, int) and restarts > 0:
        wake_text += f" · 재시작 {restarts}회"
    device = str(wake.get("device") or wake.get("requested_device") or "").strip()
    if device:
        wake_text += f" · {device[:22]}"

    v_enabled = bool(voice.get("enabled"))
    v_profile = bool(voice.get("profile_registered"))
    threshold = voice.get("threshold")
    thr_text = f" · {float(threshold):.2f}" if isinstance(threshold, (int, float)) else ""
    if not v_enabled:
        voice_text = "OFF"
    elif v_profile:
        voice_text = f"ON (프로필 등록됨{thr_text})"
    else:
        voice_text = f"ON (프로필 미등록{thr_text})"

    return [
        ("CPU", cpu_text),
        ("RAM", ram_text),
        ("GPU", gpu_text),
        ("VRAM", vram_text),
        ("Ollama 모델", model_text),
        ("호출어", wake_text),
        ("Voice ID", voice_text),
        ("Pilot", pilot_text),
    ]


def build_panel_text(snapshot: Mapping[str, Any] | None) -> str:
    """패널 7행을 한 덩어리 문자열로(로그·테스트·툴팁용)."""
    return "\n".join(f"{label}: {value}" for label, value in build_panel_rows(snapshot))


def build_footer_text(snapshot: Mapping[str, Any] | None) -> str:
    snap: Mapping[str, Any] = snapshot if isinstance(snapshot, Mapping) else {}
    wake = snap.get("wake") if isinstance(snap.get("wake"), Mapping) else {}
    state = str(wake.get("state") or ("running" if wake.get("running") else "stopped")).lower()
    label = WAKE_STATE_LABELS_KO.get(state, state or "확인 중")
    return f"음성 호출 상태: {label} · HANDS-FREE · 보이스 전용"


def build_state_badge_text(base: Any, emotion: Any) -> str:
    b = safe_base(base)
    e = safe_emotion(emotion)
    return f"{BASE_LABELS_KO.get(b, b)} · {EMOTION_LABELS_KO.get(e, e)}"


def build_hud_stylesheet() -> str:
    return """
    QWidget#hudRoot {
        background-color: #0B1220;
        color: #E5E7EB;
        font-family: "Malgun Gothic", "Segoe UI", sans-serif;
    }
    QLabel#hudTitle {
        color: #7DD3FC;
        font-size: 15px;
        font-weight: bold;
    }
    QLabel#hudBadge {
        color: #FDE68A;
        background-color: rgba(56, 189, 248, 28);
        border: 1px solid #334155;
        border-radius: 9px;
        padding: 3px 10px;
        font-size: 12px;
        font-weight: bold;
    }
    QLabel#slotCaption {
        color: #64748B;
        font-size: 10px;
    }
    QFrame#hudPanel {
        background-color: #0F172A;
        border: 1px solid #1E293B;
        border-radius: 12px;
    }
    QLabel#panelKey {
        color: #94A3B8;
        font-size: 11px;
        font-weight: bold;
    }
    QLabel#panelValue {
        color: #E2E8F0;
        font-size: 12px;
    }
    QLabel#hudFooter {
        color: #64748B;
        font-size: 10px;
    }
    """


def create_hud_window(
    snapshot_provider: Callable[[], Mapping[str, Any]] | None = None,
    *,
    bridge: Any | None = None,
    refresh_ms: int = DEFAULT_REFRESH_MS,
    orb_size: int = DEFAULT_ORB_SIZE,
    parent: Any | None = None,
    on_emergency_stop: Callable[[], Any] | None = None,
) -> Any:
    """PySide6 HUD 미니 상태창 인스턴스를 만든다(지연 import)."""
    from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QPainter, QPen, QRadialGradient
    from PySide6.QtWidgets import (
        QFormLayout,
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QSizePolicy,
        QVBoxLayout,
        QWidget,
    )

    class _OrbSlot(QWidget):
        """중앙/좌측 아키 외형 슬롯 — 투명 배경(#00000000) 예약 영역 + 플레이스홀더 오브/링."""

        def __init__(self) -> None:
            super().__init__()
            self.setObjectName("appearanceSlot")
            self.setFixedSize(int(orb_size), int(orb_size))
            self.setAutoFillBackground(False)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.setStyleSheet("background: transparent; border: none;")
            self.slot_background = APPEARANCE_SLOT_BG
            self._base = "idle"
            self._emotion = "neutral"
            self._rms = 0.0
            self._phase = 0.0
            self._timer = QTimer(self)
            self._timer.setInterval(33)
            self._timer.timeout.connect(self._tick)

        # -- 상태 API -------------------------------------------------------
        def set_appearance(self, base: Any = "idle", emotion: Any = "neutral", rms: Any = 0.0) -> None:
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
            self._phase = (self._phase + 0.085) % (math.pi * 200.0)
            self.update()

        def _level(self) -> float:
            if self._base == "talking" and self._rms <= 0.0:
                # v1.4 플레이스홀더: 아직 TTS RMS가 연결되기 전에는 말하는 동안 합성 맥동으로 반응한다.
                return 0.45 + 0.35 * abs(math.sin(self._phase * 1.7))
            return self._rms

        def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt 시그니처
            del event
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w = float(self.width())
            h = float(self.height())
            cx, cy = w / 2.0, h / 2.0
            size = min(w, h)
            base_r = size * 0.21
            level = self._level()
            base_color = QColor(HUD_BASE_COLORS.get(self._base, HUD_BASE_COLORS["idle"]))
            emo_color = QColor(HUD_EMOTION_COLORS.get(self._emotion, HUD_EMOTION_COLORS["neutral"]))
            phase = self._phase

            # 1) 외곽 글로우 (상태 색)
            glow_r = base_r * (1.75 + 0.35 * level + (0.05 * math.sin(phase) if self._base == "idle" else 0.0))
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
            p.setPen(QPen(QColor(255, 255, 255, 46), 1.2))
            p.drawEllipse(QPointF(cx, cy), core_r, core_r)

            # 3) 감정 오버레이(안쪽 작은 점/링)
            emo_r = core_r * 0.28
            ecol = QColor(emo_color)
            ecol.setAlpha(210)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ecol)
            p.drawEllipse(QPointF(cx, cy), emo_r, emo_r)

            # 4) 상태별 링
            if self._base == "talking":
                for i in range(2):
                    frac = ((phase * 0.22 + i * 0.5) % 1.0)
                    rr = base_r * (1.15 + frac * (0.75 + 0.5 * level))
                    alpha = int(max(0, 150 * (1.0 - frac)))
                    pen = QPen(QColor(base_color.red(), base_color.green(), base_color.blue(), alpha))
                    pen.setWidthF(2.5)
                    p.setPen(pen)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawEllipse(QPointF(cx, cy), rr, rr)
            elif self._base == "working":
                pen = QPen(base_color)
                pen.setWidthF(4.0)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                rect = QRectF(cx - base_r * 1.35, cy - base_r * 1.35, base_r * 2.7, base_r * 2.7)
                start_deg = int((phase * 95.0) % 360.0)
                p.drawArc(rect, int(start_deg * 16), int(110 * 16))
                pen2 = QPen(QColor(base_color.red(), base_color.green(), base_color.blue(), 90))
                pen2.setWidthF(2.0)
                p.setPen(pen2)
                rect2 = QRectF(cx - base_r * 1.55, cy - base_r * 1.55, base_r * 3.1, base_r * 3.1)
                p.drawArc(rect2, int((-start_deg * 0.7) * 16), int(70 * 16))
            else:  # idle: 완만한 숨쉬기 링
                breathe = 0.5 + 0.5 * math.sin(phase * 0.9)
                rr = base_r * (1.32 + 0.10 * breathe)
                pen = QPen(QColor(base_color.red(), base_color.green(), base_color.blue(), int(70 + 80 * breathe)))
                pen.setWidthF(2.0)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(cx, cy), rr, rr)

            # 5) 슬롯 아래 작은 캡션(투명 여백 표시용 — 외형 팩이 오면 이 위젯이 대체된다)
            p.setPen(QColor(148, 163, 184, 110))
            path_font = p.font()
            path_font.setPointSize(8)
            p.setFont(path_font)
            p.drawText(
                QRectF(0, h - 22, w, 18),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                "appearance slot · v0.4 pack placeholder",
            )
            p.end()

    class HudWindow(QWidget):
        """울트론형 HUD 미니 상태창 (보이스 전용 — 텍스트 입력·대화창 없음)."""

        snapshot_ready = Signal(object)
        visibility_changed = Signal(bool)

        def __init__(self) -> None:
            super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
            self.setObjectName("hudRoot")
            self.setWindowTitle("아키 HUD 상태창")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setStyleSheet(build_hud_stylesheet())
            self.resize(640, 372)
            self._provider = snapshot_provider
            self._refresh_ms = max(250, int(refresh_ms or DEFAULT_REFRESH_MS))
            self._closed = False
            self._inflight = False
            self._inflight_lock = threading.Lock()
            self._on_emergency_stop = on_emergency_stop
            self.last_snapshot: dict[str, Any] = {}
            self.appearance_state: dict[str, Any] = build_state_message()

            root = QVBoxLayout(self)
            root.setContentsMargins(16, 12, 16, 10)
            root.setSpacing(8)

            header = QHBoxLayout()
            self.title_label = QLabel("● 아키 HUD")
            self.title_label.setObjectName("hudTitle")
            self.state_badge = QLabel(build_state_badge_text("idle", DEFAULT_EMOTION))
            self.state_badge.setObjectName("hudBadge")
            header.addWidget(self.title_label)
            header.addSpacing(8)
            header.addWidget(self.state_badge)
            header.addStretch(1)
            root.addLayout(header)

            body = QHBoxLayout()
            body.setSpacing(12)

            left = QVBoxLayout()
            left.setSpacing(4)
            self.appearance_slot = _OrbSlot()
            left.addWidget(self.appearance_slot, 0, Qt.AlignmentFlag.AlignHCenter)
            self.slot_caption = QLabel("중앙 아키 슬롯 · 투명 배경(#00000000) — v0.4 외형 팩 대기 중(플레이스홀더)")
            self.slot_caption.setObjectName("slotCaption")
            self.slot_caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.slot_caption.setWordWrap(True)
            left.addWidget(self.slot_caption)
            left.addStretch(1)
            body.addLayout(left, 0)

            self.panel = QFrame()
            self.panel.setObjectName("hudPanel")
            panel_lay = QVBoxLayout(self.panel)
            panel_lay.setContentsMargins(14, 12, 14, 12)
            panel_lay.setSpacing(8)
            panel_title = QLabel("PC 상태")
            panel_title.setObjectName("hudTitle")
            panel_lay.addWidget(panel_title)
            form = QFormLayout()
            form.setHorizontalSpacing(14)
            form.setVerticalSpacing(7)
            self.value_labels: dict[str, QLabel] = {}
            for key in PANEL_LABELS:
                key_label = QLabel(key)
                key_label.setObjectName("panelKey")
                val_label = QLabel("—")
                val_label.setObjectName("panelValue")
                val_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
                val_label.setWordWrap(True)
                form.addRow(key_label, val_label)
                self.value_labels[key] = val_label
            panel_lay.addLayout(form)
            panel_lay.addStretch(1)
            body.addWidget(self.panel, 1)
            root.addLayout(body, 1)

            footer_row = QHBoxLayout()
            self.footer_label = QLabel("음성 호출 상태: 확인 중 · HANDS-FREE · 보이스 전용")
            self.footer_label.setObjectName("hudFooter")
            footer_row.addWidget(self.footer_label)
            footer_row.addStretch(1)
            # v1.5.0: Pilot 긴급 정지 버튼(텍스트 입력 위젯 아님 — 보이스 전용 규칙 유지)
            self.stop_button = QPushButton("🛑 긴급 정지")
            self.stop_button.setObjectName("pilotStopButton")
            self.stop_button.setToolTip("실행 중인 파일럿(Pilot) 화면 제어를 즉시 중단합니다 (Esc 두 번·마우스 40px 이동과 같은 정지)")
            self.stop_button.clicked.connect(self._on_stop_clicked)
            footer_row.addWidget(self.stop_button)
            root.addLayout(footer_row)

            self._refresh_timer = QTimer(self)
            self._refresh_timer.setInterval(self._refresh_ms)
            self._refresh_timer.timeout.connect(self.request_snapshot)
            self.snapshot_ready.connect(self._on_snapshot_received)

            self._unsubscribe = None
            if bridge is not None and hasattr(bridge, "subscribe"):
                self._unsubscribe = bridge.subscribe(self.apply_appearance_state)
                last = getattr(bridge, "last_state", None)
                if isinstance(last, Mapping):
                    self.apply_appearance_state(dict(last))

        # -- 공개 API ---------------------------------------------------------
        def refresh_interval_ms(self) -> int:
            return self._refresh_ms

        def _on_stop_clicked(self, *_args: Any) -> None:
            self.trigger_emergency_stop()

        def trigger_emergency_stop(self) -> Any:
            """긴급 정지 콜백(트레이 컨트롤러의 PilotEngine.emergency_stop)을 호출한다."""
            cb = self._on_emergency_stop
            if callable(cb):
                try:
                    return cb()
                except Exception:  # noqa: BLE001 - 버튼 클릭이 UI를 깨면 안 된다
                    return None
            return None

        def is_refresh_active(self) -> bool:
            return bool(self._refresh_timer.isActive())

        def start_timers(self) -> None:
            self._closed = False
            if not self._refresh_timer.isActive():
                self._refresh_timer.start()
            self.appearance_slot.start_animation()

        def stop_timers(self) -> None:
            self._refresh_timer.stop()
            self.appearance_slot.stop_animation()

        def request_snapshot(self) -> None:
            provider = self._provider
            if provider is None or self._closed:
                return
            with self._inflight_lock:
                if self._inflight:
                    return
                self._inflight = True

            def _worker() -> None:
                try:
                    snap = provider() if callable(provider) else {}
                except Exception as exc:  # noqa: BLE001 - HUD 갱신 실패로 UI가 죽지 않는다
                    snap = {"error": str(exc)}
                finally:
                    with self._inflight_lock:
                        self._inflight = False
                if self._closed:
                    return
                try:
                    self.snapshot_ready.emit(dict(snap) if isinstance(snap, Mapping) else {})
                except RuntimeError:
                    pass

            threading.Thread(target=_worker, name="aki-hud-snapshot", daemon=True).start()

        def apply_snapshot(self, snapshot: Mapping[str, Any] | None) -> None:
            self._on_snapshot_received(dict(snapshot) if isinstance(snapshot, Mapping) else {})

        def _on_snapshot_received(self, snapshot: Any) -> None:
            snap = snapshot if isinstance(snapshot, Mapping) else {}
            self.last_snapshot = dict(snap)
            rows = dict(build_panel_rows(snap))
            for key, label in self.value_labels.items():
                label.setText(rows.get(key, "—"))
            self.footer_label.setText(build_footer_text(snap))

        def apply_appearance_state(self, message: Any) -> None:
            """AppearanceBridge가 보낸(또는 외부에서 검증한) 상태를 슬롯·배지에 반영한다."""
            msg = message if isinstance(message, Mapping) else {}
            normalized = build_state_message(
                base=msg.get("base", "idle"),
                emotion=msg.get("emotion", DEFAULT_EMOTION),
                duration_ms=msg.get("durationMs", 4000),
                rms=msg.get("rms", 0.0),
            )
            self.appearance_state = normalized
            self.appearance_slot.set_appearance(
                normalized["base"], normalized["emotion"], normalized["rms"]
            )
            self.state_badge.setText(build_state_badge_text(normalized["base"], normalized["emotion"]))

        def current_appearance(self) -> dict[str, Any]:
            return self.appearance_slot.appearance()

        def toggle_visible(self) -> bool:
            if self.isVisible():
                self.close()
                return False
            self.show_and_raise()
            return True

        def show_and_raise(self) -> None:
            self._closed = False
            self.show()
            self.raise_()
            self.activateWindow()
            self.start_timers()
            self.request_snapshot()

        # -- Qt 이벤트 -------------------------------------------------------
        def showEvent(self, event: Any) -> None:  # noqa: N802
            self._closed = False
            super().showEvent(event)
            self.start_timers()
            self.request_snapshot()
            self.visibility_changed.emit(True)

        def closeEvent(self, event: Any) -> None:  # noqa: N802
            self._closed = True
            self.stop_timers()
            super().closeEvent(event)
            self.visibility_changed.emit(False)

        def hideEvent(self, event: Any) -> None:  # noqa: N802
            self.stop_timers()
            super().hideEvent(event)
            self.visibility_changed.emit(False)

        def dispose(self) -> None:
            self._closed = True
            self.stop_timers()
            if callable(self._unsubscribe):
                try:
                    self._unsubscribe()
                except Exception:
                    pass
                self._unsubscribe = None
            self.deleteLater()

    return HudWindow()
