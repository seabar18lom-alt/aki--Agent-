"""aki-agent v1.13.0 — 나전칠기(자개) 홀로그램 통합 HUD (보이스 전용: 텍스트 입력칸·대화창 없음).

v1.13.0 (2026-12-30, 하연님 확정):
- 기존 흰 제목줄·파란 눈알 플레이스홀더·딱딱한 목록을 폐기하고 **프레임리스 반투명 딥 네이비-청록 옻칠 유리**
  (alpha 72~78%, 둥근 모서리, 드래그 이동, 우상단 `− / ×`)로 다시 그렸다.
- **나전칠기(자개) 무지개 그라데이션** `청록 #5CE1E6 → 연보라 #B692F6 → 진주 민트 #7EE7C8 → 소프트 로즈 #F4A8C7`
  으로 은은하게 빛나는 한국 전통 문양(아자살/뇌문/창살 기하학 코너 브래킷 + 미세한 전통 격자 결 + 얇은 홀로그램 스캔라인,
  12~20% 투명도)을 배경에 깐다.
- **공식 은발 한복 아키 초상**(`assets/aki_mini_avatar.png`, 이미 번들됨) + 상태별 홀로 링
  (`대기` 아이스블루 · `작업` 앰버 · `대화` 민트).
- **왼쪽 구석 사이드 레일 5개 탭**으로 모든 기능을 통합한다:
  `🏠 홈` · `🎙️ 음성` · `⚙️ 설정` · `🔄 업데이트` · `📜 로그·승인`.
- **전신 상호작용 로비 모드(Focus/Lobby Mode)**: 홈의 아키 초상을 클릭하면 사이드 버튼·게이지·하단 바를 숨기고
  아키만 크게 표시한다. 건전한 로비 클릭 히트존 4개(`머리 head_pat` / `볼 cheek_poke` / `어깨 shoulder_tap` / `손 wave`)
  → 상태 전환(`happy/surprised/shy/talking`) + 짧은 말풍선 반응 + 대화 분위기 프리셋(`기본 / 친근 / 야간`) 대사 훅.
  `Esc` 키 또는 우상단 미니 `↩ 복귀` 버튼으로 즉시 통합 HUD로 돌아온다.
  (성적/NSFW 모드나 숨겨진 성인 터치 토글은 없다 — 건전한 기본 반응만.)
- **디코 대리 모드 토글**(기본 OFF): 홈 탭에서 `🎧 디코 대리 모드 ON/OFF`, 상태(`대기/흘려듣기/응답 중/장치 미설치`),
  듣기·송출 오디오 장치 선택, VB-Cable 미설치 안내를 보여 준다. 실제 오디오 처리·샌드박스는 `aki_agent/discord_proxy.py`.

원칙
- PySide6는 `create_hud_window()` 안에서만 지연(lazy) import 한다(헤드리스 단위 테스트·CLI 안전).
- HUD 어디에도 텍스트 입력 위젯이 없다(v1.2.0 보이스 전용 규칙 유지 — 탭·버튼·콤보·라벨뿐).
- 패널 문구·게이지·칩·로비 히트존·분위기 프리셋 계산은 순수 함수로 분리해 Qt 없이도 단위 테스트한다.
- v1.4.0 공개 API(`appearance_slot`, `value_labels`, `state_badge`, `footer_label`, `stop_button`,
  `refresh_interval_ms`, `apply_snapshot`, `apply_appearance_state`, `current_appearance`, `show_and_raise`, ...)를 유지한다.
"""

from __future__ import annotations

import math
import re
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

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
DEFAULT_WINDOW_WIDTH = 860
DEFAULT_WINDOW_HEIGHT = 600
LOBBY_WINDOW_WIDTH = 640
LOBBY_WINDOW_HEIGHT = 720
LOBBY_PORTRAIT_SIZE = 470
HUD_PORTRAIT_SIZE = 178

# ---------------------------------------------------------------------------
# 나전칠기(자개) 팔레트 · 유리판 설정
# ---------------------------------------------------------------------------

#: 나전칠기 무지개 그라데이션: 청록 → 연보라 → 진주 민트 → 소프트 로즈
NAJEON_COLORS: tuple[str, ...] = ("#5CE1E6", "#B692F6", "#7EE7C8", "#F4A8C7")
NAJEON_STOPS: tuple[float, ...] = (0.0, 0.36, 0.68, 1.0)
#: 딥 네이비-청록 옻칠 유리(알파 190~198 ≈ 74~78%)
HUD_GLASS_RGBA: tuple[tuple[int, int, int, int], ...] = (
    (8, 26, 36, 196),
    (11, 37, 48, 190),
    (8, 24, 34, 196),
    (6, 18, 27, 199),
)
#: 전통 문양 투명도(과하지 않게 12~20%)
NAJEON_MOTIF_ALPHA = 0.16
NAJEON_LATTICE_ALPHA = 0.12
NAJEON_SCANLINE_ALPHA = 0.06
HUD_CORNER_RADIUS = 22.0
HUD_BORDER_WIDTH = 1.8

#: 상태별 홀로 링: 대기 아이스블루 · 작업 앰버 · 대화 민트
HALO_COLORS: dict[str, str] = {
    "idle": "#7DD3FC",
    "working": "#F5C86B",
    "talking": "#5EEAD4",
}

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
    "muted": "수음 중지",
    "disabled": "음성 호출 꺼짐",
    "unknown": "확인 중",
}
#: v1.19.6 마이크 수음 토글 버튼 문구 — 어디서나 바로 보이는 상태 표시
MIC_BUTTON_ON_TEXT = "🎙 듣는 중"
MIC_BUTTON_MUTED_TEXT = "🔇 수음 중지"
MIC_BUTTON_MUTED_TOOLTIP = (
    "마이크 수음이 멈춰 있어요. 호출어 '아키야'도 듣지 않습니다. 누르면 다시 듣습니다."
)
MIC_BUTTON_ON_TOOLTIP = (
    "누르면 마이크 수음과 호출어 감지가 즉시 멈춥니다 (피클과 통화할 때처럼 아키를 부를 일이 없을 때)"
)
MIC_ACTION_UNAVAILABLE_KO = "마이크 수음 버튼을 쓸 수 없어요(트레이 앱에서 실행 중일 때 동작)."
PANEL_LABELS: tuple[str, ...] = ("CPU", "RAM", "GPU", "VRAM", "Ollama 모델", "호출어", "Voice ID", "Pilot")

#: 왼쪽 구석 사이드 레일 5개 탭 (id, 아이콘, 라벨)
HUD_TABS: tuple[tuple[str, str, str], ...] = (
    ("home", "🏠", "홈"),
    ("voice", "🎙️", "음성"),
    ("settings", "⚙️", "설정"),
    ("update", "🔄", "업데이트"),
    ("logs", "📜", "로그·승인"),
)
TAB_IDS: tuple[str, ...] = tuple(t[0] for t in HUD_TABS)

#: 대화 분위기 프리셋
PERSONA_TONES: tuple[str, ...] = ("default", "friendly", "night")
PERSONA_TONE_LABELS_KO: dict[str, str] = {
    "default": "기본 비서",
    "friendly": "친근(반말·장난)",
    "night": "야간(잔잔)",
}

#: 건전한 로비 클릭 히트존 4개
LOBBY_HITZONES: tuple[str, ...] = ("head_pat", "cheek_poke", "shoulder_tap", "wave")
LOBBY_HITZONE_LABELS_KO: dict[str, str] = {
    "head_pat": "머리(쓰다듬기)",
    "cheek_poke": "얼굴·볼(콕 찌르기)",
    "shoulder_tap": "어깨(톡톡)",
    "wave": "손(흔들기)",
}
#: 히트존 → 상태(happy / surprised / shy / talking)
LOBBY_HITZONE_STATES: dict[str, str] = {
    "head_pat": "happy",
    "cheek_poke": "shy",
    "shoulder_tap": "surprised",
    "wave": "talking",
}
LOBBY_STATE_EMOTION: dict[str, tuple[str, str]] = {
    "idle": ("idle", "neutral"),
    "happy": ("idle", "happy"),
    "shy": ("idle", "embarrassed"),
    "surprised": ("idle", "surprised"),
    "talking": ("talking", "happy"),
}
#: 분위기 프리셋 × 히트존 건전 반응 대사(성적·선정적 표현 없음)
LOBBY_REACTIONS: dict[str, dict[str, str]] = {
    "default": {
        "head_pat": "네, 여기 있어요. 쓰다듬어 주셔서 기분이 좋아요.",
        "cheek_poke": "앗, 볼은 살짝 간지러워요. 무슨 일이에요?",
        "shoulder_tap": "네? 부르셨어요? 바로 도와드릴게요.",
        "wave": "안녕하세요! 오늘도 함께해요.",
    },
    "friendly": {
        "head_pat": "왜 또 쓰다듬어 ㅋㅋ 기분 좋으니까 좋아~",
        "cheek_poke": "야, 볼 찌르지 마~ 간지럽잖아 ㅋㅋ",
        "shoulder_tap": "왜왜! 불렀어? 뭐 도와줄까?",
        "wave": "하이하이~ 오늘도 같이 놀자!",
    },
    "night": {
        "head_pat": "…조용히 쓰다듬어 주시네요. 고마워요.",
        "cheek_poke": "…깜짝이야. 조용한 밤이에요.",
        "shoulder_tap": "…네, 깨어 있어요. 무슨 일이에요?",
        "wave": "…안녕하세요. 오늘 하루도 수고했어요.",
    },
}
LOBBY_IDLE_HINT_KO = "아키를 눌러 보세요 — 머리 · 볼 · 어깨 · 손 (Esc 또는 ↩ 복귀 → 통합 HUD)"
LOBBY_TONE_HINTS_KO: dict[str, str] = {
    "default": "기본 비서 분위기예요.",
    "friendly": "친근한 반말·장난 분위기예요.",
    "night": "잔잔한 야간 분위기예요.",
}

BROWSER_BACKEND_CHOICES: tuple[str, ...] = ("auto", "obscura", "playwright")
MODEL_SIZE_PRESETS: tuple[str, ...] = ("7b", "14b")
#: v1.19.2: HUD 설정 탭 「🔊 아키 목소리 크기」 슬라이더 (0%~150%, 5% 단위, 기본 100%)
VOICE_VOLUME_MIN_PCT = 0
VOICE_VOLUME_MAX_PCT = 150
VOICE_VOLUME_DEFAULT_PCT = 100
VOICE_VOLUME_STEP_PCT = 5
VOICE_VOLUME_SAVE_DEBOUNCE_MS = 300
ACTION_UNAVAILABLE_KO = "이 동작은 트레이 앱과 연결됐을 때 쓸 수 있어요."

#: 공식 은발 한복 아키 초상(미니 위젯과 같은 번들 파일)
AVATAR_REL_PATH = ("assets", "aki_mini_avatar.png")
NAME_MONOGRAM = "A"

_VIRTUAL_MIC_PATTERNS: tuple[str, ...] = (
    "voicemod",
    "voicemeeter",
    "vb-audio",
    "vb-cable",
    "vb cable",
    "cable output",
    "cable input",
    "virtual audio",
    "virtual cable",
    "stereo mix",
    "loopback",
    "스테레오 믹스",
    "가상 마이크",
    "루프백",
)
_LOOPBACK_PATTERNS: tuple[str, ...] = (
    "loopback",
    "stereo mix",
    "what u hear",
    "스테레오 믹스",
    "루프백",
    "playback mix",
)

_PARAM_B_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*b(?![a-z0-9])", re.IGNORECASE)


# ---------------------------------------------------------------------------
# 기존(v1.4.0) 순수 함수 — 계약 유지
# ---------------------------------------------------------------------------


