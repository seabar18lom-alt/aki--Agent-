"""aki-agent v1.13.0 — 디코 대리 모드 (Discord Proxy Mode) 안전 모듈.

디스코드 API·셀프봇 토큰·계정 로그인을 전혀 건드리지 않는다. 오디오 입출력만 연결한다:
- **듣기**: WASAPI 루프백(또는 루프백/스테레오 믹스 입력 장치)으로 디스코드에서 들리는 소리를 흘려듣는다.
- **말하기**: VB-Cable 가상 마이크(CABLE Input 출력 장치)로 TTS(v3)를 송출한다.
  (Windows 디스코드 음성 설정에서 입력 장치를 `CABLE Output (VB-Audio Virtual Cable)`으로 골라 두면
   아키 목소리가 디코 마이크로 들어간다.)

핵심 안전 규칙
1. **기본 꺼짐(OFF)**: 사용자가 HUD의 `디코 대리 모드` 토글을 켤 때만 동작한다.
2. **호출어 게이트**: `"아키야"` 호출어가 포함된 발화만 STT → LLM(qwen2.5:7b) → TTS(v3)로 응답한다.
   v1.19.3: 일반 마이크 `wake_word.phrases`와 똑같이 유사 발음 변형(`아키야`·`아키아`·`아기야`·`악기야`·`아키`·`aki`, 대소문자·공백·문장부호 무시)도
   호출어로 인식한다(기본 호출어 `"아키야"`일 때만 — 커스텀 호출어에는 변형을 끌어오지 않는다. 선택적 `wake_phrases`로 직접 지정 가능).
   호출어가 없는 평소 대화는 저장하지 않고 LLM에도 보내지 않는다(무상태 흘려듣기, `saved` 항상 0).
3. **대화 전용 샌드박스(하드 차단)**: 디코 대리 모드에서 들어온 요청은 대화·일상 질문 전용이다.
   `file.*`, `shell.*`, `pilot.*`, `approval.*`, `agent.*`, `browser.*`, `app.*`, `comfy.*`, `skydive.*` 는
   이름만으로 즉시 차단하고, 그 밖의 도구도 **기본 거부(allowlist)** 로 막는다. 친구가 장난으로
   "아키야 내 파일 지워줘", "쉘 명령 실행해줘"라고 해도 절대 실행되지 않는다.

원칙
- 핵심 상태 머신·샌드박스(`DiscordProxyEngine`, `is_tool_blocked_in_discord_proxy`, `SandboxedToolRegistry`)은
  Qt·플랫폼 비의존 순수 Python이라 헤드리스 단위 테스트가 가능하다.
- PySide6.QtMultimedia 는 장치 목록·VB-Cable 출력 재생 함수 안에서만 지연(lazy) import 한다.
- 실제 Windows VB-Cable/루프백 실음성 왕복은 실기기 확인이 필요하다(오디오 장치가 없는 환경에서는
  `list_discord_audio_devices()` 가 빈 목록을 돌려주고 대리 모드는 `장치 미설치` 로 표시된다).
"""

from __future__ import annotations

import math
import re
import sys
import threading
import time
import unicodedata
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------

DISCORD_PROXY_WAKE_WORD = "아키야"
#: v1.19.3: 기본 호출어 `"아키야"`의 유사 발음 변형 — 일반 마이크 `wake_word.DEFAULT_WAKE_PHRASES`와 동일한 목록.
DISCORD_PROXY_DEFAULT_WAKE_PHRASES: tuple[str, ...] = ("아키야", "아키아", "아기야", "악기야", "아키", "aki")
DISCORD_PROXY_LLM_MODEL = "qwen2.5:7b"
DISCORD_PROXY_TTS_PROFILE = "v3"
DEFAULT_CALL_REPLY = "네, 아키예요. 무슨 일이에요?"
DEFAULT_LISTEN_SAMPLE_RATE = 16000

STATE_OFF = "off"
STATE_IDLE = "idle"
STATE_LISTENING = "listening"
STATE_RESPONDING = "responding"
STATE_DEVICE_MISSING = "device_missing"

#: HUD 상태 표시 문구(대기 / 흘려듣기 / 응답 중 / 장치 미설치 / 꺼짐)
STATE_LABELS_KO: dict[str, str] = {
    STATE_OFF: "꺼짐",
    STATE_IDLE: "대기",
    STATE_LISTENING: "흘려듣기",
    STATE_RESPONDING: "응답 중",
    STATE_DEVICE_MISSING: "장치 미설치",
}

#: 디코 대리 모드에서 절대 실행하면 안 되는 도구 접두사(하드 차단)
HARD_BLOCKED_TOOL_PREFIXES: tuple[str, ...] = (
    "file.",
    "shell.",
    "pilot.",
    "approval.",
    "agent.",
    "browser.",
    "app.",
    "comfy.",
    "skydive.",
    "youtube.",
    "voice.",
    "screen.",
)

#: 이름으로 한 번 더 못 박는 고위험 도구(접두사가 바뀌어도 차단)
HARD_BLOCKED_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "agent.update",
        "agent.task",
        "agent.say",
        "approval.list",
        "approval.decide",
        "pilot.execute",
        "pilot.hotkey",
        "pilot.status",
        "file.read",
        "file.search",
        "shell.exec",
        "shell.read",
        "browser.open",
        "browser.click",
        "browser.type",
        "browser.extract",
        "browser.links",
        "browser.screenshot",
        "browser.status",
        "app.launch",
        "skydive.task",
        "comfy.generate",
        "ollama.switch_model",
        "reminder.add",
        "reminder.cancel",
        "screen.look",
        "youtube.search_and_play",
    }
)

#: 디코 대리 모드 샌드박스에서 허용하는(대화·일상 질문 보조) 읽기 전용 도구만 명시한다.
#: 목록에 없는 도구는 전부 기본 거부(하드 차단)한다.
SANDBOX_SAFE_TOOLS: frozenset[str] = frozenset(
    {
        "time.now",
        "system.stats",
        "ollama.list_models",
        "wake.status",
        "memory.search",
        "reminder.list",
        "reminder.status",
    }
)

