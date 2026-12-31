"""aki-agent v1.4.0 '아키야' 호출어(웨이크 워드) 백그라운드 리스너 + 연속 음성 대화 상태 머신 + 입력 장치 선택·진단.

v1.4.0:
- `WakeWordListener` 워치독: 마이크 열기 실패·읽기 오류·입력 멈춤(stall)으로 세션이 끝나면
  `compute_restart_delay` 지수 백오프(상한 포함)로 자동 재시작하고 `on_restart`로 트레이에 알린다.
- `event_logger`(`aki_agent.wake_log.WakeEventLogger`)로 시작/장치/에러/재시작/레벨 요약/인식 결과 요약을
  `logs/wake_word.log`에 남긴다(원본 오디오 저장 없음).
- `voice_verifier`(Voice ID): 호출어가 들렸을 때만 화자를 검증해 거부 시 `on_result`를 부르지 않는다.
- `diagnostics()`에 리스너 상태·재시작 횟수·최근 재시작 사유·Voice ID 거부 횟수를 포함한다(원격 `wake.status`).

구성:
- `WakeWordConfig`: `config/agent.json`의 `wake_word` 섹션 파싱과 기본값(입력 장치 `input_device` 포함).
- v0.7.1: `AudioInputDevice`·`list_audio_input_devices`·`resolve_input_device_name`·`is_loopback_device_name`로
  마이크 입력 장치를 고르고, PC 소리를 되돌려 받는 가상 장치(Playback Mix 등)를 경고한다.
  `compute_level_percent`·`format_recent_transcripts`·`format_input_diagnostics`는 순수 함수로 분리한 진단 표시용 계산이다.
- `find_wake_phrase` / `normalize_text`: 한국어 STT 흔한 오인식(`아기야`·`아키아`·`악기야` 등)을 포함한 정규화·토큰 매칭.
- `resolve_stt_backend` / `build_stt_backend`: 가벼운 순(`speech_recognition` → `faster_whisper`) 자동 선택.
  설치되지 않은 패키지는 크래시 없이 `[WARN]` 안내만 남기고 비활성한다.
- `QtAudioSource`: PySide6.QtMultimedia `QAudioSource` 기반 16kHz mono Int16 PCM 캡처
  (별도 sounddevice/portaudio DLL이 필요 없고 PyInstaller `.exe`에 PySide6와 함께 번들된다).
- `VoiceActivitySegmenter`: RMS 에너지 임계치 기반 무음(VAD) 필터. 조용할 때는 STT(네트워크 호출)를 하지 않는다.
- `WakeWordListener`: 백그라운드 스레드 리스너. `pause()`/`resume(delay)`로 TTS 자기 목소리 에코를 차단한다.
  pause 중에는 마이크 버퍼를 계속 비워 재개 직후 자기 목소리가 다시 들어오지 않게 한다.
- `WakeConversation`: 대기 → 호출(응답 멘트) → 듣는 중 → 생각하는 중 → 말하는 중 → (무입력 auto_hide_sec) → 대기 상태 머신.
  핀 고정 시 자동 숨김을 하지 않는다.
"""

from __future__ import annotations

import enum
import importlib.util
import io
import logging
import math
import re
import struct
import tempfile
import threading
import time
import unicodedata
import wave
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

logger = logging.getLogger("aki_agent.wake_word")

DEFAULT_WAKE_PHRASES: tuple[str, ...] = ("아키야", "아키아", "아기야", "악기야", "아키", "aki")
DEFAULT_ACK_PHRASES: tuple[str, ...] = ("응, 불렀어?", "네, 여기 있어요!", "응, 무슨 일이야?")
STT_BACKEND_CHOICES: tuple[str, ...] = ("auto", "speech_recognition", "faster_whisper")
DEFAULT_STT_BACKEND = "auto"

# v0.7.1 입력 장치 선택·진단
DEFAULT_INPUT_DEVICE_LABEL = "시스템 기본 사용"
LOOPBACK_DEVICE_KEYWORDS: tuple[str, ...] = (
    "playback mix",
    "stereo mix",
    "what u hear",
    "loopback",
    "스테레오 믹스",
    "루프백",
)
LOOPBACK_DEVICE_WARNING = "지금 마이크가 아니라 PC 소리를 다시 받는 장치예요. 실제 '마이크' 장치를 골라 주세요"
# v1.12.1: 가상 마이크(Voicemod·VB-Cable·Virtual Audio Cable 등) 감지 — 호출어가 조용히 0건이 되는 원인 안내
# (리스너/장치를 임의로 바꾸지 않고 경고만 남긴다)
VIRTUAL_MIC_KEYWORDS: tuple[str, ...] = (
    "voicemod",
    "voicemeeter",
    "vb-audio",
    "vb audio",
    "vb-cable",
    "vb cable",
    "virtual cable",
    "virtual audio",
    "virtual mic",
    "virtual microphone",
    "cable output",
    "cable input",
    "stereo mix",
    "loopback",
    "what u hear",
    "playback mix",
    "스테레오 믹스",
    "루프백",
    "가상 오디오",
    "가상 마이크",
)
VIRTUAL_MIC_WARNING = (
    "가상 마이크(Voicemod·VB-Cable 등)가 입력 장치로 잡혀 있어요. "
    "호출어 '아키야'가 잘 안 들리면 설정 창의 음성 호출 탭에서 실제 마이크를 골라 주세요."
)
EMPTY_TRANSCRIPT_PLACEHOLDER = "(무음 — 레벨이 너무 낮아요 / 인식 결과 없음)"
MAX_RECENT_TRANSCRIPTS = 3
LEVEL_MIN_DB = -60.0
LEVEL_MAX_DB = 0.0
LEVEL_FULL_SCALE_RMS = 32768.0

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # int16 little-endian
CHUNK_SEC = 0.1

_STT_MODULES = {
    "speech_recognition": "speech_recognition",
    "faster_whisper": "faster_whisper",
}
_AUTO_ORDER: tuple[str, ...] = ("speech_recognition", "faster_whisper")
_STT_INSTALL_HINT = {
    "speech_recognition": "`pip install SpeechRecognition`(requirements.txt 포함, 온라인 Google 한국어 인식)",
    "faster_whisper": "`pip install faster-whisper`(오프라인 로컬 인식, 첫 실행 시 모델 자동 다운로드)",
}

# 호출어 뒤에 붙어도 '아키를 부르는 말'로 볼 조사/어미 (예: 아키야, 아키아, 아키가, 아키야!)
_PARTICLES: frozenset[str] = frozenset(
    {"", "야", "아", "요", "여", "이", "이야", "님", "씨", "가", "는", "도", "만", "를", "와", "과", "랑"}
)

# v1.19.6: 호출어 오탐(대화 중 언급) 완화 — 호출어 앞에 와도 되는 짧은 추임새.
# ("어, 아키야 뭐 해?", "저기 아키야" 같은 자연스러운 호출은 살리고,
#  "... 아키야 ..."처럼 문장 중간에 스쳐 지나간 언급은 호출로 보지 않는다.)
DEFAULT_FILLER_WORDS: tuple[str, ...] = ("어", "음", "아", "저기", "야", "자", "그", "이봐", "거")
#: v1.19.6: 호출하는 말투(호격) 접미사 — "아키야"·"아키아"처럼 부르는 형태인지 판단한다.
VOCATIVE_SUFFIXES: tuple[str, ...] = ("야", "아")
#: v1.19.6: 오탐 완화로 호출이 아니라고 판정한 이유(로그·진단 표시용).
WAKE_REJECT_NOT_LEADING = "not_leading"
WAKE_REJECT_SHORT_ALONE = "short_needs_alone"
WAKE_REJECT_NO_PHRASE = "no_phrase"
WAKE_REJECT_EMPTY = "empty"
WAKE_MATCH_OK = "matched"
WAKE_REJECT_REASONS_KO: dict[str, str] = {
    WAKE_REJECT_NOT_LEADING: "문장 중간에 스친 호출어라 호출로 보지 않았어요",
    WAKE_REJECT_SHORT_ALONE: "짧은 호출어('아키')가 문장에 섞여 있어 호출로 보지 않았어요",
}


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on", "y"):
            return True
        if low in ("0", "false", "no", "off", "n", ""):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _as_float(value: Any, default: float, *, minimum: float | None = None) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(out) or math.isinf(out):
        return default
    if minimum is not None and out < minimum:
        return default
    return out