def snap_voice_volume_pct(value: Any) -> int:
    """v1.19.2: 아키 목소리 음량(%)을 0~150 사이 5% 단위로 안전하게 맞춘다(잘못된 값은 100%)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return VOICE_VOLUME_DEFAULT_PCT
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return VOICE_VOLUME_DEFAULT_PCT
    if not math.isfinite(num):
        return VOICE_VOLUME_DEFAULT_PCT
    clamped = max(float(VOICE_VOLUME_MIN_PCT), min(float(VOICE_VOLUME_MAX_PCT), num))
    snapped = int(round(clamped / VOICE_VOLUME_STEP_PCT) * VOICE_VOLUME_STEP_PCT)
    return max(VOICE_VOLUME_MIN_PCT, min(VOICE_VOLUME_MAX_PCT, snapped))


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
    """HUD 패널에 표시할 (라벨, 값) 행을 만든다(순수 함수 — v1.4.0 계약 유지)."""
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
    if bool(wake.get("muted")):
        wake_text = WAKE_STATE_LABELS_KO["muted"]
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
    """패널 행을 한 덩어리 문자열로(로그·테스트·툴팁용)."""
    return "\n".join(f"{label}: {value}" for label, value in build_panel_rows(snapshot))


def build_footer_text(snapshot: Mapping[str, Any] | None) -> str:
    snap: Mapping[str, Any] = snapshot if isinstance(snapshot, Mapping) else {}
    wake = snap.get("wake") if isinstance(snap.get("wake"), Mapping) else {}
    state = str(wake.get("state") or ("running" if wake.get("running") else "stopped")).lower()
    label = WAKE_STATE_LABELS_KO.get(state, state or "확인 중")
    if bool(wake.get("muted")):
        label = WAKE_STATE_LABELS_KO["muted"]
    return f"음성 호출 상태: {label} · HANDS-FREE · 보이스 전용"


def build_state_badge_text(base: Any, emotion: Any) -> str:
    b = safe_base(base)
    e = safe_emotion(emotion)
    return f"{BASE_LABELS_KO.get(b, b)} · {EMOTION_LABELS_KO.get(e, e)}"


# ---------------------------------------------------------------------------
# v1.13.0 순수 함수 — 게이지·칩·디코 대리 뷰·로비·분위기
# ---------------------------------------------------------------------------


def _clamp_ratio(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num):
        return 0.0
    if num <= 0.0:
        return 0.0
    if num >= 1.0:
        return 1.0
    return round(num, 4)


def _percent_to_ratio(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num):
        return 0.0
    return _clamp_ratio(num / 100.0)


def build_home_gauges(snapshot: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """홈 탭 얇은 자개/시안 글로우 게이지 4개(CPU · RAM · VRAM · GPU)의 순수 뷰 모델."""
    snap: Mapping[str, Any] = snapshot if isinstance(snapshot, Mapping) else {}
    stats = snap.get("stats") if isinstance(snap.get("stats"), Mapping) else {}

    cpu = stats.get("cpu_percent")
    cpu_ratio = _percent_to_ratio(cpu)
    cpu_text = _fmt_num(cpu, 0, "%") if isinstance(cpu, (int, float)) and not isinstance(cpu, bool) else "—"

    ram_used = stats.get("ram_used_gb")
    ram_total = stats.get("ram_total_gb")
    ram_pct = stats.get("ram_percent")
    if isinstance(ram_used, (int, float)) and isinstance(ram_total, (int, float)) and not isinstance(ram_used, bool):
        ram_text = f"{float(ram_used):.1f} / {float(ram_total):.1f} GB"
        if isinstance(ram_pct, (int, float)) and not isinstance(ram_pct, bool):
            ram_ratio = _percent_to_ratio(ram_pct)
            ram_text += f" ({float(ram_pct):.0f}%)"
        elif float(ram_total) > 0:
            ram_ratio = _clamp_ratio(float(ram_used) / float(ram_total))
        else:
            ram_ratio = 0.0
    else:
        ram_text = "—"
        ram_ratio = 0.0

    gpu = stats.get("gpu") if isinstance(stats.get("gpu"), Mapping) else None
    if gpu is not None:
        gpu_name = str(gpu.get("name") or "GPU")
        gpu_text = gpu_name
        vram_total = gpu.get("vram_total_mb")
        vram_used = gpu.get("vram_used_mb")
        if isinstance(vram_total, (int, float)) and isinstance(vram_used, (int, float)) and float(vram_total) > 0:
            vram_ratio = _clamp_ratio(float(vram_used) / float(vram_total))
            vram_text = f"{float(vram_used) / 1024:.1f} / {float(vram_total) / 1024:.1f} GB"
        else:
            vram_ratio = 0.0
            vram_text = "—"
    else:
        gpu_name = "—"
        gpu_text = "—"
        vram_ratio = 0.0
        vram_text = "—"

    return [
        {"key": "CPU", "label": "CPU", "value_text": cpu_text, "ratio": cpu_ratio, "detail": ""},
        {"key": "RAM", "label": "RAM", "value_text": ram_text, "ratio": ram_ratio, "detail": ""},
        {"key": "VRAM", "label": "VRAM", "value_text": vram_text, "ratio": vram_ratio, "detail": ""},
        {"key": "GPU", "label": "GPU", "value_text": gpu_text, "ratio": vram_ratio, "detail": gpu_name},
    ]


def build_status_chips(snapshot: Mapping[str, Any] | None) -> list[tuple[str, str, str]]:
    """홈 탭 핵심 상태 칩: (key, 라벨, 값) — Ollama 모델 · 호출어 · Voice ID · Pilot · Browser."""
    snap: Mapping[str, Any] = snapshot if isinstance(snapshot, Mapping) else {}
    rows = dict(build_panel_rows(snap))
    model_val = rows.get("Ollama 모델", "—")
    wake_val = rows.get("호출어", "—")
    voice_val = rows.get("Voice ID", "—")
    pilot_val = rows.get("Pilot", "—")

    browser_val = "—"
    browser = snap.get("browser") if isinstance(snap.get("browser"), Mapping) else None
    if browser is not None:
        configured = str(browser.get("configured_backend") or "").strip().lower()
        active = str(browser.get("active_backend") or "").strip().lower()
        if configured and active and configured != active:
            browser_val = f"{configured} → {active}"
        elif active:
            browser_val = active
        elif configured:
            browser_val = configured
        elif browser.get("ok") is False:
            browser_val = "OFF"
    if browser_val == "—":
        root_backend = str(snap.get("browser_backend") or "").strip().lower()
        if root_backend:
            browser_val = root_backend
    return [
        ("ollama", "Ollama 모델", model_val),
        ("wake", "호출어", wake_val),
        ("voice_id", "Voice ID", voice_val),
        ("pilot", "Pilot", pilot_val),
        ("browser", "Browser", browser_val),
    ]


def build_discord_proxy_view(snapshot: Mapping[str, Any] | None) -> dict[str, Any]:
    """홈 탭 디코 대리 모드 표시용 뷰 모델(v1.20.0: 부르는 이름·자리비움 안내 포함)."""
    snap: Mapping[str, Any] = snapshot if isinstance(snapshot, Mapping) else {}
    dp = snap.get("discord_proxy") if isinstance(snap.get("discord_proxy"), Mapping) else {}
    enabled = bool(dp.get("enabled", False))
    state = str(dp.get("state") or ("listening" if enabled else "off")).strip().lower()
    labels = {"off": "꺼짐", "idle": "대기", "listening": "흘려듣기", "responding": "응답 중", "device_missing": "장치 미설치"}
    state_label = str(dp.get("state_label") or labels.get(state, state)).strip() or labels.get(state, state)
    hint = str(dp.get("hint") or "").strip()
    speak_device = str(dp.get("speak_device") or "").strip()
    listen_device = str(dp.get("listen_device") or "").strip()
    owner_names = [str(n) for n in (dp.get("owner_nicknames") or []) if str(n).strip()]
    away_mode = bool(dp.get("away_mode", True))
    if enabled and not hint and speak_device:
        hint = f"송출: {speak_device}" + (f" · 듣기: {listen_device}" if listen_device else "")
    extra = []
    if owner_names:
        extra.append("부르는 이름 " + "·".join(owner_names))
    extra.append("자리비움 안내 " + ("ON" if away_mode else "OFF"))
    if hint:
        hint = hint + "\n" + " · ".join(extra)
    else:
        hint = " · ".join(extra)
    return {
        "enabled": enabled,
        "state": state,
        "state_label": state_label,
        "hint": hint,
        "toggle_text": "디코 대리 모드 ON" if enabled else "디코 대리 모드 OFF",
        "speak_device": speak_device,
        "listen_device": listen_device,
        "device_missing": state == "device_missing",
        "blocked_count": int(dp.get("blocked_count", 0) or 0),
        "reply_count": int(dp.get("reply_count", 0) or 0),
        "away_count": int(dp.get("away_count", 0) or 0),
        "owner_nicknames": owner_names,
        "away_mode": away_mode,
        "away_reply": str(dp.get("away_reply") or ""),
        "owner_wake_enabled": bool(dp.get("owner_wake_enabled", True)),
    }


def is_virtual_mic_device_name(name: Any) -> bool:
    """Voicemod·VB-Cable 등 가상 마이크/루프백 이름 패턴(순수 함수)."""
    compact = "".join(str(name or "").lower().split())
    if not compact:
        return False
    return any("".join(p.lower().split()) in compact for p in _VIRTUAL_MIC_PATTERNS)


def is_loopback_mic_name(name: Any) -> bool:
    compact = "".join(str(name or "").lower().split())
    if not compact:
        return False
    return any("".join(p.lower().split()) in compact for p in _LOOPBACK_PATTERNS)


def normalize_mic_devices(devices: Any) -> list[dict[str, Any]]:
    """장치 목록(dict 또는 AudioInputDevice)을 `{name, is_virtual, is_loopback}` 목록으로 정규화."""
    out: list[dict[str, Any]] = []
    if not isinstance(devices, (list, tuple)):
        return out
    for dev in devices:
        if isinstance(dev, Mapping):
            name = str(dev.get("name") or dev.get("label") or "").strip()
            is_virtual = bool(dev.get("is_virtual", False))
            is_loop = bool(dev.get("is_loopback", False))
        else:
            name = str(getattr(dev, "name", "") or "").strip()
            is_virtual = bool(getattr(dev, "is_virtual", False))
            is_loop = bool(getattr(dev, "is_loopback", False))
        if not name:
            continue
        out.append(
            {
                "name": name,
                "is_virtual": bool(is_virtual or is_virtual_mic_device_name(name)),
                "is_loopback": bool(is_loop or is_loopback_mic_name(name)),
            }
        )
    return out


def choose_model_for_param(models: Sequence[Any] | None, param: str, default: str = "") -> str:
    """설치된 모델 목록에서 `7b`·`14b` 같은 파라미터 크기에 맞는 모델명을 고른다."""
    target = str(param or "").strip().lower()
    if not target:
        return default
    names: list[str] = []
    for m in models or []:
        if isinstance(m, Mapping):
            name = str(m.get("name") or m.get("model") or "").strip()
        else:
            name = str(m or "").strip()
        if name:
            names.append(name)
    for name in names:
        if format_model_short_label(name).lower() == target:
            return name
    return default or f"qwen2.5:{target}"


def safe_tone(tone: Any) -> str:
    text = str(tone or "").strip().lower()
    return text if text in PERSONA_TONES else "default"


def lobby_reaction(hitzone: Any, tone: Any = "default") -> dict[str, str]:
    """건전한 로비 히트존 반응(상태 전환 + 분위기 프리셋 대사). 알 수 없는 값은 안전하게 기본값."""
    zone = str(hitzone or "").strip().lower()
    if zone not in LOBBY_HITZONES:
        zone = "head_pat"
    t = safe_tone(tone)
    return {
        "hitzone": zone,
        "state": LOBBY_HITZONE_STATES.get(zone, "happy"),
        "tone": t,
        "line": LOBBY_REACTIONS[t][zone],
    }


def resolve_lobby_hit(x: Any, y: Any, width: Any, height: Any) -> str | None:
    """전신 로비 초상 안 클릭 좌표(px)를 건전한 히트존 id로 바꾼다(밖이면 None)."""
    try:
        w = float(width)
        h = float(height)
        px = float(x)
        py = float(y)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (w, h, px, py)) or w <= 0 or h <= 0:
        return None
    if px < 0 or py < 0 or px > w or py > h:
        return None
    u = px / w
    v = py / h
    # 손(아래 오른쪽 모서리) → 머리(위) → 볼(가운데) → 어깨(나머지)
    if u >= 0.68 and v >= 0.70:
        return "wave"
    if v <= 0.42:
        return "head_pat"
    if v <= 0.68 and 0.22 <= u <= 0.78:
        return "cheek_poke"
    return "shoulder_tap"


def normalize_result(res: Any) -> dict[str, Any]:
    """액션 콜백 반환값(dict/튜플/문자열/None)을 `{ok, message, ...}` dict로 맞춘다."""
    if isinstance(res, Mapping):
        out = dict(res)
        out.setdefault("ok", True)
        out.setdefault("message", str(out.get("msg") or ""))
        return out
    if isinstance(res, tuple) and len(res) >= 2 and isinstance(res[0], bool):
        return {"ok": bool(res[0]), "message": str(res[1])}
    if isinstance(res, str):
        return {"ok": True, "message": res}
    if res is None:
        return {"ok": True, "message": ""}
    return {"ok": True, "message": str(res)}


def resolve_hud_avatar_path(
    base_dir: str | Path | None = None,
    avatar_path: str = "",
) -> Path | None:
    """HUD 초상 이미지 경로: 사용자 지정(avatar_path) → base_dir/assets → 패키지 assets → _MEIPASS."""
    candidates: list[Path] = []
    custom = str(avatar_path or "").strip()
    if custom:
        raw = Path(custom).expanduser()
        if not raw.is_absolute() and base_dir is not None:
            candidates.append(Path(base_dir).expanduser().joinpath(raw))
        candidates.append(raw)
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


def format_approval_summary(item: Any) -> tuple[str, str]:
    """승인 대기 항목(dict) → (action_id, 한 줄 요약)."""
    if not isinstance(item, Mapping):
        return "", str(item or "").strip()[:120]
    action_id = str(item.get("action_id") or item.get("id") or item.get("approval_id") or "").strip()
    summary = str(
        item.get("summary")
        or item.get("title")
        or item.get("description")
        or item.get("action")
        or item.get("tool")
        or "(요약 없음)"
    ).strip()
    tool = str(item.get("tool") or item.get("kind_label") or item.get("kind") or "").strip()
    kind = str(item.get("risk_level") or item.get("risk") or "").strip()
    extra = " · ".join(x for x in (tool, kind) if x)
    if extra and extra not in summary:
        summary = f"{summary} [{extra}]"
    return action_id, summary[:160]

def build_hud_stylesheet() -> str:
    return """
    QWidget#hudRoot {
        background-color: transparent;
        color: #E5E7EB;
        font-family: "Malgun Gothic", "Segoe UI", "Noto Sans CJK KR", sans-serif;
    }
    QLabel#hudTitle {
        color: #C8F5F6;
        font-size: 15px;
        font-weight: bold;
        letter-spacing: 1px;
    }
    QLabel#hudSubTitle {
        color: #B692F6;
        font-size: 11px;
    }
    QLabel#hudBadge {
        color: #FDE68A;
        background-color: rgba(92, 225, 230, 30);
        border: 1px solid rgba(182, 146, 246, 120);
        border-radius: 9px;
        padding: 3px 10px;
        font-size: 12px;
        font-weight: bold;
    }
    QPushButton#railButton {
        color: #A9C7D6;
        background-color: rgba(10, 34, 46, 120);
        border: 1px solid rgba(92, 225, 230, 46);
        border-radius: 14px;
        padding: 10px 4px;
        font-size: 19px;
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
    QPushButton#hudButton {
        color: #DDF6FA;
        background-color: rgba(14, 44, 58, 150);
        border: 1px solid rgba(92, 225, 230, 90);
        border-radius: 11px;
        min-height: 14px;
        padding: 7px 12px;
        font-size: 12px;
        font-weight: bold;
    }
    QPushButton#hudButton:hover {
        border: 1px solid rgba(244, 168, 199, 190);
    }
    QPushButton#hudButton:checked {
        color: #071820;
        background-color: rgba(126, 231, 200, 220);
        border: 1px solid rgba(244, 255, 252, 220);
    }
    QPushButton#hudButton:disabled {
        color: #5E7584;
        border: 1px solid rgba(92, 225, 230, 30);
    }
    /* v1.19.6: ⁉ 마이크 수음 중지 토글 — 모든 탭·로비 모드에서 항상 보이는 버튼 */
    QPushButton#micToggle {
        color: #DDF6FA;
        background-color: rgba(14, 60, 56, 170);
        border: 1px solid rgba(126, 231, 200, 190);
        border-radius: 12px;
        min-height: 14px;
        padding: 5px 12px;
        font-size: 12px;
        font-weight: bold;
    }
    QPushButton#micToggle:hover {
        border: 1px solid rgba(244, 255, 252, 230);
        background-color: rgba(20, 76, 70, 200);
    }
    QPushButton#micToggle:checked {
        color: #2A0E12;
        background-color: rgba(248, 180, 120, 235);
        border: 1px solid rgba(255, 232, 200, 230);
    }
    QPushButton#dangerButton {
        color: #FFE4E6;
        background-color: rgba(190, 40, 66, 150);
        border: 1px solid rgba(244, 168, 199, 190);
        border-radius: 11px;
        padding: 8px 16px;
        font-size: 12px;
        font-weight: bold;
    }
    QPushButton#dangerButton:hover {
        background-color: rgba(225, 60, 90, 190);
    }
    QPushButton#discordToggle {
        color: #DDF6FA;
        background-color: rgba(14, 44, 58, 150);
        border: 1px solid rgba(92, 225, 230, 90);
        border-radius: 13px;
        padding: 8px 14px;
        font-size: 12px;
        font-weight: bold;
    }
    QPushButton#discordToggle:checked {
        color: #07161E;
        background-color: rgba(126, 231, 200, 225);
        border: 1px solid rgba(255, 255, 255, 220);
    }
    QFrame#hudPanel {
        background-color: rgba(9, 30, 42, 120);
        border: 1px solid rgba(92, 225, 230, 60);
        border-radius: 14px;
    }
    QFrame#discordPanel {
        background-color: rgba(20, 18, 48, 130);
        border: 1px solid rgba(182, 146, 246, 110);
        border-radius: 14px;
    }
    QLabel#panelTitle {
        color: #9EE8EE;
        font-size: 12px;
        font-weight: bold;
        letter-spacing: 0.5px;
    }
    QLabel#panelKey {
        color: #9BB7C7;
        font-size: 11px;
        font-weight: bold;
    }
    QLabel#panelValue {
        color: #E8F6FA;
        font-size: 12px;
    }
    QLabel#chipLabel {
        color: #E6F7FA;
        background-color: rgba(12, 40, 54, 150);
        border: 1px solid rgba(126, 231, 200, 70);
        border-radius: 10px;
        padding: 5px 9px;
        font-size: 11px;
    }
    QLabel#hintLabel {
        color: #9CB7C6;
        font-size: 11px;
    }
    QLabel#warnLabel {
        color: #FBE38E;
        font-size: 11px;
    }
    QLabel#hudFooter {
        color: #7E9EB0;
        font-size: 10px;
    }
    QLabel#statusLine {
        color: #B9F3E6;
        font-size: 11px;
    }
    QLabel#bubbleLabel {
        color: #F4FBFF;
        background-color: rgba(12, 34, 48, 185);
        border: 1px solid rgba(244, 168, 199, 170);
        border-radius: 16px;
        padding: 12px 18px;
        font-size: 14px;
    }
    QComboBox#hudCombo {
        color: #E6F7FA;
        background-color: rgba(12, 38, 52, 200);
        border: 1px solid rgba(92, 225, 230, 90);
        border-radius: 9px;
        padding: 4px 10px;
        font-size: 11px;
    }
    QComboBox#hudCombo QAbstractItemView {
        background-color: #0B2230;
        color: #E6F7FA;
        selection-background-color: #1E5A6B;
    }
    QSlider#hudSlider::groove:horizontal {
        height: 6px;
        background-color: rgba(5, 18, 26, 170);
        border: 1px solid rgba(92, 225, 230, 60);
        border-radius: 3px;
    }
    QSlider#hudSlider::sub-page:horizontal {
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #5CE1E6, stop:0.4 #B692F6, stop:0.72 #7EE7C8, stop:1 #F4A8C7);
        border-radius: 3px;
    }
    QSlider#hudSlider::handle:horizontal {
        width: 14px;
        height: 14px;
        margin: -5px 0;
        border-radius: 7px;
        background-color: #E8F6FA;
        border: 1px solid rgba(244, 168, 199, 220);
    }
    QSlider#hudSlider::handle:horizontal:hover {
        background-color: #FFFFFF;
        border: 1px solid rgba(126, 231, 200, 240);
    }
    /* v1.20.0: 설정 탭 스크롤 영역 — 배경 투명 + 슬림 나전 스크롤바 */
    QScrollArea#hudScroll {
        background-color: transparent;
        border: none;
    }
    QScrollArea#hudScroll > QWidget > QWidget,
    QScrollArea#hudScroll QWidget#qt_scrollarea_viewport,
    QWidget#settingsPage {
        background-color: transparent;
    }
    QScrollArea#hudScroll QScrollBar:vertical {
        background: transparent;
        width: 8px;
        margin: 2px 0 2px 0;
        border: none;
    }
    QScrollArea#hudScroll QScrollBar::handle:vertical {
        background-color: rgba(92, 225, 230, 110);
        border-radius: 4px;
        min-height: 24px;
    }
    QScrollArea#hudScroll QScrollBar::handle:vertical:hover {
        background-color: rgba(126, 231, 200, 190);
    }
    QScrollArea#hudScroll QScrollBar::add-line:vertical,
    QScrollArea#hudScroll QScrollBar::sub-line:vertical {
        height: 0px;
        background: none;
        border: none;
    }
    QScrollArea#hudScroll QScrollBar::add-page:vertical,
    QScrollArea#hudScroll QScrollBar::sub-page:vertical {
        background: transparent;
    }
    QLabel#logView {
        color: #BFE7EE;
        background-color: rgba(5, 18, 26, 150);
        border: 1px solid rgba(92, 225, 230, 46);
        border-radius: 10px;
        padding: 8px;
        font-family: "Consolas", "Noto Sans Mono CJK KR", monospace;
        font-size: 10px;
    }
    """


# ---------------------------------------------------------------------------
# create_hud_window — PySide6는 여기서만 지연 import
# ---------------------------------------------------------------------------


def create_hud_window(
    snapshot_provider: Callable[[], Mapping[str, Any]] | None = None,
    *,
    bridge: Any | None = None,
    refresh_ms: int = DEFAULT_REFRESH_MS,
    orb_size: int = DEFAULT_ORB_SIZE,
    parent: Any | None = None,
    on_emergency_stop: Callable[[], Any] | None = None,
    actions: Mapping[str, Callable[..., Any]] | None = None,
    avatar_path: str = "",
    base_dir: str | Path | None = None,
    persona_tone: str = "default",
    start_tab: str = "home",
) -> Any:
    """PySide6 나전칠기 홀로그램 통합 HUD 인스턴스를 만든다(지연 import)."""
    from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
    from PySide6.QtGui import (
        QBrush,
        QColor,
        QFont,
        QKeySequence,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QPixmap,
        QRadialGradient,
        QShortcut,
    )
    from PySide6.QtWidgets import (
        QButtonGroup,
        QComboBox,
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QSlider,
        QStackedWidget,
        QVBoxLayout,
        QWidget,
    )

    actions_map: dict[str, Callable[..., Any]] = dict(actions or {})
    avatar_file = resolve_hud_avatar_path(base_dir, avatar_path)

    def _najeon_gradient(x0: float, y0: float, x1: float, y1: float) -> Any:
        grad = QLinearGradient(x0, y0, x1, y1)
        for stop, color in zip(NAJEON_STOPS, NAJEON_COLORS):
            grad.setColorAt(stop, QColor(color))
        return grad

    def _draw_corner_motif(p: QPainter, cx: float, cy: float, size: float, sx: float, sy: float) -> None:
        """아자살/뇌문 느낌의 기하학 코너 브래킷(바깥 L + 안쪽 L + 작은 고리)."""

        def pt(dx: float, dy: float) -> QPointF:
            return QPointF(cx + sx * dx, cy + sy * dy)

        path = QPainterPath()
        path.moveTo(pt(6, size))
        path.lineTo(pt(6, 6))
        path.lineTo(pt(size, 6))
        p.drawPath(path)
        inner = QPainterPath()
        inner.moveTo(pt(15, size - 8))
        inner.lineTo(pt(15, 15))
        inner.lineTo(pt(size - 8, 15))
        p.drawPath(inner)
        hook = QPainterPath()
        hook.moveTo(pt(24, 34))
        hook.lineTo(pt(24, 24))
        hook.lineTo(pt(34, 24))
        hook.lineTo(pt(34, 34))
        hook.lineTo(pt(27, 34))
        p.drawPath(hook)

    def _draw_traditional_lattice(p: QPainter, w: float, h: float, brush: Any) -> None:
        """미세한 전통 창살 격자 결(은은한 나전 그라데이션)."""
        p.save()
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
        # 창살 교차점의 작은 마름모(전통 살결)
        p.setPen(QPen(brush, 1.0))
        x = step
        while x < w:
            y = step
            while y < h:
                d = 5.0
                p.drawLine(QPointF(x, y - d), QPointF(x + d, y))
                p.drawLine(QPointF(x + d, y), QPointF(x, y + d))
                p.drawLine(QPointF(x, y + d), QPointF(x - d, y))
                p.drawLine(QPointF(x - d, y), QPointF(x, y - d))
                y += step * 2.0
            x += step * 2.0
        p.restore()

    class _PortraitSlot(QWidget):
        """공식 은발 한복 아키 초상 + 상태별 홀로 링 (홈: 클릭 → 로비 / 로비: 히트존)."""

        clicked = Signal(int, int)

        def __init__(self, pixmap: Any, size: int, *, caption: bool = False) -> None:
            super().__init__()
            self.setObjectName("appearanceSlot")
            self.setFixedSize(int(size), int(size))
            self.setAutoFillBackground(False)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.slot_background = APPEARANCE_SLOT_BG
            self._pixmap = pixmap if pixmap is not None else QPixmap()
            self._base = "idle"
            self._emotion = DEFAULT_EMOTION
            self._rms = 0.0
            self._phase = 0.0
            self._lobby_mode = False
            self._lobby_state = "idle"
            self._show_caption = bool(caption)
            self._timer = QTimer(self)
            self._timer.setInterval(40)
            self._timer.timeout.connect(self._tick)

        # -- 상태 API (v1.4.0 계약) -----------------------------------------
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

        def has_avatar_pixmap(self) -> bool:
            return bool(self._pixmap is not None and not self._pixmap.isNull())

        def set_avatar_pixmap(self, pixmap: Any) -> bool:
            self._pixmap = pixmap if pixmap is not None else QPixmap()
            self.update()
            return self.has_avatar_pixmap()

        def set_lobby_mode(self, enabled: bool) -> None:
            self._lobby_mode = bool(enabled)
            if not enabled:
                self._lobby_state = "idle"
            self.update()

        def set_lobby_state(self, state: Any) -> None:
            key = str(state or "idle").strip().lower()
            if key not in LOBBY_STATE_EMOTION:
                key = "idle"
            self._lobby_state = key
            self.update()

        def lobby_state(self) -> str:
            return self._lobby_state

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
                return 0.45 + 0.35 * abs(math.sin(self._phase * 1.7))
            return self._rms

        def _current_base_emotion(self) -> tuple[str, str]:
            if self._lobby_mode and self._lobby_state != "idle":
                return LOBBY_STATE_EMOTION[self._lobby_state]
            return self._base, self._emotion

        def mousePressEvent(self, event: Any) -> None:  # noqa: N802 - Qt 시그니처
            if event.button() == Qt.MouseButton.LeftButton:
                pos = event.position()
                self.clicked.emit(int(pos.x()), int(pos.y()))
                event.accept()
                return
            super().mousePressEvent(event)

        # -- 그리기 ---------------------------------------------------------
        def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt 시그니처
            del event
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            w = float(self.width())
            h = float(self.height())
            cx, cy = w / 2.0, h / 2.0
            r = min(w, h) / 2.0 - 9.0
            base, emotion = self._current_base_emotion()
            level = self._level()
            phase = self._phase
            halo = QColor(HALO_COLORS.get(base, HALO_COLORS["idle"]))
            emo_color = QColor(HUD_EMOTION_COLORS.get(emotion, HUD_EMOTION_COLORS["neutral"]))

            # 1) 상태별 홀로 글로우(아이스블루/앰버/민트)
            if base == "talking":
                breathe = 0.5 + 0.5 * math.sin(phase * 1.4)
                glow_ext = min(10.0, 5.0 + 2.4 * level + 1.0 * breathe)
                glow_alpha = int(min(235, 120 + 96 * level))
            elif base == "working":
                swirl = 0.5 + 0.5 * math.sin(phase * 1.1)
                glow_ext = min(10.0, 4.4 + 1.6 * swirl)
                glow_alpha = 110
            else:
                breathe = 0.5 + 0.5 * math.sin(phase * 0.7)
                glow_ext = 4.0 + 1.4 * breathe
                glow_alpha = int(58 + 32 * breathe)
            glow_r = r + glow_ext
            grad = QRadialGradient(QPointF(cx, cy), glow_r)
            ratio = r / glow_r if glow_r > 0 else 0.0
            g_on = QColor(halo)
            g_on.setAlpha(glow_alpha)
            grad.setColorAt(max(0.0, ratio - 0.08), g_on)
            grad.setColorAt(min(1.0, ratio + 0.02), QColor(halo.red(), halo.green(), halo.blue(), int(glow_alpha * 0.5)))
            grad.setColorAt(1.0, QColor(halo.red(), halo.green(), halo.blue(), 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

            # 2) 나전 무지개 얇은 후광 링(자개 테두리)
            p.setBrush(Qt.BrushStyle.NoBrush)
            najeon_pen = QPen(QBrush(_najeon_gradient(cx - r, cy - r, cx + r, cy + r)), 2.2)
            p.setPen(najeon_pen)
            p.drawEllipse(QPointF(cx, cy), r + 4.6, r + 4.6)

            # 3) 원형 마스크 공식 초상
            clip = QPainterPath()
            clip.addEllipse(QPointF(cx, cy), r, r)
            p.save()
            p.setClipPath(clip)
            if self.has_avatar_pixmap():
                zoom = 1.0
                if base == "talking":
                    zoom = 1.0 + 0.018 * level
                elif base == "idle":
                    zoom = 1.0 + 0.004 * (0.5 + 0.5 * math.sin(phase * 0.7))
                d = (r * 2.0) * zoom
                p.drawPixmap(
                    QRectF(cx - d / 2.0, cy - d / 2.0, d, d),
                    self._pixmap,
                    QRectF(self._pixmap.rect()),
                )
                shade = QLinearGradient(0.0, cy + r * 0.30, 0.0, cy + r)
                shade.setColorAt(0.0, QColor(6, 16, 26, 0))
                shade.setColorAt(1.0, QColor(6, 16, 26, 86))
                p.fillRect(QRectF(cx - r, cy, r * 2.0, r), shade)
            else:
                # 초상 파일이 없을 때: 옛 눈알 대신 나전빛 모노그램 폴백
                bg = QRadialGradient(QPointF(cx - r * 0.3, cy - r * 0.35), r * 1.8)
                bg.setColorAt(0.0, QColor("#22465A"))
                bg.setColorAt(1.0, QColor("#07161F"))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(bg)
                p.drawEllipse(QPointF(cx, cy), r, r)
                font = QFont("Segoe UI", 1)
                font.setPixelSize(max(28, int(r * 0.72)))
                font.setBold(True)
                p.setFont(font)
                p.setPen(QColor(halo).lighter(125))
                p.drawText(QRectF(cx - r, cy - r, r * 2.0, r * 2.0), Qt.AlignmentFlag.AlignCenter, NAME_MONOGRAM)
            p.restore()

            # 4) 초상 위 글래스 림 + 상태별 홀로 링
            p.setBrush(Qt.BrushStyle.NoBrush)
            rim = QPen(QColor(255, 255, 255, 52))
            rim.setWidthF(1.1)
            p.setPen(rim)
            p.drawEllipse(QPointF(cx, cy), r - 0.7, r - 0.7)
            if base == "talking":
                ring_col = QColor(halo)
                ring_col.setAlpha(240)
                pen = QPen(ring_col)
                pen.setWidthF(2.4 + 1.0 * level)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawEllipse(QPointF(cx, cy), r - 0.4, r - 0.4)
                for i in range(2):
                    frac = (phase * 0.22 + i * 0.5) % 1.0
                    rr = r + 0.4 + frac * 8.0
                    alpha = int(max(0, 168 * (1.0 - frac)))
                    rp = QPen(QColor(halo.red(), halo.green(), halo.blue(), alpha))
                    rp.setWidthF(1.9)
                    p.setPen(rp)
                    p.drawEllipse(QPointF(cx, cy), rr, rr)
            elif base == "working":
                soft = QPen(QColor(halo.red(), halo.green(), halo.blue(), 90))
                soft.setWidthF(1.8)
                p.setPen(soft)
                p.drawEllipse(QPointF(cx, cy), r - 0.3, r - 0.3)
                arc_pen = QPen(halo)
                arc_pen.setWidthF(2.8)
                arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(arc_pen)
                arc_rect = QRectF(cx - (r + 0.5), cy - (r + 0.5), (r + 0.5) * 2.0, (r + 0.5) * 2.0)
                start_deg = (phase * 95.0) % 360.0
                p.drawArc(arc_rect, int(start_deg * 16), int(110 * 16))
            else:
                breathe = 0.5 + 0.5 * math.sin(phase * 0.7)
                ring_alpha = int(126 + 74 * breathe)
                ring = QPen(QColor(halo.red(), halo.green(), halo.blue(), ring_alpha))
                ring.setWidthF(2.2)
                p.setPen(ring)
                p.drawEllipse(QPointF(cx, cy), r - 0.4 + 0.5 * breathe, r - 0.4 + 0.5 * breathe)

            # 5) 감정 포인트 호 (neutral 제외)
            if emotion != "neutral":
                emo_pen = QPen(QColor(emo_color.red(), emo_color.green(), emo_color.blue(), 230))
                emo_pen.setWidthF(3.0)
                emo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(emo_pen)
                accent_rect = QRectF(cx - (r + 1.6), cy - (r + 1.6), (r + 1.6) * 2.0, (r + 1.6) * 2.0)
                p.drawArc(accent_rect, int(240 * 16), int(60 * 16))

            if self._show_caption:
                p.setPen(QColor(160, 196, 212, 170))
                f = p.font()
                f.setPointSize(8)
                p.setFont(f)
                p.drawText(
                    QRectF(0, h - 18, w, 16),
                    int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                    "초상 클릭 → 전신 로비",
                )
            p.end()

    class _GaugeBar(QWidget):
        """얇은 자개/시안 글로우 게이지 바 한 줄."""

        def __init__(self, key: str) -> None:
            super().__init__()
            self.setObjectName(f"gauge{key}")
            # v1.18.1: 큰 게이지 바 축소 — 34→26px, 트랙 6→4px
            self.setFixedHeight(26)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self._key = key
            self._value_text = "—"
            self._ratio = 0.0
            self._detail = ""
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        def set_value(self, value_text: str, ratio: float, detail: str = "") -> None:
            self._value_text = str(value_text or "—")
            self._ratio = _clamp_ratio(ratio)
            self._detail = str(detail or "")
            self.update()

        def ratio(self) -> float:
            return self._ratio

        def value_text(self) -> str:
            return self._value_text

        def paintEvent(self, event: Any) -> None:  # noqa: N802
            del event
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w = float(self.width())
            h = float(self.height())
            # 라벨
            f = QFont("Malgun Gothic", 1)
            f.setPixelSize(10)
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor("#8FD9E2"))
            p.drawText(QRectF(0, 0, 46, 15), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), self._key)
            # 값
            f2 = QFont("Malgun Gothic", 1)
            f2.setPixelSize(10)
            p.setFont(f2)
            p.setPen(QColor("#E6F7FA"))
            value_rect = QRectF(48, 0, w - 48, 15)
            p.drawText(
                value_rect,
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                self._value_text[:44],
            )
            # 트랙 (얇은 4px)
            track = QRectF(0.0, 18.0, w, 4.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(18, 46, 60, 190))
            p.drawRoundedRect(track, 2.0, 2.0)
            # 자개 글로우 채움
            if self._ratio > 0.0:
                fill_w = max(5.0, w * self._ratio)
                fill = QRectF(0.0, 18.0, fill_w, 4.0)
                glow = QColor(92, 225, 230, 60)
                p.setBrush(glow)
                p.drawRoundedRect(QRectF(0.0, 16.8, fill_w, 6.4), 3.2, 3.2)
                p.setBrush(QBrush(_najeon_gradient(0.0, 0.0, w, 0.0)))
                p.drawRoundedRect(fill, 2.0, 2.0)
            p.end()

    class _HudBackgroundMixin:
        """딥 네이비-청록 옻칠 유리 + 나전 무지개 테두리 + 전통 문양/격자/스캔라인 배경."""

        def _paint_hud_background(self, widget: QWidget) -> None:
            p = QPainter(widget)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w = float(widget.width())
            h = float(widget.height())
            rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
            path = QPainterPath()
            path.addRoundedRect(rect, HUD_CORNER_RADIUS, HUD_CORNER_RADIUS)

            # 1) 딥 네이비-청록 옻칠 유리(alpha 74~78%)
            glass = QLinearGradient(0.0, 0.0, w * 0.35, h)
            for i, rgba in enumerate(HUD_GLASS_RGBA):
                glass.setColorAt(i / (len(HUD_GLASS_RGBA) - 1), QColor(*rgba))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glass)
            p.drawPath(path)

            p.save()
            p.setClipPath(path)

            # 2) 미세한 전통 창살 격자 결 (12% 투명도)
            p.setOpacity(NAJEON_LATTICE_ALPHA)
            _draw_traditional_lattice(p, w, h, QBrush(_najeon_gradient(0.0, 0.0, w, h)))
            p.setOpacity(1.0)

            # 3) 모서리 안쪽 나전빛 은은한 글로우(자개 반사)
            for gx, gy, gcolor in (
                (0.0, 0.0, NAJEON_COLORS[0]),
                (w, 0.0, NAJEON_COLORS[1]),
                (0.0, h, NAJEON_COLORS[2]),
                (w, h, NAJEON_COLORS[3]),
            ):
                blob = QRadialGradient(QPointF(gx, gy), 190.0)
                c0 = QColor(gcolor)
                c0.setAlpha(38)
                c1 = QColor(gcolor)
                c1.setAlpha(0)
                blob.setColorAt(0.0, c0)
                blob.setColorAt(1.0, c1)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(blob)
                p.drawEllipse(QPointF(gx, gy), 190.0, 190.0)

            # 4) 아자살/뇌문 기하학 코너 브래킷 (16% 투명도)
            p.setOpacity(NAJEON_MOTIF_ALPHA)
            p.setBrush(Qt.BrushStyle.NoBrush)
            motif_pen = QPen(QBrush(_najeon_gradient(0.0, 0.0, w, h)), 1.6)
            motif_pen.setCapStyle(Qt.PenCapStyle.SquareCap)
            p.setPen(motif_pen)
            corner_size = 46.0
            _draw_corner_motif(p, 14.0, 14.0, corner_size, 1.0, 1.0)
            _draw_corner_motif(p, w - 14.0, 14.0, corner_size, -1.0, 1.0)
            _draw_corner_motif(p, 14.0, h - 14.0, corner_size, 1.0, -1.0)
            _draw_corner_motif(p, w - 14.0, h - 14.0, corner_size, -1.0, -1.0)
            # 위쪽 가운데 작은 마름모 문장
            mid_x = w / 2.0
            p.drawLine(QPointF(mid_x - 26.0, 12.0), QPointF(mid_x, 20.0))
            p.drawLine(QPointF(mid_x, 20.0), QPointF(mid_x + 26.0, 12.0))
            p.drawLine(QPointF(mid_x - 12.0, 14.0), QPointF(mid_x, 18.0))
            p.drawLine(QPointF(mid_x, 18.0), QPointF(mid_x + 12.0, 14.0))
            p.setOpacity(1.0)

            # 5) 얇은 홀로그램 스캔라인
            p.setOpacity(NAJEON_SCANLINE_ALPHA)
            scan_pen = QPen(QColor(190, 245, 250), 1.0)
            p.setPen(scan_pen)
            y = 2.0
            while y < h:
                p.drawLine(QPointF(0.0, y), QPointF(w, y))
                y += 4.0
            p.setOpacity(1.0)

            # 6) 유리 상단 하이라이트
            sheen = QLinearGradient(0.0, 0.0, 0.0, h * 0.30)
            sheen.setColorAt(0.0, QColor(210, 248, 255, 30))
            sheen.setColorAt(1.0, QColor(210, 248, 255, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(sheen)
            p.drawRect(QRectF(0.0, 0.0, w, h * 0.30))
            p.restore()

            # 7) 나전 무지개 그라데이션 테두리 + 안쪽 얇은 선
            p.setBrush(Qt.BrushStyle.NoBrush)
            border = QPen(QBrush(_najeon_gradient(0.0, 0.0, w, h)), HUD_BORDER_WIDTH)
            p.setPen(border)
            p.drawPath(path)
            inner_path = QPainterPath()
            inner_rect = rect.adjusted(3.5, 3.5, -3.5, -3.5)
            inner_path.addRoundedRect(inner_rect, HUD_CORNER_RADIUS - 3.0, HUD_CORNER_RADIUS - 3.0)
            p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
            p.drawPath(inner_path)
            p.end()

    class HudWindow(_HudBackgroundMixin, QWidget):
        """나전칠기 홀로그램 통합 HUD (보이스 전용 — 텍스트 입력·대화창 없음)."""

        snapshot_ready = Signal(object)
        visibility_changed = Signal(bool)
        action_done = Signal(str, object)
        lobby_changed = Signal(bool)

        def __init__(self) -> None:
            super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
            self.setObjectName("hudRoot")
            self.setWindowTitle("아키 HUD 상태창")
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            self.setStyleSheet(build_hud_stylesheet())
            self.setMinimumSize(720, 480)
            self.resize(DEFAULT_WINDOW_WIDTH, DEFAULT_WINDOW_HEIGHT)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

            self._provider = snapshot_provider
            self._refresh_ms = max(250, int(refresh_ms or DEFAULT_REFRESH_MS))
            self._actions = actions_map
            self._closed = False
            self._inflight = False
            self._inflight_lock = threading.Lock()
            self._on_emergency_stop = on_emergency_stop
            self.last_snapshot: dict[str, Any] = {}
            self.appearance_state: dict[str, Any] = build_state_message()
            self._syncing = False
            self._drag_offset: Any = None
            self.current_tab = safe_tab = start_tab if start_tab in TAB_IDS else "home"
            self.lobby_active = False
            self.persona_tone = safe_tone(persona_tone)
            self.lobby_state = "idle"
            self.last_lobby_action: dict[str, str] = {}
            self.lobby_action_count = 0
            self.last_update_result: dict[str, Any] = {}
            self.last_action_name = ""
            self.last_action_result: dict[str, Any] = {}
            self._lobby_token = 0
            self._approval_signature: tuple[Any, ...] = ()
            self.approval_buttons: list[tuple[str, Any, Any]] = []
            self._normal_size = QSize(DEFAULT_WINDOW_WIDTH, DEFAULT_WINDOW_HEIGHT)
            self._version_text = ""
            self._mic_devices: list[dict[str, Any]] = []
            self._discord_view: dict[str, Any] = build_discord_proxy_view({})
            self._discord_local_enabled = False
            self._discord_devices_loaded = False
            self._pending_updates: list[Callable[[], None]] = []
            self.mic_muted = False

            # -- 공식 아키 초상 QPixmap -----------------------------------------
            portrait_pixmap = QPixmap(str(avatar_file)) if avatar_file is not None else QPixmap()
            if not portrait_pixmap.isNull():
                portrait_pixmap = portrait_pixmap.scaled(
                    QSize(512, 512),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
            self._portrait_pixmap = portrait_pixmap
            self.has_avatar_pixmap = bool(not portrait_pixmap.isNull())
            self.avatar_file = str(avatar_file) if avatar_file is not None else ""

            # =================================================================
            # 루트 레이아웃: [왼쪽 사이드 레일] [본문(헤더 + 스택 + 푸터)]
            # =================================================================
            root = QHBoxLayout(self)
            root.setContentsMargins(16, 16, 16, 14)
            root.setSpacing(12)

            # --- 왼쪽 구석 사이드 레일(5개 탭) --------------------------------
            self.side_rail = QWidget()
            self.side_rail.setObjectName("sideRail")
            rail_lay = QVBoxLayout(self.side_rail)
            rail_lay.setContentsMargins(0, 4, 0, 2)
            rail_lay.setSpacing(8)
            self.tab_group = QButtonGroup(self)
            self.tab_group.setExclusive(True)
            self.tab_buttons: dict[str, QPushButton] = {}
            self.tab_labels: dict[str, QLabel] = {}
            for tab_id, icon, label in HUD_TABS:
                btn = QPushButton(icon)
                btn.setObjectName("railButton")
                btn.setCheckable(True)
                btn.setToolTip(label)
                btn.setFixedSize(62, 48)
                btn.clicked.connect(lambda _checked=False, tid=tab_id: self.show_tab(tid))
                self.tab_group.addButton(btn)
                self.tab_buttons[tab_id] = btn
                rail_lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
                cap = QLabel(label)
                cap.setObjectName("railLabel")
                cap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                cap.setWordWrap(False)
                cap.setFixedWidth(66)
                rail_lay.addWidget(cap, 0, Qt.AlignmentFlag.AlignHCenter)
                self.tab_labels[tab_id] = cap
            rail_lay.addStretch(1)
            root.addWidget(self.side_rail, 0)

            # --- 본문 컬럼 -----------------------------------------------------
            self.main_column = QWidget()
            self.main_column.setObjectName("mainColumn")
            main_lay = QVBoxLayout(self.main_column)
            main_lay.setContentsMargins(0, 0, 0, 0)
            main_lay.setSpacing(8)

            # 헤더(드래그 영역 + 상태 배지 + − / ×)
            self.header_bar = QWidget()
            self.header_bar.setObjectName("headerBar")
            header = QHBoxLayout(self.header_bar)
            header.setContentsMargins(6, 0, 0, 0)
            header.setSpacing(8)
            self.title_label = QLabel("● AKI 나전 HUD")
            self.title_label.setObjectName("hudTitle")
            self.title_sub = QLabel("NAJEON HOLOGRAM")
            self.title_sub.setObjectName("hudSubTitle")
            self.state_badge = QLabel(build_state_badge_text("idle", DEFAULT_EMOTION))
            self.state_badge.setObjectName("hudBadge")
            header.addWidget(self.title_label)
            header.addWidget(self.title_sub)
            header.addSpacing(8)
            header.addWidget(self.state_badge)
            header.addSpacing(8)
            # v1.19.6 ⁉ 마이크 수음 중지 버튼 — 모든 탭에서 항상 보이고, 로비 모드에서도 상단에 그대로 남긴다.
            self.mic_button = QPushButton(MIC_BUTTON_ON_TEXT)
            self.mic_button.setObjectName("micToggle")
            self.mic_button.setCheckable(True)
            self.mic_button.setChecked(False)
            self.mic_button.setToolTip(MIC_BUTTON_ON_TOOLTIP)
            self.mic_button.clicked.connect(self._on_mic_toggle_clicked)
            header.addWidget(self.mic_button)
            header.addStretch(1)
            self.min_button = QPushButton("−")
            self.min_button.setObjectName("winButton")
            self.min_button.setToolTip("숨기기 (트레이에서 다시 열기)")
            # v1.18.1: showMinimized는 Windows DWM이 좌상단 잔상을 남겨서 → OS 최소화 대신 hide()
            self.min_button.clicked.connect(self.hide_to_tray)
            self.close_button = QPushButton("×")
            self.close_button.setObjectName("winButton")
            self.close_button.setToolTip("HUD 닫기")
            self.close_button.clicked.connect(self.close)
            header.addWidget(self.min_button)
            header.addWidget(self.close_button)
            main_lay.addWidget(self.header_bar, 0)

            # 페이지 스택 (5 탭 + 로비)
            self.stack = QStackedWidget()
            self.stack.setObjectName("pageStack")
            self.tab_pages: dict[str, QWidget] = {}
            self._page_index: dict[str, int] = {}

            # 공통 값 라벨(v1.4.0 계약: value_labels["CPU"] 등) — 숨김 유지
            self.value_labels: dict[str, QLabel] = {}
            for key in PANEL_LABELS:
                lbl = QLabel("—")
                lbl.setObjectName("panelValue")
                lbl.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
                lbl.hide()
                self.value_labels[key] = lbl

            home_page = self._build_home_page()
            voice_page = self._build_voice_page()
            settings_page = self._build_settings_page()
            update_page = self._build_update_page()
            logs_page = self._build_logs_page()
            lobby_page = self._build_lobby_page()

            for tid, page in (
                ("home", home_page),
                ("voice", voice_page),
                ("settings", settings_page),
                ("update", update_page),
                ("logs", logs_page),
            ):
                self.tab_pages[tid] = page
                self._page_index[tid] = self.stack.addWidget(page)
            self.lobby_page = lobby_page
            self.lobby_page_index = self.stack.addWidget(lobby_page)
            main_lay.addWidget(self.stack, 1)

            # 하단 바
            self.footer_bar = QWidget()
            self.footer_bar.setObjectName("footerBar")
            footer_row = QHBoxLayout(self.footer_bar)
            footer_row.setContentsMargins(6, 0, 0, 0)
            footer_row.setSpacing(8)
            self.footer_label = QLabel("음성 호출 상태: 확인 중 · HANDS-FREE · 보이스 전용")
            self.footer_label.setObjectName("hudFooter")
            self.status_line_label = QLabel("")
            self.status_line_label.setObjectName("statusLine")
            footer_row.addWidget(self.footer_label)
            footer_row.addStretch(1)
            footer_row.addWidget(self.status_line_label)
            main_lay.addWidget(self.footer_bar, 0)

            root.addWidget(self.main_column, 1)

            # 탭 초기 상태
            self.show_tab(self.current_tab)

            # Esc → 로비 복귀 (위젯/자식 어디에 포커스가 있어도)
            self._esc_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
            self._esc_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self._esc_shortcut.activated.connect(self.handle_escape)

            self._refresh_timer = QTimer(self)
            self._refresh_timer.setInterval(self._refresh_ms)
            self._refresh_timer.timeout.connect(self.request_snapshot)
            self.snapshot_ready.connect(self._on_snapshot_received)
            self.action_done.connect(self._on_action_done)

            self._unsubscribe = None
            if bridge is not None and hasattr(bridge, "subscribe"):
                self._unsubscribe = bridge.subscribe(self.apply_appearance_state)
                last = getattr(bridge, "last_state", None)
                if isinstance(last, Mapping):
                    self.apply_appearance_state(dict(last))

        # =====================================================================
        # 페이지 구성
        # =====================================================================
        def _panel_frame(self, object_name: str = "hudPanel") -> Any:
            frame = QFrame()
            frame.setObjectName(object_name)
            return frame

        def _build_home_page(self) -> Any:
            page = QWidget()
            page.setObjectName("homePage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)

            hero = QHBoxLayout()
            hero.setSpacing(14)
            portrait_col = QVBoxLayout()
            portrait_col.setSpacing(2)
            self.appearance_slot = _PortraitSlot(self._portrait_pixmap, HUD_PORTRAIT_SIZE, caption=False)
            self.appearance_slot.clicked.connect(self._on_home_portrait_clicked)
            portrait_col.addWidget(self.appearance_slot, 0, Qt.AlignmentFlag.AlignHCenter)
            self.portrait_caption = QLabel("초상 클릭 → 전신 상호작용 로비")
            self.portrait_caption.setObjectName("hintLabel")
            self.portrait_caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            portrait_col.addWidget(self.portrait_caption, 0, Qt.AlignmentFlag.AlignHCenter)
            hero.addLayout(portrait_col, 0)

            gauge_col = QVBoxLayout()
            gauge_col.setSpacing(4)
            panel = self._panel_frame()
            panel_lay = QVBoxLayout(panel)
            panel_lay.setContentsMargins(14, 10, 14, 10)
            panel_lay.setSpacing(2)
            panel_title = QLabel("PC 상태 · 나전 게이지")
            panel_title.setObjectName("panelTitle")
            panel_lay.addWidget(panel_title)
            self.gauges: dict[str, _GaugeBar] = {}
            for key in ("CPU", "RAM", "VRAM", "GPU"):
                bar = _GaugeBar(key)
                self.gauges[key] = bar
                panel_lay.addWidget(bar)
            gauge_col.addWidget(panel)
            hero.addLayout(gauge_col, 1)
            lay.addLayout(hero)

            # 핵심 상태 칩 5개
            chip_row = QHBoxLayout()
            chip_row.setSpacing(6)
            self.chip_labels: dict[str, QLabel] = {}
            for key, label in (
                ("ollama", "Ollama 모델"),
                ("wake", "호출어"),
                ("voice_id", "Voice ID"),
                ("pilot", "Pilot"),
                ("browser", "Browser"),
            ):
                chip = QLabel(f"{label}\n—")
                chip.setObjectName("chipLabel")
                chip.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                chip.setWordWrap(False)
                chip.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                self.chip_labels[key] = chip
                chip_row.addWidget(chip, 1)
            lay.addLayout(chip_row)

            # 디코 대리 모드 패널
            discord_panel = self._panel_frame("discordPanel")
            dp_lay = QVBoxLayout(discord_panel)
            dp_lay.setContentsMargins(14, 10, 14, 10)
            dp_lay.setSpacing(6)
            dp_top = QHBoxLayout()
            dp_top.setSpacing(8)
            dp_title = QLabel("🎧 디코 대리 모드")
            dp_title.setObjectName("panelTitle")
            self.discord_state_label = QLabel("상태: 꺼짐")
            self.discord_state_label.setObjectName("panelValue")
            self.discord_toggle = QPushButton("디코 대리 모드 OFF")
            self.discord_toggle.setObjectName("discordToggle")
            self.discord_toggle.setCheckable(True)
            self.discord_toggle.setChecked(False)
            self.discord_toggle.setToolTip(
                "디스코드 API·계정 토큰은 전혀 건드리지 않고, 오디오 입출력(루프백 듣기 + VB-Cable 송출)만 연결해요. "
                "'아키야' 호출어가 들릴 때만 대화 전용 샌드박스로 응답해요."
            )
            self.discord_toggle.clicked.connect(self._on_discord_toggle_clicked)
            # v1.20.0: 부르는 이름(닉네임)·자리비움 안내를 직접 설정하는 창을 연다.
            self.discord_settings_button = QPushButton("⚙ 세부 설정")
            self.discord_settings_button.setObjectName("hudButton")
            self.discord_settings_button.setToolTip(
                "디코 대리 모드 세부 설정 — 하연님을 부르는 이름(서버 닉네임)을 직접 추가·삭제하고, "
                "자리비움 안내 문구와 연속 대화 시간을 바꿀 수 있어요."
            )
            self.discord_settings_button.clicked.connect(self._on_discord_settings_clicked)
            dp_top.addWidget(dp_title)
            dp_top.addWidget(self.discord_state_label)
            dp_top.addStretch(1)
            dp_top.addWidget(self.discord_settings_button)
            dp_top.addWidget(self.discord_toggle)
            dp_lay.addLayout(dp_top)

            dp_dev_row = QHBoxLayout()
            dp_dev_row.setSpacing(8)
            lbl_listen = QLabel("듣기(디코 소리·루프백)")
            lbl_listen.setObjectName("panelKey")
            self.discord_listen_combo = QComboBox()
            self.discord_listen_combo.setObjectName("hudCombo")
            self.discord_listen_combo.setMinimumWidth(190)
            self.discord_listen_combo.addItem("자동 (스테레오 믹스)", "")
            self.discord_listen_combo.currentIndexChanged.connect(self._on_discord_device_changed)
            lbl_speak = QLabel("송출(VB-Cable)")
            lbl_speak.setObjectName("panelKey")
            self.discord_speak_combo = QComboBox()
            self.discord_speak_combo.setObjectName("hudCombo")
            self.discord_speak_combo.setMinimumWidth(190)
            self.discord_speak_combo.addItem("자동 (CABLE Input)", "")
            self.discord_speak_combo.currentIndexChanged.connect(self._on_discord_device_changed)
            dp_dev_row.addWidget(lbl_listen)
            dp_dev_row.addWidget(self.discord_listen_combo, 1)
            dp_dev_row.addWidget(lbl_speak)
            dp_dev_row.addWidget(self.discord_speak_combo, 1)
            dp_lay.addLayout(dp_dev_row)

            self.discord_hint_label = QLabel(
                "기본 OFF · '아키야'는 수다·조회, '희연아'처럼 하연님 이름을 부르면 자리비움 안내로 답해요(⚙ 세부 설정)."
            )
            self.discord_hint_label.setObjectName("hintLabel")
            self.discord_hint_label.setWordWrap(True)
            dp_lay.addWidget(self.discord_hint_label)
            lay.addWidget(discord_panel)

            lay.addStretch(1)
            bottom_row = QHBoxLayout()
            bottom_row.addStretch(1)
            self.stop_button = QPushButton("🛑 긴급 정지")
            self.stop_button.setObjectName("dangerButton")
            self.stop_button.setToolTip("실행 중인 파일럿(Pilot) 화면 제어를 즉시 중단합니다 (Esc 두 번·마우스 40px 이동과 같은 정지)")
            self.stop_button.clicked.connect(self._on_stop_clicked)
            bottom_row.addWidget(self.stop_button)
            lay.addLayout(bottom_row)
            return page

        def _build_voice_page(self) -> Any:
            page = QWidget()
            page.setObjectName("voicePage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            title = QLabel("🎙️ 음성 · 마이크 · 호출어")
            title.setObjectName("hudTitle")
            lay.addWidget(title)

            head = self._panel_frame()
            hl = QVBoxLayout(head)
            hl.setContentsMargins(14, 12, 14, 12)
            hl.setSpacing(8)

            mic_row = QHBoxLayout()
            mic_row.setSpacing(8)
            mic_key = QLabel("마이크 장치")
            mic_key.setObjectName("panelKey")
            self.mic_combo = QComboBox()
            self.mic_combo.setObjectName("hudCombo")
            self.mic_combo.setMinimumWidth(320)
            self.mic_combo.addItem("시스템 기본 사용", "")
            self.mic_combo.currentIndexChanged.connect(self._on_mic_device_changed)
            self.btn_refresh_mic = QPushButton("🔄 장치 새로고침")
            self.btn_refresh_mic.setObjectName("hudButton")
            self.btn_refresh_mic.clicked.connect(self._on_refresh_mic_devices)
            mic_row.addWidget(mic_key)
            mic_row.addWidget(self.mic_combo, 1)
            mic_row.addWidget(self.btn_refresh_mic)
            hl.addLayout(mic_row)

            self.mic_warning_label = QLabel("")
            self.mic_warning_label.setObjectName("warnLabel")
            self.mic_warning_label.setWordWrap(True)
            hl.addWidget(self.mic_warning_label)

            self.wake_status_label = QLabel("호출어 상태: 확인 중")
            self.wake_status_label.setObjectName("panelValue")
            self.wake_status_label.setWordWrap(True)
            hl.addWidget(self.wake_status_label)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            self.btn_restart_wake = QPushButton("🔁 호출어 재시작")
            self.btn_restart_wake.setObjectName("hudButton")
            self.btn_restart_wake.clicked.connect(self._on_restart_wake_clicked)
            self.btn_voice_enroll = QPushButton("🎙️ 내 목소리 3문장 등록 열기")
            self.btn_voice_enroll.setObjectName("hudButton")
            self.btn_voice_enroll.clicked.connect(self._on_open_voice_enroll_clicked)
            btn_row.addWidget(self.btn_restart_wake)
            btn_row.addWidget(self.btn_voice_enroll)
            btn_row.addStretch(1)
            hl.addLayout(btn_row)
            lay.addWidget(head)

            note = QLabel(
                "가상 마이크(Voicemod·VB-Cable·스테레오 믹스 등)를 고르면 ⚠ 경고가 뜹니다 — 호출어용으로는 실제 마이크를 골라 주세요. "
                "Voice ID는 원본 음성을 저장하지 않고 특징 벡터만 저장합니다."
            )
            note.setObjectName("hintLabel")
            note.setWordWrap(True)
            lay.addWidget(note)
            lay.addStretch(1)
            return page

        def _build_settings_page(self) -> Any:
            # v1.20.0: 기본 창(860×600)에서도 버튼이 찌그러지지 않도록 설정 내용을 QScrollArea로 감싼다.
            # (v1.19.2에서 목소리 크기 패널이 추가되며 세로 요구 높이가 스택 가용 높이 511px를 넘었고,
            #  QPushButton#hudButton이 11px까지 압축돼 라벨이 그려지지 않던 문제)
            scroll = QScrollArea()
            scroll.setObjectName("hudScroll")
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            page = QWidget()
            page.setObjectName("settingsPage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 8, 0)
            lay.setSpacing(10)
            title = QLabel("⚙️ 설정 · 모델 · 분위기")
            title.setObjectName("hudTitle")
            lay.addWidget(title)

            # 1) Ollama 7b ↔ 14b
            model_panel = self._panel_frame()
            ml = QVBoxLayout(model_panel)
            ml.setContentsMargins(14, 10, 14, 10)
            ml.setSpacing(6)
            model_top = QHBoxLayout()
            mkey = QLabel("Ollama 모델 (7b ↔ 14b)")
            mkey.setObjectName("panelTitle")
            self.model_current_label = QLabel("현재: —")
            self.model_current_label.setObjectName("panelValue")
            model_top.addWidget(mkey)
            model_top.addStretch(1)
            model_top.addWidget(self.model_current_label)
            ml.addLayout(model_top)
            model_btns = QHBoxLayout()
            model_btns.setSpacing(8)
            self.model_buttons: dict[str, QPushButton] = {}
            for size_label in MODEL_SIZE_PRESETS:
                b = QPushButton(f"{size_label} 모델로 전환")
                b.setObjectName("hudButton")
                b.setCheckable(True)
                b.clicked.connect(lambda _checked=False, s=size_label: self._on_model_preset_clicked(s))
                self.model_buttons[size_label] = b
                model_btns.addWidget(b)
            model_btns.addStretch(1)
            ml.addLayout(model_btns)
            lay.addWidget(model_panel)

            # 1.5) v1.19.2: 🔊 아키 목소리 크기 슬라이더 (0%~150%, 5% 단위, 기본 100%)
            #      슬라이더를 움직이면 숫자 표시가 즉시 바뀌고, 300ms 디봐운스 또는 손을 떨 때(릴리스) 바로 저장·반영된다.
            voice_panel = self._panel_frame()
            vl = QVBoxLayout(voice_panel)
            vl.setContentsMargins(14, 10, 14, 10)
            vl.setSpacing(6)
            voice_top = QHBoxLayout()
            voice_top.setSpacing(8)
            vkey = QLabel("🔊 아키 목소리 크기")
            vkey.setObjectName("panelTitle")
            self.voice_volume_label = QLabel(f"{VOICE_VOLUME_DEFAULT_PCT}%")
            self.voice_volume_label.setObjectName("panelValue")
            self.voice_volume_label.setMinimumWidth(44)
            self.voice_volume_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            voice_top.addWidget(vkey)
            voice_top.addStretch(1)
            voice_top.addWidget(self.voice_volume_label)
            vl.addLayout(voice_top)
            self.voice_volume_slider = QSlider(Qt.Orientation.Horizontal)
            self.voice_volume_slider.setObjectName("hudSlider")
            self.voice_volume_slider.setRange(VOICE_VOLUME_MIN_PCT, VOICE_VOLUME_MAX_PCT)
            self.voice_volume_slider.setSingleStep(VOICE_VOLUME_STEP_PCT)
            self.voice_volume_slider.setPageStep(10)
            self.voice_volume_slider.setValue(VOICE_VOLUME_DEFAULT_PCT)
            self.voice_volume_slider.setToolTip("아키 목소리만 따로 조절합니다 — 0% 무음 · 100% 기본 · 150% 최대")
            self.voice_volume_slider.valueChanged.connect(self._on_voice_volume_changed)
            self.voice_volume_slider.sliderReleased.connect(self._on_voice_volume_released)
            vl.addWidget(self.voice_volume_slider)
            voice_hint = QLabel(
                "0% 무음 · 100% 기본 · 150% 최대 — 바꾸면 다음 아키 말부터 바로 반영·저장됩니다 (PC 전체 볼륨과 별개)."
            )
            voice_hint.setObjectName("hintLabel")
            voice_hint.setWordWrap(True)
            vl.addWidget(voice_hint)
            lay.addWidget(voice_panel)
            self._voice_volume_timer = QTimer(self)
            self._voice_volume_timer.setSingleShot(True)
            self._voice_volume_timer.setInterval(VOICE_VOLUME_SAVE_DEBOUNCE_MS)
            self._voice_volume_timer.timeout.connect(self._flush_voice_volume)

            # 2) 브라우저 백엔드
            br_panel = self._panel_frame()
            bl = QHBoxLayout(br_panel)
            bl.setContentsMargins(14, 10, 14, 10)
            bl.setSpacing(8)
            bkey = QLabel("브라우저 백엔드")
            bkey.setObjectName("panelTitle")
            self.browser_backend_combo = QComboBox()
            self.browser_backend_combo.setObjectName("hudCombo")
            self.browser_backend_combo.setMinimumWidth(130)
            for choice in BROWSER_BACKEND_CHOICES:
                self.browser_backend_combo.addItem(choice, choice)
            self.browser_backend_combo.currentIndexChanged.connect(self._on_browser_backend_changed)
            bl.addWidget(bkey)
            bl.addStretch(1)
            bl.addWidget(self.browser_backend_combo)
            lay.addWidget(br_panel)

            # 3) 위젯 위치 초기화 + 간결 모드
            misc_panel = self._panel_frame()
            pl = QVBoxLayout(misc_panel)
            pl.setContentsMargins(14, 10, 14, 10)
            pl.setSpacing(8)
            row1 = QHBoxLayout()
            row1.setSpacing(8)
            self.btn_reset_widget_pos = QPushButton("📍 위젯 위치 초기화 (화면 위 가운데)")
            self.btn_reset_widget_pos.setObjectName("hudButton")
            self.btn_reset_widget_pos.clicked.connect(self._on_reset_widget_position_clicked)
            self.btn_concise = QPushButton("간결 답변 모드 OFF")
            self.btn_concise.setObjectName("hudButton")
            self.btn_concise.setCheckable(True)
            self.btn_concise.clicked.connect(self._on_concise_toggled)
            row1.addWidget(self.btn_reset_widget_pos)
            row1.addWidget(self.btn_concise)
            row1.addStretch(1)
            pl.addLayout(row1)

            tone_key = QLabel("대화 분위기 프리셋")
            tone_key.setObjectName("panelTitle")
            pl.addWidget(tone_key)
            tone_row = QHBoxLayout()
            tone_row.setSpacing(8)
            self.tone_group = QButtonGroup(self)
            self.tone_group.setExclusive(True)
            self.tone_buttons: dict[str, QPushButton] = {}
            for tone in PERSONA_TONES:
                tb = QPushButton(PERSONA_TONE_LABELS_KO[tone])
                tb.setObjectName("hudButton")
                tb.setCheckable(True)
                tb.clicked.connect(lambda _checked=False, t=tone: self._on_tone_button_clicked(t))
                self.tone_group.addButton(tb)
                self.tone_buttons[tone] = tb
                tone_row.addWidget(tb)
            tone_row.addStretch(1)
            pl.addLayout(tone_row)
            self.tone_hint_label = QLabel(LOBBY_TONE_HINTS_KO[self.persona_tone])
            self.tone_hint_label.setObjectName("hintLabel")
            pl.addWidget(self.tone_hint_label)
            lay.addWidget(misc_panel)

            # 4) v1.14.0: Agent Factory (5단계 에이전트 생성 마법사 열기)
            factory_panel = self._panel_frame()
            fl = QHBoxLayout(factory_panel)
            fl.setContentsMargins(14, 10, 14, 10)
            fl.setSpacing(8)
            fkey = QLabel("🧩 에이전트 팩토리")
            fkey.setObjectName("panelTitle")
            fhint = QLabel("이름·호출어·성격·목소리·초상·테마 → 패키지 1개")
            fhint.setObjectName("hintLabel")
            # v1.20.0: 폰트 메트릭이 넓은 환경에서도 가로로 넘치지 않게 남는 폭만큼만 쓰고 줄어들 수 있도록 한다.
            fhint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.btn_factory = QPushButton("🧩 새 에이전트 만들기 (Factory)")
            self.btn_factory.setObjectName("hudButton")
            self.btn_factory.clicked.connect(self._on_open_factory_clicked)
            fl.addWidget(fkey)
            fl.addWidget(fhint, 1)
            fl.addWidget(self.btn_factory)
            lay.addWidget(factory_panel)

            # 5) v1.15.0: 폰 아키 나전칠기 리모컨(Tailscale + PWA) 주소·토큰 복사 및 안내(텍스트 입력칸 없음)
            remote_panel = self._panel_frame()
            rl = QVBoxLayout(remote_panel)
            rl.setContentsMargins(14, 10, 14, 10)
            rl.setSpacing(6)
            rtop = QHBoxLayout()
            rtop.setSpacing(8)
            rkey = QLabel("📱 폰 리모컨 (나전칠기 PWA)")
            rkey.setObjectName("panelTitle")
            self.remote_url_label = QLabel("주소: http://127.0.0.1:8765 (대기)")
            self.remote_url_label.setObjectName("panelValue")
            # v1.20.0: 긴 주소가 들어와도 가로 스크롤/잘림 없이 남는 폭에 맞춰 줄어들도록 한다.
            self.remote_url_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.btn_copy_remote = QPushButton("📋 주소·토큰 복사")
            self.btn_copy_remote.setObjectName("hudButton")
            self.btn_copy_remote.clicked.connect(self._on_copy_remote_clicked)
            rtop.addWidget(rkey)
            rtop.addWidget(self.remote_url_label, 1)
            rtop.addWidget(self.btn_copy_remote)
            rl.addLayout(rtop)
            self.remote_tailscale_label = QLabel(
                "Tailscale 안내: PC와 폰 모두 Tailscale을 설치·로그인한 뒤, PC의 Tailscale IP(100.x.y.z)와 페어링 토큰으로 접속해 홈 화면에 추가하세요."
            )
            self.remote_tailscale_label.setObjectName("hintLabel")
            self.remote_tailscale_label.setWordWrap(True)
            rl.addWidget(self.remote_tailscale_label)
            lay.addWidget(remote_panel)

            lay.addStretch(1)
            self._sync_tone_buttons()
            scroll.setWidget(page)
            self.settings_scroll = scroll
            self.settings_page = page
            return scroll

        def _build_update_page(self) -> Any:
            page = QWidget()
            page.setObjectName("updatePage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            title = QLabel("🔄 업데이트")
            title.setObjectName("hudTitle")
            lay.addWidget(title)

            panel = self._panel_frame()
            pl = QVBoxLayout(panel)
            pl.setContentsMargins(14, 12, 14, 12)
            pl.setSpacing(8)
            self.update_current_label = QLabel("현재 버전: v—")
            self.update_current_label.setObjectName("panelValue")
            self.update_release_label = QLabel("최신 릴리스 확인을 눌러 주세요.")
            self.update_release_label.setObjectName("panelValue")
            self.update_release_label.setWordWrap(True)
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            self.btn_check_update = QPushButton("🔎 최신 릴리스 확인")
            self.btn_check_update.setObjectName("hudButton")
            self.btn_check_update.clicked.connect(self._on_check_update_clicked)
            self.btn_perform_update = QPushButton("⚡ 원클릭 업데이트")
            self.btn_perform_update.setObjectName("hudButton")
            self.btn_perform_update.setEnabled(False)
            self.btn_perform_update.clicked.connect(self._on_perform_update_clicked)
            btn_row.addWidget(self.btn_check_update)
            btn_row.addWidget(self.btn_perform_update)
            btn_row.addStretch(1)
            self.update_changelog_title = QLabel("체인지로그 요약")
            self.update_changelog_title.setObjectName("panelTitle")
            self.update_changelog_label = QLabel("—")
            self.update_changelog_label.setObjectName("logView")
            self.update_changelog_label.setWordWrap(True)
            self.update_changelog_label.setMinimumHeight(120)
            self.update_changelog_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            pl.addWidget(self.update_current_label)
            pl.addWidget(self.update_release_label)
            pl.addLayout(btn_row)
            pl.addWidget(self.update_changelog_title)
            pl.addWidget(self.update_changelog_label, 1)
            lay.addWidget(panel, 1)
            return page

        def _build_logs_page(self) -> Any:
            page = QWidget()
            page.setObjectName("logsPage")
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            title = QLabel("📜 로그 · 승인 대기")
            title.setObjectName("hudTitle")
            lay.addWidget(title)

            self.approvals_panel = self._panel_frame()
            ap_lay = QVBoxLayout(self.approvals_panel)
            ap_lay.setContentsMargins(14, 10, 14, 10)
            ap_lay.setSpacing(6)
            self.approvals_count_label = QLabel("대기 중 승인: 0건")
            self.approvals_count_label.setObjectName("panelTitle")
            ap_lay.addWidget(self.approvals_count_label)
            self.approvals_list_container = QWidget()
            self.approvals_list_layout = QVBoxLayout(self.approvals_list_container)
            self.approvals_list_layout.setContentsMargins(0, 0, 0, 0)
            self.approvals_list_layout.setSpacing(5)
            ap_lay.addWidget(self.approvals_list_container)
            self.approvals_empty_label = QLabel("대기 중인 승인이 없어요.")
            self.approvals_empty_label.setObjectName("hintLabel")
            ap_lay.addWidget(self.approvals_empty_label)
            lay.addWidget(self.approvals_panel)

            self.logs_title = QLabel("최근 작업 · 호출어 로그")
            self.logs_title.setObjectName("panelTitle")
            lay.addWidget(self.logs_title)
            self.logs_label = QLabel("최근 로그가 없어요.")
            self.logs_label.setObjectName("logView")
            self.logs_label.setWordWrap(True)
            self.logs_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            self.logs_label.setMinimumHeight(150)
            lay.addWidget(self.logs_label, 1)
            return page

        def _build_lobby_page(self) -> Any:
            page = QWidget()
            page.setObjectName("lobbyPage")
            page.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            top = QHBoxLayout()
            # v1.19.6: 로비 모드(헤더 숨김)에서도 마이크 수음을 끌 수 있도록 버튼을 하나 더 둔다.
            self.lobby_mic_button = QPushButton(MIC_BUTTON_ON_TEXT)
            self.lobby_mic_button.setObjectName("micToggle")
            self.lobby_mic_button.setCheckable(True)
            self.lobby_mic_button.setChecked(False)
            self.lobby_mic_button.setToolTip(MIC_BUTTON_ON_TOOLTIP)
            self.lobby_mic_button.clicked.connect(self._on_mic_toggle_clicked)
            top.addWidget(self.lobby_mic_button)
            top.addStretch(1)
            self.btn_lobby_back = QPushButton("↩ 복귀")
            self.btn_lobby_back.setObjectName("hudButton")
            self.btn_lobby_back.setToolTip("Esc — 통합 HUD로 돌아가기")
            self.btn_lobby_back.clicked.connect(self.exit_lobby)
            top.addWidget(self.btn_lobby_back)
            lay.addLayout(top)

            self.lobby_portrait = _PortraitSlot(self._portrait_pixmap, LOBBY_PORTRAIT_SIZE, caption=False)
            self.lobby_portrait.set_lobby_mode(True)
            self.lobby_portrait.clicked.connect(self._on_lobby_portrait_clicked)
            lay.addWidget(self.lobby_portrait, 0, Qt.AlignmentFlag.AlignHCenter)

            self.lobby_bubble = QLabel(LOBBY_IDLE_HINT_KO)
            self.lobby_bubble.setObjectName("bubbleLabel")
            self.lobby_bubble.setWordWrap(True)
            self.lobby_bubble.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.lobby_bubble.setMinimumHeight(54)
            lay.addWidget(self.lobby_bubble)
            lay.addStretch(1)
            return page

        # =====================================================================
        # 공개 API (v1.4.0 계약 + v1.13.0 추가)
        # =====================================================================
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
            if self.lobby_active:
                self.lobby_portrait.start_animation()

        def stop_timers(self) -> None:
            self._refresh_timer.stop()
            self.appearance_slot.stop_animation()
            self.lobby_portrait.stop_animation()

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

            # 홈: 게이지 + 상태 칩 + 디코 대리 뷰
            for g in build_home_gauges(snap):
                bar = self.gauges.get(g["key"])
                if bar is not None:
                    bar.set_value(g["value_text"], float(g["ratio"]), str(g.get("detail") or ""))
            for key, label_text, value in build_status_chips(snap):
                chip = self.chip_labels.get(key)
                if chip is not None:
                    chip.setText(f"{label_text}\n{value}")
                    chip.setToolTip(f"{label_text}: {value}")

            view = build_discord_proxy_view(snap)
            if "discord_proxy" not in snap and self._discord_local_enabled:
                view = dict(view)
                view.update(
                    {
                        "enabled": True,
                        "state": "listening",
                        "state_label": "흘려듣기",
                        "toggle_text": "디코 대리 모드 ON",
                    }
                )
            self._apply_discord_view(view)
            self._sync_discord_devices(snap)
            # v1.19.6: 마이크 수음 중지 상태를 항상 보이는 버튼에 반영
            self._sync_mic_state(snap)

            # 음성: 호출어 상태 · 마이크 경고
            wake = snap.get("wake") if isinstance(snap.get("wake"), Mapping) else {}
            self.wake_status_label.setText(f"호출어 상태: {rows.get('호출어', '—')}")
            if wake.get("mic_warning"):
                self.mic_warning_label.setText(f"⚠ {wake.get('mic_warning')}")
            elif wake.get("is_virtual_mic"):
                self.mic_warning_label.setText("⚠ 가상 마이크가 호출어 입력으로 잡혀 있어요 — 실제 마이크를 골라 주세요.")
            else:
                self.mic_warning_label.setText("")
            if "mic_devices" in snap and isinstance(snap.get("mic_devices"), (list, tuple)):
                self._set_mic_devices(snap.get("mic_devices"))
            self._sync_mic_selection(snap)

            # 설정: 모델/브라우저/간결 모드/분위기
            model = str(snap.get("ollama_model") or "").strip()
            if model:
                short = format_model_short_label(model)
                self.model_current_label.setText(f"현재: {short + ' · ' if short else ''}{model}")
                for size_label, btn in self.model_buttons.items():
                    btn.setChecked(short.lower() == size_label)
            self._sync_browser_backend(snap)
            if "concise_mode" in snap and not self._syncing:
                self._syncing = True
                try:
                    self.btn_concise.setChecked(bool(snap.get("concise_mode")))
                    self.btn_concise.setText("간결 답변 모드 ON" if bool(snap.get("concise_mode")) else "간결 답변 모드 OFF")
                finally:
                    self._syncing = False
            # v1.19.2: 설정 탭 목소리 슬라이더를 현재 값으로 동기화(리모컨에서 바꾼 값도 따라간다)
            self._sync_voice_volume(snap)
            if "persona_tone" in snap:
                self._apply_tone(safe_tone(snap.get("persona_tone")), announce=False)
            if isinstance(snap.get("remote_api"), Mapping):
                ri = snap["remote_api"]
                r_url = str(ri.get("url") or ri.get("bind_url") or "http://127.0.0.1:8765")
                r_state = "실행 중" if ri.get("running") else ("설정됨" if ri.get("enabled") else "꺼짐")
                tok_state = "토큰 있음" if ri.get("token_present") else "토큰 미설정"
                self.remote_url_label.setText(f"{r_url} ({r_state} · {tok_state})")
                if ri.get("tailscale_guide"):
                    self.remote_tailscale_label.setText(str(ri["tailscale_guide"]))

            # 업데이트: 현재 버전
            version = str(snap.get("version") or "").strip()
            if version:
                self._version_text = version
                self.update_current_label.setText(f"현재 버전: v{version}")

            # 로그·승인
            if "approvals" in snap:
                self._rebuild_approvals(snap.get("approvals"))
            if "recent_logs" in snap:
                self._set_recent_logs(snap.get("recent_logs"))

        # -- v1.4.0 외형 상태 ----------------------------------------------------
        def apply_appearance_state(self, message: Any) -> None:
            """AppearanceBridge가 보낸(또는 외부에서 검증한) 상태를 초상·배지에 반영한다."""
            msg = message if isinstance(message, Mapping) else {}
            normalized = build_state_message(
                base=msg.get("base", "idle"),
                emotion=msg.get("emotion", DEFAULT_EMOTION),
                duration_ms=msg.get("durationMs", 5000),
                rms=msg.get("rms", 0.0),
            )
            self.appearance_state = normalized
            self.appearance_slot.set_appearance(normalized["base"], normalized["emotion"], normalized["rms"])
            self.lobby_portrait.set_appearance(normalized["base"], normalized["emotion"], normalized["rms"])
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
            # v1.18.1: hide()로 내려 두었거나 OS 최소화 상태가 남아 있으면 먼저 정상 상태로 되돌린다.
            if self.windowState() & (Qt.WindowState.WindowMinimized | Qt.WindowState.WindowMaximized):
                self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
            self.show()
            self.raise_()
            self.activateWindow()
            self.start_timers()
            self.request_snapshot()

        def hide_to_tray(self) -> None:
            """v1.18.1: 최소화 버튼 — OS 최소화(DWM 잔상) 대신 위젯을 숨긴다. 트레이 토글·show_and_raise로 복귀."""
            self._drag_offset = None
            self.hide()

        # =====================================================================
        # 탭 전환
        # =====================================================================
        def show_tab(self, tab_id: Any) -> bool:
            tid = str(tab_id or "").strip().lower()
            if tid not in self.tab_pages:
                return False
            if self.lobby_active:
                self._leave_lobby_state()
            self.current_tab = tid
            self.stack.setCurrentIndex(self._page_index[tid])
            for k, btn in self.tab_buttons.items():
                btn.setChecked(k == tid)
            if tid == "voice":
                self._refresh_mic_devices_if_needed()
            if tid == "update":
                self._sync_update_button_state()
            return True

        def tab_ids(self) -> tuple[str, ...]:
            return TAB_IDS

        # =====================================================================
        # 전신 상호작용 로비 모드 (건전한 기본 반응만)
        # =====================================================================
        def _on_home_portrait_clicked(self, _x: int = 0, _y: int = 0) -> None:
            if not self.lobby_active:
                self.enter_lobby()

        def enter_lobby(self) -> bool:
            if self.lobby_active:
                return False
            self.lobby_active = True
            self.lobby_state = "idle"
            self._lobby_token += 1
            self._normal_size = self.size()
            # 좌측 사이드 · 헤더 · 하단 바 숨김 — 아키만 크게
            self.side_rail.hide()
            self.header_bar.hide()
            self.footer_bar.hide()
            self.stack.setCurrentIndex(self.lobby_page_index)
            self.lobby_portrait.set_lobby_mode(True)
            self.lobby_portrait.set_lobby_state("idle")
            self.lobby_bubble.setText(LOBBY_IDLE_HINT_KO)
            self.resize(LOBBY_WINDOW_WIDTH, LOBBY_WINDOW_HEIGHT)
            self.lobby_portrait.start_animation()
            self.setFocus()
            self.lobby_changed.emit(True)
            return True

        def _leave_lobby_state(self) -> None:
            self.lobby_active = False
            self.lobby_state = "idle"
            self._lobby_token += 1
            self.side_rail.show()
            self.header_bar.show()
            self.footer_bar.show()
            self.lobby_portrait.set_lobby_mode(False)
            self.lobby_portrait.set_lobby_state("idle")
            self.lobby_portrait.stop_animation()
            self.stack.setCurrentIndex(self._page_index.get(self.current_tab, 0))
            for k, btn in self.tab_buttons.items():
                btn.setChecked(k == self.current_tab)
            self.resize(self._normal_size)

        def exit_lobby(self) -> bool:
            if not self.lobby_active:
                return False
            self._leave_lobby_state()
            self.lobby_changed.emit(False)
            return True

        def handle_escape(self) -> bool:
            """Esc: 로비 모드면 즉시 통합 HUD로 복귀."""
            if self.lobby_active:
                return self.exit_lobby()
            return False

        def _on_lobby_portrait_clicked(self, x: int, y: int) -> None:
            if not self.lobby_active:
                return
            hit = resolve_lobby_hit(x, y, self.lobby_portrait.width(), self.lobby_portrait.height())
            self.apply_lobby_reaction(hit)

        def apply_lobby_reaction(self, hitzone: Any) -> dict[str, str]:
            """히트존 반응 적용: 상태 전환 + 말풍선 대사(분위기 프리셋) + 잠시 후 idle 복귀."""
            reaction = lobby_reaction(hitzone, self.persona_tone)
            self.lobby_state = reaction["state"]
            self.last_lobby_action = dict(reaction)
            self.lobby_action_count += 1
            self.lobby_portrait.set_lobby_mode(True)
            self.lobby_portrait.set_lobby_state(reaction["state"])
            self.lobby_bubble.setText(reaction["line"])
            self._lobby_token += 1
            token = self._lobby_token
            QTimer.singleShot(3200, lambda: self._reset_lobby_state(token))
            return reaction

        def _reset_lobby_state(self, token: int) -> None:
            if not self.lobby_active or token != self._lobby_token:
                return
            self.lobby_state = "idle"
            self.lobby_portrait.set_lobby_state("idle")
            self.lobby_bubble.setText(LOBBY_IDLE_HINT_KO)

        # =====================================================================
        # 대화 분위기 프리셋
        # =====================================================================
        def _sync_tone_buttons(self) -> None:
            for tone, btn in self.tone_buttons.items():
                btn.setChecked(tone == self.persona_tone)
            self.tone_hint_label.setText(LOBBY_TONE_HINTS_KO.get(self.persona_tone, ""))

        def _apply_tone(self, tone: Any, *, announce: bool = True) -> str:
            t = safe_tone(tone)
            changed = t != self.persona_tone
            self.persona_tone = t
            self._syncing = True
            try:
                self._sync_tone_buttons()
            finally:
                self._syncing = False
            if self.lobby_active and self.lobby_state == "idle":
                self.lobby_bubble.setText(f"{LOBBY_TONE_HINTS_KO[t]} {LOBBY_IDLE_HINT_KO}")
            if announce and changed:
                self.set_status_message(f"대화 분위기: {PERSONA_TONE_LABELS_KO[t]}")
            return t

        def set_persona_tone(self, tone: Any) -> str:
            t = self._apply_tone(tone, announce=False)
            res = self._invoke("set_persona_tone", t, quiet=True)
            if res is not None:
                self.last_action_result = normalize_result(res)
            return self.persona_tone

        def _on_tone_button_clicked(self, tone: str) -> None:
            if self._syncing:
                return
            self.set_persona_tone(tone)
            # 체크 상태를 현재 값으로 강제 동기화(같은 버튼 재클릭 시 해제 방지)
            self._sync_tone_buttons()

        # =====================================================================
        # 액션 호출 헬퍼
        # =====================================================================
        def set_status_message(self, text: Any) -> None:
            self.status_line_label.setText(str(text or "")[:160])

        def _invoke(self, key: str, *args: Any, quiet: bool = False, **kwargs: Any) -> Any:
            """빠른 로컬 액션 호출. 콜백이 없으면 None(가능하면 상태 문구로 안내)."""
            fn = self._actions.get(key)
            self.last_action_name = key
            if not callable(fn):
                if not quiet:
                    self.set_status_message(ACTION_UNAVAILABLE_KO)
                self.last_action_result = {"ok": False, "message": ACTION_UNAVAILABLE_KO}
                return None
            try:
                res = fn(*args, **kwargs) if kwargs else fn(*args)
            except Exception as exc:  # noqa: BLE001 - 버튼 하나가 HUD를 깨면 안 된다
                msg = f"작업 실패: {type(exc).__name__}: {exc}"
                if not quiet:
                    self.set_status_message(msg)
                self.last_action_result = {"ok": False, "message": msg}
                return None
            norm = normalize_result(res)
            self.last_action_result = norm
            if not quiet and norm.get("message"):
                self.set_status_message(norm["message"])
            return res

        def _invoke_async(self, key: str, *args: Any) -> bool:
            """네트워크·오래 걸리는 액션(업데이트 확인/실행)은 워커 스레드에서 실행하고 시그널로 받는다."""
            fn = self._actions.get(key)
            self.last_action_name = key
            if not callable(fn):
                self.set_status_message(ACTION_UNAVAILABLE_KO)
                self.last_action_result = {"ok": False, "message": ACTION_UNAVAILABLE_KO}
                return False

            def _worker() -> None:
                try:
                    res = fn(*args)
                except Exception as exc:  # noqa: BLE001
                    res = {"ok": False, "message": f"작업 실패: {type(exc).__name__}: {exc}"}
                try:
                    self.action_done.emit(key, res)
                except RuntimeError:
                    pass

            threading.Thread(target=_worker, name=f"aki-hud-action-{key}", daemon=True).start()
            return True

        def _on_action_done(self, key: str, res: Any) -> None:
            norm = normalize_result(res)
            self.last_action_result = norm
            if key == "check_update":
                self._apply_update_result(norm)
            elif key == "perform_update":
                if norm.get("message"):
                    self.set_status_message(norm["message"])
                if norm.get("ok"):
                    self.update_release_label.setText(norm.get("message") or "업데이트를 시작했어요.")
            if norm.get("message") and key not in ("perform_update",):
                self.set_status_message(norm["message"])

        # =====================================================================
        # 홈: 디코 대리 모드
        # =====================================================================
        def _apply_discord_view(self, view: Mapping[str, Any]) -> None:
            self._discord_view = dict(view)
            enabled = bool(view.get("enabled", False))
            state_label = str(view.get("state_label") or ("꺼짐" if not enabled else "대기"))
            hint = str(view.get("hint") or "")
            self._syncing = True
            try:
                self.discord_toggle.setChecked(enabled)
                self.discord_toggle.setText(str(view.get("toggle_text") or ("디코 대리 모드 ON" if enabled else "디코 대리 모드 OFF")))
            finally:
                self._syncing = False
            self.discord_state_label.setText(f"상태: {state_label}")
            if enabled and view.get("device_missing"):
                self.discord_hint_label.setObjectName("warnLabel")
            else:
                self.discord_hint_label.setObjectName("hintLabel")
            if hint:
                self.discord_hint_label.setText(hint)
            elif enabled:
                self.discord_hint_label.setText(
                    f"아키야 호출어만 응답 · 대화 전용 샌드박스(파일·셸·파일럿·브라우저 도구 하드 차단) · 차단 {int(view.get('blocked_count', 0))}건"
                )
            else:
                self.discord_hint_label.setText(
                    "기본 OFF · 디스코드 계정·토큰은 건드리지 않고 오디오 입출력만 연결해요. '아키야' 호출어가 들릴 때만 응답해요."
                )
            style = self.discord_hint_label.style()
            if style is not None:
                style.unpolish(self.discord_hint_label)
                style.polish(self.discord_hint_label)

        def _on_discord_settings_clicked(self) -> None:
            """v1.20.0: 디코 대리 모드 세부 설정 창 열기."""
            self._invoke("open_discord_settings")

        def _on_discord_toggle_clicked(self, checked: bool | None = None) -> None:
            if self._syncing:
                return
            want = bool(self.discord_toggle.isChecked() if checked is None else checked)
            res = self._invoke("discord_toggle", want, quiet=True)
            if isinstance(res, Mapping):
                status = dict(res)
            elif res is not None:
                status = {"enabled": want}
            else:
                self._discord_local_enabled = want
                status = {"enabled": want}
            enabled = bool(status.get("enabled", want))
            self._discord_local_enabled = enabled
            state = str(status.get("state") or ("listening" if enabled else "off")).lower()
            labels = {"off": "꺼짐", "idle": "대기", "listening": "흘려듣기", "responding": "응답 중", "device_missing": "장치 미설치"}
            self._apply_discord_view(
                {
                    "enabled": enabled,
                    "state": state,
                    "state_label": str(status.get("state_label") or labels.get(state, state)),
                    "hint": str(status.get("hint") or ""),
                    "device_missing": state == "device_missing",
                    "toggle_text": "디코 대리 모드 ON" if enabled else "디코 대리 모드 OFF",
                    "blocked_count": status.get("blocked_count", 0),
                }
            )
            msg = f"디코 대리 모드 {'ON' if enabled else 'OFF'} · 상태: {labels.get(state, state)}"
            if enabled and state == "device_missing":
                self.set_status_message("디코 대리 모드: VB-Cable 장치를 찾지 못했어요 — 안내를 확인해 주세요.")
            else:
                self.set_status_message(msg)

        def _sync_discord_devices(self, snap: Mapping[str, Any]) -> None:
            devs = snap.get("discord_devices")
            if not isinstance(devs, Mapping):
                return
            inputs = [d for d in devs.get("inputs", []) if isinstance(d, Mapping)]
            outputs = [d for d in devs.get("outputs", []) if isinstance(d, Mapping)]
            if not inputs and not outputs:
                self._load_discord_devices_once()
                return
            self._discord_devices_loaded = True
            self._syncing = True
            try:
                self.discord_listen_combo.clear()
                self.discord_listen_combo.addItem("자동 (스테레오 믹스)", "")
                for d in inputs:
                    name = str(d.get("name") or "").strip()
                    if not name:
                        continue
                    tag = " ⚠루프백" if d.get("is_loopback") else (" ⚠가상" if d.get("is_virtual") else "")
                    self.discord_listen_combo.addItem(f"{name}{tag}", name)
                self.discord_speak_combo.clear()
                self.discord_speak_combo.addItem("자동 (CABLE Input)", "")
                for d in outputs:
                    name = str(d.get("name") or "").strip()
                    if not name:
                        continue
                    tag = " ⭐VB-Cable" if d.get("is_vb_cable") else ""
                    self.discord_speak_combo.addItem(f"{name}{tag}", name)
                dp = snap.get("discord_proxy") if isinstance(snap.get("discord_proxy"), Mapping) else {}
                want_listen = str(dp.get("listen_device") or "")
                want_speak = str(dp.get("speak_device") or "")
                idx = self.discord_listen_combo.findData(want_listen)
                self.discord_listen_combo.setCurrentIndex(idx if idx >= 0 else 0)
                idx = self.discord_speak_combo.findData(want_speak)
                self.discord_speak_combo.setCurrentIndex(idx if idx >= 0 else 0)
            finally:
                self._syncing = False

        def _load_discord_devices_once(self) -> None:
            """스냅샷에 장치 목록이 비어 있으면 콜백(메인 스레드)으로 한 번만 읽어 온다."""
            if self._discord_devices_loaded:
                return
            fn = self._actions.get("discord_devices")
            if not callable(fn):
                self._discord_devices_loaded = True
                return
            try:
                res = fn()
            except Exception:  # noqa: BLE001
                self._discord_devices_loaded = True
                return
            if isinstance(res, Mapping) and (res.get("inputs") or res.get("outputs")):
                dp = self.last_snapshot.get("discord_proxy") if isinstance(self.last_snapshot.get("discord_proxy"), Mapping) else {}
                self._sync_discord_devices({"discord_devices": res, "discord_proxy": dp})
            else:
                self._discord_devices_loaded = True

        def _on_discord_device_changed(self, _index: int = 0) -> None:
            if self._syncing:
                return
            listen = str(self.discord_listen_combo.currentData() or "")
            speak = str(self.discord_speak_combo.currentData() or "")
            self._invoke("set_discord_devices", listen_device=listen, speak_device=speak)

        # =====================================================================
        # 음성 탭
        # =====================================================================
        def _set_mic_devices(self, devices: Any) -> None:
            normalized = normalize_mic_devices(devices)
            if normalized == self._mic_devices and self.mic_combo.count() > 0:
                return
            self._mic_devices = normalized
            self._syncing = True
            try:
                current = str(self.mic_combo.currentData() or "")
                self.mic_combo.clear()
                self.mic_combo.addItem("시스템 기본 사용", "")
                for d in normalized:
                    tags = []
                    if d["is_virtual"]:
                        tags.append("⚠ 가상 마이크")
                    if d["is_loopback"]:
                        tags.append("⚠ 루프백")
                    suffix = f"  [{' / '.join(tags)}]" if tags else ""
                    self.mic_combo.addItem(f"{d['name']}{suffix}", d["name"])
                idx = self.mic_combo.findData(current)
                self.mic_combo.setCurrentIndex(idx if idx >= 0 else 0)
            finally:
                self._syncing = False

        def _refresh_mic_devices_if_needed(self) -> None:
            if self._mic_devices:
                return
            devs = None
            fn = self._actions.get("mic_devices")
            if callable(fn):
                try:
                    devs = fn()
                except Exception:  # noqa: BLE001
                    devs = None
            if isinstance(devs, Mapping):
                devs = devs.get("devices")
            if isinstance(devs, (list, tuple)):
                self._set_mic_devices(devs)
                # 장치 목록이 이제 생겼으니 현재 호출어 입력 장치로 선택을 맞춘다.
                self._sync_mic_selection(self.last_snapshot)

        def _on_refresh_mic_devices(self) -> None:
            self._mic_devices = []
            self._refresh_mic_devices_if_needed()
            self.set_status_message(f"마이크 장치 {len(self._mic_devices)}개를 새로 읽었어요.")

        def _sync_mic_selection(self, snap: Mapping[str, Any]) -> None:
            wake = snap.get("wake") if isinstance(snap.get("wake"), Mapping) else {}
            requested = str(wake.get("requested_device") or wake.get("device") or "")
            # '시스템 기본' 표기는 실제 장치 이름이 아니므로 선택을 건드리지 않는다.
            if not requested or requested.startswith("시스템 기본"):
                return
            idx = self.mic_combo.findData(requested)
            if idx >= 0 and idx != self.mic_combo.currentIndex() and not self._syncing:
                self._syncing = True
                try:
                    self.mic_combo.setCurrentIndex(idx)
                finally:
                    self._syncing = False
            self._update_mic_warning(requested)

        def _update_mic_warning(self, name: Any) -> None:
            if wake_warns_virtual(name):
                self.mic_warning_label.setText(
                    "⚠ 가상 마이크(Voicemod·VB-Cable·스테레오 믹스 등)가 선택돼 있어요 — 호출어에는 실제 마이크를 골라 주세요."
                )
            else:
                self.mic_warning_label.setText("")

        def _on_mic_device_changed(self, _index: int = 0) -> None:
            if self._syncing:
                return
            name = str(self.mic_combo.currentData() or "")
            self._update_mic_warning(name)
            res = self._invoke("select_mic_device", name)
            if res is not None:
                self.set_status_message(self.last_action_result.get("message") or f"마이크 장치: {name or '시스템 기본'}")

        def _on_restart_wake_clicked(self) -> None:
            # v1.19.6: 수음 중지 상태에서 '호출어 재시작'을 누르면 마이크를 다시 켜는 쪽이 자연스럽다.
            if bool(getattr(self, "mic_muted", False)):
                self._set_mic_muted(False)
                return
            self._invoke("restart_wake")

        # =====================================================================
        # v1.19.6 마이크 수음 중지 버튼 (모든 탭·로비 모드 공통, 항상 표시)
        # =====================================================================
        def _set_mic_muted(self, muted: bool) -> Any:
            """버튼 클릭 → 백엔드(트레이 컨트롤러)에 수음 중지/재개를 요청하고 버튼 상태를 바로 반영한다."""
            target = bool(muted)
            self.mic_muted = target
            self._apply_mic_button(target)
            if not callable(self._actions.get("set_mic_muted")):
                self.set_status_message(MIC_ACTION_UNAVAILABLE_KO)
                self.last_action_result = {"ok": False, "message": MIC_ACTION_UNAVAILABLE_KO}
                # 실제로 바꿀 수단이 없으면 버튼 체크도 되돌린다(가짜 상태 표시 금지).
                self._apply_mic_button(not target)
                return None
            res = self._invoke("set_mic_muted", target)
            norm = normalize_result(res)
            if norm.get("muted") is not None:
                self._apply_mic_button(bool(norm.get("muted")))
            elif not norm.get("ok"):
                # 실제로 바뀌지 않았으면 버튼도 되돌린다.
                self._apply_mic_button(not target)
            return res

        def _apply_mic_button(self, muted: bool) -> None:
            self.mic_muted = bool(muted)
            text = MIC_BUTTON_MUTED_TEXT if muted else MIC_BUTTON_ON_TEXT
            tip = MIC_BUTTON_MUTED_TOOLTIP if muted else MIC_BUTTON_ON_TOOLTIP
            for btn in (getattr(self, "mic_button", None), getattr(self, "lobby_mic_button", None)):
                if btn is None:
                    continue
                was_blocked = btn.blockSignals(True)
                try:
                    btn.setChecked(bool(muted))
                    btn.setText(text)
                    btn.setToolTip(tip)
                finally:
                    btn.blockSignals(was_blocked)
                try:
                    btn.setProperty("muted", bool(muted))
                    btn.style().unpolish(btn)
                    btn.style().polish(btn)
                except Exception:  # noqa: BLE001 - 스타일 재적용 실패는 UI를 깨지 않는다
                    pass

        def _on_mic_toggle_clicked(self, checked: bool | None = None) -> None:
            self._set_mic_muted(bool(checked))

        def _sync_mic_state(self, snap: Mapping[str, Any]) -> None:
            """스냅샷의 wake.muted(또는 mic_muted)를 버튼에 반영한다(폰 리모컨·트레이 메뉴와 동기화)."""
            raw: Any = None
            if "mic_muted" in snap:
                raw = snap.get("mic_muted")
            else:
                wake = snap.get("wake") if isinstance(snap.get("wake"), Mapping) else {}
                raw = wake.get("muted") if "muted" in wake else None
            if raw is None:
                return
            muted = bool(raw)
            if muted == bool(getattr(self, "mic_muted", False)):
                return
            self._apply_mic_button(muted)

        def _on_open_voice_enroll_clicked(self) -> None:
            self._invoke("open_voice_enroll")

        # =====================================================================
        # 설정 탭
        # =====================================================================
        def _sync_browser_backend(self, snap: Mapping[str, Any]) -> None:
            backend = str(snap.get("browser_backend") or "").strip().lower()
            if not backend:
                browser = snap.get("browser") if isinstance(snap.get("browser"), Mapping) else None
                if browser is not None:
                    backend = str(browser.get("configured_backend") or "").strip().lower()
            if backend not in BROWSER_BACKEND_CHOICES:
                return
            idx = self.browser_backend_combo.findData(backend)
            if idx >= 0 and idx != self.browser_backend_combo.currentIndex() and not self._syncing:
                self._syncing = True
                try:
                    self.browser_backend_combo.setCurrentIndex(idx)
                finally:
                    self._syncing = False

        def _on_browser_backend_changed(self, _index: int = 0) -> None:
            if self._syncing:
                return
            backend = str(self.browser_backend_combo.currentData() or "auto")
            self._invoke("set_browser_backend", backend)

        # --- v1.19.2: 🔊 아키 목소리 크기 슬라이더 ---------------------------------
        def _sync_voice_volume(self, snap: Mapping[str, Any]) -> None:
            """스냅샷의 voice_output_volume(0.0~1.5)을 0~150% 슬라이더에 반영한다.

            사용자가 슬라이더를 잡고 있거나 저장 디바운스가 도는 중에는 건드리지 않는다.
            """
            if "voice_output_volume" not in snap:
                return
            raw = snap.get("voice_output_volume")
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                return
            pct = snap_voice_volume_pct(float(raw) * 100.0)
            if self._voice_volume_timer.isActive() or self.voice_volume_slider.isSliderDown():
                return
            if self.voice_volume_slider.value() == pct and self.voice_volume_label.text() == f"{pct}%":
                return
            self._syncing = True
            try:
                self.voice_volume_slider.setValue(pct)
                self.voice_volume_label.setText(f"{pct}%")
            finally:
                self._syncing = False

        def _on_voice_volume_changed(self, value: int) -> None:
            if self._syncing:
                return
            pct = snap_voice_volume_pct(int(value))
            if pct != int(value):
                self._syncing = True
                try:
                    self.voice_volume_slider.setValue(pct)
                finally:
                    self._syncing = False
            self.voice_volume_label.setText(f"{pct}%")
            # 드래그 중에는 연결된 디봐운스를 다시 시작하고, 멈추면 한 번만 저장한다.
            self._voice_volume_timer.start()

        def _on_voice_volume_released(self) -> None:
            if self._voice_volume_timer.isActive():
                self._voice_volume_timer.stop()
                self._flush_voice_volume()

        def _flush_voice_volume(self) -> None:
            if self._syncing:
                return
            pct = snap_voice_volume_pct(int(self.voice_volume_slider.value()))
            self.voice_volume_label.setText(f"{pct}%")
            vol = round(pct / 100.0, 2)
            self._invoke("set_voice_output_volume", vol)

        def _on_model_preset_clicked(self, size_label: str) -> None:
            if self._syncing:
                return
            models = self.last_snapshot.get("ollama_models") if isinstance(self.last_snapshot, Mapping) else None
            model_name = choose_model_for_param(models if isinstance(models, (list, tuple)) else [], size_label, default=f"qwen2.5:{size_label}")
            self._invoke("switch_model", model_name)
            # 체크 상태는 현재 모델 기준으로 다시 동기화(이미 같은 버튼 재클릭 방지)
            cur = str(self.last_snapshot.get("ollama_model") or "")
            short = format_model_short_label(cur).lower()
            for size, btn in self.model_buttons.items():
                btn.setChecked(size == short)

        def _on_reset_widget_position_clicked(self) -> None:
            res = self._invoke("reset_widget_position")
            if res is not None and not self.last_action_result.get("message"):
                self.set_status_message("미니 위젯을 화면 위 가운데로 되돌렸어요.")

        def _on_concise_toggled(self, checked: bool | None = None) -> None:
            if self._syncing:
                return
            want = bool(self.btn_concise.isChecked() if checked is None else checked)
            self.btn_concise.setText("간결 답변 모드 ON" if want else "간결 답변 모드 OFF")
            self._invoke("set_concise_mode", want)

        def _on_open_factory_clicked(self) -> None:
            """v1.14.0: HUD 설정 탭 → 트레이의 🧩 새 에이전트 만들기 (Factory) 창을 연다."""
            res = self._invoke("open_factory")
            if res is None:
                self.set_status_message("에이전트 팩토리는 트레이 앱과 연결됐을 때 열 수 있어요.")

        def _on_copy_remote_clicked(self) -> None:
            """v1.15.0: HUD 설정 탭 → 폰 리모컨 주소·페어링 토큰을 클립보드에 복사한다."""
            res = self._invoke("copy_remote_pairing")
            if res is None:
                self.set_status_message("폰 리모컨 복사 기능은 트레이 앱과 연결됐을 때 사용할 수 있어요.")

        # =====================================================================
        # 업데이트 탭
        # =====================================================================
        def _sync_update_button_state(self) -> None:
            has_update = bool(self.last_update_result.get("has_update", False))
            self.btn_perform_update.setEnabled(has_update)

        def _apply_update_result(self, res: Mapping[str, Any]) -> None:
            d = dict(res)
            self.last_update_result = d
            cur = str(d.get("current_version") or self._version_text or "").strip()
            latest = str(d.get("latest_version") or "").strip()
            has = bool(d.get("has_update", False))
            if cur:
                self.update_current_label.setText(f"현재 버전: v{cur.lstrip('v')}")
            if has and latest:
                self.update_release_label.setText(f"🆕 새 버전 v{latest.lstrip('v')} 사용 가능 — 원클릭 업데이트를 눌러 주세요.")
            else:
                self.update_release_label.setText(str(d.get("message") or "현재 최신 버전이에요."))
            notes = str(d.get("notes") or d.get("changelog") or d.get("body") or "").strip()
            self.update_changelog_label.setText(notes[:1200] if notes else "체인지로그 요약이 없어요.")
            self.btn_perform_update.setEnabled(has)

        def _on_check_update_clicked(self) -> None:
            self.update_release_label.setText("최신 릴리스 확인 중…")
            if not self._invoke_async("check_update"):
                return

        def _on_perform_update_clicked(self) -> None:
            self.set_status_message("업데이트를 시작하는 중…")
            if not self._invoke_async("perform_update"):
                return

        # =====================================================================
        # 로그·승인 탭
        # =====================================================================
        def _rebuild_approvals(self, items: Any) -> None:
            entries: list[tuple[str, str]] = []
            if isinstance(items, (list, tuple)):
                for it in items:
                    aid, summary = format_approval_summary(it)
                    entries.append((aid, summary))
            signature = tuple(entries)
            if signature == self._approval_signature:
                return
            self._approval_signature = signature
            # 기존 버튼 제거
            while self.approvals_list_layout.count():
                child = self.approvals_list_layout.takeAt(0)
                w = child.widget()
                if w is not None:
                    w.deleteLater()
            self.approval_buttons = []
            self.approvals_count_label.setText(f"대기 중 승인: {len(entries)}건")
            self.approvals_empty_label.setVisible(len(entries) == 0)
            for aid, summary in entries:
                row_w = QWidget()
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(6)
                lbl = QLabel(summary)
                lbl.setObjectName("panelValue")
                lbl.setWordWrap(True)
                btn_ok = QPushButton("✅ 승인")
                btn_ok.setObjectName("hudButton")
                btn_ok.clicked.connect(lambda _checked=False, a=aid: self._on_approval_click(a, "approve"))
                btn_no = QPushButton("🚫 거부")
                btn_no.setObjectName("dangerButton")
                btn_no.clicked.connect(lambda _checked=False, a=aid: self._on_approval_click(a, "reject"))
                rl.addWidget(lbl, 1)
                rl.addWidget(btn_ok)
                rl.addWidget(btn_no)
                self.approvals_list_layout.addWidget(row_w)
                self.approval_buttons.append((aid, btn_ok, btn_no))

        def _on_approval_click(self, action_id: str, decision: str) -> None:
            res = self._invoke("decide_approval", action_id, decision)
            if res is None:
                return
            norm = normalize_result(res)
            if norm.get("message"):
                self.set_status_message(norm["message"])
            else:
                self.set_status_message(f"승인 처리: {decision} ({action_id[:8]})")

        def _set_recent_logs(self, lines: Any) -> None:
            if isinstance(lines, str):
                items = [ln for ln in lines.splitlines() if ln.strip()]
            elif isinstance(lines, (list, tuple)):
                items = [str(ln) for ln in lines if str(ln).strip()]
            else:
                items = []
            text = "\n".join(items[-14:]) if items else "최근 로그가 없어요."
            self.logs_label.setText(text[:2400])

        # =====================================================================
        # 드래그 이동 + 키 이벤트
        # =====================================================================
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
            if event.key() == Qt.Key.Key_Escape and self.handle_escape():
                event.accept()
                return
            super().keyPressEvent(event)

        def paintEvent(self, event: Any) -> None:  # noqa: N802
            del event
            self._paint_hud_background(self)

        # =====================================================================
        # Qt 표시/숨김
        # =====================================================================
        def changeEvent(self, event: Any) -> None:  # noqa: N802
            # v1.18.1: OS 최소화(WindowStateChange + WindowMinimized)가 되면 DWM 잔상 대신 조용히 hide()한다.
            if event.type() == QEvent.Type.WindowStateChange and (
                self.windowState() & Qt.WindowState.WindowMinimized
            ):
                QTimer.singleShot(0, self._hide_after_minimize)
            super().changeEvent(event)

        def _hide_after_minimize(self) -> None:
            if not self.isVisible():
                return
            if self.windowState() & Qt.WindowState.WindowMinimized:
                self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
            self.hide()

        def showEvent(self, event: Any) -> None:  # noqa: N802
            self._closed = False
            super().showEvent(event)
            self.start_timers()
            self.request_snapshot()
            if self.lobby_active:
                self.lobby_portrait.start_animation()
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


def wake_warns_virtual(name: Any) -> bool:
    """호출어 입력 장치가 가상 마이크/루프백이면 경고 대상(순수 함수)."""
    return bool(is_virtual_mic_device_name(name) or is_loopback_mic_name(name))
