"""aki-agent v1.15.2 — 📱 나전칠기 1회용 페어링 카드 창 & 자동 캡처.

아키가 스스로 PC 화면에 `Tailscale 주소 + 5분 1회용 6자리 PIN` 카드를 띄우고,
카드 단독 PNG로 캡처해 원격 우체통 결과(`remote.pair_card`)로 돌려주기 위한 모듈이다.

보안 원칙:
- 카드에는 **1회용 6자리 PIN**과 **비비밀 접속 주소**만 표시한다.
- 영구 Bearer 토큰(`AKI_REMOTE_TOKEN`)은 이 모듈로 전달되지도, 표시되지도 않는다.
- 1회용 PIN은 `remote_api.py`의 메모리 슬롯에만 존재하며 5분(300초) 후 만료·1회 사용 후 즉시 소비된다.
- 카드 창은 5분 타이머 만료 또는 `닫기` 클릭, 또는 PIN 사용 완료 시 자동으로 사라진다.
- PySide6는 함수 안에서만 지연 import 한다(헤드리스 환경에서도 이 모듈 import는 안전).

Qt 스레드 규칙:
- `TrayController`의 원격 우체통 처리는 백그라운드 스레드에서 실행된다.
- `run_tray_app()`이 `QApplication`을 만든 직후 메인 스레드에서 `init_qt_dispatcher()`를 1회 호출하면,
  다른 스레드는 `run_on_qt_main_thread(fn)`(결과 대기) 또는 `post_to_qt_main_thread(fn)`(대기 없음)로
  카드 창 생성·캡처를 GUI 스레드에서 안전하게 실행할 수 있다.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("aki_agent.pair_card_window")

#: 카드 표시 문구(테스트·문서 계약)
PAIR_CARD_TITLE = "📱 아키 리모컨 연결 (1회용)"
PAIR_CARD_SUBTITLE = "폰 브라우저에서 PC 주소를 열고, 아래 6자리 PIN을 입력하세요"
PAIR_CARD_ADDRESS_CAPTION = "PC 주소 (폰 브라우저 주소창에 입력)"
PAIR_CARD_PIN_CAPTION = "1회용 PIN · 1회 사용 후 즉시 만료"
PAIR_CARD_EXPIRY_NOTE = "5분 후 자동 닫힘 · 1회 사용 후 즉시 만료"
PAIR_CARD_FOOTER = "영구 토큰은 표시하지 않습니다 · 이 PIN은 5분 동안 1회만 사용할 수 있어요"
PAIR_CARD_CLOSE_TEXT = "닫기"

#: 1회용 PIN 기본 유효 시간(초) — 5분
PAIR_CARD_TTL_SEC = 300
#: 카드가 화면에 그려진 뒤 캡처하기까지의 대기(ms)
PAIR_CARD_SHOW_DELAY_MS = 400
#: 카드 창 기본 크기(px)
PAIR_CARD_WIDTH = 860
PAIR_CARD_HEIGHT = 640
#: 캡처 PNG의 투명 모서리 뒤에 깔아 둘 불투명 배경(Drive·앱 미리보기 가독성)
PAIR_CARD_CAPTURE_BG = "#050D14"

#: 나전칠기(자개) 팔레트 — HUD(`hud_window.py`)와 동일한 무지개 그라데이션
NAJEON_COLORS: tuple[str, ...] = ("#5CE1E6", "#B692F6", "#7EE7C8", "#F4A8C7")
NAJEON_STOPS: tuple[float, ...] = (0.0, 0.36, 0.68, 1.0)
#: 카드 유리판(캡처 가독성을 위해 HUD보다 살짝 진한 딥 네이비-청록)
CARD_GLASS_RGBA: tuple[tuple[int, int, int, int], ...] = (
    (8, 26, 36, 244),
    (11, 37, 48, 238),
    (8, 24, 34, 244),
    (6, 18, 27, 248),
)
CARD_CORNER_RADIUS = 26.0
CARD_BORDER_WIDTH = 2.6

_TAILSCALE_IPV4_NET = ipaddress.ip_network("100.64.0.0/10")
_LAN_IPV4_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_PIN_DIGITS_RE = re.compile(r"\D+")


# ---------------------------------------------------------------------------
# 순수 로직 (Qt 없이 테스트 가능)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PairCardModel:
    """페어링 카드 한 장을 그리는 데 필요한 비밀·비비밀 값 묶음."""

    pin: str
    address: str
    address_kind: str  # "tailscale" | "lan" | "localhost"
    address_hint: str
    expires_in_sec: int = PAIR_CARD_TTL_SEC
    title: str = PAIR_CARD_TITLE

    @property
    def pin_plain(self) -> str:
        return _PIN_DIGITS_RE.sub("", str(self.pin or ""))

    @property
    def pin_pretty(self) -> str:
        return format_pin_pretty(self.pin)

    @property
    def pin_caption(self) -> str:
        return PAIR_CARD_PIN_CAPTION

    @property
    def expiry_note(self) -> str:
        return PAIR_CARD_EXPIRY_NOTE


def format_pin_pretty(pin: str) -> str:
    """6자리 PIN을 `482 917`처럼 3+3으로 나눠 읽기 쉽게 표시한다."""
    digits = _PIN_DIGITS_RE.sub("", str(pin or ""))
    if len(digits) == 6:
        return f"{digits[:3]} {digits[3:]}"
    return digits or str(pin or "")


def _ip_obj(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(str(raw or "").strip().strip("[]"))
    except ValueError:
        return None


def _is_tailscale_ip(raw: str) -> bool:
    ip = _ip_obj(raw)
    if isinstance(ip, ipaddress.IPv4Address):
        return ip in _TAILSCALE_IPV4_NET
    return False


def _is_lan_ipv4(raw: str) -> bool:
    ip = _ip_obj(raw)
    return isinstance(ip, ipaddress.IPv4Address) and any(ip in net for net in _LAN_IPV4_NETS)


def _host_fmt(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def detect_lan_ipv4() -> list[str]:
    """현재 호스트의 사설 LAN IPv4를 읽기 전용으로 추정한다(패킷 전송 없음)."""
    found: list[str] = []
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None)
        for info in infos:
            raw_ip = str(info[4][0] or "").split("%", 1)[0]
            if _is_lan_ipv4(raw_ip) and raw_ip not in found:
                found.append(raw_ip)
    except Exception:
        pass
    if not found:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.connect(("10.255.255.255", 1))
                cand = sock.getsockname()[0]
            finally:
                sock.close()
            if _is_lan_ipv4(cand) and cand not in found:
                found.append(cand)
        except Exception:
            pass
    return found


def resolve_pair_card_address(
    *,
    bind_host: str,
    port: int,
    tailscale_ips: list[str] | None = None,
    lan_ips: list[str] | None = None,
) -> dict[str, str]:
    """카드에 표시할 PC 주소를 정한다 — 감지된 Tailscale IPv4 우선, 없으면 사설 LAN, 마지막으로 127.0.0.1.

    반환: `{"url": "http://100.x.y.z:8765", "kind": "tailscale|lan|localhost", "hint": "안내 1줄"}`
    """
    host = str(bind_host or "").strip() or "127.0.0.1"
    try:
        port_i = int(port)
    except (TypeError, ValueError):
        port_i = 0

    # 1) 서버가 Tailscale IP에 직접 바인딩한 경우 그 주소가 곧 접속 주소
    if _is_tailscale_ip(host):
        return {
            "url": f"http://{_host_fmt(host)}:{port_i}",
            "kind": "tailscale",
            "hint": "폰에서 Tailscale 앱을 켠 뒤 위 주소를 여세요.",
        }

    # 2) 서버가 사설 LAN IP에 직접 바인딩한 경우(allow_lan=true)
    if _is_lan_ipv4(host):
        return {
            "url": f"http://{_host_fmt(host)}:{port_i}",
            "kind": "lan",
            "hint": "같은 Wi-Fi(사설 LAN)에 연결된 폰에서 여는 주소예요.",
        }

    # 3) 루프백 바인딩 — 폰이 쓸 수 있는 주소(Tailscale IPv4 우선)를 감지해 표시
    if tailscale_ips is None:
        try:
            from aki_agent.remote_api import detect_tailscale_ips

            ts_all = detect_tailscale_ips()
        except Exception:
            ts_all = []
    else:
        ts_all = list(tailscale_ips)
    ts_v4 = [ip for ip in ts_all if _is_tailscale_ip(ip)]
    if ts_v4:
        return {
            "url": f"http://{ts_v4[0]}:{port_i}",
            "kind": "tailscale",
            "hint": "폰에서 Tailscale을 켜고 여세요 · PC 서버가 127.0.0.1에만 열려 있으면 접속되지 않아요.",
        }

    lan_all = list(lan_ips) if lan_ips is not None else detect_lan_ipv4()
    lan_v4 = [ip for ip in lan_all if _is_lan_ipv4(ip)]
    if lan_v4:
        return {
            "url": f"http://{lan_v4[0]}:{port_i}",
            "kind": "lan",
            "hint": "Tailscale 대신 같은 Wi-Fi(사설 LAN) 주소예요 · PC 서버가 127.0.0.1에만 열려 있으면 접속되지 않아요.",
        }

    return {
        "url": f"http://127.0.0.1:{port_i}",
        "kind": "localhost",
        "hint": "Tailscale 주소를 찾지 못해 로컬 주소로 표시돼요 — 이 주소는 PC에서만 접속됩니다.",
    }


def build_pair_card_model(
    pin: str,
    *,
    bind_host: str,
    port: int,
    tailscale_ips: list[str] | None = None,
    lan_ips: list[str] | None = None,
    expires_in_sec: int = PAIR_CARD_TTL_SEC,
    title: str = PAIR_CARD_TITLE,
) -> PairCardModel:
    """1회용 PIN + 접속 주소로 `PairCardModel`을 만든다(영구 토큰은 받지 않는다)."""
    addr = resolve_pair_card_address(
        bind_host=bind_host,
        port=port,
        tailscale_ips=tailscale_ips,
        lan_ips=lan_ips,
    )
    try:
        ttl = int(round(float(expires_in_sec)))
    except (TypeError, ValueError):
        ttl = PAIR_CARD_TTL_SEC
    ttl = max(1, min(PAIR_CARD_TTL_SEC, ttl))
    return PairCardModel(
        pin=_PIN_DIGITS_RE.sub("", str(pin or "")),
        address=addr["url"],
        address_kind=addr["kind"],
        address_hint=addr["hint"],
        expires_in_sec=ttl,
        title=str(title or PAIR_CARD_TITLE),
    )


def countdown_text(remaining_sec: int | float) -> str:
    """남은 시간을 `⏳ 04:59 남음 · 5분 후 자동 닫힘 · 1회 사용 후 즉시 만료` 문구로 만든다."""
    try:
        sec = max(0, int(remaining_sec))
    except (TypeError, ValueError):
        sec = 0
    mm, ss = divmod(sec, 60)
    return f"⏳ {mm:02d}:{ss:02d} 남음 · {PAIR_CARD_EXPIRY_NOTE}"


# ---------------------------------------------------------------------------
# Qt 메인 스레드 디스패처
# ---------------------------------------------------------------------------

_dispatcher: Any | None = None
_dispatcher_lock = threading.Lock()


def init_qt_dispatcher() -> bool:
    """`QApplication` 생성 직후 GUI 메인 스레드에서 1회 호출한다(시그널 수신 QObject를 메인 스레드에 둔다)."""
    global _dispatcher
    with _dispatcher_lock:
        if _dispatcher is not None:
            return True
        try:
            from PySide6.QtCore import QObject, Signal
        except Exception as exc:  # pragma: no cover - Qt 없는 환경
            logger.debug("[PairCard] Qt 디스패처 초기화 실패: %s", exc)
            return False

        class _QtCallDispatcher(QObject):
            invoke = Signal(object)

            def __init__(self) -> None:
                super().__init__()
                self.invoke.connect(self._run)

            def _run(self, fn: Any) -> None:
                try:
                    fn()
                except Exception:  # noqa: BLE001 - 백그라운드 작업 예외가 GUI 루프를 깨면 안 된다
                    logger.exception("[PairCard] 메인 스레드 작업 실패")

        _dispatcher = _QtCallDispatcher()
        return True


def reset_qt_dispatcher_for_tests() -> None:
    """테스트에서 디스패처를 비운다."""
    global _dispatcher
    with _dispatcher_lock:
        _dispatcher = None


def _on_qt_main_thread() -> tuple[bool, Any]:
    """(QApplication 존재 여부, 현재 스레드가 GUI 메인 스레드인지)를 돌려준다."""
    try:
        from PySide6.QtCore import QCoreApplication, QThread
    except Exception:
        return False, True
    app = QCoreApplication.instance()
    if app is None:
        return False, True
    try:
        return True, QThread.currentThread() == app.thread()
    except Exception:
        return True, True


def post_to_qt_main_thread(fn: Callable[[], Any]) -> bool:
    """`fn`을 GUI 메인 스레드로 비동기 전달한다(대기하지 않음). 메인 스레드면 즉시 실행."""
    has_app, is_main = _on_qt_main_thread()
    if not has_app or is_main or _dispatcher is None:
        try:
            fn()
            return True
        except Exception:  # noqa: BLE001
            logger.exception("[PairCard] 메인 스레드 작업 실패")
            return False
    try:
        _dispatcher.invoke.emit(fn)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("[PairCard] 메인 스레드 신호 전달 실패")
        return False


def run_on_qt_main_thread(fn: Callable[[], Any], *, timeout: float = 20.0) -> Any:
    """`fn`을 GUI 메인 스레드에서 실행하고 결과(또는 예외)를 돌려준다. 이미 메인 스레드면 바로 실행."""
    has_app, is_main = _on_qt_main_thread()
    if not has_app or is_main:
        return fn()
    if _dispatcher is None:
        # 디스패처가 없으면(예: CLI 단독 실행) 이 스레드에서 바로 실행하는 수밖에 없다.
        logger.warning("[PairCard] Qt 디스패처 미초기화 — 현재 스레드에서 직접 실행")
        return fn()
    box: dict[str, Any] = {}
    done = threading.Event()

    def _wrapper() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - 호출 스레드로 예외를 되돌린다
            box["error"] = exc
        finally:
            done.set()

    try:
        _dispatcher.invoke.emit(_wrapper)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Qt 메인 스레드로 작업을 넘기지 못했어요: {exc}") from exc
    if not done.wait(timeout):
        raise TimeoutError("Qt 메인 스레드 작업이 시간 안에 끝나지 않았어요.")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# ---------------------------------------------------------------------------
# 카드 창 (PySide6 지연 import)
# ---------------------------------------------------------------------------


def create_pair_card_window(
    model: PairCardModel,
    *,
    on_closed: Callable[[], Any] | None = None,
    parent: Any | None = None,
) -> Any:
    """나전칠기 1회용 페어링 카드 창을 만든다(프레임리스·반투명·최상단·포커스 비탈취)."""
    from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
    from PySide6.QtGui import (
        QBrush,
        QColor,
        QFont,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QRadialGradient,
    )
    from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

    from aki_agent.topmost import raise_qt_topmost

    font_mono = '"Consolas", "Cascadia Mono", "D2Coding", "Noto Sans Mono CJK KR", "DejaVu Sans Mono", monospace'
    sans_families = ["Malgun Gothic", "Noto Sans CJK KR", "Noto Sans KR", "Noto Color Emoji", "Segoe UI Emoji"]

    def _sans_font(px: int, weight: int = 400) -> Any:
        f = QFont()
        f.setFamilies(sans_families)
        f.setPixelSize(int(px))
        f.setWeight(QFont.Weight(int(weight)))
        return f

    def _najeon_gradient(x0: float, y0: float, x1: float, y1: float) -> Any:
        grad = QLinearGradient(x0, y0, x1, y1)
        for stop, color in zip(NAJEON_STOPS, NAJEON_COLORS):
            grad.setColorAt(stop, QColor(color))
        return grad

    class PairCardWindow(QWidget):
        """딥 네이비-청록 옻칠 유리 + 나전 무지개 테두리의 1회용 리모컨 연결 카드."""

        def __init__(self) -> None:
            super().__init__(parent)
            self.model = model
            self._on_closed = on_closed
            self._closed_notified = False
            self._used = False
            self.setObjectName("pairCardWindow")
            self.setWindowTitle(model.title)
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setFixedSize(PAIR_CARD_WIDTH, PAIR_CARD_HEIGHT)
            self._deadline = time.monotonic() + float(max(1, int(model.expires_in_sec)))

            root = QVBoxLayout(self)
            root.setContentsMargins(40, 34, 40, 30)
            root.setSpacing(12)

            # --- 제목 줄 ---
            self.lbl_title = QLabel(model.title)
            self.lbl_title.setObjectName("pairCardTitle")
            self.lbl_title.setFont(_sans_font(27, 700))
            self.lbl_title.setStyleSheet(
                "color: #F4FCFF; letter-spacing: 0.5px; background: transparent;"
            )
            root.addWidget(self.lbl_title)

            self.lbl_subtitle = QLabel(PAIR_CARD_SUBTITLE)
            self.lbl_subtitle.setObjectName("pairCardSubtitle")
            self.lbl_subtitle.setFont(_sans_font(14, 400))
            self.lbl_subtitle.setStyleSheet("color: #9FD3E0; background: transparent;")
            root.addWidget(self.lbl_subtitle)
            root.addSpacing(4)

            # --- PC 주소 패널 ---
            addr_panel = QWidget()
            addr_panel.setObjectName("pairCardAddressPanel")
            addr_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            addr_panel.setStyleSheet(
                "QWidget#pairCardAddressPanel {"
                " background-color: rgba(3, 16, 24, 168);"
                " border: 1px solid rgba(92, 225, 230, 0.34);"
                " border-radius: 18px; }"
            )
            addr_lay = QVBoxLayout(addr_panel)
            addr_lay.setContentsMargins(24, 16, 24, 16)
            addr_lay.setSpacing(4)
            cap_addr = QLabel(PAIR_CARD_ADDRESS_CAPTION)
            cap_addr.setObjectName("pairCardAddressCaption")
            cap_addr.setFont(_sans_font(12, 700))
            cap_addr.setStyleSheet(
                "color: #7FDDE6; letter-spacing: 1.2px; background: transparent;"
            )
            addr_lay.addWidget(cap_addr)
            self.lbl_address = QLabel(model.address)
            self.lbl_address.setObjectName("pairCardAddress")
            addr_font = QFont()
            addr_font.setFamilies(["Consolas", "Cascadia Mono", "D2Coding", "Noto Sans Mono CJK KR", "DejaVu Sans Mono", "Menlo"])
            addr_font.setStyleHint(QFont.StyleHint.Monospace)
            addr_font.setBold(True)
            addr_font.setPixelSize(29)
            self.lbl_address.setFont(addr_font)
            self.lbl_address.setStyleSheet("color: #EAFBFF; background: transparent;")
            self.lbl_address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            addr_lay.addWidget(self.lbl_address)
            self.lbl_address_hint = QLabel(model.address_hint)
            self.lbl_address_hint.setObjectName("pairCardAddressHint")
            self.lbl_address_hint.setWordWrap(True)
            self.lbl_address_hint.setFont(_sans_font(12, 400))
            self.lbl_address_hint.setStyleSheet("color: #8FB9C6; background: transparent;")
            addr_lay.addWidget(self.lbl_address_hint)
            root.addWidget(addr_panel)

            # --- 1회용 PIN 패널 ---
            pin_panel = QWidget()
            pin_panel.setObjectName("pairCardPinPanel")
            pin_panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            pin_panel.setStyleSheet(
                "QWidget#pairCardPinPanel {"
                " background-color: rgba(6, 26, 38, 190);"
                " border: 1.6px solid rgba(182, 146, 246, 0.55);"
                " border-radius: 20px; }"
            )
            pin_lay = QVBoxLayout(pin_panel)
            pin_lay.setContentsMargins(24, 14, 24, 16)
            pin_lay.setSpacing(2)
            cap_pin = QLabel(PAIR_CARD_PIN_CAPTION)
            cap_pin.setObjectName("pairCardPinCaption")
            cap_pin.setFont(_sans_font(12, 700))
            cap_pin.setStyleSheet(
                "color: #C9B4FF; letter-spacing: 1.2px; background: transparent;"
            )
            pin_lay.addWidget(cap_pin)
            self.lbl_pin = QLabel(model.pin_pretty)
            self.lbl_pin.setObjectName("pairCardPin")
            self.lbl_pin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pin_font = QFont()
            pin_font.setFamilies(
                ["Consolas", "Cascadia Mono", "D2Coding", "Noto Sans Mono CJK KR", "DejaVu Sans Mono", "Menlo", "monospace"]
            )
            pin_font.setStyleHint(QFont.StyleHint.Monospace)
            pin_font.setBold(True)
            pin_font.setPixelSize(108)
            pin_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 6.0)
            self.lbl_pin.setFont(pin_font)
            self.lbl_pin.setStyleSheet(
                f"color: #FFFFFF; font-family: {font_mono}; background: transparent; padding: 4px 0px 0px 0px;"
            )
            pin_lay.addWidget(self.lbl_pin, 1)
            root.addWidget(pin_panel, 1)

            # --- 카운트다운 · 안내 ---
            self.lbl_countdown = QLabel(countdown_text(model.expires_in_sec))
            self.lbl_countdown.setObjectName("pairCardCountdown")
            self.lbl_countdown.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.lbl_countdown.setFont(_sans_font(16, 700))
            self.lbl_countdown.setStyleSheet("color: #FFE7A8; background: transparent;")
            root.addWidget(self.lbl_countdown)

            self.lbl_footer = QLabel(PAIR_CARD_FOOTER)
            self.lbl_footer.setObjectName("pairCardFooter")
            self.lbl_footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.lbl_footer.setWordWrap(True)
            self.lbl_footer.setFont(_sans_font(12, 400))
            self.lbl_footer.setStyleSheet("color: #7FA4B2; background: transparent;")
            root.addWidget(self.lbl_footer)

            btn_row = QWidget()
            btn_row.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            btn_lay = QVBoxLayout(btn_row)
            btn_lay.setContentsMargins(0, 0, 0, 0)
            self.btn_close = QPushButton(PAIR_CARD_CLOSE_TEXT)
            self.btn_close.setObjectName("pairCardCloseButton")
            self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_close.setFixedSize(140, 42)
            self.btn_close.setFont(_sans_font(14, 700))
            self.btn_close.setStyleSheet(
                "QPushButton#pairCardCloseButton {"
                " color: #EAFBFF;"
                " background-color: rgba(92, 225, 230, 0.16);"
                " border: 1px solid rgba(92, 225, 230, 0.55);"
                " border-radius: 12px; padding: 6px 16px; }"
                "QPushButton#pairCardCloseButton:hover { background-color: rgba(92, 225, 230, 0.30); }"
                "QPushButton#pairCardCloseButton:pressed { background-color: rgba(126, 231, 200, 0.40); }"
            )
            self.btn_close.clicked.connect(self.close)
            btn_lay.addWidget(self.btn_close, 0, Qt.AlignmentFlag.AlignRight)
            root.addWidget(btn_row)

            self._timer = QTimer(self)
            self._timer.setInterval(250)
            self._timer.timeout.connect(self._tick)
            self._timer.start()

        # -- 타이머·수명 --------------------------------------------------
        def remaining_sec(self) -> int:
            return max(0, int(round(self._deadline - time.monotonic())))

        def is_expired(self) -> bool:
            return time.monotonic() >= self._deadline

        def _tick(self) -> None:
            if self._used:
                return
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                self.lbl_countdown.setText("⌛ 만료됨 — 창을 닫습니다")
                self.close()
                return
            self.lbl_countdown.setText(countdown_text(int(remaining + 0.999)))

        def mark_one_time_pin_used(self) -> None:
            """폰에서 1회용 PIN이 성공적으로 쓰이면 카드를 즉시 닫는다."""
            self._used = True
            try:
                self.lbl_countdown.setText("✅ 1회용 PIN 사용 완료 — 창을 닫습니다")
            except Exception:
                pass
            self.close()

        def _detach_callbacks(self) -> None:
            self._on_closed = None

        def closeEvent(self, event: Any) -> None:  # noqa: N802
            try:
                self._timer.stop()
            except Exception:
                pass
            cb = self._on_closed
            self._on_closed = None
            if cb is not None and not self._closed_notified:
                self._closed_notified = True
                try:
                    cb()
                except Exception:  # noqa: BLE001
                    logger.exception("[PairCard] 닫힘 콜백 오류")
            super().closeEvent(event)

        def showEvent(self, event: Any) -> None:  # noqa: N802
            super().showEvent(event)
            try:
                screen = self.screen() or self.windowHandle().screen()
                if screen is not None:
                    geo = screen.availableGeometry()
                    self.move(
                        geo.x() + max(0, (geo.width() - self.width()) // 2),
                        geo.y() + max(0, (geo.height() - self.height()) // 2),
                    )
            except Exception:
                pass
            # 최상단·포커스 비탈취(Windows HWND_TOPMOST | SWP_NOACTIVATE)
            raise_qt_topmost(self, always_on_top=True)

        def raise_on_top(self) -> bool:
            return bool(raise_qt_topmost(self, always_on_top=True))

        # -- 나전칠기 배경 -------------------------------------------------
        def paintEvent(self, event: Any) -> None:  # noqa: N802
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w = float(self.width())
            h = float(self.height())
            rect = QRectF(1.5, 1.5, w - 3.0, h - 3.0)
            path = QPainterPath()
            path.addRoundedRect(rect, CARD_CORNER_RADIUS, CARD_CORNER_RADIUS)

            # 1) 딥 네이비-청록 옻칠 유리
            glass = QLinearGradient(0.0, 0.0, w * 0.35, h)
            for i, rgba in enumerate(CARD_GLASS_RGBA):
                glass.setColorAt(i / (len(CARD_GLASS_RGBA) - 1), QColor(*rgba))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glass)
            p.drawPath(path)

            p.save()
            p.setClipPath(path)

            # 2) 은은한 전통 창살 격자
            p.setOpacity(0.11)
            lattice_pen = QPen(QBrush(_najeon_gradient(0.0, 0.0, w, h)), 1.0)
            p.setPen(lattice_pen)
            step = 36.0
            x = step
            while x < w:
                p.drawLine(QPointF(x, 0.0), QPointF(x, h))
                x += step
            y = step
            while y < h:
                p.drawLine(QPointF(0.0, y), QPointF(w, y))
                y += step
            p.setOpacity(1.0)

            # 3) 네 모서리 자개빛 글로우
            for gx, gy, gcolor in (
                (0.0, 0.0, NAJEON_COLORS[0]),
                (w, 0.0, NAJEON_COLORS[1]),
                (0.0, h, NAJEON_COLORS[2]),
                (w, h, NAJEON_COLORS[3]),
            ):
                blob = QRadialGradient(QPointF(gx, gy), 230.0)
                c0 = QColor(gcolor)
                c0.setAlpha(46)
                c1 = QColor(gcolor)
                c1.setAlpha(0)
                blob.setColorAt(0.0, c0)
                blob.setColorAt(1.0, c1)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(blob)
                p.drawEllipse(QPointF(gx, gy), 230.0, 230.0)

            # 4) 아자살/뇌문 기하학 코너 브래킷
            p.setOpacity(0.20)
            p.setBrush(Qt.BrushStyle.NoBrush)
            motif_pen = QPen(QBrush(_najeon_gradient(0.0, 0.0, w, h)), 1.7)
            motif_pen.setCapStyle(Qt.PenCapStyle.SquareCap)
            p.setPen(motif_pen)

            def _corner(cx: float, cy: float, size: float, sx: float, sy: float) -> None:
                def pt(dx: float, dy: float) -> QPointF:
                    return QPointF(cx + sx * dx, cy + sy * dy)

                outer = QPainterPath()
                outer.moveTo(pt(5, size))
                outer.lineTo(pt(5, 5))
                outer.lineTo(pt(size, 5))
                p.drawPath(outer)
                inner = QPainterPath()
                inner.moveTo(pt(14, size - 8))
                inner.lineTo(pt(14, 14))
                inner.lineTo(pt(size - 8, 14))
                p.drawPath(inner)
                hook = QPainterPath()
                hook.moveTo(pt(23, 33))
                hook.lineTo(pt(23, 23))
                hook.lineTo(pt(33, 23))
                hook.lineTo(pt(33, 33))
                hook.lineTo(pt(26, 33))
                p.drawPath(hook)

            csize = 46.0
            _corner(15.0, 15.0, csize, 1.0, 1.0)
            _corner(w - 15.0, 15.0, csize, -1.0, 1.0)
            _corner(15.0, h - 15.0, csize, 1.0, -1.0)
            _corner(w - 15.0, h - 15.0, csize, -1.0, -1.0)
            p.setOpacity(1.0)

            # 4-b) 위쪽 가운데 작은 나전 마름모 장식
            mid_x = w / 2.0
            p.setPen(QPen(QBrush(_najeon_gradient(mid_x - 60, 0, mid_x + 60, 0)), 1.5))
            p.drawLine(QPointF(mid_x - 8.0, 10.0), QPointF(mid_x, 16.0))
            p.drawLine(QPointF(mid_x, 16.0), QPointF(mid_x + 8.0, 10.0))
            p.drawLine(QPointF(mid_x, 10.0), QPointF(mid_x, 16.0))

            # 5) 홀로그램 스캔라인
            p.setOpacity(0.05)
            p.setPen(QPen(QColor(190, 245, 250), 1.0))
            y = 2.0
            while y < h:
                p.drawLine(QPointF(0.0, y), QPointF(w, y))
                y += 4.0
            p.setOpacity(1.0)

            # 6) 상단 유리 하이라이트
            sheen = QLinearGradient(0.0, 0.0, 0.0, h * 0.28)
            sheen.setColorAt(0.0, QColor(210, 248, 255, 28))
            sheen.setColorAt(1.0, QColor(210, 248, 255, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(sheen)
            p.drawRect(QRectF(0.0, 0.0, w, h * 0.28))
            p.restore()

            # 7) 나전 무지개 그라데이션 테두리 + 안쪽 얇은 선
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QBrush(_najeon_gradient(0.0, 0.0, w, h)), CARD_BORDER_WIDTH))
            p.drawPath(path)
            inner_path = QPainterPath()
            inner_rect = rect.adjusted(4.5, 4.5, -4.5, -4.5)
            inner_path.addRoundedRect(inner_rect, CARD_CORNER_RADIUS - 4.0, CARD_CORNER_RADIUS - 4.0)
            p.setPen(QPen(QColor(255, 255, 255, 34), 1.0))
            p.drawPath(inner_path)
            p.end()

    window = PairCardWindow()
    return window


# ---------------------------------------------------------------------------
# 캡처 · 표시 헬퍼
# ---------------------------------------------------------------------------


def save_pair_card_widget_png(
    widget: Any,
    out_path: str | Path,
    *,
    background: str = PAIR_CARD_CAPTURE_BG,
) -> tuple[int, int]:
    """카드 위젯을 카드 단독 PNG로 저장한다(투명 모서리 뒤에 불투명 짙은 배경 합성)."""
    from PySide6.QtGui import QColor, QImage, QPainter

    pix = widget.grab()
    if pix.isNull():
        raise RuntimeError("페어링 카드를 렌더하지 못했어요(빈 픽스맵).")
    w, h = int(pix.width()), int(pix.height())
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(background))
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.drawPixmap(0, 0, pix)
    painter.end()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not img.save(str(out), "PNG"):
        raise RuntimeError(f"페어링 카드 PNG 저장 실패: {out}")
    return w, h


def render_pair_card_preview(
    model: PairCardModel,
    out_path: str | Path,
    *,
    background: str = PAIR_CARD_CAPTURE_BG,
) -> Path:
    """오프스크린(QT_QPA_PLATFORM=offscreen)에서 카드 1장을 PNG로 렌더한다(미리보기·테스트)."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    window = create_pair_card_window(model)
    try:
        window.show()
        app.processEvents()
        save_pair_card_widget_png(window, out_path, background=background)
        return Path(out_path)
    finally:
        window._detach_callbacks()
        window._timer.stop()
        window.hide()
        window.close()
        app.processEvents()