def _as_str_list(value: Any, default: Sequence[str]) -> list[str]:
    if isinstance(value, str):
        items = [p.strip() for p in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = [str(p).strip() for p in value if str(p).strip()]
    else:
        return list(default)
    cleaned = [p for p in items if p]
    return cleaned or list(default)


@dataclass(slots=True)
class WakeWordConfig:
    """`wake_word` 설정 섹션. AgentConfig가 없어도 안전한 기본값을 유지한다."""

    enabled: bool = True
    phrases: list[str] = field(default_factory=lambda: list(DEFAULT_WAKE_PHRASES))
    stt_backend: str = DEFAULT_STT_BACKEND
    energy_threshold: float = 450.0
    silence_sec: float = 0.7
    max_phrase_sec: float = 4.0
    cooldown_sec: float = 2.0
    auto_hide_sec: float = 15.0
    ack_phrases: list[str] = field(default_factory=lambda: list(DEFAULT_ACK_PHRASES))
    resume_delay_sec: float = 0.4
    language: str = "ko-KR"
    whisper_model: str = "small"
    min_speech_sec: float = 0.25
    preroll_sec: float = 0.3
    input_device: str = ""  # "" = 시스템 기본 입력 장치, 그 외는 QAudioDevice.description() 이름
    # v1.19.6 호출어 오탐(대화 중 언급) 완화
    # - mention_guard: 호출어가 문장 맨 앞(짧은 추임새 허용)에 있을 때만 실제 호출로 인정
    # - short_phrase_alone: 호격이 아닌 짧은 호출어("아키"·"aki")는 그것만 말했을 때만 인정
    mention_guard: bool = True
    short_phrase_alone: bool = True
    # v1.4.0 워치독: 오류로 멈추면 지수 백오프(상한 포함)로 자동 재시작
    watchdog_enabled: bool = True
    watchdog_backoff_sec: float = 1.0
    watchdog_backoff_max_sec: float = 30.0
    watchdog_stall_sec: float = 20.0
    watchdog_reset_after_sec: float = 60.0

    @classmethod
    def from_dict(cls, data: Any) -> "WakeWordConfig":
        cfg = cls()
        if not isinstance(data, dict):
            return cfg
        cfg.enabled = _as_bool(data.get("enabled", cfg.enabled), cfg.enabled)
        cfg.phrases = _as_str_list(data.get("phrases"), DEFAULT_WAKE_PHRASES)
        cfg.ack_phrases = _as_str_list(data.get("ack_phrases"), DEFAULT_ACK_PHRASES)
        backend = str(data.get("stt_backend", cfg.stt_backend) or cfg.stt_backend).strip().lower()
        backend = backend.replace("-", "_")
        cfg.stt_backend = backend if backend in STT_BACKEND_CHOICES else "auto"
        cfg.energy_threshold = _as_float(data.get("energy_threshold"), cfg.energy_threshold, minimum=0.0)
        cfg.silence_sec = _as_float(data.get("silence_sec"), cfg.silence_sec, minimum=0.05)
        cfg.max_phrase_sec = _as_float(data.get("max_phrase_sec"), cfg.max_phrase_sec, minimum=0.5)
        if cfg.max_phrase_sec < cfg.silence_sec:
            cfg.max_phrase_sec = cfg.silence_sec
        cfg.cooldown_sec = _as_float(data.get("cooldown_sec"), cfg.cooldown_sec, minimum=0.0)
        cfg.auto_hide_sec = _as_float(data.get("auto_hide_sec"), cfg.auto_hide_sec, minimum=1.0)
        cfg.resume_delay_sec = _as_float(data.get("resume_delay_sec"), cfg.resume_delay_sec, minimum=0.0)
        cfg.language = str(data.get("language", cfg.language) or cfg.language).strip() or "ko-KR"
        cfg.whisper_model = str(data.get("whisper_model", cfg.whisper_model) or cfg.whisper_model).strip() or "small"
        cfg.min_speech_sec = _as_float(data.get("min_speech_sec"), cfg.min_speech_sec, minimum=0.05)
        cfg.preroll_sec = _as_float(data.get("preroll_sec"), cfg.preroll_sec, minimum=0.0)
        cfg.input_device = str(data.get("input_device", cfg.input_device) or "").strip()
        # v1.19.6 호출어 오탐 완화 옵션(기본 켜짐 — 명시적으로 끄면 예전처럼 문장 어디서든 반응)
        cfg.mention_guard = _as_bool(data.get("mention_guard", cfg.mention_guard), cfg.mention_guard)
        cfg.short_phrase_alone = _as_bool(
            data.get("short_phrase_alone", cfg.short_phrase_alone), cfg.short_phrase_alone
        )
        # v1.4.0 워치독 설정(잘못된 값은 안전한 기본값/클램프)
        cfg.watchdog_enabled = _as_bool(data.get("watchdog_enabled", cfg.watchdog_enabled), cfg.watchdog_enabled)
        cfg.watchdog_backoff_sec = max(
            0.05, _as_float(data.get("watchdog_backoff_sec"), cfg.watchdog_backoff_sec, minimum=0.0)
        )
        cfg.watchdog_backoff_max_sec = max(
            cfg.watchdog_backoff_sec,
            _as_float(data.get("watchdog_backoff_max_sec"), cfg.watchdog_backoff_max_sec, minimum=0.0),
        )
        cfg.watchdog_stall_sec = max(
            1.0, _as_float(data.get("watchdog_stall_sec"), cfg.watchdog_stall_sec, minimum=0.0)
        )
        cfg.watchdog_reset_after_sec = max(
            0.0, _as_float(data.get("watchdog_reset_after_sec"), cfg.watchdog_reset_after_sec, minimum=0.0)
        )
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "phrases": list(self.phrases),
            "stt_backend": self.stt_backend,
            "energy_threshold": self.energy_threshold,
            "silence_sec": self.silence_sec,
            "max_phrase_sec": self.max_phrase_sec,
            "cooldown_sec": self.cooldown_sec,
            "auto_hide_sec": self.auto_hide_sec,
            "ack_phrases": list(self.ack_phrases),
            "resume_delay_sec": self.resume_delay_sec,
            "language": self.language,
            "whisper_model": self.whisper_model,
            "min_speech_sec": self.min_speech_sec,
            "preroll_sec": self.preroll_sec,
            "input_device": self.input_device,
            "mention_guard": self.mention_guard,
            "short_phrase_alone": self.short_phrase_alone,
            "watchdog_enabled": self.watchdog_enabled,
            "watchdog_backoff_sec": self.watchdog_backoff_sec,
            "watchdog_backoff_max_sec": self.watchdog_backoff_max_sec,
            "watchdog_stall_sec": self.watchdog_stall_sec,
            "watchdog_reset_after_sec": self.watchdog_reset_after_sec,
        }


def compute_restart_delay(attempt: int, base_sec: float, max_sec: float) -> float:
    """v1.4.0 워치독 지수 백오프: attempt(1부터) → min(max_sec, base_sec * 2^(attempt-1))."""
    try:
        n = max(1, int(attempt))
    except (TypeError, ValueError):
        n = 1
    try:
        base = max(0.0, float(base_sec))
        cap = max(base, float(max_sec))
    except (TypeError, ValueError):
        base, cap = 1.0, 30.0
    # 아주 큰 attempt에서도 오버플로 없이 상한에 도달하게 한다.
    if n - 1 >= 40:
        return cap
    return min(cap, base * (2 ** (n - 1)))


def wake_config_from_agent(cfg: Any) -> WakeWordConfig:
    """AgentConfig 또는 dict에서 `wake_word` 설정을 꺼낸다."""
    raw = getattr(cfg, "raw", None)
    if isinstance(raw, dict):
        return WakeWordConfig.from_dict(raw.get("wake_word"))
    if isinstance(cfg, dict):
        return WakeWordConfig.from_dict(cfg.get("wake_word"))
    return WakeWordConfig()


# ---------------------------------------------------------------------------
# 호출어 정규화·매칭
# ---------------------------------------------------------------------------

_NON_WORD_RE = re.compile(r"[^0-9a-z가-힣ㄱ-ㅎㅏ-ㅣ\s]+")


def normalize_text(text: Any) -> str:
    """NFKC + 소문자 + 문장부호 제거 + 공백 정리."""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    s = _NON_WORD_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _compact(text: str) -> str:
    return normalize_text(text).replace(" ", "")


def _sorted_phrases(phrases: Sequence[str]) -> list[str]:
    """긴 호출어가 먼저 오도록 정렬(아키야 → 아키아 → 아키 순)."""
    items = [str(p) for p in phrases if str(p or "").strip()]
    return sorted(items, key=lambda p: len(_compact(p)), reverse=True)


def find_wake_phrase(text: Any, phrases: Sequence[str] = DEFAULT_WAKE_PHRASES) -> str | None:
    """발화에서 호출어를 찾으면 설정에 적힌 원래 표현을 돌려주고, 없으면 None.

    - 정확 일치: "아키야"
    - 문장 속 토큰: "아키야, 오늘 뭐 해?" / "아키 불렀어"
    - 조사 결합: "아키가" "아키야!" "aki야"
    - 띄어쓰기 오인식: "아 키 야"
    - 무관한 문장 거부: "오늘 날씨 어때?" / "아키텍처 좋다" → None
    """
    norm = normalize_text(text)
    if not norm:
        return None
    compact = norm.replace(" ", "")
    tokens = norm.split(" ")
    for raw_phrase in _sorted_phrases(phrases):
        p = _compact(raw_phrase)
        if not p:
            continue
        if compact == p:
            return raw_phrase
        for tok in tokens:
            if tok == p:
                return raw_phrase
            if tok.startswith(p) and tok[len(p) :] in _PARTICLES:
                return raw_phrase
    return None


def strip_leading_wake_phrase(text: Any, phrases: Sequence[str] = DEFAULT_WAKE_PHRASES) -> tuple[bool, str]:
    """문장 앞의 호출어를 떼어 (호출어 포함 여부, 나머지 문장)을 반환한다.

    "아키야 오늘 뭐 해?" → (True, "오늘 뭐 해?") / "아키야" → (True, "")
    호출어가 없으면 (False, 원문). 나머지 문장의 문장부호·대소문자는 원문을 유지한다.
    """
    raw = str(text or "").strip()
    norm = normalize_text(raw)
    if not norm:
        return False, ""
    tokens = norm.split(" ")
    best_len = 0
    best_n = 0
    for raw_phrase in _sorted_phrases(phrases):
        p = _compact(raw_phrase)
        if not p:
            continue
        acc = ""
        for i, tok in enumerate(tokens[:4], start=1):
            acc += tok
            if acc == p or (acc.startswith(p) and acc[len(p) :] in _PARTICLES):
                if len(p) > best_len:
                    best_len = len(p)
                    best_n = i
                break
            if len(acc) > len(p) + 2:
                break
    if best_len == 0:
        return False, raw
    orig_tokens = raw.split()
    consumed = 0
    idx = 0
    while idx < len(orig_tokens) and consumed < best_n:
        cleaned = normalize_text(orig_tokens[idx])
        if cleaned:
            consumed += len(cleaned.split(" "))
        idx += 1
    rest = " ".join(orig_tokens[idx:]).strip()
    return True, rest


# ---------------------------------------------------------------------------
# v1.19.6 호출어 오탐(대화 중 언급) 완화 — 실제 호출 판정
# ---------------------------------------------------------------------------


def phrase_is_vocative(phrase: Any) -> bool:
    """호격(부르는 말투)인지 — "아키야"·"아키아"는 True, 짧은 "아키"·"aki"는 False."""
    compact = _compact(phrase)
    if len(compact) < 3:
        return False
    return any(compact.endswith(suffix) for suffix in VOCATIVE_SUFFIXES)


def _token_matches(tokens: Sequence[str], phrases: Sequence[str]) -> list[tuple[int, int, str, int]]:
    """토큰 목록에서 호출어 후보를 모두 찾는다 — (시작 토큰, 끝 토큰(미포함), 설정 호출어, 길이)."""
    out: list[tuple[int, int, str, int]] = []
    sorted_phrases = _sorted_phrases(phrases)
    for start in range(len(tokens)):
        for raw_phrase in sorted_phrases:
            p = _compact(raw_phrase)
            if not p:
                continue
            acc = ""
            for end in range(start, min(len(tokens), start + 4)):
                acc += tokens[end]
                if acc == p or (acc.startswith(p) and acc[len(p) :] in _PARTICLES):
                    out.append((start, end + 1, raw_phrase, len(p)))
                    break
                if len(acc) > len(p) + 2:
                    break
    return out