SANDBOX_BLOCKED_MESSAGE = "디코 대리 모드 샌드박스에서는 이 도구를 실행할 수 없어요(대화 전용)."

VB_CABLE_HINT_KO = (
    "VB-Cable 가상 마이크(CABLE Input)를 찾지 못했어요. https://vb-audio.com/Cable/ 에서 "
    "VB-CABLE을 설치하고 Windows를 한 번 다시 시작한 뒤, 디스코드 음성 설정의 입력 장치를 "
    "'CABLE Output (VB-Audio Virtual Cable)'으로 골라 주세요. 설치 전까지는 대리 모드가 "
    "'장치 미설치' 상태로 멈춰 있어요."
)

LOOPBACK_LISTEN_HINT_KO = (
    "디코에서 들리는 소리를 들으려면 '스테레오 믹스(루프백)' 같은 루프백 입력 장치를 골라 주세요."
)

_VB_CABLE_PATTERNS: tuple[str, ...] = (
    "vb-audio",
    "vb audio",
    "vb-cable",
    "vb cable",
    "virtual cable",
    "cable input",
    "cable output",
    "cable-a",
    "cable-b",
)

_LOOPBACK_PATTERNS: tuple[str, ...] = (
    "loopback",
    "stereo mix",
    "what u hear",
    "스테레오 믹스",
    "루프백",
    "playback mix",
    "가상 케이블 루프백",
)

_SANDBOX_SAFE_LOWER: frozenset[str] = frozenset(n.lower() for n in SANDBOX_SAFE_TOOLS)
_HARD_BLOCKED_LOWER: frozenset[str] = frozenset(n.lower() for n in HARD_BLOCKED_TOOL_NAMES)
_HARD_BLOCKED_PREFIXES_LOWER: tuple[str, ...] = tuple(p.lower() for p in HARD_BLOCKED_TOOL_PREFIXES)


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in ("1", "true", "yes", "on"):
            return True
        if norm in ("0", "false", "no", "off"):
            return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    return default


def _as_str(value: Any, default: str, *, max_chars: int = 200) -> str:
    if not isinstance(value, str):
        return default
    text = value.strip()
    if not text:
        return default
    return text[:max_chars]


def _clean_device(value: Any) -> str:
    return str(value or "").strip()[:200]


_WAKE_PHRASE_MAX_ITEMS = 24
_WAKE_PHRASE_MAX_CHARS = 40
_WAKE_PARTICLES: frozenset[str] = frozenset(
    {"", "야", "아", "요", "여", "이", "이야", "님", "씨", "가", "는", "도", "만", "를", "와", "과", "랑"}
)
_WAKE_TOKEN_RE = re.compile(r"[0-9A-Za-z가-힣ㄱ-ㅎㅏ-ㅣ]+")


def _squash_no_space(text: Any) -> str:
    return "".join(str(text or "").split()).lower()


def _normalize_wake_phrase_list(value: Any) -> list[str]:
    """v1.19.3: `wake_phrases` 설정값을 정리한다(문자열 목록 또는 쉼표 구분 문자열, 중복·빈 항목 제거)."""
    if isinstance(value, str):
        items: list[Any] = re.split(r"[,\n]", value)
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        text = item.strip()[:_WAKE_PHRASE_MAX_CHARS]
        if not text:
            continue
        key = _squash_no_space(unicodedata.normalize("NFKC", text))
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= _WAKE_PHRASE_MAX_ITEMS:
            break
    return out


def resolve_wake_phrases(wake_word: Any = DISCORD_PROXY_WAKE_WORD, wake_phrases: Any = None) -> list[str]:
    """v1.19.3: 실제로 인식할 호출어 목록을 돌려준다.

    - `wake_phrases`가 비어 있고 `wake_word`가 기본값(`"아키야"`)이면 기본 변형 6개
      (`아키야`, `아키아`, `아기야`, `악기야`, `아키`, `aki`).
    - `wake_phrases`가 비어 있고 커스텀 호출어(예: `"별이야"`)이면 **그 호출어 하나만** 쓴다
      (Agent Factory 커스텀 에이전트에 아키 변형이 새지 않게).
    - `wake_phrases`를 직접 지정하면 호출어(`wake_word`) + 지정한 변형 목록을 쓴다.
    """
    primary = str(wake_word or "").strip()[:_WAKE_PHRASE_MAX_CHARS] or DISCORD_PROXY_WAKE_WORD
    explicit = _normalize_wake_phrase_list(wake_phrases)
    if explicit:
        out = [primary]
        seen = {_squash_no_space(unicodedata.normalize("NFKC", primary))}
        for phrase in explicit:
            key = _squash_no_space(unicodedata.normalize("NFKC", phrase))
            if key in seen:
                continue
            seen.add(key)
            out.append(phrase)
        return out
    default_key = _squash_no_space(DISCORD_PROXY_WAKE_WORD)
    if _squash_no_space(unicodedata.normalize("NFKC", primary)) == default_key:
        return list(DISCORD_PROXY_DEFAULT_WAKE_PHRASES)
    return [primary]