def show_pair_card_and_capture(
    model: PairCardModel,
    *,
    screenshot_dir: str | Path,
    delay_ms: int = PAIR_CARD_SHOW_DELAY_MS,
    on_closed: Callable[[], Any] | None = None,
    background: str = PAIR_CARD_CAPTURE_BG,
) -> dict[str, Any]:
    """카드를 최상단에 띄워 `delay_ms` 동안 그린 뒤 카드 단독 PNG로 저장한다(창은 타이머/닫기까지 유지).

    반드시 Qt GUI 메인 스레드에서 호출해야 한다(`run_on_qt_main_thread` 경유).
    반환: `{"window": PairCardWindow, "screenshot_file": str, "width": int, "height": int}`
    """
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        raise RuntimeError("QApplication이 없어 페어링 카드 창을 띄울 수 없어요.")

    window = create_pair_card_window(model, on_closed=on_closed)
    window.show()
    window.raise_on_top()
    app.processEvents()

    # 카드가 실제로 그려지도록 잠시 중첩 이벤트 루프를 돌린다(기본 0.4초).
    if int(delay_ms) > 0:
        loop = QEventLoop()
        QTimer.singleShot(int(delay_ms), loop.quit)
        loop.exec()
    app.processEvents()
    window.raise_on_top()

    out_dir = Path(screenshot_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = (out_dir / f"pair_card_{stamp}.png").resolve()
    try:
        w, h = save_pair_card_widget_png(window, out_path, background=background)
    except Exception:
        window._detach_callbacks()
        window._timer.stop()
        window.close()
        raise
    return {
        "window": window,
        "screenshot_file": str(out_path),
        "width": int(w),
        "height": int(h),
    }