def _strip_token_range(raw: str, start: int, end: int) -> str:
    """정규화 토큰 [start, end) 구간(호출어)을 원문에서 덜어 낸다(문장부호·대소문자 원문 유지).

    "아키야 오늘 뭐 해?"(0,1) → "오늘 뭐 해?" / "오늘 날씨 알려줬 아키야"(3,4) → "오늘 날씨 알려줬"
    """
    orig_tokens = raw.split()
    kept: list[str] = []
    idx = 0  # 지금까지 지나간 정규화 토큰 수
    for tok in orig_tokens:
        cleaned = normalize_text(tok)
        if not cleaned:
            # 문장부호만 있는 조각 — 호출어 뒤쪽이면 살리고 앞·안쪽이면 버린다.
            if idx >= end:
                kept.append(tok)
            continue
        width = len(cleaned.split(" "))
        if idx + width <= start or idx >= end:
            kept.append(tok)
        idx += width
    return re.sub(r"[ \t]+", " ", " ".join(kept)).strip()


def _is_leading_with_fillers(tokens: Sequence[str], start: int, filler_words: Sequence[str]) -> bool:
    """호출어 앞에 짧은 추임새(어/음/저기…)만 있는지 — 문장 중간 언급을 걸러 낸다."""
    if start <= 0:
        return True
    fillers = {normalize_text(w) for w in filler_words if str(w or "").strip()}
    return all(tok in fillers for tok in tokens[:start])


def _strip_leading_fillers(text: str, filler_words: Sequence[str]) -> str:
    """호출어 앞에 붙은 추임새("어, 아키야 …"의 "어,")를 남은 문장에서도 떼어 낸다."""
    fillers = {normalize_text(w) for w in filler_words if str(w or "").strip()}
    tokens = str(text or "").split()
    idx = 0
    dropped = False
    while idx < len(tokens):
        cleaned = normalize_text(tokens[idx])
        if not cleaned:
            idx += 1
            continue
        if cleaned in fillers:
            idx += 1
            dropped = True
            continue
        break
    if not dropped:
        return str(text or "").strip()
    rest = " ".join(tokens[idx:]).strip()
    return rest.lstrip(",.?!~·…、， ").strip()


@dataclass(slots=True, frozen=True)
class WakeDetection:
    """한 발화에 대한 호출 판정 결과 — 호출어(없으면 None), 남은 문장, 판정 이유."""

    phrase: str | None = None
    remainder: str = ""
    reason: str = WAKE_REJECT_NO_PHRASE
    matched_text: str = ""

    @property
    def matched(self) -> bool:
        return self.phrase is not None

    @property
    def reason_ko(self) -> str:
        return WAKE_REJECT_REASONS_KO.get(self.reason, "")


def detect_wake(
    text: Any,
    phrases: Sequence[str] = DEFAULT_WAKE_PHRASES,
    *,
    mention_guard: bool = True,
    short_phrase_alone: bool = True,
    filler_words: Sequence[str] = DEFAULT_FILLER_WORDS,
) -> WakeDetection:
    """v1.19.6: 호출어를 실제 '호출'로 볼지 판정한다(대화 중 언급 오탐 완화).

    - mention_guard=True: 호출어가 문장 맨 앞(짧은 추임새 허용)에 있어야 호출로 인정한다.
      "아키야 오늘 뭐 해?" → 호출 / "그런데 아키야 말이야" → 호출 아님(언급)
    - short_phrase_alone=True: 호격이 아닌 짧은 호출어("아키"·"aki")는 그것만 말했을 때만 인정한다.
      "아키" → 호출 / "아키 뭐 해" → 호출 아님(대화 중 이름 언급로 간주)
    - 두 옵션을 모두 끄면 예전(find_wake_phrase)처럼 문장 어디에 있어도 호출로 본다.
    """
    raw = str(text or "").strip()
    if not raw:
        return WakeDetection(None, "", WAKE_REJECT_EMPTY)
    norm = normalize_text(raw)
    if not norm:
        return WakeDetection(None, raw, WAKE_REJECT_EMPTY)
    tokens = norm.split(" ")
    matches = _token_matches(tokens, phrases)
    if not matches:
        return WakeDetection(None, raw, WAKE_REJECT_NO_PHRASE)
    # 가장 앞에서 시작하는 후보(동률이면 긴 호출어)를 쓴다.
    start, end, raw_phrase, _plen = min(matches, key=lambda m: (m[0], -m[3]))
    rest = _strip_token_range(raw, start, end)
    if mention_guard and start > 0 and _is_leading_with_fillers(tokens, start, filler_words):
        # 앞에 붙은 추임새는 남은 문장에서도 지운다("어, 아키야 뭐 해?" → "뭐 해?").
        rest = _strip_leading_fillers(rest, filler_words)
    if mention_guard and not _is_leading_with_fillers(tokens, start, filler_words):
        return WakeDetection(None, raw, WAKE_REJECT_NOT_LEADING, matched_text=raw_phrase)
    if short_phrase_alone and not phrase_is_vocative(raw_phrase) and rest.strip():
        return WakeDetection(None, raw, WAKE_REJECT_SHORT_ALONE, matched_text=raw_phrase)
    return WakeDetection(raw_phrase, rest, WAKE_MATCH_OK, matched_text=raw_phrase)


# ---------------------------------------------------------------------------
# STT 백엔드
# ---------------------------------------------------------------------------


class STTError(RuntimeError):
    """STT 오류 공통."""


class STTUnavailableError(STTError):
    """STT 패키지/모델을 사용할 수 없음."""


class TranscriptionError(STTError):
    """일시적 인식 실패(네트워크 요청 오류 등)."""


class STTBackend(ABC):
    """호출어 리스너가 쓰는 음성 인식 백엔드 인터페이스."""

    name: str = "base"

    @abstractmethod
    def transcribe(self, wav_bytes: bytes) -> str:
        """16kHz mono 16bit WAV 바이트를 텍스트로 변환한다(무음이면 빈 문자열)."""

    def close(self) -> None:
        return None


class SpeechRecognitionBackend(STTBackend):
    """SpeechRecognition 패키지의 Google Web Speech API(한국어) 백엔드. 가볍고 .exe 번들에 적합."""

    name = "speech_recognition"

    def __init__(
        self,
        language: str = "ko-KR",
        *,
        sr_module: Any = None,
        recognize: Callable[[bytes, str], str] | None = None,
    ) -> None:
        self.language = language
        self._recognize = recognize
        self._sr = sr_module
        if self._recognize is None and self._sr is None:
            try:
                import speech_recognition as sr  # lazy import
            except Exception as exc:  # pragma: no cover - 환경 의존
                raise STTUnavailableError(f"SpeechRecognition 패키지를 불러올 수 없습니다: {exc}") from exc
            self._sr = sr

    def transcribe(self, wav_bytes: bytes) -> str:
        if self._recognize is not None:
            return str(self._recognize(wav_bytes, self.language) or "").strip()
        sr = self._sr
        audio = sr.AudioData(wav_bytes, SAMPLE_RATE, SAMPLE_WIDTH)
        recognizer = sr.Recognizer()
        try:
            return str(recognizer.recognize_google(audio, language=self.language) or "").strip()
        except sr.UnknownValueError:
            return ""
        except sr.RequestError as exc:
            raise TranscriptionError(f"Google 음성 인식 요청 실패: {exc}") from exc


class FasterWhisperBackend(STTBackend):
    """faster-whisper 로컬 오프라인 백엔드(선택 설치). 모델은 첫 호출 시 준비한다."""

    name = "faster_whisper"

    def __init__(self, model_size: str = "small", language: str = "ko", *, model: Any = None) -> None:
        self.language = language
        self.model_size = model_size
        self._model = model
        if self._model is None:
            try:
                from faster_whisper import WhisperModel  # lazy import
            except Exception as exc:  # pragma: no cover - 환경 의존
                raise STTUnavailableError(f"faster-whisper 패키지를 불러올 수 없습니다: {exc}") from exc
            try:
                self._model = WhisperModel(model_size, device="cpu", compute_type="int8")
            except Exception as exc:  # pragma: no cover - 모델 다운로드 의존
                raise STTError(f"faster-whisper 모델 로드 실패: {exc}") from exc

    def transcribe(self, wav_bytes: bytes) -> str:
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tf.write(wav_bytes)
                tmp_path = tf.name
            segments, _info = self._model.transcribe(
                tmp_path, language=self.language, beam_size=1, vad_filter=False
            )
            return " ".join(str(getattr(seg, "text", "") or "").strip() for seg in segments).strip()
        except Exception as exc:
            raise TranscriptionError(f"faster-whisper 인식 실패: {exc}") from exc
        finally:
            if tmp_path:
                try:
                    Path(tmp_path).unlink(missing_ok=True)
                except OSError:
                    pass


def _module_available(module_name: str, finder: Callable[[str], Any] | None = None) -> bool:
    finder = finder or importlib.util.find_spec
    try:
        return finder(module_name) is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        return False


def resolve_stt_backend(
    requested: str = "auto", *, find_spec: Callable[[str], Any] | None = None
) -> tuple[str | None, str]:
    """설정값에 따라 STT 백엔드 이름을 고른다. (백엔드명 | None, 상태 메시지)."""
    req = str(requested or "auto").strip().lower().replace("-", "_")
    if req not in STT_BACKEND_CHOICES:
        return None, (
            f"[WARN] 마이크 호출(STT): 알 수 없는 stt_backend '{requested}' 입니다. "
            "auto·speech_recognition·faster_whisper 중 하나를 선택하세요."
        )
    if req == "auto":
        for name in _AUTO_ORDER:
            if _module_available(_STT_MODULES[name], find_spec):
                return name, f"STT 엔진: {name} (auto 선택, 설치 확인됨)"
        return None, (
            "[WARN] 마이크 호출(STT): 사용 가능한 음성 인식 엔진이 없습니다. "
            f"{_STT_INSTALL_HINT['speech_recognition']} 또는 {_STT_INSTALL_HINT['faster_whisper']} 후 다시 실행하세요."
        )
    if _module_available(_STT_MODULES[req], find_spec):
        return req, f"STT 엔진: {req} (설치 확인됨)"
    return None, f"[WARN] 마이크 호출(STT): '{req}' 패키지가 설치되어 있지 않습니다. {_STT_INSTALL_HINT[req]}"