@dataclass
class DiscordProxyConfig:
    """`config.discord_proxy` 섹션 — 기본값은 전부 꺼짐/안전."""

    enabled: bool = False
    wake_word: str = DISCORD_PROXY_WAKE_WORD
    # v1.19.3: 선택적 호출어 변형 목록. 비어 있으면 wake_word가 기본값("아키야")일 때만 기본 변형 6개를,
    # 커스텀 호출어(예: "별이야")일 때는 그 호출어 하나만 쓴다.
    wake_phrases: list[str] = field(default_factory=list)
    llm_model: str = DISCORD_PROXY_LLM_MODEL
    tts_profile: str = DISCORD_PROXY_TTS_PROFILE
    stt_backend: str = "auto"
    listen_device: str = ""  # 디코 소리를 흘려들을 입력 장치(루프백/스테레오 믹스). "" = 자동
    speak_device: str = ""  # TTS를 송출할 가상 마이크 출력 장치(CABLE Input). "" = 자동 탐지
    sample_rate: int = DEFAULT_LISTEN_SAMPLE_RATE

    @classmethod
    def from_mapping(cls, raw: Any = None) -> "DiscordProxyConfig":
        cfg = cls()
        if not isinstance(raw, Mapping):
            return cfg
        cfg.enabled = _as_bool(raw.get("enabled"), cfg.enabled)
        cfg.wake_word = _as_str(raw.get("wake_word"), cfg.wake_word, max_chars=40)
        cfg.wake_phrases = _normalize_wake_phrase_list(raw.get("wake_phrases"))
        cfg.llm_model = _as_str(raw.get("llm_model"), cfg.llm_model, max_chars=120)
        cfg.tts_profile = _as_str(raw.get("tts_profile"), cfg.tts_profile, max_chars=40)
        backend = str(raw.get("stt_backend", cfg.stt_backend) or cfg.stt_backend).strip().lower().replace("-", "_")
        cfg.stt_backend = backend if backend in ("auto", "speech_recognition", "faster_whisper") else "auto"
        cfg.listen_device = _clean_device(raw.get("listen_device"))
        cfg.speak_device = _clean_device(raw.get("speak_device"))
        try:
            sr = int(raw.get("sample_rate", cfg.sample_rate))
            if 8000 <= sr <= 48000:
                cfg.sample_rate = sr
        except (TypeError, ValueError):
            pass
        return cfg

    @classmethod
    def from_agent(cls, cfg: Any) -> "DiscordProxyConfig":
        raw = getattr(cfg, "raw", None) if not isinstance(cfg, Mapping) else cfg
        if not isinstance(raw, Mapping):
            return cls()
        return cls.from_mapping(raw.get("discord_proxy"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "wake_word": self.wake_word,
            "wake_phrases": list(self.wake_phrases),
            "llm_model": self.llm_model,
            "tts_profile": self.tts_profile,
            "stt_backend": self.stt_backend,
            "listen_device": self.listen_device,
            "speak_device": self.speak_device,
            "sample_rate": int(self.sample_rate),
        }


def normalize_proxy_config(raw: Any = None) -> DiscordProxyConfig:
    if isinstance(raw, DiscordProxyConfig):
        return DiscordProxyConfig.from_mapping(raw.to_dict())
    return DiscordProxyConfig.from_mapping(raw)


# ---------------------------------------------------------------------------
# 장치 이름 판별 (순수 함수)
# ---------------------------------------------------------------------------


def _compact_lower(name: Any) -> str:
    return "".join(str(name or "").lower().split())


def is_vb_cable_device_name(name: Any) -> bool:
    """VB-Audio Virtual Cable 계열 장치 이름인지(대소문자·공백 무시)."""
    text = _compact_lower(name)
    if not text:
        return False
    return any(_compact_lower(p) in text for p in _VB_CABLE_PATTERNS)


def is_vb_cable_speak_device(name: Any) -> bool:
    """TTS를 송출할 VB-Cable 출력 장치 후보(`CABLE Input` / VB-Audio Virtual Cable)."""
    if not is_vb_cable_device_name(name):
        return False
    text = _compact_lower(name)
    # 'CABLE Output'은 녹음(입력) 쪽 이름이라 송출 대상에서 제외한다.
    if "cableoutput" in text and "cableinput" not in text:
        return False
    return True


def is_loopback_listen_device(name: Any) -> bool:
    """디코 소리를 흘려들을 루프백/스테레오 믹스 입력 장치인지."""
    text = _compact_lower(name)
    if not text:
        return False
    if any(_compact_lower(p) in text for p in _LOOPBACK_PATTERNS):
        return True
    # VB-Cable 의 CABLE Output 은 디스코드로 나가는 소리이므로 되돌려 듣기 대상으로 쓰지 않는다.
    return False


def pick_speak_device(devices: list[str], preferred: str = "") -> str:
    """송출 장치 선택: 사용자가 고른 이름(있으면) → 자동으로 VB-Cable 출력 장치."""
    pref = str(preferred or "").strip()
    names = [str(d or "").strip() for d in devices or [] if str(d or "").strip()]
    if pref and pref in names:
        return pref
    for name in names:
        if is_vb_cable_speak_device(name):
            return name
    return ""


def pick_listen_device(devices: list[str], preferred: str = "") -> str:
    """듣기 장치 선택: 사용자가 고른 이름(있으면) → 자동으로 루프백/스테레오 믹스 입력."""
    pref = str(preferred or "").strip()
    names = [str(d or "").strip() for d in devices or [] if str(d or "").strip()]
    if pref and pref in names:
        return pref
    for name in names:
        if is_loopback_listen_device(name):
            return name
    return ""


# ---------------------------------------------------------------------------
# 샌드박스 (하드 차단 · 기본 거부 allowlist)
# ---------------------------------------------------------------------------


def _norm_tool(name: Any) -> str:
    return str(name or "").strip().lower()


def is_tool_blocked_in_discord_proxy(name: Any) -> bool:
    """디코 대리 모드 샌드박스에서 이 도구를 차단하는지(기본 거부).

    - 빈 이름·미등록/알 수 없는 도구 → 차단
    - `file.*` `shell.*` `pilot.*` `approval.*` `agent.*` `browser.*` 등 → 이름만으로 즉시 차단
    - `SANDBOX_SAFE_TOOLS` 에 명시된 읽기 전용 대화 보조 도구만 허용
    """
    tool = _norm_tool(name)
    if not tool:
        return True
    if tool in _HARD_BLOCKED_LOWER:
        return True
    if any(tool.startswith(prefix) for prefix in _HARD_BLOCKED_PREFIXES_LOWER):
        return True
    if tool in _SANDBOX_SAFE_LOWER:
        return False
    return True


def is_tool_allowed_in_discord_proxy(name: Any) -> bool:
    return not is_tool_blocked_in_discord_proxy(name)


def discord_proxy_block_reason(name: Any) -> str:
    tool = _norm_tool(name)
    if not tool:
        return "도구 이름이 비어 있어 차단했어요."
    if tool in _HARD_BLOCKED_LOWER or any(tool.startswith(p) for p in _HARD_BLOCKED_PREFIXES_LOWER):
        return f"고위험 도구 '{tool}' 는 디코 대리 모드 샌드박스에서 하드 차단돼요."
    if tool in _SANDBOX_SAFE_LOWER:
        return ""
    return f"'{tool}' 는 디코 대리 모드 대화 전용 허용 목록에 없어 차단했어요(기본 거부)."


def filter_tool_schemas_for_discord_proxy(schemas: Any) -> list[dict[str, Any]]:
    """LLM에 넘길 tool 스키마 중 샌드박스 허용 도구만 남긴다."""
    out: list[dict[str, Any]] = []
    if not isinstance(schemas, (list, tuple)):
        return out
    for schema in schemas:
        if not isinstance(schema, Mapping):
            continue
        fn = schema.get("function") if isinstance(schema.get("function"), Mapping) else {}
        name = fn.get("name") if isinstance(fn, Mapping) else None
        if name is None:
            name = schema.get("name")
        if not is_tool_blocked_in_discord_proxy(name):
            out.append(dict(schema))
    return out


class SandboxedToolRegistry:
    """디코 대리 모드 전용 도구 게이트 — 허용 목록 밖의 모든 도구를 하드 차단한다.

    기존 `ToolRegistry` 를 감싸서 `names()`·`list_tools()`·`tool_schemas()` 에는 허용 도구만 노출하고,
    `invoke()` 로 차단 도구가 들어와도 절대 내부 레지스트리를 호출하지 않고 `status="blocked"` 결과를 준다.
    """

    def __init__(self, inner: Any = None, *, on_block: Callable[[str, str], None] | None = None) -> None:
        self._inner = inner
        self._on_block = on_block
        self.blocked_calls: list[dict[str, Any]] = []

    def _blocked_result(self, tool: str, reason: str) -> Any:
        self.blocked_calls.append({"tool": tool, "reason": reason, "at": time.time()})
        if callable(self._on_block):
            try:
                self._on_block(tool, reason)
            except Exception:  # noqa: BLE001 - 기록 실패가 차단을 풀지 않는다
                pass
        try:
            from aki_agent.tool_registry import ToolCallResult

            return ToolCallResult(
                tool=str(tool or ""),
                ok=False,
                status="blocked",
                error=reason or SANDBOX_BLOCKED_MESSAGE,
                risk_level="high_risk",
            )
        except Exception:  # noqa: BLE001 - tool_registry를 못 불러와도 차단 결과는 돌려준다
            return {
                "tool": str(tool or ""),
                "ok": False,
                "status": "blocked",
                "error": reason or SANDBOX_BLOCKED_MESSAGE,
            }

    # -- ToolRegistry 호환 인터페이스 --------------------------------------
    def names(self, *, include_disabled: bool = True) -> list[str]:
        try:
            inner_names = list(self._inner.names(include_disabled=include_disabled)) if self._inner is not None else []
        except Exception:
            inner_names = []
        return [n for n in inner_names if is_tool_allowed_in_discord_proxy(n)]

    def list_tools(self, *, include_disabled: bool = True) -> list[Any]:
        try:
            specs = list(self._inner.list_tools(include_disabled=include_disabled)) if self._inner is not None else []
        except Exception:
            specs = []
        return [s for s in specs if is_tool_allowed_in_discord_proxy(getattr(s, "name", ""))]

    def tool_schemas(self) -> list[dict[str, Any]]:
        try:
            schemas = list(self._inner.tool_schemas()) if self._inner is not None else []
        except Exception:
            schemas = []
        return filter_tool_schemas_for_discord_proxy(schemas)

    def get(self, name: Any) -> Any:
        if is_tool_blocked_in_discord_proxy(name):
            return None
        try:
            return self._inner.get(name) if self._inner is not None else None
        except Exception:
            return None

    def is_disabled(self, name: Any) -> bool:
        if is_tool_blocked_in_discord_proxy(name):
            return True
        try:
            return bool(self._inner.is_disabled(name)) if self._inner is not None else True
        except Exception:
            return True

    def invoke(self, name: Any, args: Mapping[str, Any] | None = None, *, approval_queue: Any | None = None) -> Any:
        reason = discord_proxy_block_reason(name)
        if reason or is_tool_blocked_in_discord_proxy(name):
            return self._blocked_result(str(name or ""), reason or SANDBOX_BLOCKED_MESSAGE)
        if self._inner is None:
            return self._blocked_result(str(name or ""), "디코 대리 모드에는 도구 실행기가 연결되지 않았어요.")
        # 승인 큐는 절대 넘기지 않는다(디코에서 승인 요청을 만들 수 없게).
        return self._inner.invoke(name, args, approval_queue=None)


# ---------------------------------------------------------------------------
# 호출어 추출 (순수 함수)
# ---------------------------------------------------------------------------


_WAKE_STRIP_CHARS = " \t\r\n,.!?~…·:;-_\"'()[]{}<>「」『』“”‘’"


def _wake_tokens(raw: str) -> list[tuple[str, int, int]]:
    """원문에서 호출어 비교용 토큰(정규화 문자열, 원문 시작·끝 인덱스)을 만든다."""
    out: list[tuple[str, int, int]] = []
    for m in _WAKE_TOKEN_RE.finditer(raw):
        norm = unicodedata.normalize("NFKC", m.group(0)).lower()
        if norm:
            out.append((norm, m.start(), m.end()))
    return out


def _find_wake_match(raw: str, phrases: Sequence[str]) -> tuple[int, int, str] | None:
    """v1.19.3: 가장 긴 구문 우선으로 호출어 위치 (시작, 끝, 구문)을 찾는다. 없으면 None.

    - 문장 속 토큰: "아키야, 오늘 뭐해?" / "어 아키야"
    - 조사 결합: "아키가", "아키야!", "aki야"
    - 띄어쓰기 오인식: "아 키 야", "아키 야"
    - 무관한 단어 거부: "아키텍처", "making" → None
    """
    tokens = _wake_tokens(raw)
    if not tokens:
        return None
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    for phrase in phrases:
        text = str(phrase or "").strip()
        if not text:
            continue
        norm = unicodedata.normalize("NFKC", text).lower()
        compact = "".join(m.group(0) for m in _WAKE_TOKEN_RE.finditer(norm))
        if not compact or compact in seen:
            continue
        seen.add(compact)
        candidates.append((text, compact))
    # 긴 구문 우선: "아키야"가 "아키"보다 먼저 매칭돼야 "야 …"가 남지 않는다.
    candidates.sort(key=lambda item: len(item[1]), reverse=True)
    for raw_phrase, compact in candidates:
        for i in range(len(tokens)):
            acc = ""
            for j in range(i, min(i + 4, len(tokens))):
                acc += tokens[j][0]
                if acc == compact or (acc.startswith(compact) and acc[len(compact) :] in _WAKE_PARTICLES):
                    return tokens[i][1], tokens[j][2], raw_phrase
                if not compact.startswith(acc) and not acc.startswith(compact):
                    break
                if len(acc) > len(compact) + 2:
                    break
    return None


def contains_wake_word(
    text: Any,
    wake_word: str = DISCORD_PROXY_WAKE_WORD,
    wake_phrases: Sequence[str] | None = None,
) -> bool:
    """발화에 호출어(기본 호출어면 유사 발음 변형 포함)가 포함됐는지(대소문자·공백·문장부호 무시)."""
    raw = str(text or "").strip()
    if not raw:
        return False
    return _find_wake_match(raw, resolve_wake_phrases(wake_word, wake_phrases)) is not None


def strip_wake_word(
    text: Any,
    wake_word: str = DISCORD_PROXY_WAKE_WORD,
    wake_phrases: Sequence[str] | None = None,
) -> tuple[bool, str]:
    """호출어를 떼어내고 (호출어 포함 여부, 남은 요청 문장)을 돌려준다.

    v1.19.3: 긴 구문 우선 제거 — "아키야 오늘 날씨" → "오늘 날씨" ("아키"가 먼저 떼어져
    "야 오늘 날씨"가 남지 않는다). 대소문자·공백·문장부호 무시.
    """
    raw = str(text or "").strip()
    if not raw:
        return False, raw
    match = _find_wake_match(raw, resolve_wake_phrases(wake_word, wake_phrases))
    if match is None:
        return False, raw
    start, end, _phrase = match
    left = raw[:start]
    right = raw[end:].lstrip(_WAKE_STRIP_CHARS)
    rest = re.sub(r"[ \t]+", " ", (left + right)).strip()
    rest = rest.lstrip(_WAKE_STRIP_CHARS).strip()
    return True, rest


# ---------------------------------------------------------------------------
# 엔진 (상태 머신 + 파이프라인, Qt 비의존)
# ---------------------------------------------------------------------------


class DiscordProxyEngine:
    """디코 대리 모드 상태 머신.

    - `set_enabled(True)` → 장치 확인(probe) → 준비됨이면 `listening(흘려듣기)`,
      VB-Cable 등이 없으면 `device_missing(장치 미설치)`.
    - `handle_transcript(text)` → 호출어 없으면 즉시 무시(LLM 0회·저장 0건),
      호출어가 있으면 `responding(응답 중)` → chat_fn → speak_fn → 다시 `listening`.
    - `handle_tool_call(name, args)` → 샌드박스 하드 차단(차단 시 invoker 절대 호출 안 함).
    """

    def __init__(
        self,
        config: Any = None,
        *,
        chat_fn: Callable[[str], Any] | None = None,
        speak_fn: Callable[[str], Any] | None = None,
        stt_fn: Callable[[bytes], str] | None = None,
        device_probe: Callable[[], Mapping[str, Any]] | None = None,
        tool_invoker: Callable[..., Any] | None = None,
        on_state_change: Callable[[str], Any] | None = None,
    ) -> None:
        self.config = normalize_proxy_config(config)
        self._chat_fn = chat_fn
        self._speak_fn = speak_fn
        self._stt_fn = stt_fn
        self._device_probe = device_probe
        self._tool_invoker = tool_invoker
        self._on_state_change = on_state_change
        self._lock = threading.RLock()
        self._enabled = bool(self.config.enabled)
        self._state = STATE_OFF
        self._probe: dict[str, Any] = {}
        self.stats: dict[str, int] = {
            "ignored": 0,
            "replies": 0,
            "blocked_tools": 0,
            "stt_calls": 0,
            "llm_calls": 0,
            "tts_calls": 0,
            "saved": 0,
        }
        self.blocked_log: list[dict[str, Any]] = []
        self.last_reply = ""
        self.last_error = ""
        with self._lock:
            self._refresh_state_locked()

    # -- 상태 ---------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def state_label(self) -> str:
        return STATE_LABELS_KO.get(self.state, self.state)

    def _set_state(self, state: str) -> None:
        changed = state != self._state
        self._state = state
        if changed and callable(self._on_state_change):
            try:
                self._on_state_change(state)
            except Exception:  # noqa: BLE001
                pass

    def _run_probe(self) -> dict[str, Any]:
        if self._device_probe is None:
            return {
                "ready": True,
                "vb_cable_present": True,
                "speak_device": self.config.speak_device,
                "listen_device": self.config.listen_device,
                "missing": [],
                "hint": "",
            }
        try:
            raw = self._device_probe() or {}
        except Exception as exc:  # noqa: BLE001 - 장치 조회 실패는 '장치 미설치'로 안전 처리
            return {
                "ready": False,
                "vb_cable_present": False,
                "speak_device": "",
                "listen_device": "",
                "missing": ["probe_error"],
                "hint": f"오디오 장치를 확인하지 못했어요: {exc}",
            }
        probe = dict(raw) if isinstance(raw, Mapping) else {}
        vb = bool(probe.get("vb_cable_present", False))
        missing = list(probe.get("missing") or [])
        if not vb and "vb_cable" not in missing:
            missing.append("vb_cable")
        probe["vb_cable_present"] = vb
        probe["missing"] = missing
        probe["ready"] = bool(vb and not [m for m in missing if m != "listen_device"])
        if not vb:
            probe["hint"] = str(probe.get("hint") or VB_CABLE_HINT_KO)
        return probe

    def _refresh_state_locked(self) -> None:
        if not self._enabled:
            self._probe = {}
            self._set_state(STATE_OFF)
            return
        probe = self._run_probe()
        self._probe = probe
        if not probe.get("ready", False):
            self._set_state(STATE_DEVICE_MISSING)
        else:
            self._set_state(STATE_LISTENING)

    def probe_devices(self) -> dict[str, Any]:
        """현재 장치 상태를 다시 확인한다."""
        with self._lock:
            if self._enabled:
                self._refresh_state_locked()
            return dict(self._probe)

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._enabled = bool(enabled)
            self._refresh_state_locked()
            return self.status()

    def toggle(self) -> dict[str, Any]:
        with self._lock:
            self._enabled = not self._enabled
            self._refresh_state_locked()
            return self.status()

    def mark_listening(self) -> None:
        """오디오 캡처가 실제로 시작됐을 때 호출(켜짐·장치 준비 상태면 흘려듣기로)."""
        with self._lock:
            if self._enabled and self._state == STATE_IDLE:
                self._set_state(STATE_LISTENING)

    def update_config(self, **changes: Any) -> dict[str, Any]:
        with self._lock:
            merged = self.config.to_dict()
            for key, value in changes.items():
                if key in merged and value is not None:
                    merged[key] = value
            self.config = DiscordProxyConfig.from_mapping(merged)
            if "enabled" in changes:
                self._enabled = bool(self.config.enabled)
            self._refresh_state_locked()
            return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            probe = dict(self._probe) if isinstance(self._probe, Mapping) else {}
            return {
                "enabled": bool(self._enabled),
                "state": self._state,
                "state_label": STATE_LABELS_KO.get(self._state, self._state),
                "wake_word": self.config.wake_word,
                "wake_phrases": resolve_wake_phrases(self.config.wake_word, self.config.wake_phrases),
                "llm_model": self.config.llm_model,
                "tts_profile": self.config.tts_profile,
                "listen_device": str(probe.get("listen_device") or self.config.listen_device or ""),
                "speak_device": str(probe.get("speak_device") or self.config.speak_device or ""),
                "vb_cable_present": bool(probe.get("vb_cable_present", False)),
                "device_missing": bool(self._state == STATE_DEVICE_MISSING),
                "hint": str(probe.get("hint") or ""),
                "blocked_count": int(self.stats.get("blocked_tools", 0)),
                "reply_count": int(self.stats.get("replies", 0)),
                "ignored_count": int(self.stats.get("ignored", 0)),
                "llm_calls": int(self.stats.get("llm_calls", 0)),
                "saved_transcripts": 0,
                "last_reply": self.last_reply,
                "last_error": self.last_error,
            }

    # -- 파이프라인 -----------------------------------------------------------
    def handle_transcript(self, text: Any) -> dict[str, Any]:
        """STT 결과 한 문장 처리. 반환 dict 로 호출·저장 여부를 투명하게 남긴다."""
        with self._lock:
            if not self._enabled:
                return {
                    "handled": False,
                    "action": "disabled",
                    "llm_called": False,
                    "saved": False,
                    "spoken": False,
                    "blocked_tools": [],
                }
            if self._state == STATE_DEVICE_MISSING:
                return {
                    "handled": False,
                    "action": "device_missing",
                    "llm_called": False,
                    "saved": False,
                    "spoken": False,
                    "blocked_tools": [],
                }
            raw = str(text or "").strip()
            has_wake, prompt = strip_wake_word(raw, self.config.wake_word, self.config.wake_phrases)
            if not has_wake:
                # 평소 대화(호출어 없음): 저장 안 함 · LLM 전송 안 함
                self.stats["ignored"] = int(self.stats.get("ignored", 0)) + 1
                return {
                    "handled": False,
                    "action": "ignored",
                    "reason": "no_wake_word",
                    "llm_called": False,
                    "saved": False,
                    "spoken": False,
                    "blocked_tools": [],
                }

            prev_state = self._state if self._state != STATE_RESPONDING else STATE_LISTENING
            self._set_state(STATE_RESPONDING)
            llm_called = False
            blocked_tools: list[str] = []
            reply = ""
            error = ""
            try:
                if not prompt:
                    reply = DEFAULT_CALL_REPLY
                elif callable(self._chat_fn):
                    self.stats["llm_calls"] = int(self.stats.get("llm_calls", 0)) + 1
                    llm_called = True
                    result = self._chat_fn(prompt)
                    if isinstance(result, Mapping):
                        raw_reply = result.get("reply", "")
                        tool_calls = result.get("tool_calls") or []
                        if isinstance(tool_calls, (list, tuple)):
                            for call in tool_calls:
                                name = call.get("name") if isinstance(call, Mapping) else getattr(call, "name", "")
                                args = call.get("arguments", call.get("args")) if isinstance(call, Mapping) else {}
                                call_res = self.handle_tool_call(name, args if isinstance(args, Mapping) else {})
                                if call_res.get("blocked"):
                                    blocked_tools.append(str(name or ""))
                        reply = str(raw_reply or "")
                    else:
                        reply = str(result or "")
                else:
                    error = "대화 함수(chat_fn)가 연결되지 않았어요."
            except Exception as exc:  # noqa: BLE001 - 응답 실패가 대리 모드를 멈추게 하지 않는다
                error = f"{type(exc).__name__}: {exc}"
            reply = str(reply or "").strip()
            if error:
                self.last_error = error
            spoken = False
            if reply and callable(self._speak_fn):
                self.stats["tts_calls"] = int(self.stats.get("tts_calls", 0)) + 1
                try:
                    spoken = bool(self._speak_fn(reply))
                except Exception as exc:  # noqa: BLE001
                    self.last_error = f"TTS 송출 실패: {type(exc).__name__}: {exc}"
            if reply:
                self.last_reply = reply[:300]
                self.stats["replies"] = int(self.stats.get("replies", 0)) + 1
            # 응답 중에는 들어온 발화를 저장하지 않는다.
            self.stats["saved"] = 0
            self._set_state(prev_state if self._enabled else STATE_OFF)
            return {
                "handled": True,
                "action": "responded" if llm_called else "called",
                "prompt": prompt,
                "reply": reply,
                "llm_called": llm_called,
                "saved": False,
                "spoken": spoken,
                "blocked_tools": blocked_tools,
                "error": error,
            }

    def handle_audio(self, pcm: bytes) -> dict[str, Any]:
        """오디오 조각(16kHz mono Int16) → STT → handle_transcript. 꺼져 있으면 STT도 하지 않는다."""
        with self._lock:
            if not self._enabled or self._state == STATE_DEVICE_MISSING:
                return {
                    "handled": False,
                    "action": "disabled" if not self._enabled else "device_missing",
                    "llm_called": False,
                    "saved": False,
                    "spoken": False,
                    "blocked_tools": [],
                }
            stt = self._stt_fn
        if not callable(stt) or not pcm:
            return {
                "handled": False,
                "action": "no_audio",
                "llm_called": False,
                "saved": False,
                "spoken": False,
                "blocked_tools": [],
            }
        try:
            text = stt(bytes(pcm))
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self.last_error = f"STT 실패: {type(exc).__name__}: {exc}"
            return {
                "handled": False,
                "action": "stt_error",
                "llm_called": False,
                "saved": False,
                "spoken": False,
                "blocked_tools": [],
            }
        with self._lock:
            self.stats["stt_calls"] = int(self.stats.get("stt_calls", 0)) + 1
        result = self.handle_transcript(text)
        result["transcript"] = str(text or "")
        return result

    def handle_tool_call(
        self,
        name: Any,
        args: Mapping[str, Any] | None = None,
        *,
        invoker: Callable[..., Any] | None = None,
    ) -> dict[str, Any]:
        """디코 대리 모드에서 들어온 도구 호출을 샌드박스로 검사한다.

        차단 대상이면 invoker 를 절대 호출하지 않고 `blocked=True` 를 돌려준다.
        """
        tool = str(name or "").strip()
        if is_tool_blocked_in_discord_proxy(tool):
            reason = discord_proxy_block_reason(tool) or SANDBOX_BLOCKED_MESSAGE
            with self._lock:
                self.stats["blocked_tools"] = int(self.stats.get("blocked_tools", 0)) + 1
                self.blocked_log.append({"tool": tool, "reason": reason, "at": time.time()})
                if len(self.blocked_log) > 50:
                    del self.blocked_log[:-50]
            return {"ok": False, "blocked": True, "tool": tool, "reason": reason, "result": None}
        fn = invoker if callable(invoker) else self._tool_invoker
        if not callable(fn):
            return {"ok": False, "blocked": False, "tool": tool, "reason": "no_invoker", "result": None}
        try:
            res = fn(tool, dict(args or {}))
            return {"ok": True, "blocked": False, "tool": tool, "reason": "", "result": res}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "blocked": False, "tool": tool, "reason": str(exc), "result": None}

    def recent_blocked(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.blocked_log[-max(1, int(limit)):])


