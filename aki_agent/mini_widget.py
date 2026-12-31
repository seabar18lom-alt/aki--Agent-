"""aki-agent v1.18.1 — 화면 위 가운데 투명 미니 위젯 (보이스 전용: 텍스트 입력칸 없음).

v1.18.1 (2026-12-31): 하연님 피드백 "말 걸면 오른쪽 밑에 자꾸 네모칸 나오고 … 그냥 가운데 위에 떠있는 원
저거면 충분하다고 말할때나 일할때는 저 원 테두리가 파동치는거면 충분해 … 다운로드든 뭐든 게이지 바도
쓸데없이 커" — 상태 표시를 화면 위 가운데 원형 오브(이 위젯) 하나로 통합한다.
- `apply_wake_state(state)`: 호출 상태(listening/thinking/speaking)를 오브 테두리 파동으로 표시한다.
  listening=시안, thinking=바이올렛 회전 호 + 잔물결, speaking/talking=민트 리플 + 잔물결, working=앰버 회전 호.
  idle로 돌아오면 외형 기본 상태(idle/talking/working)의 은은한 호흡 링으로 복귀.
- `set_progress(percent, text, state)` / `clear_progress()`: 다운로드·작업 진행은 초상 테두리 바로 바깥의
  얇은 진행 아크(2.8px, 불확정이면 회전 호) + 원 아래 초소형 다크 캡슐 한 줄(`42% 다운로드`, 최대 16자)로만
  표시한다. 큰 게이지 바·우하단 카드·우하단 팝업은 쓰지 않는다. 캡슐이 보일 때만 위젯 높이가 118→138px로
  늘고, 평소에는 기존 96×118px 그대로다.
- `set_topmost_paused(paused)`: 앱 대화상자(예: 내 목소리 3문장 등록)가 열려 있는 동안 최상단 재고정을 잠시
  멈춘다(대화상자가 위젯 뒤로 밀리지 않게). `set_avatar_frame_source(source)`는 나중에 GIF/APNG/프레임
  시퀀스·Live2D 뷰를 붙일 때 `frame(phase_ms)->QPixmap` 소스만 갈아 끼우는 확장 지점이다(현재는 정지 PNG).
- 상태별 색: `ORB_STATE_COLORS` (idle #9CC4E4 · talking/speaking #5EEAD4 · working #F5C86B ·
  listening #38BDF8 · thinking #A78BFA).

v1.12.1 (2026-12-30): 하연님 확정 "화면 위 가운데가 좋을거같아"(2026-12-30 01:01 KST).
- 기본 위치를 주 모니터 `availableGeometry` 기준 **가로 중앙 · 상단 여백 12px(`top_center`)**로 이동.
  우하단 시계 위에 있던 기존 미니 위젯이 `PC 확인: 화면 캡처 · 진행 중` 진행 카드(우하단)와 겹치던 문제 해소.
- 기존 v1.11.x의 **우하단 자동 기본 좌표**로 저장돼 있던 설정은 업데이트 후 처음 한 번 자동으로 위 가운데로
  옮긴다(`position_version < 2` + 저장 좌표가 옛 우하단 기본값과 일치 → `position_version=2`, 저장 좌표 비움).
  사용자가 드래그해 둔 다른 좌표는 그대로 보존한다.
- 우클릭/트레이 `📍 위젯 위치 초기화 (화면 위 가운데)` → 저장 좌표를 지우고 위 가운데로 되돌림.

v1.11.1 (2026-12-29): 하연님이 v1.11.0 실기기 캡처의 파란 눈알 같은 임시 미니 오브(`_MiniOrb`)를 보고
"별론데", "디자인이"라고 지적 → **공식 아키 초상 원형 포트레이트**로 대개편.
- 번들 초상 `assets/aki_mini_avatar.png`(256×256, 얼굴·어깨 정사각 크롭)를 원형 마스크
  (`QPainterPath.addEllipse` + `setClipPath`)로 그린다.
- 상태 반응 글로우 링: `idle`=은은한 슬레이트/아이스블루, `talking`=밝은 민트/시안 펄스(RMS 반응),
  `working`=부드러운 앰버/골드 회전 호, 감정별 은은한 포인트 호.
- 위젯 크기 `96×118`(초상 원형 72×72 + 드롭 섀도우/글로우 여유 88×88 + 반투명 다크 알약 `AKI ●` 배지).
- 이미지가 없거나 로드 실패 시에도 옛 눈알이 아니라 깔끔한 모노그램(`A`) + 네온 링 폴백.
- `config.hud.avatar_path`(선택, 기본 "")로 외부 PNG 초상으로 바로 교체 가능(없으면 번들 초상).

하연님 확정(2026-12-29): "그래 그거야" + "부르면 제일 위에 뜨게하는 것도 넣자 게임이든 뭐든 젤 위에뜨기"
- 프레임리스 · 투명 배경 · 작업표시줄 미표시(`Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool`).
- 기본 위치(v1.12.1): **주 모니터 화면 위 가운데** — `availableGeometry`(작업표시줄 제외 영역)의
  가로 중앙, 위쪽에서 `DEFAULT_TOP_MARGIN`(12px)만큼 내린 자리. 드래그로 옮기면 위치를 기억한다
  (`config.hud.widget_x` / `widget_y`). v1.11.x의 우하단 자동 좌표는 한 번만 위 가운데로 이전한다.
- 표시 내용: `AppearanceBridge` 실시간 구독으로 반응하는 **공식 아키 초상 원형 포트레이트**
  (`idle`/`talking`/`working` · 감정 포인트 · RMS 반응) + 반투명 다크 알약 배지 `AKI ●`.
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
import re
import sys
from dataclasses import dataclass
from pathlib import Path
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

DEFAULT_WIDGET_WIDTH = 96
DEFAULT_WIDGET_HEIGHT = 118
#: v1.11.x 옛 우하단 기본 여백(마이그레이션 판별용) · v1.12.1 위 가운데 기본 상단 여백
DEFAULT_MARGIN = 10
DEFAULT_TOP_MARGIN = 12
#: v1.12.1 위치 규칙 버전 — 0/1은 v1.11.x(우하단 기본), 2는 top-center 기본 + 사용자 드래그 좌표 보존
POSITION_VERSION = 2
#: v1.12.1 옛 우하단 자동 좌표 판별 허용 오차(px)
LEGACY_POSITION_TOLERANCE = 2
DEFAULT_POSITION_ANCHOR = "top_center"
#: v1.14.0: Agent Factory가 고른 위젯 기본 위치(top_center / bottom_right)
WIDGET_ANCHORS: tuple[str, ...] = ("top_center", "bottom_right")

#: v1.11.1: 초상 원형 지름 72px — 글로우·링·드롭 섀도우 여유를 포함한 포트레이트 위젯 88×88px
AVATAR_DIAMETER = 72
PORTRAIT_SIZE = 88
BADGE_HEIGHT = 20
NAME_LABEL_TEXT = "AKI"

#: v1.11.1: 번들 공식 아키 초상(얼굴·어깨 정사각 크롭 256×256 PNG)
AVATAR_REL_PATH = ("assets", "aki_mini_avatar.png")
AVATAR_SIZE_PX = 256
MAX_AVATAR_PATH_CHARS = 512

#: v1.11.1: 상태 반응 링 색 — idle 은은한 슬레이트/아이스블루 · talking 밝은 민트/시안 · working 부드러운 앰버/골드
WIDGET_BASE_COLORS: dict[str, str] = {
    "idle": "#9CC4E4",
    "talking": "#5EEAD4",
    "working": "#F5C86B",
}
WIDGET_EMOTION_COLORS: dict[str, str] = dict(HUD_EMOTION_COLORS)

#: v1.18.1: 오브 상태별 테두리 파동 색 — 기존 idle/talking/working 유지 + listening/thinking/speaking/disabled
ORB_STATE_COLORS: dict[str, str] = {
    "idle": WIDGET_BASE_COLORS["idle"],
    "talking": WIDGET_BASE_COLORS["talking"],
    "speaking": WIDGET_BASE_COLORS["talking"],
    "working": WIDGET_BASE_COLORS["working"],
    "listening": "#38BDF8",
    "thinking": "#A78BFA",
    "disabled": "#64748B",
}
#: v1.18.1: 오브 아래 초소형 상태 캡슐(진행/다운로드 문구) — 진행 중일 때만 보임
CAPSULE_HEIGHT = 18
CAPSULE_WIDTH = DEFAULT_WIDGET_WIDTH - 8
CAPSULE_EXTRA_HEIGHT = CAPSULE_HEIGHT + 2
CAPSULE_MAX_CHARS = 16
PROGRESS_DONE_VISIBLE_MS = 3000

#: v1.18.1: 호출 상태 문자열 → 오브 테두리 파동 모드("" = 외형 기본 상태)
WAKE_STATE_TO_ORB: dict[str, str] = {
    "listening": "listening",
    "thinking": "thinking",
    "speaking": "speaking",
    "working": "working",
    "disabled": "disabled",
    # v1.19.6: 마이크 수음 중지도 '꺼짐' 모양으로 보여 준다.
    "muted": "disabled",
    "idle": "",
}

#: v1.19.6: 오브 우클릭 메뉴의 마이크 수음 항목 문구
MIC_MENU_ON_TEXT = "🎙 마이크 수음 켜짐 (듣는 중)"
MIC_MENU_MUTED_TEXT = "🔇 마이크 수음 중지됨 (눌러서 켜기)"

__all__ = [
    "AVATAR_DIAMETER",
    "AVATAR_REL_PATH",
    "AVATAR_SIZE_PX",
    "BADGE_HEIGHT",
    "DEFAULT_MARGIN",
    "DEFAULT_POSITION_ANCHOR",
    "DEFAULT_TOPMOST_REFRESH_MS",
    "DEFAULT_TOP_MARGIN",
    "DEFAULT_WIDGET_HEIGHT",
    "DEFAULT_WIDGET_WIDTH",
    "FULLSCREEN_LIMIT_NOTE_KO",
    "HudConfig",
    "LEGACY_POSITION_TOLERANCE",
    "MAX_AVATAR_PATH_CHARS",
    "MINI_WIDGET_CONTEXT_LABELS",
    "MIC_MENU_ON_TEXT",
    "MIC_MENU_MUTED_TEXT",
    "NAME_LABEL_TEXT",
    "PORTRAIT_SIZE",
    "POSITION_VERSION",
    "compute_legacy_bottom_right_position",
    "is_legacy_bottom_right_position",
    "needs_position_migration",
    "TOP_LEVEL_HINT_KO",
    "WIDGET_BASE_COLORS",
    "WIDGET_EMOTION_COLORS",
    "CAPSULE_HEIGHT",
    "CAPSULE_WIDTH",
    "CAPSULE_EXTRA_HEIGHT",
    "compact_progress_label",
    "ORB_STATE_COLORS",
    "WAKE_STATE_TO_ORB",
    "apply_win32_topmost",
    "clamp_to_geometry",
    "compute_default_position",
    "create_mini_widget",
    "format_pending_approvals_label",
    "load_hud_config",
    "resolve_mini_avatar_path",
    "resolve_widget_position",
    "set_win32_click_through",
]

MINI_WIDGET_CONTEXT_LABELS: tuple[str, ...] = (
    "📊 HUD 상태창",
    "⏳ 승인 대기",
    "📌 항상 위 유지",
    "🖱️ 클릭 투과",
    "🙈 위젯 숨기기",
    "📍 위젯 위치 초기화 (화면 위 가운데)",
)

TOP_LEVEL_HINT_KO = (
    "클릭: HUD 상태창 열기/닫기 · 우클릭: HUD 상태창, 승인 대기, 항상 위 유지, 클릭 투과, 위젯 숨기기, "
    "위젯 위치 초기화 (화면 위 가운데) · "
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


def _as_avatar_path(value: Any) -> str:
    """v1.11.1: `config.hud.avatar_path` — 문자열만 허용, 앞뒤 공백 제거·상한 512자."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if len(text) > MAX_AVATAR_PATH_CHARS:
        text = text[:MAX_AVATAR_PATH_CHARS]
    return text