def build_stt_backend(
    cfg: WakeWordConfig,
    *,
    find_spec: Callable[[str], Any] | None = None,
    backend_factory: Callable[[str, WakeWordConfig], STTBackend] | None = None,
) -> tuple[STTBackend | None, str]:
    """설정에 맞는 STT 백엔드를 만든다. 실패해도 예외 없이 (None, 안내문)을 반환한다."""
    name, status = resolve_stt_backend(cfg.stt_backend, find_spec=find_spec)
    if name is None:
        return None, status
    try:
        if backend_factory is not None:
            backend = backend_factory(name, cfg)
        elif name == "speech_recognition":
            backend = SpeechRecognitionBackend(language=cfg.language)
        else:
            backend = FasterWhisperBackend(model_size=cfg.whisper_model, language="ko")
    except Exception as exc:
        return None, f"[WARN] 마이크 호출(STT): {name} 초기화 실패 — {exc}"
    return backend, status


# ---------------------------------------------------------------------------
# 마이크 캡처 (PySide6.QtMultimedia)
# ---------------------------------------------------------------------------


class AudioCaptureError(RuntimeError):
    """마이크 장치가 없거나 입력을 시작할 수 없음."""


# ---------------------------------------------------------------------------
# v0.7.1 입력 장치 목록·선택·경고 (순수 함수 위주, 단위 테스트 가능)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class AudioInputDevice:
    """마이크 입력 장치 한 개(설명 문자열 = Qt `QAudioDevice.description()`)."""

    name: str
    is_default: bool = False

    @property
    def is_loopback(self) -> bool:
        return is_loopback_device_name(self.name)

    @property
    def is_virtual(self) -> bool:
        """v1.12.1: Voicemod·VB-Cable·Virtual Audio 등 가상 마이크인지."""
        return is_virtual_mic_name(self.name)


def is_loopback_device_name(name: Any) -> bool:
    """장치 이름이 실제 마이크가 아니라 PC 소리를 되돌려 받는 가상 장치인지 판별한다."""
    text = str(name or "").strip().casefold()
    if not text:
        return False
    return any(keyword in text for keyword in LOOPBACK_DEVICE_KEYWORDS)


def loopback_device_warning(name: Any) -> str:
    """되돌림 장치면 경고 문구를, 아니면 빈 문자열을 돌려준다."""
    return LOOPBACK_DEVICE_WARNING if is_loopback_device_name(name) else ""


def is_virtual_mic_name(name: Any) -> bool:
    """v1.12.1: 장치 이름이 Voicemod·VB-Cable·Virtual Audio 등 가상 마이크인지 판별한다."""
    text = str(name or "").strip().casefold()
    if not text:
        return False
    if is_loopback_device_name(text):
        return True
    return any(keyword in text for keyword in VIRTUAL_MIC_KEYWORDS)


def virtual_mic_warning(name: Any) -> str:
    """v1.12.1: 가상 마이크면 한국어 경고 1줄, 아니면 빈 문자열."""
    return VIRTUAL_MIC_WARNING if is_virtual_mic_name(name) else ""


def _raw_device_description(dev: Any) -> str:
    try:
        if dev is None:
            return ""
        if hasattr(dev, "isNull") and dev.isNull():
            return ""
        return str(dev.description() or "").strip()
    except Exception:
        return ""


def _raw_device_is_default(dev: Any) -> bool:
    try:
        if hasattr(dev, "isDefault"):
            return bool(dev.isDefault())
    except Exception:
        return False
    return False


def _convert_audio_input_devices(raw_devices: Sequence[Any], default_desc: str = "") -> list[AudioInputDevice]:
    out: list[AudioInputDevice] = []
    default_key = str(default_desc or "").strip().casefold()
    for dev in raw_devices or []:
        if isinstance(dev, AudioInputDevice):
            if dev.name:
                out.append(dev)
            continue
        desc = _raw_device_description(dev)
        if not desc:
            continue
        is_def = _raw_device_is_default(dev) or (bool(default_key) and desc.casefold() == default_key)
        out.append(AudioInputDevice(name=desc, is_default=is_def))
    return out


def list_audio_input_devices(provider: Callable[[], Any] | None = None) -> list[AudioInputDevice]:
    """입력 장치 목록을 반환한다. Qt/PySide6가 없거나 조회에 실패하면 빈 목록을 돌려준다.

    `provider`는 테스트용으로 Qt 장치 객체 목록(또는 AudioInputDevice 목록)을 돌려주는 함수다.
    """
    default_desc = ""
    if provider is None:
        try:
            from PySide6.QtMultimedia import QMediaDevices
        except Exception:
            return []
        try:
            raw = list(QMediaDevices.audioInputs())
        except Exception:
            return []
        try:
            default_desc = _raw_device_description(QMediaDevices.defaultAudioInput())
        except Exception:
            default_desc = ""
        return _convert_audio_input_devices(raw, default_desc)
    try:
        raw = list(provider())
    except Exception:
        return []
    return _convert_audio_input_devices(raw)


def resolve_input_device_name(requested: Any, devices: Sequence[AudioInputDevice]) -> tuple[str, bool]:
    """요청한 이름의 장치를 목록에서 찾아 (실제 사용할 이름, 기본 장치로 폴백했는지)를 돌려준다.

    `requested`가 비어 있으면 시스템 기본(is_default, 없으면 첫 장치) 이름을 쓴다.
    요청한 장치가 목록에 없으면(분리·이름 변경) 시스템 기본으로 폴백하고 두 번째 값을 True로 한다.
    """
    req = str(requested or "").strip()
    devs = [d for d in devices or [] if str(getattr(d, "name", "") or "").strip()]
    if req:
        for dev in devs:
            if dev.name.strip().casefold() == req.casefold():
                return dev.name.strip(), False
    default_name = ""
    for dev in devs:
        if getattr(dev, "is_default", False):
            default_name = dev.name.strip()
            break
    if not default_name and devs:
        default_name = devs[0].name.strip()
    return default_name, bool(req)


def find_audio_input_device(devices: Sequence[Any], requested_name: Any) -> Any | None:
    """Qt 장치 객체 목록에서 description이 요청 이름과 일치하는 장치를 찾는다(없으면 None)."""
    req = str(requested_name or "").strip().casefold()
    if not req:
        return None
    for dev in devices or []:
        if _raw_device_description(dev).casefold() == req:
            return dev
    return None


def format_device_display_label(device: AudioInputDevice) -> str:
    """설정 드롭다운에 표시할 장치 라벨(이름 + 기본/경고 태그)."""
    tags: list[str] = []
    if device.is_default:
        tags.append("시스템 기본")
    if device.is_loopback:
        tags.append("⚠ PC 소리 되돌림")
    elif device.is_virtual:
        tags.append("⚠ 가상 마이크")
    return f"{device.name}  [{', '.join(tags)}]" if tags else device.name


def format_missing_device_label(name: str) -> str:
    """설정에는 있으나 지금 연결되어 있지 않은 장치를 드롭다운에 보여 줄 라벨."""
    return f"{str(name or '').strip()}  [지금 연결 안 됨 — 기본 장치로 폴백]"


def format_wake_test_notice(has_listener: bool, device_name: str = "") -> str:
    """트레이 `🔊 "아키야" 호출 테스트` 결과를 알림으로 보여 줄 문장."""
    if not has_listener:
        return "호출 응답을 재생했어요. 질문 듣기는 비활성입니다(마이크/STT 엔진 확인 필요)."
    dev = str(device_name or "").strip()
    if dev:
        return f"호출 응답을 재생한 뒤 듣는 중으로 전환됩니다 (입력: {dev})."
    return "호출 응답을 재생한 뒤 듣는 중으로 전환됩니다."


class AudioSource(Protocol):
    def open(self) -> None:
        ...

    def read_chunk(self, max_samples: int = ..., timeout_sec: float = ...) -> bytes | None:
        ...

    def close(self) -> None:
        ...


class QtAudioSource:
    """PySide6.QtMultimedia `QAudioSource` pull-mode 캡처 (16kHz mono Int16 little-endian).

    v0.7.1: `device_name`이 있으면 그 이름(`QAudioDevice.description()`)의 장치를 연다.
    지정 장치가 사라졌으면(분리·이름 변경) `open_warnings`에 `[WARN]` 안내를 남기고
    시스템 기본 입력 장치로 폴백한다(크래시 없음).
    """

    name = "qtmultimedia"

    def __init__(self, sample_rate: int = SAMPLE_RATE, device_name: str = "") -> None:
        self.sample_rate = int(sample_rate)
        self.device_name = str(device_name or "").strip()
        self._source: Any = None
        self._io: Any = None
        self._loop: Any = None
        self._event_loop_cls: Any = None
        self.device_description = ""
        self.open_warnings: list[str] = []

    def open(self) -> None:
        try:
            from PySide6.QtCore import QEventLoop
            from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
        except Exception as exc:
            raise AudioCaptureError(f"PySide6.QtMultimedia를 불러올 수 없습니다: {exc}") from exc
        try:
            all_devices = list(QMediaDevices.audioInputs())
        except Exception:
            all_devices = []
        try:
            default_device = QMediaDevices.defaultAudioInput()
        except Exception as exc:
            raise AudioCaptureError(f"마이크 장치 조회 실패: {exc}") from exc

        device: Any = None
        if self.device_name:
            device = find_audio_input_device(all_devices, self.device_name)
            if device is None:
                self.open_warnings.append(
                    f"[WARN] 지정한 마이크 입력 장치 '{self.device_name}'를 찾을 수 없어요"
                    "(USB 분리 또는 이름 변경). 시스템 기본 입력 장치로 대신 엽니다."
                )
        if device is None:
            device = default_device
        if device is None or device.isNull():
            raise AudioCaptureError("마이크 입력 장치를 찾지 못했어요.")

        fmt = QAudioFormat()
        fmt.setSampleRate(self.sample_rate)
        fmt.setChannelCount(CHANNELS)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        try:
            supported = bool(device.isFormatSupported(fmt))
        except Exception:
            supported = True
        if not supported:
            raise AudioCaptureError(
                f"마이크가 {self.sample_rate}Hz 모노 16비트 입력 형식을 지원하지 않아요. "
                "Windows 소리 설정에서 기본 입력 장치를 확인해 주세요."
            )

        try:
            self._source = QAudioSource(device, fmt)
            self._source.setBufferSize(self.sample_rate * SAMPLE_WIDTH * 2)  # 약 2초
            self._io = self._source.start()
        except Exception as exc:
            raise AudioCaptureError(f"마이크 입력을 시작하지 못했어요: {exc}") from exc
        if self._io is None:
            raise AudioCaptureError("마이크 입력을 시작하지 못했어요. Windows 개인정보 보호에서 마이크 접근을 허용해 주세요.")
        self._loop = QEventLoop()
        self._event_loop_cls = QEventLoop
        try:
            self.device_description = str(device.description() or "")
        except Exception:
            self.device_description = ""

    def read_chunk(self, max_samples: int = int(SAMPLE_RATE * CHUNK_SEC), timeout_sec: float = 0.5) -> bytes:
        if self._io is None:
            return b""
        need = max(SAMPLE_WIDTH, int(max_samples) * SAMPLE_WIDTH)
        buf = bytearray()
        deadline = time.monotonic() + max(0.01, float(timeout_sec))
        while len(buf) < need:
            try:
                data = self._io.read(need - len(buf))
            except Exception:
                data = None
            if data:
                buf.extend(bytes(data))
                continue
            if time.monotonic() >= deadline:
                break
            if self._loop is not None and self._event_loop_cls is not None:
                try:
                    self._loop.processEvents(self._event_loop_cls.ProcessEventsFlag.AllEvents, 20)
                except Exception:
                    time.sleep(0.01)
            else:
                time.sleep(0.01)
        return bytes(buf)

    def close(self) -> None:
        source = self._source
        self._source = None
        self._io = None
        self._loop = None
        if source is not None:
            try:
                source.stop()
            except Exception:
                pass