# ---------------------------------------------------------------------------
# 오디오 장치·VB-Cable 재생 (PySide6.QtMultimedia 지연 import)
# ---------------------------------------------------------------------------


def list_discord_audio_devices() -> dict[str, Any]:
    """디코 대리 모드에서 고를 입력(듣기)·출력(송출) 장치 목록. Qt 없음/실패 시 빈 목록."""
    result: dict[str, Any] = {"inputs": [], "outputs": [], "error": ""}
    try:
        from PySide6.QtMultimedia import QMediaDevices
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"QtMultimedia를 불러올 수 없어요: {exc}"
        return result
    try:
        default_in = ""
        default_out = ""
        try:
            default_in = str(QMediaDevices.defaultAudioInput().description() or "")
        except Exception:
            pass
        try:
            default_out = str(QMediaDevices.defaultAudioOutput().description() or "")
        except Exception:
            pass
        for dev in list(QMediaDevices.audioInputs()):
            name = str(dev.description() or "")
            if not name:
                continue
            result["inputs"].append(
                {
                    "name": name,
                    "is_loopback": bool(is_loopback_listen_device(name)),
                    "is_virtual": bool(is_vb_cable_device_name(name)),
                    "is_default": bool(name == default_in),
                }
            )
        for dev in list(QMediaDevices.audioOutputs()):
            name = str(dev.description() or "")
            if not name:
                continue
            result["outputs"].append(
                {
                    "name": name,
                    "is_vb_cable": bool(is_vb_cable_speak_device(name)),
                    "is_virtual": bool(is_vb_cable_device_name(name)),
                    "is_default": bool(name == default_out),
                }
            )
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"오디오 장치 목록 조회 실패: {exc}"
    return result