def _as_position_version(value: Any) -> int:
    """v1.12.1: `config.hud.position_version` — 없거나 깨졌으면 0(레거시 v1.12.0 이하)."""
    if value is None or isinstance(value, bool):
        return 0
    try:
        num = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, min(num, 1_000_000))


def _as_widget_anchor(value: Any) -> str:
    """v1.14.0: `config.hud.widget_anchor` — top_center(기본) / bottom_right."""
    text = str(value or "").strip().lower()
    return text if text in WIDGET_ANCHORS else DEFAULT_POSITION_ANCHOR


@dataclass(slots=True)
class HudConfig:
    """`config.hud` 설정 (v1.11.0, avatar_path v1.11.1)."""

    mini_widget_enabled: bool = True
    always_on_top: bool = True
    click_through: bool = False
    widget_x: int | None = None
    widget_y: int | None = None
    topmost_refresh_ms: int = DEFAULT_TOPMOST_REFRESH_MS
    avatar_path: str = ""
    position_version: int = 0
    widget_anchor: str = DEFAULT_POSITION_ANCHOR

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
                avatar_path=_as_avatar_path(raw.avatar_path),
                position_version=_as_position_version(raw.position_version),
                widget_anchor=_as_widget_anchor(raw.widget_anchor),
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
            avatar_path=_as_avatar_path(section.get("avatar_path")),
            position_version=_as_position_version(section.get("position_version")),
            widget_anchor=_as_widget_anchor(section.get("widget_anchor")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mini_widget_enabled": bool(self.mini_widget_enabled),
            "always_on_top": bool(self.always_on_top),
            "click_through": bool(self.click_through),
            "widget_x": self.widget_x,
            "widget_y": self.widget_y,
            "topmost_refresh_ms": int(self.topmost_refresh_ms),
            "avatar_path": str(self.avatar_path or ""),
            "position_version": int(self.position_version),
            "widget_anchor": str(self.widget_anchor or DEFAULT_POSITION_ANCHOR),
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


def compact_progress_label(percent: Any = None, text: Any = "", state: Any = "busy") -> str:
    """v1.18.1: 오브 아래 초소형 캡슐용 한 줄 진행 문구(최대 16자, 순수 함수).

    - 완료/실패는 `완료`/`실패`
    - 진행 중 + 퍼센트: `42% 다운로드` (라벨이 없으면 `42%`)
    - 퍼센트 없음: 라벨 앞 16자 또는 `진행 중`
    - 제목·경과 시간 `(3초)`·`작업 중 42% —` 머리말은 잘라낸다.
    """
    st = str(state or "busy").strip().lower()
    if st == "done":
        return "완료"
    if st == "failed":
        return "실패"
    raw = str(text or "").strip()
    label = raw
    if "—" in label:
        label = label.split("—", 1)[1].strip()
    label = re.sub(r"\s*\([^()]*\)\s*$", "", label).strip()
    label = re.sub(r"^작업\s*중\s*\d*%?\s*", "", label).strip()
    pct = ""
    try:
        if percent is not None and not isinstance(percent, bool):
            pct = f"{max(0, min(100, int(percent)))}%"
    except (TypeError, ValueError):
        pct = ""
    if pct and label:
        out = f"{pct} {label}"
    elif pct:
        out = pct
    else:
        out = label or "진행 중"
    out = " ".join(out.split())
    if len(out) > CAPSULE_MAX_CHARS:
        out = out[:CAPSULE_MAX_CHARS].rstrip()
    return out


def resolve_mini_avatar_path(
    config: Any = None,
    base_dir: str | Path | None = None,
) -> Path | None:
    """v1.11.1: 미니 위젯 초상 이미지 경로를 찾는다.

    우선순위: `config.hud.avatar_path`(외부 PNG 교체) → `base_dir/assets/aki_mini_avatar.png`
    → 패키지 루트 `assets/aki_mini_avatar.png` → PyInstaller `sys._MEIPASS/assets/aki_mini_avatar.png`.
    어느 것도 없으면 `None`(위젯은 모노그램 + 네온 링 폴백으로 그린다).
    """
    cfg = load_hud_config(config)
    candidates: list[Path] = []
    custom = (cfg.avatar_path or "").strip()
    if custom:
        raw_custom = Path(custom).expanduser()
        if not raw_custom.is_absolute() and base_dir is not None:
            candidates.append(Path(base_dir).expanduser().joinpath(raw_custom))
        candidates.append(raw_custom)
    if base_dir is not None:
        candidates.append(Path(base_dir).expanduser().joinpath(*AVATAR_REL_PATH))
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
    margin: int = DEFAULT_TOP_MARGIN,
) -> tuple[int, int]:
    """v1.12.1 기본 좌표: 주 모니터 `availableGeometry`의 **가로 중앙 · 위쪽 여백 `margin`(12px)**."""
    gx, gy, gw, gh = _geo_tuple(geo)
    x = gx + (gw - int(widget_w)) // 2
    y = gy + int(margin)
    return clamp_to_geometry(x, y, widget_w, widget_h, geo)