def make_audio_source(device_name: str = "") -> AudioSource:
    """마이크 캡처 소스(PySide6.QtMultimedia)를 만든다. device_name이 있으면 그 장치를 연다."""
    return QtAudioSource(device_name=device_name)


def probe_audio_inputs() -> tuple[bool, str]:
    """오디오 입력 장치를 조회한다. (사용 가능 여부, 한국어 안내)."""
    try:
        from PySide6.QtMultimedia import QMediaDevices  # noqa: F401 - import 확인
    except Exception as exc:
        return False, f"PySide6.QtMultimedia를 불러올 수 없습니다 ({exc})"
    try:
        # QMediaDevices.audioInputs()는 QCoreApplication 없이도 동작한다(앱 객체를 만들면 이후 QApplication 생성과 충돌 가능).
        devices = list_audio_input_devices()
    except Exception as exc:
        return False, f"오디오 입력 장치 조회 실패 ({exc})"
    if not devices:
        return False, "마이크 입력 장치를 찾지 못했습니다 (Windows 소리 설정에서 입력 장치를 확인하세요)"
    return True, f"마이크 {len(devices)}개"


# ---------------------------------------------------------------------------
# 오디오 유틸 + VAD
# ---------------------------------------------------------------------------


def rms_energy(samples: Sequence[int]) -> float:
    """int16 PCM 샘플의 RMS 에너지."""
    n = len(samples)
    if n == 0:
        return 0.0
    total = 0.0
    for x in samples:
        fx = float(x)
        total += fx * fx
    return math.sqrt(total / n)


def pcm16_bytes_to_samples(data: bytes | bytearray | memoryview) -> list[int]:
    raw = bytes(data)
    if len(raw) % 2:
        raw = raw[:-1]
    if not raw:
        return []
    return list(struct.unpack(f"<{len(raw) // 2}h", raw))


def compute_level_percent(samples_or_rms: Sequence[int] | float) -> int:
    """int16 PCM 샘플(또는 이미 구한 RMS)을 0~100% 입력 레벨로 변환한다(순수 함수).

    -60dB(≈RMS 33) 이하는 0%, 0dB(풀스케일 32768)는 100%인 로그 스케일이다.
    ``energy_threshold`` 기본값 450(RMS)은 약 38%로 표시된다.
    """
    if isinstance(samples_or_rms, (int, float)):
        rms = float(samples_or_rms)
    else:
        rms = rms_energy(samples_or_rms)
    if math.isnan(rms) or math.isinf(rms) or rms <= 0.0:
        return 0
    if rms >= LEVEL_FULL_SCALE_RMS:
        return 100
    db = 20.0 * math.log10(rms / LEVEL_FULL_SCALE_RMS)
    if db <= LEVEL_MIN_DB:
        return 0
    if db >= LEVEL_MAX_DB:
        return 100
    return int(round((db - LEVEL_MIN_DB) / (LEVEL_MAX_DB - LEVEL_MIN_DB) * 100.0))


def level_percent_to_text(level_percent: int) -> str:
    """레벨 숫자를 사용자가 바로 이해할 짧은 문장으로 바꾼다."""
    pct = max(0, min(100, int(level_percent)))
    if pct < 5:
        return f"입력 레벨: {pct}% (거의 무음 — 마이크 장치를 확인해 보세요)"
    if pct < 30:
        return f"입력 레벨: {pct}% (작은 소리)"
    return f"입력 레벨: {pct}% (소리 들어오는 중)"


def format_recent_transcripts(entries: Sequence[str], limit: int = MAX_RECENT_TRANSCRIPTS) -> str:
    """최근 STT 결과(마지막 limit건)를 표시 문자열로 만든다(비어 있으면 무음 안내)."""
    items = [str(e).strip() for e in (entries or []) if str(e).strip()]
    if not items:
        return EMPTY_TRANSCRIPT_PLACEHOLDER
    keep = max(1, int(limit))
    return "\n".join(f"· {item}" for item in items[-keep:])


def format_input_diagnostics(
    level_percent: int,
    active_device: str = "",
    recent: Sequence[str] | None = None,
    *,
    running: bool = True,
    stt_name: str = "",
) -> str:
    """설정 창 '음성 호출' 탭의 입력 레벨·마지막 들린 문장 안내 문자열."""
    if not running:
        return (
            "입력 레벨: — (호출어 리스너가 꺼져 있어요)\n"
            f"최근 들린 문장: {EMPTY_TRANSCRIPT_PLACEHOLDER}"
        )
    lines = [level_percent_to_text(level_percent)]
    dev_text = str(active_device or "").strip()
    if dev_text:
        lines.append(f"사용 중인 입력 장치: {dev_text}")
        mic_warn = virtual_mic_warning(dev_text)
        if mic_warn:
            lines.append(f"⚠ {mic_warn}")
    lines.append("최근 들린 문장:")
    lines.append(format_recent_transcripts(list(recent or [])))
    if str(stt_name or "").strip():
        lines.append(f"STT: {str(stt_name).strip()}")
    return "\n".join(lines)


def encode_wav_pcm16(samples: Sequence[int], sample_rate: int = SAMPLE_RATE) -> bytes:
    """int16 샘플 목록을 WAV(PCM 16bit mono) 바이트로 만든다."""
    pcm = struct.pack(f"<{len(samples)}h", *[max(-32768, min(32767, int(s))) for s in samples]) if samples else b""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm)
    return buf.getvalue()


class VoiceActivitySegmenter:
    """RMS 에너지 기반 VAD 필터. 말소리 구간만 잘라 돌려주고 무음은 버린다."""

    def __init__(self, cfg: WakeWordConfig, sample_rate: int = SAMPLE_RATE) -> None:
        self.cfg = cfg
        self.sample_rate = int(sample_rate)
        self._preroll: list[list[int]] = []
        self._preroll_samples = 0
        self._speech: list[int] = []
        self._speaking = False
        self._silence_samples = 0
        self._voiced_samples = 0

    def reset(self) -> None:
        self._preroll = []
        self._preroll_samples = 0
        self._speech = []
        self._speaking = False
        self._silence_samples = 0
        self._voiced_samples = 0

    def feed(self, samples: Sequence[int]) -> list[list[int]]:
        """청크를 넣으면 완성된 '말소리 구간' 목록을 반환한다(보통 0개 또는 1개)."""
        if not samples:
            return []
        cfg = self.cfg
        n = len(samples)
        loud = rms_energy(samples) >= cfg.energy_threshold

        if not self._speaking:
            self._preroll.append(list(samples))
            self._preroll_samples += n
            max_pre = int(max(0.0, cfg.preroll_sec) * self.sample_rate)
            while len(self._preroll) > 1 and self._preroll_samples - len(self._preroll[0]) >= max_pre:
                self._preroll_samples -= len(self._preroll.pop(0))
            if loud:
                self._speaking = True
                self._speech = [s for chunk in self._preroll for s in chunk]
                self._voiced_samples = n
                self._silence_samples = 0
                self._preroll.clear()
                self._preroll_samples = 0
            return []

        self._speech.extend(samples)
        if loud:
            self._silence_samples = 0
            self._voiced_samples += n
        else:
            self._silence_samples += n

        dur = len(self._speech) / self.sample_rate
        silence_dur = self._silence_samples / self.sample_rate
        voiced_dur = self._voiced_samples / self.sample_rate
        if silence_dur >= cfg.silence_sec or dur >= cfg.max_phrase_sec:
            segment = self._speech
            keep = voiced_dur >= cfg.min_speech_sec
            self.reset()
            return [segment] if keep else []
        return []


# ---------------------------------------------------------------------------
# 백그라운드 리스너 + 에코 방지 pause/resume
# ---------------------------------------------------------------------------


class _ThreadTimer:
    def __init__(self, delay: float, fn: Callable[[], None]) -> None:
        self._timer = threading.Timer(max(0.0, float(delay)), fn)
        self._timer.daemon = True
        self._timer.start()

    def cancel(self) -> None:
        self._timer.cancel()


def _make_thread_timer(delay: float, fn: Callable[[], None]) -> _ThreadTimer:
    return _ThreadTimer(delay, fn)