def probe_vb_cable_devices(
    prefer_listen: str = "",
    prefer_speak: str = "",
    devices: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """디코 대리 모드 준비 상태 확인: VB-Cable 송출 장치·듣기 장치 탐지."""
    devs = dict(devices) if isinstance(devices, Mapping) else list_discord_audio_devices()
    inputs = [str(d.get("name") or "") for d in devs.get("inputs", []) if isinstance(d, Mapping)]
    outputs = [str(d.get("name") or "") for d in devs.get("outputs", []) if isinstance(d, Mapping)]
    speak = pick_speak_device(outputs, prefer_speak)
    listen = pick_listen_device(inputs, prefer_listen)
    vb_present = bool(speak) or any(is_vb_cable_speak_device(o) for o in outputs)
    missing: list[str] = []
    if not vb_present:
        missing.append("vb_cable")
    if not listen:
        missing.append("listen_device")
    return {
        "vb_cable_present": vb_present,
        "speak_device": speak,
        "listen_device": listen,
        "missing": missing,
        "ready": bool(vb_present),
        "hint": "" if vb_present else VB_CABLE_HINT_KO,
        "listen_hint": "" if listen else LOOPBACK_LISTEN_HINT_KO,
        "devices": devs,
    }


def build_discord_proxy_wake_config(base_wake: Any, proxy_config: Any = None, *, listen_device: str = "") -> Any:
    """기존 호출어 설정을 복제해 디코 대리 모드 전용 리스너 설정을 만든다(호출어 `"아키야"`)."""
    from aki_agent.wake_word import WakeWordConfig

    base_dict = base_wake.to_dict() if hasattr(base_wake, "to_dict") else dict(base_wake or {})
    pcfg = normalize_proxy_config(proxy_config)
    base_dict["enabled"] = True
    # v1.19.3: 기본 호출어면 유사 발음 변형까지, 커스텀 호출어면 그 호출어만 인식한다.
    base_dict["phrases"] = resolve_wake_phrases(pcfg.wake_word, pcfg.wake_phrases)
    base_dict["ack_phrases"] = []
    base_dict["auto_hide_sec"] = max(1.0, float(base_dict.get("auto_hide_sec", 15.0) or 15.0))
    if listen_device:
        base_dict["input_device"] = str(listen_device).strip()
    elif pcfg.listen_device:
        base_dict["input_device"] = pcfg.listen_device
    wcfg = WakeWordConfig.from_dict(base_dict)
    # 호출 응답 멘트는 대리 모드에서 쓰지 않는다(빈 목록은 from_dict가 기본값으로 되돌리므로 직접 비운다).
    wcfg.ack_phrases = []
    return wcfg


def play_wav_to_output_device(wav_source: Any, device_name: str, *, timeout_sec: float = 30.0) -> tuple[bool, str]:
    """WAV 파일(경로 또는 bytes)을 지정한 출력 장치(VB-Cable CABLE Input)로 재생한다.

    PySide6.QtMultimedia `QAudioSink` 를 지연 import 해서 쓴다. 부분 실패 시 (False, 안내)를 돌려주고
    호출자를 죽이지 않는다. 블로킹 함수라 워커 스레드에서 부르는 것을 권장한다.
    """
    name = str(device_name or "").strip()
    if not name:
        return False, "송출할 가상 마이크(CABLE Input) 장치가 지정되지 않았어요."
    data: bytes
    try:
        if isinstance(wav_source, (bytes, bytearray, memoryview)):
            import io

            wf = wave.open(io.BytesIO(bytes(wav_source)), "rb")
            params = wf.getparams()
            data = wf.readframes(params.nframes)
            wf.close()
        else:
            with wave.open(str(wav_source), "rb") as wf:
                params = wf.getparams()
                data = wf.readframes(params.nframes)
    except Exception as exc:  # noqa: BLE001
        return False, f"WAV 파일을 읽지 못했어요: {exc}"
    try:
        from PySide6.QtCore import QEventLoop, QIODevice
        from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
    except Exception as exc:  # noqa: BLE001
        return False, f"QtMultimedia를 불러올 수 없어요: {exc}"
    try:
        target = None
        for dev in list(QMediaDevices.audioOutputs()):
            if str(dev.description() or "") == name:
                target = dev
                break
        if target is None:
            return False, f"출력 장치 '{name}'를 찾지 못했어요."
        fmt = QAudioFormat()
        fmt.setSampleRate(int(params.framerate or 32000))
        fmt.setChannelCount(int(params.nchannels or 1))
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        sink = QAudioSink(target, fmt)
        sink.setBufferSize(max(4096, int(fmt.sampleRate() * 2 * fmt.channelCount() * 0.5)))
        io_dev = sink.start()
        if io_dev is None:
            return False, f"'{name}' 장치로 송출을 시작하지 못했어요."
        io_dev.write(data)
        try:
            io_dev.close()  # 쓰기 종료 → 남은 버퍼까지 재생
        except Exception:
            pass
        loop = QEventLoop()
        deadline = time.monotonic() + max(1.0, float(timeout_sec))
        while time.monotonic() < deadline:
            try:
                state = sink.state()
            except Exception:
                break
            if state != QAudioSink.State.ActiveState:
                break
            loop.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
        sink.stop()
        return True, f"'{name}'(으)로 송출했어요."
    except Exception as exc:  # noqa: BLE001
        return False, f"가상 마이크 송출 실패: {type(exc).__name__}: {exc}"


__all__ = [
    "DEFAULT_CALL_REPLY",
    "DISCORD_PROXY_DEFAULT_WAKE_PHRASES",
    "DISCORD_PROXY_LLM_MODEL",
    "DISCORD_PROXY_TTS_PROFILE",
    "DISCORD_PROXY_WAKE_WORD",
    "DiscordProxyConfig",
    "DiscordProxyEngine",
    "HARD_BLOCKED_TOOL_NAMES",
    "HARD_BLOCKED_TOOL_PREFIXES",
    "LOOPBACK_LISTEN_HINT_KO",
    "SANDBOX_BLOCKED_MESSAGE",
    "SANDBOX_SAFE_TOOLS",
    "STATE_DEVICE_MISSING",
    "STATE_IDLE",
    "STATE_LABELS_KO",
    "STATE_LISTENING",
    "STATE_OFF",
    "STATE_RESPONDING",
    "SandboxedToolRegistry",
    "VB_CABLE_HINT_KO",
    "build_discord_proxy_wake_config",
    "contains_wake_word",
    "discord_proxy_block_reason",
    "filter_tool_schemas_for_discord_proxy",
    "is_loopback_listen_device",
    "is_tool_allowed_in_discord_proxy",
    "is_tool_blocked_in_discord_proxy",
    "is_vb_cable_device_name",
    "is_vb_cable_speak_device",
    "list_discord_audio_devices",
    "normalize_proxy_config",
    "pick_listen_device",
    "pick_speak_device",
    "play_wav_to_output_device",
    "probe_vb_cable_devices",
    "resolve_wake_phrases",
    "strip_wake_word",
]