def compute_legacy_bottom_right_position(
    geo: Any,
    widget_w: int = DEFAULT_WIDGET_WIDTH,
    widget_h: int = DEFAULT_WIDGET_HEIGHT,
    margin: int = DEFAULT_MARGIN,
) -> tuple[int, int]:
    """v1.11.x 옛 기본 좌표(작업표시줄 시계 바로 위 우하단) — 마이그레이션 판별용."""
    gx, gy, gw, gh = _geo_tuple(geo)
    x = gx + gw - int(widget_w) - int(margin)
    y = gy + gh - int(widget_h) - int(margin)
    return clamp_to_geometry(x, y, widget_w, widget_h, geo)


def is_legacy_bottom_right_position(
    x: Any,
    y: Any,
    geo: Any,
    widget_w: int = DEFAULT_WIDGET_WIDTH,
    widget_h: int = DEFAULT_WIDGET_HEIGHT,
    margin: int = DEFAULT_MARGIN,
    tolerance: int = LEGACY_POSITION_TOLERANCE,
) -> bool:
    """저장 좌표가 v1.11.x 우하단 자동 기본 좌표와 (허용 오차 안에서) 같은지."""
    if x is None or y is None:
        return False
    try:
        px, py = int(round(float(x))), int(round(float(y)))
    except (TypeError, ValueError, OverflowError):
        return False
    ox, oy = compute_legacy_bottom_right_position(geo, widget_w, widget_h, margin)
    tol = max(0, int(tolerance))
    return abs(px - ox) <= tol and abs(py - oy) <= tol


def needs_position_migration(
    config: Any,
    geo: Any,
    widget_w: int = DEFAULT_WIDGET_WIDTH,
    widget_h: int = DEFAULT_WIDGET_HEIGHT,
    margin: int = DEFAULT_MARGIN,
) -> bool:
    """v1.12.1: v1.11.x 우하단 자동 좌표가 저장된 레거시 설정인지 판별한다.

    `position_version >= POSITION_VERSION`이면 새 규칙으로 저장된 좌표이므로 절대 건드리지 않는다.
    저장 좌표가 사용자가 드래그한 다른 위치라면 False(보존).
    """
    cfg = load_hud_config(config)
    if int(cfg.position_version or 0) >= POSITION_VERSION:
        return False
    if cfg.widget_x is None or cfg.widget_y is None:
        return False
    return is_legacy_bottom_right_position(cfg.widget_x, cfg.widget_y, geo, widget_w, widget_h, margin)