class WakeWordListener:
    """백그라운드 마이크 리스너.

    - 무음 구간은 `VoiceActivitySegmenter`가 걸러 STT 호출이 일어나지 않는다.
    - `pause()` 중에는 마이크 입력을 읽어서 버리고 세그먼트를 초기화한다(TTS 에코 차단).
    - `resume(delay_sec)`은 재생 종료 뒤 0.3~0.5초 지연 후 리스너를 다시 연다.
    """

    def __init__(
        self,
        cfg: WakeWordConfig,
        *,
        on_result: Callable[[str, str | None], None],
        stt_backend: STTBackend | None,
        audio_factory: Callable[[], AudioSource] | None = None,
        on_error: Callable[[str], None] | None = None,
        stt_status: str = "",
        timer_factory: Callable[[float, Callable[[], None]], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sample_rate: int = SAMPLE_RATE,
        chunk_sec: float = CHUNK_SEC,
        on_restart: Callable[[int, float, str], None] | None = None,
        event_logger: Any | None = None,
        voice_verifier: Callable[[Sequence[int], int], Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self.on_result = on_result
        self.on_error = on_error
        self.on_restart = on_restart
        self.event_logger = event_logger
        self.voice_verifier = voice_verifier
        self.stt_backend = stt_backend
        self.stt_status = stt_status
        self.requested_device_name = str(getattr(cfg, "input_device", "") or "").strip()
        if audio_factory is None:
            self._audio_factory = lambda: make_audio_source(self.requested_device_name)
        else:
            self._audio_factory = audio_factory
        self._timer_factory = timer_factory or _make_thread_timer
        self._clock = clock
        self._sample_rate = int(sample_rate)
        self._chunk_samples = max(1, int(self._sample_rate * chunk_sec))
        self._segmenter = VoiceActivitySegmenter(cfg, sample_rate=self._sample_rate)
        self._pause_event = threading.Event()
        self._reset_event = threading.Event()
        self._stop_event = threading.Event()
        # v1.19.6 사용자 요청 '마이크 수음 중지' — 스트림을 닫고 스레드를 끝내 호출어 감지도 완전히 멈춘다.
        self._muted = False
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._resume_timer: Any = None
        self._audio: AudioSource | None = None
        self._last_error = ""
        self._cooldown_until = 0.0
        self.transcribe_calls = 0
        self.phrase_hits = 0
        self.last_transcript = ""
        self.last_heard_at: float | None = None
        self.pause_count = 0
        self.resume_count = 0
        self.resume_calls: list[float | None] = []
        # v0.7.1 진단 상태(설정 창 레벨 미터·최근 들린 문장)
        self.active_device_name = ""
        self.open_warnings: list[str] = []
        self.last_level_percent = 0
        self.recent_transcripts: list[str] = []
        # v1.4.0 워치독·Voice ID 진단 상태
        self.restart_count = 0
        self.last_restart_reason = ""
        self.last_restart_delay = 0.0
        self.restart_history: list[dict[str, Any]] = []
        self._restarting = False
        self.voice_id_rejects = 0
        self.voice_id_last = ""
        self.voice_id_checks = 0
        # v1.19.6 오탐 완화 진단 — 언급만 하고 지나간 호출어(호출로 보지 않은 횟수)
        self.mention_ignored = 0
        self.last_mention_ignored_reason = ""

    @property
    def is_running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive() and not self._stop_event.is_set())

    @property
    def listener_state(self) -> str:
        """muted | running | paused | restarting | stopped"""
        if self._muted:
            return "muted"
        if not self.is_running:
            return "stopped"
        if self._restarting:
            return "restarting"
        if self._pause_event.is_set():
            return "paused"
        return "running"

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    @property
    def is_muted(self) -> bool:
        """v1.19.6: 사용자가 마이크 수음을 끈 상태인지(스트림·감지 모두 중지)."""
        return bool(self._muted)

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def stt_backend_name(self) -> str:
        return getattr(self.stt_backend, "name", "stt")

    def diagnostics(self) -> dict[str, Any]:
        """설정 창 레벨 미터·최근 들린 문장 표시용 스냅샷(v0.7.1 + v1.4.0 워치독·Voice ID)."""
        with self._lock:
            recent = list(self.recent_transcripts)
        active_dev = str(self.active_device_name or "")
        requested_dev = str(self.requested_device_name or "")
        mic_name = active_dev or requested_dev
        return {
            "level": int(self.last_level_percent),
            "active_device": active_dev,
            "requested_device": requested_dev,
            "is_virtual_mic": bool(is_virtual_mic_name(mic_name)),
            "mic_warning": virtual_mic_warning(mic_name),
            "recent": recent,
            "running": bool(self.is_running),
            "paused": bool(self.is_paused),
            "muted": bool(self._muted),
            "state": self.listener_state,
            "last_error": str(self._last_error or ""),
            "stt": self.stt_backend_name,
            "phrase_hits": int(self.phrase_hits),
            "watchdog_enabled": bool(self.cfg.watchdog_enabled),
            "restart_count": int(self.restart_count),
            "last_restart_reason": str(self.last_restart_reason or ""),
            "last_restart_delay": float(self.last_restart_delay),
            "voice_id_checks": int(self.voice_id_checks),
            "voice_id_rejects": int(self.voice_id_rejects),
            "voice_id_last": str(self.voice_id_last or ""),
            "mention_ignored": int(self.mention_ignored),
            "mention_ignored_reason": str(self.last_mention_ignored_reason or ""),
            "mention_guard": bool(getattr(self.cfg, "mention_guard", True)),
            "short_phrase_alone": bool(getattr(self.cfg, "short_phrase_alone", True)),
        }

    def _log_event(self, method: str, *args: Any, **kwargs: Any) -> None:
        """이벤트 로거 호출 — 로거가 없거나 오류를 내도 호출어 흐름을 막지 않는다."""
        lg = self.event_logger
        if lg is None:
            return
        fn = getattr(lg, method, None)
        if not callable(fn):
            return
        try:
            fn(*args, **kwargs)
        except Exception:
            pass

    def start(self) -> tuple[bool, str]:
        if self._muted:
            self._last_error = "마이크 수음이 중지되어 있어요 — HUD의 마이크 버튼으로 다시 켜 주세요."
            return False, self._last_error
        if not self.cfg.enabled:
            self._last_error = "음성 호출이 설정에서 꺼져 있습니다 (wake_word.enabled=false)."
            return False, self._last_error
        if self.stt_backend is None:
            self._last_error = self.stt_status or (
                "[WARN] 마이크 호출(STT): 음성 인식 엔진을 사용할 수 없습니다. "
                "`pip install SpeechRecognition` 후 다시 실행하세요."
            )
            return False, self._last_error
        with self._lock:
            if self.is_running:
                return True, f"호출어 대기 중 (STT={self.stt_backend_name})"
            self._stop_event.clear()
            self._pause_event.clear()
            self._reset_event.clear()
            self._cooldown_until = 0.0
            self._segmenter.reset()
            self._restarting = False
            self._thread = threading.Thread(target=self._run, name="aki-wake-listener", daemon=True)
            self._thread.start()
        first_phrase = self.cfg.phrases[0] if self.cfg.phrases else "아키야"
        self._log_event(
            "start",
            device=self.requested_device_name or "시스템 기본",
            stt=self.stt_backend_name,
            phrases=list(self.cfg.phrases or []),
        )
        return True, f"호출어 대기 시작 (STT={self.stt_backend_name}, '{first_phrase}' 감지)"

    def stop(self, timeout_sec: float = 1.5) -> None:
        self._stop_event.set()
        with self._lock:
            self._cancel_resume_timer_locked()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=timeout_sec)
        self._thread = None
        self._restarting = False
        self._log_event("stop", reason="stop")

    def pause(self) -> None:
        """TTS 재생 직전에 호출: 즉시 리스너를 멈추고 버퍼를 비운다."""
        with self._lock:
            self._cancel_resume_timer_locked()
            self._pause_event.set()
            self._reset_event.set()
            self.pause_count += 1

    def mute(self, timeout_sec: float = 1.5) -> None:
        """v1.19.6 '마이크 수음 중지' — 마이크 스트림을 닫고 리스너 스레드를 끝낸다.

        TTS 중 에코 방지용 `pause()`와 달리 장치를 정말 닫으므로 Windows 마이크 표시가 꺼지고
        CPU·네트워크(STT) 쓰기도 없다. `unmute()`가 다시 켜기 전까지는 `start()`·`resume()`도 무시된다.
        """
        with self._lock:
            self._muted = True
            self._cancel_resume_timer_locked()
            self._pause_event.set()
            self._reset_event.set()
        self.stop(timeout_sec=timeout_sec)
        self._log_event("mute")

    def unmute(self) -> tuple[bool, str]:
        """v1.19.6 마이크 수음 재개 — 리스너 스레드를 새로 열고 호출어 감지를 다시 시작한다."""
        with self._lock:
            self._muted = False
            self._pause_event.clear()
            self._reset_event.clear()
        self._log_event("unmute")
        return self.start()

    def resume(self, delay_sec: float | None = None) -> None:
        """TTS 재생 종료 후 호출: delay_sec(기본 0.4초) 뒤 리스너 재개."""
        if self._muted:
            # 수음 중지 상태에서는 TTS 재생 뒤 재개 요청도 무시한다(마이크를 다시 열지 않음).
            return
        delay = self.cfg.resume_delay_sec if delay_sec is None else float(delay_sec)
        with self._lock:
            self._cancel_resume_timer_locked()
            self.resume_count += 1
            self.resume_calls.append(None if delay_sec is None else float(delay_sec))
            if delay <= 0:
                self._do_resume_locked()
            else:
                self._resume_timer = self._timer_factory(delay, self._on_resume_timer)

    def _on_resume_timer(self) -> None:
        with self._lock:
            self._resume_timer = None
            self._do_resume_locked()

    def _do_resume_locked(self) -> None:
        if self._muted:
            return
        self._pause_event.clear()
        self._reset_event.set()
        self._cooldown_until = 0.0

    def _cancel_resume_timer_locked(self) -> None:
        timer = self._resume_timer
        self._resume_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _notify_error(self, msg: str) -> None:
        self._last_error = msg
        logger.warning("[호출어] %s", msg)
        self._log_event("error", msg)
        if self.on_error is not None:
            try:
                self.on_error(msg)
            except Exception:
                logger.exception("[호출어] on_error 처리 중 예외")

    def _run(self) -> None:
        """v1.4.0: 워치독 루프. 세션이 오류로 끝나면 지수 백오프(상한 포함)로 자동 재시작한다."""
        attempt = 0
        try:
            while not self._stop_event.is_set():
                session_started = self._clock()
                status, detail = self._run_session()
                if self._stop_event.is_set() or status == "stopped":
                    break
                if status == "stream_end":
                    # 테스트용 스크립트 소스/정상 스트림 종료 — 오류가 아니므로 재시작하지 않는다.
                    break
                if not self.cfg.watchdog_enabled:
                    break
                stable_sec = float(getattr(self.cfg, "watchdog_reset_after_sec", 60.0) or 0.0)
                if stable_sec > 0.0 and (self._clock() - session_started) >= stable_sec:
                    attempt = 0
                attempt += 1
                delay = compute_restart_delay(
                    attempt,
                    float(getattr(self.cfg, "watchdog_backoff_sec", 1.0) or 1.0),
                    float(getattr(self.cfg, "watchdog_backoff_max_sec", 30.0) or 30.0),
                )
                self.restart_count += 1
                self.last_restart_reason = str(detail or status)
                self.last_restart_delay = float(delay)
                with self._lock:
                    self.restart_history.append(
                        {
                            "attempt": int(attempt),
                            "delay_sec": round(float(delay), 3),
                            "reason": self.last_restart_reason[:160],
                            "at": round(float(self._clock()), 3),
                        }
                    )
                    if len(self.restart_history) > 10:
                        del self.restart_history[:-10]
                    self._restarting = True
                logger.warning(
                    "[호출어] 워치독 재시작 #%d (%.1f초 뒤): %s", attempt, delay, self.last_restart_reason
                )
                self._log_event(
                    "restart",
                    attempt=attempt,
                    delay_sec=delay,
                    reason=self.last_restart_reason,
                    max_delay_sec=float(getattr(self.cfg, "watchdog_backoff_max_sec", 30.0) or 30.0),
                )
                if self.on_restart is not None:
                    try:
                        self.on_restart(attempt, float(delay), self.last_restart_reason)
                    except Exception:
                        logger.exception("[호출어] on_restart 처리 중 예외")
                if self._stop_event.wait(delay):
                    break
                self._restarting = False
        except Exception as exc:  # pragma: no cover - 방어적
            logger.exception("[호출어] 워치독 루프 예외")
            self._notify_error(f"[WARN] 호출어 리스너 오류: {exc}")
        finally:
            self._restarting = False
            self._audio = None
            self.last_level_percent = 0
            self._stop_event.set()

    def _run_session(self) -> tuple[str, str]:
        """리스너 한 세션(마이크 열기 → 읽기 루프). (종료 상태, 사유)를 반환한다."""
        audio: AudioSource | None = None
        try:
            try:
                audio = self._audio_factory()
                self._audio = audio
                audio.open()
            except Exception as exc:
                msg = (
                    f"[WARN] 마이크 입력 장치를 열 수 없어요: {exc} "
                    "(Windows 설정 > 개인정보 보호 > 마이크 접근을 확인하세요)"
                )
                self._notify_error(msg)
                return "open_error", msg

            # v0.7.1: 실제 열린 장치 이름과 폴백 경고(지정 장치 분리·이름 변경 시 기본 장치로 열림)
            desc = str(getattr(audio, "device_description", "") or "").strip()
            if desc:
                self.active_device_name = desc
            open_warnings = list(getattr(audio, "open_warnings", None) or [])
            self._log_event(
                "device",
                active=desc or self.active_device_name,
                requested=self.requested_device_name,
                warnings=open_warnings,
            )
            for warn_text in open_warnings:
                msg = str(warn_text or "").strip()
                if msg:
                    with self._lock:
                        self.open_warnings.append(msg)
                    self._notify_error(msg)

            last_data_at = self._clock()
            read_errors = 0
            while not self._stop_event.is_set():
                if self._pause_event.is_set():
                    if self._reset_event.is_set():
                        self._segmenter.reset()
                        self._reset_event.clear()
                    last_data_at = self._clock()
                    # pause 중에도 마이크 버퍼를 읽어 버려 복귀 직후 TTS 에코가 들어오지 않게 한다.
                    try:
                        paused_chunk = audio.read_chunk(self._chunk_samples, timeout_sec=0.05)
                        self._note_chunk_level(paused_chunk)
                    except Exception:
                        time.sleep(0.05)
                    continue

                try:
                    chunk = audio.read_chunk(self._chunk_samples, timeout_sec=0.5)
                    read_errors = 0
                except Exception as exc:
                    read_errors += 1
                    self._notify_error(f"[WARN] 마이크 입력 읽기 실패: {exc}")
                    if read_errors >= 3:
                        return "read_error", f"마이크 입력 읽기 실패: {exc}"
                    time.sleep(0.2)
                    continue
                if chunk is None:
                    return "stream_end", "오디오 스트림 종료(장치 분리 또는 테스트)"  # 테스트/스트림 종료
                if self._stop_event.is_set():
                    return "stopped", ""
                if self._pause_event.is_set():
                    continue
                if not chunk:
                    # v1.4.0: 마이크 스트림이 빈 청크만 계속 주면(멈춤) 워치독이 재시작한다.
                    stall_sec = float(getattr(self.cfg, "watchdog_stall_sec", 20.0) or 0.0)
                    if stall_sec > 0.0 and (self._clock() - last_data_at) >= stall_sec:
                        msg = f"[WARN] 마이크 입력이 {stall_sec:.0f}초 동안 비어 있어 리스너를 재시작합니다"
                        self._notify_error(msg)
                        return "stall", msg
                    continue
                last_data_at = self._clock()
                if self._reset_event.is_set():
                    self._segmenter.reset()
                    self._reset_event.clear()

                samples = pcm16_bytes_to_samples(chunk)
                if not samples:
                    continue
                self.last_level_percent = compute_level_percent(samples)
                self._log_event("level", self.last_level_percent)
                now = self._clock()
                if now < self._cooldown_until:
                    continue
                for segment in self._segmenter.feed(samples):
                    if self._stop_event.is_set() or self._pause_event.is_set():
                        break
                    self._process_segment(segment)
            return "stopped", ""
        except Exception as exc:  # pragma: no cover - 방어적
            logger.exception("[호출어] 리스너 예외")
            msg = f"[WARN] 호출어 리스너 오류: {exc}"
            self._notify_error(msg)
            return "unexpected", msg
        finally:
            if audio is not None:
                try:
                    audio.close()
                except Exception:
                    pass
            self._audio = None
            self.last_level_percent = 0

    def _note_chunk_level(self, chunk: bytes | None) -> None:
        if not chunk:
            return
        samples = pcm16_bytes_to_samples(chunk)
        if samples:
            self.last_level_percent = compute_level_percent(samples)

    def _record_recent_transcript(self, text: str) -> None:
        entry = str(text or "").strip() or EMPTY_TRANSCRIPT_PLACEHOLDER
        with self._lock:
            self.recent_transcripts.append(entry)
            if len(self.recent_transcripts) > MAX_RECENT_TRANSCRIPTS:
                del self.recent_transcripts[:-MAX_RECENT_TRANSCRIPTS]

    def _process_segment(self, samples: Sequence[int]) -> None:
        if self._pause_event.is_set() or self._stop_event.is_set():
            return
        wav_bytes = encode_wav_pcm16(samples, sample_rate=self._sample_rate)
        self.transcribe_calls += 1
        try:
            text = str(self.stt_backend.transcribe(wav_bytes) or "").strip() if self.stt_backend else ""
        except Exception as exc:
            self._last_error = f"[WARN] 음성 인식 실패: {exc}"
            logger.warning("[호출어] %s", exc)
            self._log_event("error", exc, context="stt")
            return
        self.last_transcript = text
        self.last_heard_at = self._clock()
        self._record_recent_transcript(text)
        if not text or self._pause_event.is_set():
            self._log_event("transcript", text, wake_phrase=None)
            return
        phrase = find_wake_phrase(text, self.cfg.phrases)
        # v1.19.6 오탐 완화: 문장 중간에 스친 인급·짧은 호출어 나열는 호출로 보지 않는다.
        detection = detect_wake(
            text,
            self.cfg.phrases,
            mention_guard=bool(getattr(self.cfg, "mention_guard", True)),
            short_phrase_alone=bool(getattr(self.cfg, "short_phrase_alone", True)),
        )
        if phrase is not None and detection.reason in (WAKE_REJECT_NOT_LEADING, WAKE_REJECT_SHORT_ALONE):
            self.mention_ignored += 1
            self.last_mention_ignored_reason = detection.reason
            self._log_event(
                "transcript",
                text,
                wake_phrase=None,
                ignored_mention=detection.reason,
                matched_text=detection.matched_text,
            )
            phrase = None
        voice_note = ""
        if phrase is not None and self.voice_verifier is not None:
            # v1.4.0 Voice ID: 호출어가 들렸을 때만 화자를 검증한다(연속 대화 문장은 그대로 통과).
            self.voice_id_checks += 1
            accepted = True
            reason = ""
            detail = ""
            score = None
            threshold = None
            try:
                verdict = self.voice_verifier(samples, self._sample_rate)
                if isinstance(verdict, tuple):
                    accepted = bool(verdict[0]) if verdict else True
                    detail = str(verdict[1]) if len(verdict) > 1 else ""
                else:
                    accepted = bool(getattr(verdict, "accepted", True))
                    reason = str(getattr(verdict, "reason", "") or "")
                    detail = str(getattr(verdict, "detail", "") or "")
                    score = getattr(verdict, "score", None)
                    threshold = getattr(verdict, "threshold", None)
            except Exception as exc:  # noqa: BLE001 - 검증 오류는 통과 쪽이 안전(무응답 방지)
                accepted = True
                reason = "error"
                detail = f"Voice ID 검증 오류로 통과했어요: {exc}"
            self.voice_id_last = detail
            self._log_event("voice_id", accepted, reason=reason, score=score, threshold=threshold)
            if not accepted:
                self.voice_id_rejects += 1
                self._log_event("transcript", text, wake_phrase=None, voice_id=f"rejected:{reason or 'mismatch'}")
                return
            voice_note = f"accepted:{reason or 'matched'}"
        self._log_event("transcript", text, wake_phrase=phrase, voice_id=voice_note)
        if phrase is not None:
            self.phrase_hits += 1
            self._cooldown_until = self._clock() + max(0.0, self.cfg.cooldown_sec)
        try:
            self.on_result(text, phrase)
        except Exception:
            logger.exception("[호출어] on_result 처리 중 예외")


# ---------------------------------------------------------------------------
# 상태 머신 (대기 → 호출 → 응답 → 질문 → 자동 숨김 → 대기)
# ---------------------------------------------------------------------------


class WakeState(str, enum.Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    DISABLED = "disabled"


WAKE_STATE_LABELS: dict[str, str] = {
    "idle": "대기",
    "listening": "듣는 중",
    "thinking": "생각하는 중",
    "speaking": "말하는 중",
    "disabled": "호출 꺼짐",
}


def _default_task_runner(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="aki-wake-conversation", daemon=True).start()


class WakeConversation:
    """호출어 감지 이후의 UI/음성/대화 흐름을 담당하는 상태 머신.

    - `handle_speech(text, phrase)` : 리스너가 전사한 문장을 받는다.
    - `handle_wake()` : '아키야' 감지 → 팝업 표시 + 응답 멘트 재생 → 연속 질문 듣기.
    - `submit_text(text)` : 질문을 Brain으로 보내 응답 말풍선 + 음성 재생.
    - `auto_hide_sec` 동안 입력이 없으면 `hide_manual("auto")`, 핀 고정이면 유지.
    - 음성 재생 전 `listener.pause()`, 재생 후 `listener.resume()`으로 자기 목소리 에코를 막는다.
    """

    def __init__(
        self,
        cfg: WakeWordConfig,
        *,
        speak_fn: Callable[[str], None],
        think_fn: Callable[[str], str],
        listener: WakeWordListener | None = None,
        stop_speaking_fn: Callable[[], Any] | None = None,
        on_show: Callable[[], None] | None = None,
        on_hide: Callable[[], None] | None = None,
        on_state: Callable[[str, str], None] | None = None,
        on_user_text: Callable[[str], None] | None = None,
        on_assistant_text: Callable[[str], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        task_runner: Callable[[Callable[[], None]], None] | None = None,
        timer_factory: Callable[[float, Callable[[], None]], Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self._speak_fn = speak_fn
        self._think_fn = think_fn
        self._listener = listener
        self._stop_speaking_fn = stop_speaking_fn
        self.on_show = on_show
        self.on_hide = on_hide
        self.on_state = on_state
        self.on_user_text = on_user_text
        self.on_assistant_text = on_assistant_text
        self.on_notice = on_notice
        self.on_error = on_error
        self._task_runner = task_runner or _default_task_runner
        self._timer_factory = timer_factory or _make_thread_timer
        self._lock = threading.RLock()
        self.state: WakeState = WakeState.IDLE
        self.visible: bool = False
        self.pinned: bool = False
        self.last_user_text: str = ""
        self.last_assistant_text: str = ""
        self.on_wake_count: int = 0
        self.ack_phrases_played: list[str] = []
        self._session: int = 0
        self._hide_timer: Any = None
        self._ack_index: int = 0

    # -- 내부 유틸 ---------------------------------------------------------

    def attach_listener(self, listener: WakeWordListener | None) -> None:
        self._listener = listener

    def _emit(self, callback: Callable[..., Any] | None, *args: Any) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            logger.exception("[호출어] 콜백 처리 중 예외")

    def _label(self, state: WakeState) -> str:
        return WAKE_STATE_LABELS.get(state.value, state.value)

    def _emit_state(self, state: WakeState) -> None:
        self._emit(self.on_state, state.value, self._label(state))

    def _next_ack_locked(self) -> str:
        acks = list(self.cfg.ack_phrases) or list(DEFAULT_ACK_PHRASES)
        ack = acks[self._ack_index % len(acks)]
        self._ack_index += 1
        self.ack_phrases_played.append(ack)
        return ack

    def _cancel_hide_timer_locked(self) -> None:
        timer = self._hide_timer
        self._hide_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _arm_hide_timer_locked(self) -> None:
        self._cancel_hide_timer_locked()
        if self.pinned:
            return
        delay = max(0.05, float(self.cfg.auto_hide_sec))
        self._hide_timer = self._timer_factory(delay, self._on_auto_hide)

    def _pause_listener(self) -> None:
        listener = self._listener
        if listener is None:
            return
        try:
            listener.pause()
        except Exception:
            logger.exception("[호출어] 리스너 pause 실패")

    def _resume_listener(self, immediate: bool = False) -> None:
        listener = self._listener
        if listener is None:
            return
        is_paused_fn = getattr(listener, "is_paused", None)
        if immediate and callable(is_paused_fn) and not is_paused_fn():
            return
        try:
            listener.resume(0.0 if immediate else None)
        except Exception:
            logger.exception("[호출어] 리스너 resume 실패")

    # -- 공개 API ----------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self.state.value,
                "label": self._label(self.state),
                "visible": self.visible,
                "pinned": self.pinned,
                "on_wake_count": self.on_wake_count,
            }

    def handle_speech(self, text: str, phrase: str | None = None) -> bool:
        """리스너가 전사한 문장을 처리한다."""
        text = str(text or "").strip()
        if not text:
            return False
        with self._lock:
            state = self.state
        if state in (WakeState.IDLE, WakeState.DISABLED):
            # v1.19.6: 문장 중간 인급("... 아키야 ...")은 호출로 보지 않는다(mention_guard).
            if phrase or self._detect(text).matched:
                return self.handle_wake(text)
            return False
        if state == WakeState.LISTENING:
            detection = self._detect(text)
            has_wake = detection.matched
            remainder = detection.remainder if has_wake else text
            if has_wake and not remainder:
                return self._reack()
            if has_wake and remainder:
                text = remainder
            return self.submit_text(text)
        return False

    def _detect(self, text: str) -> WakeDetection:
        """v1.19.6 호출 판정(대화 중 인급 오탐 완화 설정을 그대로 적용)."""
        return detect_wake(
            text,
            self.cfg.phrases,
            mention_guard=bool(getattr(self.cfg, "mention_guard", True)),
            short_phrase_alone=bool(getattr(self.cfg, "short_phrase_alone", True)),
        )

    def handle_wake(self, trigger_text: str = "") -> bool:
        """'아키야' 호출 감지: 팝업 표시 + 응답 멘트 + 연속 질문 듣기.

        v0.7.3: ack 응답 멘트는 음성으로만 말하고 팝업 말풍선에는 띄우지 않는다
        (호출하면 고정 문구가 계속 보여 '데모'처럼 느껴지던 문제).
        말풍선은 비워 두고, 실제 응답만 on_assistant_text로 표시한다.
        """
        with self._lock:
            if self.state in (WakeState.THINKING, WakeState.SPEAKING):
                return False
            self._cancel_hide_timer_locked()
            self._session += 1
            session = self._session
            self.on_wake_count += 1
            ack = self._next_ack_locked()
            self.visible = True
            self.state = WakeState.SPEAKING
        self._emit(self.on_show)
        self._emit(self.on_user_text, "")
        self._emit(self.on_assistant_text, "")
        self._emit_state(WakeState.SPEAKING)
        self._task_runner(lambda: self._speak_and_continue(ack, session, resume_state=WakeState.LISTENING))
        return True

    def submit_text(self, text: str) -> bool:
        """질문 텍스트(STT 전사 또는 입력칸)를 Brain에 보내고 응답을 말한다."""
        text = str(text or "").strip()
        if not text:
            return False
        with self._lock:
            if self.state != WakeState.LISTENING or not self.visible:
                return False
            self._cancel_hide_timer_locked()
            self._session += 1
            session = self._session
            self.last_user_text = text
            self.state = WakeState.THINKING
        self._emit(self.on_user_text, text)
        self._emit(self.on_assistant_text, "")
        self._emit_state(WakeState.THINKING)
        self._task_runner(lambda: self._think_and_reply(text, session))
        return True

    def force_listen(self) -> bool:
        """듣는 중 상태로 맞추고 리스너를 즉시 재개한다(호환용 API, 팝업에는 버튼 없음)."""
        with self._lock:
            if self.state != WakeState.LISTENING or not self.visible:
                return False
            self._cancel_hide_timer_locked()
            self._session += 1
            self._arm_hide_timer_locked()
        self._resume_listener(immediate=True)
        self._emit(self.on_notice, "듣고 있어요. 말씀하시면 바로 알아들어요.")
        return True

    def set_pinned(self, pinned: bool) -> None:
        with self._lock:
            self.pinned = bool(pinned)
            if self.pinned:
                self._cancel_hide_timer_locked()
            elif self.visible and self.state == WakeState.LISTENING:
                self._arm_hide_timer_locked()

    def open_manual(self) -> bool:
        """트레이 메뉴 '아키 팝업 열기'."""
        with self._lock:
            if self.state != WakeState.IDLE:
                return False
            self._session += 1
            self.visible = True
            self.state = WakeState.LISTENING
            self._arm_hide_timer_locked()
        self._emit(self.on_show)
        self._emit(self.on_user_text, "")
        self._emit(self.on_assistant_text, "")
        self._emit_state(WakeState.LISTENING)
        self._resume_listener(immediate=True)
        return True

    def hide_manual(self, reason: str = "user") -> bool:
        """× 버튼/자동 숨김: 팝업만 숨기고 호출어 대기(IDLE)로 돌아간다."""
        with self._lock:
            if not self.visible and self.state == WakeState.IDLE:
                return False
            self._session += 1
            self._cancel_hide_timer_locked()
            self.visible = False
            self.state = WakeState.IDLE
            self.last_user_text = ""
            self.last_assistant_text = ""
        if reason == "user" and self._stop_speaking_fn is not None:
            try:
                self._stop_speaking_fn()
            except Exception:
                pass
        self._resume_listener(immediate=True)
        self._emit(self.on_hide)
        self._emit_state(WakeState.IDLE)
        return True

    # -- 비동기 작업 -------------------------------------------------------

    def _speak_and_continue(
        self,
        text: str,
        session: int,
        *,
        resume_state: WakeState = WakeState.LISTENING,
        pause_first: bool = True,
    ) -> None:
        if pause_first:
            self._pause_listener()
        try:
            if text:
                self._speak_fn(text)
        except Exception as exc:
            self._emit(self.on_error, f"음성 재생 실패: {exc}")
        with self._lock:
            stale = session != self._session or not self.visible
            if not stale:
                self.state = resume_state
                if not self.pinned:
                    self._arm_hide_timer_locked()
        if stale:
            return
        self._emit_state(resume_state)
        self._resume_listener()

    def _think_and_reply(self, text: str, session: int) -> None:
        self._pause_listener()
        reply = ""
        try:
            reply = str(self._think_fn(text) or "").strip()
        except Exception as exc:
            self._emit(self.on_error, f"대화 처리 실패: {exc}")
        if not reply:
            reply = "지금은 대답을 못 했어요. 잠시 후 다시 말해 주세요."
        with self._lock:
            if session != self._session or not self.visible:
                return
            self.last_assistant_text = reply
            self.state = WakeState.SPEAKING
        self._emit(self.on_assistant_text, reply)
        self._emit_state(WakeState.SPEAKING)
        self._speak_and_continue(reply, session, resume_state=WakeState.LISTENING, pause_first=False)

    def _reack(self) -> bool:
        with self._lock:
            if self.state != WakeState.LISTENING:
                return False
            self._cancel_hide_timer_locked()
            self._session += 1
            session = self._session
            self.on_wake_count += 1
            ack = self._next_ack_locked()
            self.state = WakeState.SPEAKING
        self._emit(self.on_assistant_text, "")
        self._emit_state(WakeState.SPEAKING)
        self._task_runner(lambda: self._speak_and_continue(ack, session, resume_state=WakeState.LISTENING))
        return True

    def _on_auto_hide(self) -> None:
        with self._lock:
            self._hide_timer = None
            if self.pinned or not self.visible or self.state != WakeState.LISTENING:
                return
        self.hide_manual("auto")