def resolve_widget_position(
    config: Any,
    geo: Any,
    widget_w: int = DEFAULT_WIDGET_WIDTH,
    widget_h: int = DEFAULT_WIDGET_HEIGHT,
    margin: int = DEFAULT_TOP_MARGIN,
) -> tuple[int, int]:
    """저장 위치가 있으면 복원(화면 안으로 클램프), 없으면 `hud.widget_anchor` 기본 위치.

    v1.14.0: `widget_anchor=bottom_right`면 화면 우하단(작업표시줄 시계 위 여백 `DEFAULT_MARGIN`), 아니면 위 가운데.
    레거시(v1.11.x) 우하단 자동 좌표는 한 번 위 가운데로 이전한다.
    """
    cfg = load_hud_config(config)
    if cfg.widget_x is not None and cfg.widget_y is not None:
        if needs_position_migration(cfg, geo, widget_w, widget_h):
            return compute_default_position(geo, widget_w, widget_h, margin)
        return clamp_to_geometry(cfg.widget_x, cfg.widget_y, widget_w, widget_h, geo)
    if str(cfg.widget_anchor or "").strip().lower() == "bottom_right":
        return compute_legacy_bottom_right_position(geo, widget_w, widget_h, DEFAULT_MARGIN)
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
    base_dir: str | Path | None = None,
    on_click: Callable[[], Any] | None = None,
    on_toggle_hud: Callable[[], Any] | None = None,
    on_open_approvals: Callable[[], Any] | None = None,
    pending_approvals: Callable[[], Any] | None = None,
    on_toggle_always_on_top: Callable[[bool], Any] | None = None,
    on_toggle_click_through: Callable[[bool], Any] | None = None,
    on_hide: Callable[[], Any] | None = None,
    on_position_changed: Callable[[int, int], Any] | None = None,
    on_position_reset: Callable[[], Any] | None = None,
    # v1.19.6: 오브 우클릭 메뉴에서도 마이크 수음을 끌 수 있게 한다.
    on_toggle_mic_muted: Callable[[bool], Any] | None = None,
    mic_muted: Callable[[], Any] | None = None,
    parent: Any | None = None,
) -> Any:
    """PySide6 투명 미니 위젯 인스턴스를 만든다(지연 import)."""
    from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import (
        QColor,
        QFont,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
        QRadialGradient,
    )
    from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMenu, QSizePolicy, QVBoxLayout, QWidget

    cfg = load_hud_config(config)
    widget_base_dir = base_dir

    class _StaticAvatarSource:
        """v1.18.1: 정지 초상(1장) 프레임 소스 — 애니메이션 확장 지점.

        나중에 GIF/APNG/프레임 시퀀스나 Live2D·QWebEngine 뷰를 넣을 때는
        `frame(phase_ms) -> QPixmap`을 구현한 소스를 `_MiniPortrait.set_frame_source()`로
        넘기기만 하면 된다. 테두리 파동·진행 아크·캡슐·드래그 처리는 그대로 재사용한다.
        """

        def __init__(self, pixmap: Any = None) -> None:
            self._pixmap = pixmap if pixmap is not None else QPixmap()

        def frame(self, phase_ms: float) -> Any:
            del phase_ms
            return self._pixmap

        def set_pixmap(self, pixmap: Any) -> None:
            self._pixmap = pixmap if pixmap is not None else QPixmap()

        def has_frame(self) -> bool:
            return bool(self._pixmap is not None and not self._pixmap.isNull())

    class _MiniPortrait(QWidget):
        """v1.11.1: 공식 아키 초상 원형 포트레이트 + 상태 반응 글로우 링.

        v1.18.1: 화면 위 가운데 오브 하나로 상태를 통합한다.
        - `listening`(시안)·`thinking`(바이올렛)·`speaking`/`talking`(민트)·`working`(앰버) 상태에서
          원 테두리가 잔물결처럼 파동치고 리플/회전 호가 번진다(idle은 은은한 호흡만).
        - 진행률(`set_progress`)은 초상 테두리 바로 바깥의 얇은 아크(2.8px)로만 표시한다.
        - 초상은 `_frame_source`(기본 정지 PNG)에서 그리며, 교체 가능한 확장 지점이다.
        """

        def __init__(self, avatar_pixmap: Any = None) -> None:
            super().__init__()
            self.setObjectName("miniPortrait")
            self.setFixedSize(PORTRAIT_SIZE, PORTRAIT_SIZE)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self._pixmap = avatar_pixmap if avatar_pixmap is not None else QPixmap()
            self._frame_source: Any = _StaticAvatarSource(self._pixmap)
            self._base = "idle"
            self._emotion = DEFAULT_EMOTION
            self._rms = 0.0
            self._phase = 0.0
            self._activity = ""
            self._progress_state = ""
            self._progress_percent: int | None = None
            self._timer = QTimer(self)
            self._timer.setInterval(40)
            self._timer.timeout.connect(self._tick)

        # -- 상태 API -------------------------------------------------------
        def set_appearance(self, base: Any = "idle", emotion: Any = DEFAULT_EMOTION, rms: Any = 0.0) -> None:
            self._base = safe_base(base)
            self._emotion = safe_emotion(emotion)
            self._rms = clamp_rms(rms)
            self.update()

        def set_activity(self, activity: Any) -> None:
            """호출 상태 오버라이드 — 빈 값/`idle`이면 외형 기본 상태(idle/talking/working)로 돌아간다."""
            key = str(activity or "").strip().lower()
            if key in ("listening", "thinking", "speaking", "working", "disabled"):
                self._activity = key
            else:
                self._activity = ""
            self.update()

        def activity(self) -> str:
            return str(self._activity or self._base)

        def set_progress(self, percent: Any = None, state: Any = "busy") -> None:
            st = str(state or "busy").strip().lower()
            if st not in ("busy", "done", "failed"):
                self.clear_progress()
                return
            try:
                pct = None if percent is None or isinstance(percent, bool) else max(0, min(100, int(percent)))
            except (TypeError, ValueError):
                pct = None
            self._progress_state = st
            self._progress_percent = pct
            self.update()

        def clear_progress(self) -> None:
            self._progress_state = ""
            self._progress_percent = None
            self.update()

        def progress(self) -> tuple[str, int | None]:
            return (str(self._progress_state), self._progress_percent)

        def set_rms(self, rms: Any) -> None:
            self._rms = clamp_rms(rms)
            self.update()

        def appearance(self) -> dict[str, Any]:
            return {"base": self._base, "emotion": self._emotion, "rms": self._rms}

        def has_avatar_pixmap(self) -> bool:
            """번들/교체 초상(또는 프레임 소스)이 실제로 로드돼 있는지."""
            try:
                if self._frame_source is not None and hasattr(self._frame_source, "has_frame"):
                    return bool(self._frame_source.has_frame())
            except Exception:  # noqa: BLE001
                pass
            return bool(self._pixmap is not None and not self._pixmap.isNull())

        def set_avatar_pixmap(self, pixmap: Any) -> bool:
            """정지 초상 QPixmap 교체(빈/None pixmap이면 모노그램 + 네온 링 폴백)."""
            self._pixmap = pixmap if pixmap is not None else QPixmap()
            if self._frame_source is not None and hasattr(self._frame_source, "set_pixmap"):
                self._frame_source.set_pixmap(self._pixmap)
            else:
                self._frame_source = _StaticAvatarSource(self._pixmap)
            self.update()
            return self.has_avatar_pixmap()

        def set_frame_source(self, source: Any) -> bool:
            """v1.18.1 확장 지점: `frame(phase_ms)->QPixmap`을 주는 소스로 초상 렌더러를 교체한다."""
            if source is None:
                self._frame_source = _StaticAvatarSource(self._pixmap)
                self.update()
                return self.has_avatar_pixmap()
            if not hasattr(source, "frame"):
                return False
            self._frame_source = source
            self.update()
            return self.has_avatar_pixmap()

        def current_frame_pixmap(self) -> Any:
            try:
                if self._frame_source is not None:
                    return self._frame_source.frame(self._phase * 1000.0)
            except Exception:  # noqa: BLE001
                pass
            return QPixmap()

        def start_animation(self) -> None:
            if not self._timer.isActive():
                self._timer.start()

        def stop_animation(self) -> None:
            if self._timer.isActive():
                self._timer.stop()

        def is_animating(self) -> bool:
            return bool(self._timer.isActive())

        def _tick(self) -> None:
            self._phase = (self._phase + 0.09) % (math.pi * 200.0)
            if self.isVisible():
                self.update()

        def _level(self) -> float:
            mode = self._activity or self._base
            if mode in ("talking", "speaking") and self._rms <= 0.0:
                # TTS RMS가 아직 연결되지 않은 플레이스홀더: 말하는 동안 합성 맥동으로 반응
                return 0.45 + 0.35 * abs(math.sin(self._phase * 1.7))
            if mode == "listening" and self._rms <= 0.0:
                return 0.35 + 0.25 * abs(math.sin(self._phase * 1.2))
            return self._rms

        # -- 그리기 ---------------------------------------------------------
        def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt 시그니처
            del event
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            w = float(self.width())
            h = float(self.height())
            cx, cy = w / 2.0, h / 2.0
            r = AVATAR_DIAMETER / 2.0
            level = self._level()
            base = self._base
            mode = self._activity or base
            phase = self._phase
            mode_color = QColor(ORB_STATE_COLORS.get(mode, ORB_STATE_COLORS["idle"]))
            base_color = QColor(WIDGET_BASE_COLORS.get(base, WIDGET_BASE_COLORS["idle"]))
            emo_color = QColor(WIDGET_EMOTION_COLORS.get(self._emotion, WIDGET_EMOTION_COLORS["neutral"]))

            # 1) 부드러운 드롭 섀도우
            shadow_r = r + 4.5
            sg = QRadialGradient(QPointF(cx, cy + 2.0), shadow_r)
            sg.setColorAt(0.0, QColor(0, 0, 0, 120))
            sg.setColorAt(r / shadow_r, QColor(0, 0, 0, 95))
            sg.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(sg)
            p.drawEllipse(QPointF(cx, cy + 2.0), shadow_r, shadow_r)

            # 2) 상태 반응 외곽 글로우
            if mode in ("talking", "speaking"):
                breathe = 0.5 + 0.5 * math.sin(phase * 1.4)
                glow_ext = min(7.5, 4.2 + 2.2 * level + 0.9 * breathe)
                glow_alpha = int(min(235, 118 + 96 * level))
            elif mode == "listening":
                breathe = 0.5 + 0.5 * math.sin(phase * 1.5)
                glow_ext = min(7.5, 4.0 + 1.5 * level + 0.8 * breathe)
                glow_alpha = int(min(225, 112 + 66 * level + 22 * breathe))
            elif mode == "thinking":
                breathe = 0.5 + 0.5 * math.sin(phase * 1.2)
                glow_ext = min(7.5, 3.8 + 1.2 * breathe)
                glow_alpha = int(96 + 28 * breathe)
            elif mode == "working":
                swirl = 0.5 + 0.5 * math.sin(phase * 1.1)
                glow_ext = min(7.5, 3.8 + 1.4 * swirl)
                glow_alpha = 104
            elif mode == "disabled":
                glow_ext = 2.8
                glow_alpha = 40
            else:
                breathe = 0.5 + 0.5 * math.sin(phase * 0.7)
                glow_ext = 3.2 + 1.2 * breathe
                glow_alpha = int(54 + 30 * breathe)
            glow_r = r + glow_ext
            grad = QRadialGradient(QPointF(cx, cy), glow_r)
            ratio = r / glow_r
            g_on = QColor(mode_color)
            g_on.setAlpha(glow_alpha)
            g_off = QColor(mode_color)
            g_off.setAlpha(0)
            grad.setColorAt(max(0.0, ratio - 0.08), g_on)
            grad.setColorAt(
                min(1.0, ratio + 0.02),
                QColor(mode_color.red(), mode_color.green(), mode_color.blue(), int(glow_alpha * 0.55)),
            )
            grad.setColorAt(1.0, g_off)
            p.setBrush(grad)
            p.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

            # 3) 감정별 은은한 포인트 헤일로 (링 바깥쪽만)
            if self._emotion != "neutral":
                halo_r = r + 5.5
                halo = QRadialGradient(QPointF(cx, cy), halo_r)
                h_ratio = r / halo_r
                hcol = QColor(emo_color)
                hcol.setAlpha(72)
                hcol0 = QColor(emo_color)
                hcol0.setAlpha(0)
                halo.setColorAt(max(0.0, h_ratio - 0.02), hcol0)
                halo.setColorAt(min(1.0, h_ratio + 0.01), hcol)
                halo.setColorAt(1.0, hcol0)
                p.setBrush(halo)
                p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

            # 4) 원형 마스크(QPainterPath.addEllipse + setClipPath) 아키 초상
            clip = QPainterPath()
            clip.addEllipse(QPointF(cx, cy), r, r)
            p.save()
            p.setClipPath(clip)
            frame_pix = self.current_frame_pixmap()
            has_frame = bool(frame_pix is not None and not frame_pix.isNull())
            if has_frame:
                zoom = 1.0
                if mode in ("talking", "speaking"):
                    zoom = 1.0 + 0.016 * level
                elif mode == "idle":
                    zoom = 1.0 + 0.004 * (0.5 + 0.5 * math.sin(phase * 0.7))
                d = (r * 2.0) * zoom
                p.drawPixmap(
                    QRectF(cx - d / 2.0, cy - d / 2.0, d, d),
                    frame_pix,
                    QRectF(frame_pix.rect()),
                )
                # 아래쪽 은은한 디테일 섀도우
                shade = QLinearGradient(0.0, cy + r * 0.30, 0.0, cy + r)
                shade.setColorAt(0.0, QColor(8, 12, 24, 0))
                shade.setColorAt(1.0, QColor(8, 12, 24, 76))
                p.fillRect(QRectF(cx - r, cy, r * 2.0, r), shade)
            else:
                # 폴백: 옛 눈알 대신 깔끔한 모노그램('A') 디스크 + 네온 링
                bg = QRadialGradient(QPointF(cx - r * 0.3, cy - r * 0.35), r * 1.8)
                bg.setColorAt(0.0, QColor("#2B3B54"))
                bg.setColorAt(1.0, QColor("#0B1220"))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(bg)
                p.drawEllipse(QPointF(cx, cy), r, r)
                font = QFont("Segoe UI", 1)
                font.setPixelSize(30)
                font.setBold(True)
                p.setFont(font)
                p.setPen(QColor(mode_color).lighter(125))
                p.drawText(QRectF(cx - r, cy - r, r * 2.0, r * 2.0), Qt.AlignmentFlag.AlignCenter, NAME_LABEL_TEXT[0])
            p.restore()

            # 5) 초상 위 얇은 글래스 림 + 상단 하이라이트
            p.setBrush(Qt.BrushStyle.NoBrush)
            rim = QPen(QColor(255, 255, 255, 46))
            rim.setWidthF(1.1)
            p.setPen(rim)
            p.drawEllipse(QPointF(cx, cy), r - 0.7, r - 0.7)
            gloss = QPen(QColor(255, 255, 255, 62))
            gloss.setWidthF(1.4)
            gloss.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(gloss)
            gloss_rect = QRectF(cx - r + 2.4, cy - r + 2.4, (r - 2.4) * 2.0, (r - 2.4) * 2.0)
            p.drawArc(gloss_rect, int(58 * 16), int(64 * 16))

            def _wavy_border(color: QColor, *, amp: float, speed: float, waves: int, width: float, alpha: int) -> None:
                """v1.18.1: 원 테두리를 따라 잔물결이 흐르는 파동선(사인 변조 폴리라인)."""
                path = QPainterPath()
                steps = 96
                for i in range(steps + 1):
                    theta = (math.tau * i) / steps
                    rr = (r - 1.1) + amp * math.sin(waves * theta - phase * speed)
                    px = cx + rr * math.cos(theta)
                    py = cy + rr * math.sin(theta)
                    if i == 0:
                        path.moveTo(px, py)
                    else:
                        path.lineTo(px, py)
                path.closeSubpath()
                pen = QPen(QColor(color.red(), color.green(), color.blue(), max(0, min(255, int(alpha)))))
                pen.setWidthF(width)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(pen)
                p.drawPath(path)

            # 6) 상태 반응 링 + v1.18.1 테두리 파동 + 리플
            if mode in ("talking", "speaking"):
                # 밝은 민트/시안 펄스 + RMS 기반 굵기/발광 + 물결 리플 + 테두리 파동
                ring_col = QColor(mode_color)
                ring_col.setAlpha(238)
                pen = QPen(ring_col)
                pen.setWidthF(2.4 + 1.0 * level)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(cx, cy), r - 0.4, r - 0.4)
                inner = QPen(QColor(214, 255, 248, int(90 + 70 * level)))
                inner.setWidthF(1.0)
                p.setPen(inner)
                p.drawEllipse(QPointF(cx, cy), r - 2.6, r - 2.6)
                _wavy_border(mode_color, amp=1.2 + 1.2 * level, speed=3.0, waves=8, width=2.1, alpha=int(200 + 45 * level))
                for i in range(2):
                    frac = (phase * 0.22 + i * 0.5) % 1.0
                    rr = r + 0.4 + frac * 6.4
                    alpha = int(max(0, 168 * (1.0 - frac)))
                    if alpha > 0:
                        rp = QPen(QColor(mode_color.red(), mode_color.green(), mode_color.blue(), alpha))
                        rp.setWidthF(1.9)
                        p.setPen(rp)
                        p.drawEllipse(QPointF(cx, cy), rr, rr)
            elif mode == "listening":
                # 시안 테두리 + 잔물결 파동 + 바깥으로 퍼져 나가는 리플 2겹
                ring_col = QColor(mode_color)
                ring_col.setAlpha(235)
                pen = QPen(ring_col)
                pen.setWidthF(2.2 + 0.7 * level)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(cx, cy), r - 0.4, r - 0.4)
                _wavy_border(mode_color, amp=1.4 + 1.2 * level, speed=2.8, waves=8, width=2.0, alpha=int(175 + 55 * level))
                for i in range(2):
                    frac = (phase * 0.17 + i * 0.5) % 1.0
                    rr = r + 0.6 + frac * (5.0 + 1.8 * level)
                    alpha = int(max(0.0, 165.0 * (1.0 - frac)))
                    if alpha > 0:
                        rp = QPen(QColor(mode_color.red(), mode_color.green(), mode_color.blue(), alpha))
                        rp.setWidthF(1.8)
                        p.setPen(rp)
                        p.drawEllipse(QPointF(cx, cy), rr, rr)
            elif mode == "thinking":
                # 바이올렛 회전 원호 + 잔물결 파동
                soft = QPen(QColor(mode_color.red(), mode_color.green(), mode_color.blue(), 92))
                soft.setWidthF(1.8)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(soft)
                p.drawEllipse(QPointF(cx, cy), r - 0.3, r - 0.3)
                _wavy_border(mode_color, amp=0.9 + 0.35 * math.sin(phase * 1.3), speed=1.9, waves=6, width=1.8, alpha=205)
                arc_pen = QPen(mode_color)
                arc_pen.setWidthF(2.8)
                arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(arc_pen)
                arc_rect = QRectF(cx - (r + 0.5), cy - (r + 0.5), (r + 0.5) * 2.0, (r + 0.5) * 2.0)
                start_deg = (phase * 80.0) % 360.0
                p.drawArc(arc_rect, int(start_deg * 16), int(110 * 16))
            elif mode == "working":
                # 부드러운 앰버/골드 링 + 회전 원호 + 잔물결 파동
                soft = QPen(QColor(mode_color.red(), mode_color.green(), mode_color.blue(), 86))
                soft.setWidthF(1.8)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(soft)
                p.drawEllipse(QPointF(cx, cy), r - 0.3, r - 0.3)
                _wavy_border(mode_color, amp=1.0 + 0.3 * math.sin(phase * 1.2), speed=2.0, waves=6, width=1.8, alpha=200)
                arc_pen = QPen(mode_color)
                arc_pen.setWidthF(2.8)
                arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(arc_pen)
                arc_rect = QRectF(cx - (r + 0.5), cy - (r + 0.5), (r + 0.5) * 2.0, (r + 0.5) * 2.0)
                start_deg = (phase * 95.0) % 360.0
                p.drawArc(arc_rect, int(start_deg * 16), int(110 * 16))
                tail_angle = math.radians(start_deg)
                tx = cx + (r + 0.5) * math.cos(tail_angle)
                ty = cy - (r + 0.5) * math.sin(tail_angle)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 246, 220, 235))
                p.drawEllipse(QPointF(tx, ty), 2.1, 2.1)
            elif mode == "disabled":
                dim = QPen(QColor(mode_color.red(), mode_color.green(), mode_color.blue(), 110))
                dim.setWidthF(1.8)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(dim)
                p.drawEllipse(QPointF(cx, cy), r - 0.4, r - 0.4)
            else:
                # idle: 은은한 슬레이트/아이스블루 숨쉬는 링
                breathe = 0.5 + 0.5 * math.sin(phase * 0.7)
                ring_alpha = int(118 + 74 * breathe)
                ring = QPen(QColor(base_color.red(), base_color.green(), base_color.blue(), ring_alpha))
                ring.setWidthF(2.2)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(ring)
                p.drawEllipse(QPointF(cx, cy), r - 0.4 + 0.5 * breathe, r - 0.4 + 0.5 * breathe)
                outer = QPen(QColor(base_color.red(), base_color.green(), base_color.blue(), int(36 + 36 * breathe)))
                outer.setWidthF(1.3)
                p.setPen(outer)
                p.drawEllipse(QPointF(cx, cy), r + 1.7 + 0.7 * breathe, r + 1.7 + 0.7 * breathe)

            # 7) 감정별 은은한 포인트 호 (neutral 제외)
            if self._emotion != "neutral":
                emo_pen = QPen(QColor(emo_color.red(), emo_color.green(), emo_color.blue(), 225))
                emo_pen.setWidthF(2.5)
                emo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(emo_pen)
                accent_rect = QRectF(cx - (r + 1.2), cy - (r + 1.2), (r + 1.2) * 2.0, (r + 1.2) * 2.0)
                # 아래쪽 중앙 44° 호 (Qt 각도는 +x축 기준 반시계)
                p.drawArc(accent_rect, int(248 * 16), int(44 * 16))

            # 8) v1.18.1: 슬림 진행 아크 — 초상 테두리 바로 바깥(2.8px)에만 표시
            if self._progress_state:
                pcol = {
                    "busy": QColor("#38BDF8"),
                    "done": QColor("#34D399"),
                    "failed": QColor("#F87171"),
                }.get(self._progress_state, QColor("#38BDF8"))
                arc_r = r + 2.4
                arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2.0, arc_r * 2.0)
                p.setBrush(Qt.BrushStyle.NoBrush)
                if not (self._progress_state == "done" and self._progress_percent is None):
                    track = QPen(QColor(148, 163, 184, 70))
                    track.setWidthF(2.0)
                    p.setPen(track)
                    p.drawEllipse(QPointF(cx, cy), arc_r, arc_r)
                pen = QPen(pcol)
                pen.setWidthF(2.8)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                if self._progress_percent is None and self._progress_state == "busy":
                    start_deg = 90.0 - ((phase * 72.0) % 360.0)
                    p.drawArc(arc_rect, int(start_deg * 16), int(-70 * 16))
                else:
                    pct = 100 if self._progress_state == "done" else int(self._progress_percent or 0)
                    pct = max(0, min(100, pct))
                    p.drawArc(arc_rect, int(90 * 16), int(-360 * 16 * (pct / 100.0)))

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
        position_reset = Signal()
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
            self._on_position_reset = on_position_reset
            self._on_toggle_mic_muted = on_toggle_mic_muted
            self._mic_muted = mic_muted
            self._drag_offset: Any | None = None
            self._dragged = False
            self._user_moved = bool(self.config.widget_x is not None and self.config.widget_y is not None)
            self.appearance_state: dict[str, Any] = build_state_message()
            self._menu: Any | None = None
            self._menu_actions: dict[str, Any] = {}
            self._wake_text = ""
            self._topmost_paused = False
            self._capsule_visible = False
            # v1.18.1: 완료/실패 진행 표시는 3초 뒤 자동으로 숨긴다(기존 진행 카드와 같은 규칙)
            self._progress_hide_timer = QTimer(self)
            self._progress_hide_timer.setSingleShot(True)
            self._progress_hide_timer.timeout.connect(self.clear_progress)

            root = QVBoxLayout(self)
            root.setContentsMargins(4, 4, 4, 4)
            root.setSpacing(2)

            # v1.11.1: 번들 공식 아키 초상(또는 config.hud.avatar_path 외부 PNG) 로드
            self.avatar_path = resolve_mini_avatar_path(self.config, base_dir=widget_base_dir)
            avatar_pixmap = QPixmap(str(self.avatar_path)) if self.avatar_path is not None else QPixmap()
            if self.avatar_path is not None and avatar_pixmap.isNull():
                self.avatar_path = None
            self.portrait = _MiniPortrait(avatar_pixmap)
            root.addWidget(self.portrait, 0, Qt.AlignmentFlag.AlignHCenter)

            # 반투명 다크 알약형 `AKI ●` 라벨 배지
            self.badge = QWidget()
            self.badge.setObjectName("miniBadge")
            self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.badge.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.badge.setFixedHeight(BADGE_HEIGHT)
            badge_row = QHBoxLayout(self.badge)
            badge_row.setContentsMargins(8, 0, 8, 0)
            badge_row.setSpacing(3)
            badge_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.status_dot = QLabel("●")
            self.status_dot.setObjectName("miniStatusDot")
            self.status_dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.status_dot.setStyleSheet(
                f"color: {WIDGET_BASE_COLORS['idle']}; background: transparent; border: none; font-size: 9px;"
            )
            self.name_label = QLabel(NAME_LABEL_TEXT)
            self.name_label.setObjectName("miniNameLabel")
            self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.name_label.setStyleSheet(
                "color: #EAF2FB; background: transparent; border: none; "
                "font-family: 'Malgun Gothic', 'Segoe UI', sans-serif; font-size: 10px; font-weight: 700;"
            )
            badge_row.addWidget(self.name_label, 0, Qt.AlignmentFlag.AlignVCenter)
            badge_row.addWidget(self.status_dot, 0, Qt.AlignmentFlag.AlignVCenter)
            root.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignHCenter)

            # v1.18.1: 초소형 상태 캡슐 — 진행/다운로드 같은 작업 중에만 오브 바로 아래 한 줄로 표시
            self.status_capsule = QLabel("")
            self.status_capsule.setObjectName("miniStatusCapsule")
            self.status_capsule.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.status_capsule.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.status_capsule.setFixedHeight(CAPSULE_HEIGHT)
            self.status_capsule.setFixedWidth(CAPSULE_WIDTH)
            self.status_capsule.setStyleSheet(
                "QLabel#miniStatusCapsule { background-color: rgba(11, 18, 32, 205); color: #EAF2FB; "
                "border: 1px solid rgba(125, 211, 252, 120); border-radius: 9px; "
                "font-family: 'Malgun Gothic', 'Segoe UI', sans-serif; font-size: 9px; padding: 0 4px; }"
            )
            self.status_capsule.hide()
            root.addWidget(self.status_capsule, 0, Qt.AlignmentFlag.AlignHCenter)
            self._update_badge_style("idle")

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
        def _update_badge_style(self, base: str) -> None:
            """v1.11.1: 반투명 다크 알약 배지 — 상태 링 색을 얇은 테두리에 은은하게 반영."""
            color = WIDGET_BASE_COLORS.get(base, WIDGET_BASE_COLORS["idle"])
            qc = QColor(color)
            self.badge.setStyleSheet(
                "QWidget#miniBadge { background-color: rgba(11, 18, 32, 202); "
                f"border: 1px solid rgba({qc.red()}, {qc.green()}, {qc.blue()}, 128); border-radius: 9px; }}"
            )

        def apply_appearance_state(self, message: Any) -> None:
            """AppearanceBridge가 보낸(또는 검증한) 상태를 초상 포트레이트·배지에 반영한다."""
            msg = message if isinstance(message, Mapping) else {}
            normalized = build_state_message(
                base=msg.get("base", "idle"),
                emotion=msg.get("emotion", DEFAULT_EMOTION),
                duration_ms=msg.get("durationMs", 4000),
                rms=msg.get("rms", 0.0),
            )
            self.appearance_state = normalized
            self.portrait.set_appearance(normalized["base"], normalized["emotion"], normalized["rms"])
            color = WIDGET_BASE_COLORS.get(normalized["base"], WIDGET_BASE_COLORS["idle"])
            self.status_dot.setStyleSheet(
                f"color: {color}; background: transparent; border: none; font-size: 9px;"
            )
            self._update_badge_style(normalized["base"])
            self._refresh_tooltip()

        def current_appearance(self) -> dict[str, Any]:
            return self.portrait.appearance()

        # -- v1.18.1: 호출 상태·진행 표시(우하단 팝업 대체 — 오브 하나로 통합) ----------
        def apply_wake_state(self, state: Any) -> None:
            """호출 대화 상태(listening/thinking/speaking/idle/disabled)를 오브 테두리 파동에 반영한다."""
            key = str(state or "").strip().lower()
            self.portrait.set_activity(WAKE_STATE_TO_ORB.get(key, ""))
            if key in ("idle", "disabled"):
                self._wake_text = ""
                self._refresh_tooltip()

        def wake_activity(self) -> str:
            return self.portrait.activity()

        def set_wake_text(self, text: Any) -> None:
            """마지막 발화·안내 문구를 툴팁에만 남긴다(화면에 별도 말풍선·네모칸 없음)."""
            self._wake_text = str(text or "").strip()
            self._refresh_tooltip()

        def _refresh_tooltip(self) -> None:
            state = self.appearance_state
            tip = widget_tooltip_text(state.get("base", "idle"), state.get("emotion", DEFAULT_EMOTION))
            if self._wake_text:
                tip = f"{self._wake_text[:140]}\n{tip}"
            self.setToolTip(tip)

        def set_progress(self, percent: Any = None, text: Any = "", state: Any = "busy") -> None:
            """v1.18.1: 슬림 진행 아크 + 초소형 캡슐. state가 busy/done/failed가 아니면 숨긴다."""
            st = str(state or "busy").strip().lower()
            if st not in ("busy", "done", "failed"):
                self.clear_progress()
                return
            try:
                pct = None if percent is None or isinstance(percent, bool) else max(0, min(100, int(percent)))
            except (TypeError, ValueError):
                pct = None
            self.portrait.set_progress(pct, st)
            label = compact_progress_label(pct, text, st)
            fm = self.status_capsule.fontMetrics()
            shown = fm.elidedText(label, Qt.TextElideMode.ElideRight, CAPSULE_WIDTH - 12)
            self.status_capsule.setText(shown)
            self._set_capsule_visible(bool(shown))
            if st in ("done", "failed"):
                self._progress_hide_timer.start(int(PROGRESS_DONE_VISIBLE_MS))
            else:
                self._progress_hide_timer.stop()
            self._apply_orb_size()

        def clear_progress(self) -> None:
            self._progress_hide_timer.stop()
            self.portrait.clear_progress()
            self.status_capsule.setText("")
            self._set_capsule_visible(False)
            self._apply_orb_size()

        def progress_text(self) -> str:
            return self.status_capsule.text()

        def is_progress_active(self) -> bool:
            return bool(self._capsule_visible)

        def _set_capsule_visible(self, visible: bool) -> None:
            value = bool(visible)
            self._capsule_visible = value
            if value:
                self.status_capsule.show()
            else:
                self.status_capsule.hide()

        def _apply_orb_size(self) -> None:
            height = DEFAULT_WIDGET_HEIGHT + (CAPSULE_EXTRA_HEIGHT if self._capsule_visible else 0)
            if self.height() != height:
                self.setFixedHeight(height)
            lay = self.layout()
            if lay is not None:
                lay.invalidate()
                lay.activate()
            self.updateGeometry()
            self.update()

        def set_topmost_paused(self, paused: bool) -> None:
            """v1.18.1: 앱 대화상자가 열려 있는 동안 최상단 재고정을 잠시 멈춘다."""
            self._topmost_paused = bool(paused)
            if not self._topmost_paused and self.isVisible():
                self.raise_on_top()

        def is_topmost_paused(self) -> bool:
            return bool(self._topmost_paused)

        def set_avatar_frame_source(self, source: Any) -> bool:
            """v1.18.1 확장 지점: `frame(phase_ms)->QPixmap` 소스(애니메이션·Live2D 등)로 초상 교체."""
            loaded = self.portrait.set_frame_source(source)
            self.update()
            return bool(loaded)

        # -- v1.11.1 초상 교체 헬퍼 -----------------------------------------
        def has_avatar_pixmap(self) -> bool:
            """공식 아키 초상(또는 교체 초상)이 실제 QPixmap으로 로드돼 있는지."""
            return self.portrait.has_avatar_pixmap()

        def avatar_path_used(self) -> str | None:
            return str(self.avatar_path) if self.avatar_path is not None else None

        def set_avatar_pixmap(self, pixmap: Any) -> bool:
            """외부에서 만든 QPixmap 초상으로 바로 교체(빈 pixmap이면 모노그램 폴백)."""
            loaded = self.portrait.set_avatar_pixmap(pixmap)
            self.update()
            return bool(loaded)

        def reload_avatar(self, config: Any = None, base_dir: Any = None) -> bool:
            """`config.hud.avatar_path`/번들 초상을 다시 읽어 초상을 교체한다(외형 팩 호환)."""
            if config is not None:
                self.config.avatar_path = load_hud_config(config).avatar_path
            search_dir = base_dir if base_dir is not None else widget_base_dir
            path = resolve_mini_avatar_path(self.config, base_dir=search_dir)
            pixmap = QPixmap(str(path)) if path is not None else QPixmap()
            if path is not None and pixmap.isNull():
                path = None
            self.avatar_path = path
            loaded = self.portrait.set_avatar_pixmap(pixmap)
            self.update()
            return bool(loaded)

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
            # v1.12.1: v1.11.x 우하단 자동 좌표로 저장돼 있으면 한 번만 위 가운데로 이전한다.
            if needs_position_migration(self.config, geo, self.width(), self.height()):
                self.config.widget_x = None
                self.config.widget_y = None
                self.config.position_version = POSITION_VERSION
                self._user_moved = False
                x, y = compute_default_position(geo, self.width(), self.height(), DEFAULT_TOP_MARGIN)
                self.move(x, y)
                self._notify_position_reset()
                return
            x, y = resolve_widget_position(self.config, geo, self.width(), self.height(), DEFAULT_TOP_MARGIN)
            self.move(x, y)
            if save:
                self._notify_position()

        def _notify_position(self) -> None:
            pos = self.pos()
            self.config.widget_x = int(pos.x())
            self.config.widget_y = int(pos.y())
            self.config.position_version = POSITION_VERSION
            self.position_changed.emit(int(pos.x()), int(pos.y()))
            if callable(self._on_position_changed):
                try:
                    self._on_position_changed(int(pos.x()), int(pos.y()))
                except Exception:  # noqa: BLE001
                    pass

        def _notify_position_reset(self) -> None:
            self.position_reset.emit()
            if callable(self._on_position_reset):
                try:
                    self._on_position_reset()
                except Exception:  # noqa: BLE001
                    pass

        def reset_position(self) -> None:
            """저장된 위치를 버리고 기본(화면 위 가운데, v1.12.1)으로 되돌린다."""
            self.config.widget_x = None
            self.config.widget_y = None
            self.config.position_version = POSITION_VERSION
            self._user_moved = False
            self._apply_position(save=False)
            self._notify_position_reset()

        def is_default_top_center(self) -> bool:
            """현재 위치가 기본 위 가운데 좌표인지(검증·표시용)."""
            geo = self._screen_geometry()
            return (int(self.x()), int(self.y())) == compute_default_position(
                geo, self.width(), self.height(), DEFAULT_TOP_MARGIN
            )

        # -- 최상단 -----------------------------------------------------------
        def raise_on_top(self) -> bool:
            """최상단으로 올린다 — 포커스 비탈취(`NOACTIVATE`). always_on_top=False면 raise_만."""
            if self._topmost_paused:
                return False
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
            if self._topmost_paused or self._drag_offset is not None:
                return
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
            self.portrait.start_animation()
            self.raise_on_top()
            if self.config.always_on_top and not self._topmost_timer.isActive():
                self._topmost_timer.start()
            self.visibility_changed.emit(True)

        def hide_widget(self) -> None:
            self._topmost_timer.stop()
            self.portrait.stop_animation()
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
            if str(new_cfg.avatar_path or "") != str(self.config.avatar_path or ""):
                self.config.avatar_path = new_cfg.avatar_path
                self.reload_avatar()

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
            # v1.19.6: 마이크 수음 중지/재개 (항상 쓰는 버튼 — 오브 우클릭 메뉴에도 둘다)
            act_mic = menu.addAction("🎙 마이크 수음")
            act_mic.setCheckable(True)
            act_mic.setChecked(self._current_mic_muted())
            act_mic.setText(MIC_MENU_MUTED_TEXT if act_mic.isChecked() else MIC_MENU_ON_TEXT)
            act_mic.toggled.connect(self._on_mic_action_toggled)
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
            menu.addSeparator()
            act_reset = menu.addAction("📍 위젯 위치 초기화 (화면 위 가운데)")
            act_reset.triggered.connect(lambda *_a: self.reset_position())
            self._menu = menu
            self._menu_actions = {
                "hud": act_hud,
                "approvals": act_approvals,
                "always_on_top": act_top,
                "click_through": act_click,
                "hide": act_hide,
                "reset_position": act_reset,
                "mic": act_mic,
            }
            return menu

        def _sync_menu_checks(self) -> None:
            act_mic = self._menu_actions.get("mic")
            if act_mic is not None:
                try:
                    muted = self._current_mic_muted()
                    act_mic.blockSignals(True)
                    act_mic.setChecked(muted)
                    act_mic.setText(MIC_MENU_MUTED_TEXT if muted else MIC_MENU_ON_TEXT)
                    act_mic.blockSignals(False)
                except Exception:  # noqa: BLE001
                    pass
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

        # -- v1.19.6 마이크 수음(음소거) -------------------------------------------
        def _current_mic_muted(self) -> bool:
            fn = self._mic_muted
            if callable(fn):
                try:
                    return bool(fn())
                except Exception:  # noqa: BLE001
                    return False
            return False

        def _on_mic_action_toggled(self, checked: bool) -> None:
            """오브 우클릭 메뉴의 '🎙 마이크 수음' — 실제 리스너를 멈추거나 다시 켠다."""
            target = bool(checked)
            self._mic_action_text(target)
            fn = self._on_toggle_mic_muted
            if not callable(fn):
                return
            try:
                fn(target)
            except Exception:  # noqa: BLE001
                pass
            if not self._current_mic_muted():
                # 실제로 바뀌지 않았으면 체크 상태를 되돌린다.
                self._mic_action_text(False)

        def _mic_action_text(self, muted: bool) -> None:
            act_mic = self._menu_actions.get("mic")
            if act_mic is None:
                return
            try:
                act_mic.blockSignals(True)
                act_mic.setChecked(bool(muted))
                act_mic.setText(MIC_MENU_MUTED_TEXT if muted else MIC_MENU_ON_TEXT)
                act_mic.blockSignals(False)
            except Exception:  # noqa: BLE001
                pass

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
            self.portrait.stop_animation()
            super().hideEvent(event)

        def dispose(self) -> None:
            self._topmost_timer.stop()
            self.portrait.stop_animation()
            if callable(self._unsubscribe):
                try:
                    self._unsubscribe()
                except Exception:  # noqa: BLE001
                    pass
                self._unsubscribe = None
            self.close()
            self.deleteLater()

    return MiniWidget()
