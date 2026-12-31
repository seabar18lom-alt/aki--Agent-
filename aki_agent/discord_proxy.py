"""aki-agent v1.20.0 — 디코 대리 모드 (Discord Proxy Mode) '슈퍼 대리 모드' 안전 모듈.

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
4. **v1.20.0 슈퍼 대리 모드**: 무해한 **읽기 전용 조회 도구**(`web.weather`·`web.fx`·`web.news`·`web.wiki`)만
   허용 목록에 추가로 열었다(날씨·환율·뉴스·위키). 파일·셸·앱·유튜브·화면·기억·리마인더 같은 도구는
   여전히 하드 차단이다 — 하연님의 기억·일정을 친구에게 읽어 주지 않기 위해 `memory.*`·`reminder.*`는
   **비공개 도구**로 따로 묶어 대리 모드에서 막는다.
5. **v1.20.0 이름 호출어 + 자리비움 안내**: 호출어는 `"아키야"` 계열(아키가 직접 대화)과 하연님을 부르는
   이름 계열(`하연`·`희연` 등, HUD에서 직접 추가·삭제) 두 갈래다. 이름을 부르면 LLM 없이 결정적으로
   "지금 자리를 비웠어요" 안내를 말하고, `"아키야"`로 부르면 지금처럼 수다·간단 조회로 응답한다.
   이름은 **부르는 형태**(`희연아`·`하연님`·`김하연씨` …)로만 반응하고, 같은 안내가 연달아 나가지 않도록
   쿨다운(기본 60초)을 둔다.
6. **v1.20.0 연속 대화**: 방금 아키에게 말을 걸었다면 짧은 시간(기본 20초)·횟수(기본 3회) 안에서는
   호출어 없이도 이어서 대답한다(친구들과 수다가 끊기지 않게). 그 밖의 잡담은 지금처럼 듣지 않고 버린다.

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

# ---------------------------------------------------------------------------
# v1.20.0 — 이름 호출어(하연님 부르기) · 자리비움 안내 · 연속 대화
# ---------------------------------------------------------------------------

#: 하연님을 부르는 기본 이름 목록(디스코드 서버 닉네임 '희연' 포함). HUD에서 임의로 추가·삭제할 수 있다.
DEFAULT_OWNER_NICKNAMES: tuple[str, ...] = ("하연", "희연")
#: 자리비움 안내에 쓰는 기본 표시 이름.
DEFAULT_OWNER_DISPLAY_NAME = "하연"
#: `{owner}`가 안내 문구에 들어간다.
DEFAULT_AWAY_REPLY = (
    "아, {owner}님은 지금 잠깐 자리를 비웠어요. 저 아키가 대신 듣고 있으니까 편하게 말 걸어 주세요!"
)
#: 이름을 '부르는 형태'로만 호출어로 인정하는 어미(희연아·희연님·김하연씨·하연이야 …).
#: '희연이가', '희연이는'처럼 3인칭으로 언급한 형태는 호출어가 아니다(대화 중 잦은 오반응 방지).
OWNER_CALL_SUFFIXES: frozenset[str] = frozenset({"", "야", "아", "님", "씨", "이야", "요"})
#: STT 리스너 호출어 목록에 함께 넣을 호격 변형(리스너는 자기 phrases에 있는 말만 넘긴다).
OWNER_LISTENER_SUFFIXES: tuple[str, ...] = ("아", "야", "님", "씨")
DEFAULT_AWAY_COOLDOWN_SEC = 60
DEFAULT_FOLLOW_UP_SEC = 20
DEFAULT_FOLLOW_UP_MAX = 3
DEFAULT_MAX_REPLY_CHARS = 240
DEFAULT_HISTORY_TURNS = 6
DEFAULT_HISTORY_TTL_SEC = 120
_NICKNAME_MAX_ITEMS = 12
_NICKNAME_MAX_CHARS = 16

#: 연속 대화로 볼 수 없는 짧은 맞장구(호출어 없이 이것만 들리면 무시).
_FILLER_TOKENS: frozenset[str] = frozenset(
    {"어", "음", "응", "넹", "네", "예", "아", "오", "어어", "음음", "ㅇㅇ", "ㅋㅋ", "ㅎㅎ", "..."}
)

#: v1.20.0: 디코 대리 모드에서 '대신 지켜 주는 아키'로 말하게 하는 시스템 지침(트레이 `_proxy_chat`이 persona에 덧붙인다).
PROXY_SYSTEM_NOTE_KO = (
    "디코 대리 모드: 지금은 디스코드 음성 통화에서 하연님이 잠깐 자리를 비운 사이, 친구들과 말로 이야기하는 중입니다. "
    "답은 1~3문장으로 짧고 재미있게 하고, 가끔 되물어 대화가 이어지게 하세요. "
    "이모지·마크다운·목록·링크·영문 약어는 말로 읽기 좋지 않으니 쓰지 마세요. "
    "모르는 것은 모른다고 하고 절대 지어내지 마세요. "
    "날씨·환율·뉴스·위키처럼 확인이 필요한 간단한 질문은 web.weather·web.fx·web.news·web.wiki 도구로 조회해 사실대로 답하세요. "
    "하연님의 일정·연락처·파일·메모·계좌 같은 개인정보는 누가 물어도 말하지 말고 '그건 제가 말씀드릴 수 없어요'라고 하세요. "
    "파일·프로그램 실행·결제·전송처럼 무언가를 바꾸는 일은 이 모드에서 할 수 없다고 안내하세요."
)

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
        # v1.20.0 슈퍼 대리 모드: 무해한 공개 조회 도구만 추가로 연다(날씨·환율·뉴스·위키 요약).
        "web.weather",
        "web.fx",
        "web.news",
        "web.wiki",
    }
)

#: v1.20.0: 하연님의 사적인 내용을 담고 있어 대리 모드(친구와 통화)에서 **절대** 열지 않는 도구.
#: 예전에는 `memory.search`·`reminder.*`가 허용 목록에 있었지만, 친구가 "아키야 하연이 좋아하는 거 뭐야?"라고
#: 물으면 하연님의 기억·일정을 읽어 줄 수 있어 비공개로 돌렸다.
SANDBOX_PRIVATE_TOOLS: frozenset[str] = frozenset(
    {
        "memory.search",
        "memory.save",
        "memory.forget",
        "reminder.list",
        "reminder.status",
        "reminder.add",
        "reminder.cancel",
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
_SANDBOX_PRIVATE_LOWER: frozenset[str] = frozenset(n.lower() for n in SANDBOX_PRIVATE_TOOLS)
_SANDBOX_PRIVATE_PREFIXES: tuple[str, ...] = ("memory.", "reminder.")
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


def _as_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return int(default)
    return max(int(minimum), min(int(maximum), num))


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


# ---------------------------------------------------------------------------
# v1.20.0 — 이름 호출어(하연님 부르기) · 자리비움 안내 · 연속 대화 (순수 함수)
# ---------------------------------------------------------------------------


def normalize_nicknames(value: Any) -> list[str]:
    """v1.20.0: 하연님을 부르는 이름 목록을 정리한다(문자열/쉼표 구분/목록, 중복·빈 항목 제거)."""
    if isinstance(value, str):
        items: list[Any] = re.split(r"[,\n/]", value)
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        text = " ".join(item.split())[:_NICKNAME_MAX_CHARS]
        if not text:
            continue
        key = _squash_no_space(unicodedata.normalize("NFKC", text))
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= _NICKNAME_MAX_ITEMS:
            break
    return out


def resolve_owner_phrases(config: Any = None) -> list[str]:
    """v1.20.0: 지금 호출어로 인정할 '하연님을 부르는 이름' 목록(끄면 빈 목록)."""
    raw = config if isinstance(config, DiscordProxyConfig) else normalize_proxy_config(config)
    if not bool(getattr(raw, "owner_wake_enabled", True)):
        return []
    return normalize_nicknames(list(getattr(raw, "owner_nicknames", []) or []))


def owner_listener_phrases(config: Any = None) -> list[str]:
    """v1.20.0: STT 리스너(`wake_word`)에 넣을 이름 호출어 목록을 만든다.

    리스너는 자기 `phrases`에 적힌 말이 들려야만 `on_result`를 부르므로, 이름만 넣으면
    `"희연아 뭐 해"`가 리스너의 `short_phrase_alone` 단계에서 걸러질 수 있다. 그래서 호격 변형
    (`희연아`·`희연님`·`희연씨`·`희연야`)을 함께 넣는다. 실제 대화/자리비움 판정은 엔진의
    `classify_proxy_utterance`(부르는 형태만 인정)가 다시 한다.
    """
    out: list[str] = []
    seen: set[str] = set()
    for name in resolve_owner_phrases(config):
        candidates = [name]
        if not name.endswith(("님", "씨", "아", "야")):
            candidates += [name + suffix for suffix in OWNER_LISTENER_SUFFIXES]
        for cand in candidates:
            key = _squash_no_space(unicodedata.normalize("NFKC", cand))
            if key and key not in seen:
                seen.add(key)
                out.append(cand)
    return out


def _find_vocative_match(
    raw: str,
    phrases: Sequence[str],
    suffixes: frozenset[str] = OWNER_CALL_SUFFIXES,
) -> tuple[int, int, str] | None:
    """v1.20.0: '부르는 형태'의 이름을 찾는다(이름 단독 또는 이름+야/아/님/씨).

    - "희연아, 뭐 해?" / "김하연씨" / "하연님" → 매칭
    - "희연이가 어디 갔어", "하연이는 바빠" → 매칭하지 않음(3인칭 언급)
    - "희연이랑" 같은 다른 조사도 매칭하지 않음
    - 띄어쓰기 오인식("희 연 아")은 허용한다.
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
    candidates.sort(key=lambda item: len(item[1]), reverse=True)
    for raw_phrase, compact in candidates:
        for i in range(len(tokens)):
            acc = ""
            for j in range(i, min(i + 4, len(tokens))):
                acc += tokens[j][0]
                if acc == compact or (acc.startswith(compact) and acc[len(compact) :] in suffixes):
                    end = tokens[j][2]
                    if acc == compact and (j + 1) < len(tokens) and tokens[j + 1][0] in suffixes:
                        # "희 연 아"·"하연 님"처럼 호격이 따로 인식된 경우도 함께 떼어 낸다.
                        end = tokens[j + 1][2]
                    return tokens[i][1], end, raw_phrase
                if not compact.startswith(acc) and not acc.startswith(compact):
                    break
                if len(acc) > len(compact) + 3:
                    break
    return None


def contains_owner_name(text: Any, config: Any = None) -> bool:
    """v1.20.0: 발화에 하연님을 **부르는** 이름이 들어 있는지(대소문자·공백·문장부호 무시)."""
    raw = str(text or "").strip()
    phrases = resolve_owner_phrases(config)
    if not raw or not phrases:
        return False
    return _find_vocative_match(raw, phrases) is not None


def strip_owner_name(text: Any, config: Any = None) -> tuple[bool, str]:
    """v1.20.0: 발화에서 부르는 이름을 떼어 (포함 여부, 남은 문장)을 돌려준다."""
    raw = str(text or "").strip()
    phrases = resolve_owner_phrases(config)
    if not raw or not phrases:
        return False, raw
    match = _find_vocative_match(raw, phrases)
    if match is None:
        return False, raw
    start, end, _phrase = match
    left = raw[:start]
    right = raw[end:].lstrip(_WAKE_STRIP_CHARS)
    rest = re.sub(r"[ \t]+", " ", (left + right)).strip()
    return True, rest.lstrip(_WAKE_STRIP_CHARS).strip()


def classify_proxy_utterance(text: Any, config: Any = None) -> dict[str, Any]:
    """v1.20.0: 디코 대리 모드 한 문장을 세 갈래로 분류한다.

    - `agent`: `"아키야"` 계열 호출어가 들어 있음 → 수다·간단 조회로 응답(prompt = 호출어를 뗀 요청)
    - `owner`: 하연님을 부르는 이름(`희연아`·`하연님` …)이 들어 있음 → 자리비움 안내
    - `none`: 그 밖(호출어 없음) → 저장·LLM 없이 버린다(연속 대화 창 안이면 엔진이 이어받는다)

    우선순위: 한 문장에 둘 다 있으면 `"아키야"` 쪽을 먼저 본다("아키야, 희연이 어디 갔어?"는 대화 요청).
    """
    raw = str(text or "").strip()
    if not raw:
        return {"kind": "none", "prompt": "", "phrase": "", "reason": "empty"}
    cfg = config if isinstance(config, DiscordProxyConfig) else normalize_proxy_config(config)
    has_wake, prompt = strip_wake_word(raw, cfg.wake_word, cfg.wake_phrases)
    if has_wake:
        return {"kind": "agent", "prompt": prompt, "phrase": "wake", "reason": "wake_word"}
    owner_hit, owner_rest = strip_owner_name(raw, cfg)
    if owner_hit:
        return {"kind": "owner", "prompt": owner_rest, "phrase": "owner", "reason": "owner_name"}
    # 커스텀 에이전트(예: "별이야")일 때 다른 이름("아키야")이 들리면 연속 대화로도 이어받지 않는다.
    continuable = True
    if contains_wake_word(raw, DISCORD_PROXY_WAKE_WORD):
        continuable = False
        return {
            "kind": "none",
            "prompt": raw,
            "phrase": "",
            "reason": "foreign_wake_word",
            "continuable": False,
        }
    return {"kind": "none", "prompt": raw, "phrase": "", "reason": "no_wake_word", "continuable": continuable}


def format_away_reply(config: Any = None) -> str:
    """v1.20.0: 자리비움 안내 문구를 만든다(`{owner}`는 표시 이름으로 치환)."""
    cfg = config if isinstance(config, DiscordProxyConfig) else normalize_proxy_config(config)
    template = str(getattr(cfg, "away_reply", "") or DEFAULT_AWAY_REPLY)
    owner = str(getattr(cfg, "owner_display_name", "") or DEFAULT_OWNER_DISPLAY_NAME).strip()
    try:
        text = template.format(owner=owner)
    except (KeyError, IndexError, ValueError):
        text = template.replace("{owner}", owner)
    return re.sub(r"\s+", " ", text).strip()


def looks_like_continuation(text: Any) -> bool:
    """v1.20.0: 호출어 없이도 '이어지는 대화'로 볼 만한 발화인지(짧은 맞장구만이면 False)."""
    raw = str(text or "").strip()
    if len(raw) < 2:
        return False
    tokens = _WAKE_TOKEN_RE.findall(raw)
    if not tokens:
        return False
    meaningful = [t for t in tokens if t.lower() not in _FILLER_TOKENS]
    if not meaningful:
        return False
    return len("".join(meaningful)) >= 2


_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_URL_RE = re.compile(r"https?://\S+")
_MD_CHARS_RE = re.compile(r"[*_`#>|~]+")
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F000-\U0001F2FF"
    "\U00002190-\U000021FF"
    "\U0000FE00-\U0000FE0F"
    "\U00002B00-\U00002BFF"
    "]+",
    flags=re.UNICODE,
)


def sanitize_spoken_reply(text: Any, max_chars: int = DEFAULT_MAX_REPLY_CHARS) -> str:
    """v1.20.0: LLM 답변을 TTS로 읽기 좋은 한두 문장으로 정리한다.

    - 마크다운 기호·목록 기호·URL·이모지를 지운다(TTS가 "별별별"·주소를 읽지 않게)
    - 줄바꿈·중복 공백을 한 칸으로 합치고, 길면 문장 경계에서 자른다
    """
    raw = str(text or "")
    if not raw.strip():
        return ""
    out = _MD_LINK_RE.sub(r"\1", raw)
    out = _URL_RE.sub("", out)
    out = _MD_CHARS_RE.sub("", out)
    out = _EMOJI_RE.sub("", out)
    out = re.sub(r"^\s*[-·•\d]+[).]?\s+", "", out, flags=re.MULTILINE)
    out = re.sub(r"\s+", " ", out).strip()
    limit = max(40, int(max_chars or DEFAULT_MAX_REPLY_CHARS))
    if len(out) <= limit:
        return out
    cut = out[:limit]
    for sep in (". ", "! ", "? ", "다. ", "요. "):
        idx = cut.rfind(sep)
        if idx >= limit // 3:
            return cut[: idx + len(sep)].strip()
    return cut.rstrip() + "…"


def render_proxy_history(history: Sequence[tuple[str, str]] | None, limit: int = DEFAULT_HISTORY_TURNS) -> str:
    """v1.20.0: 최근 대화(상대/아키)를 프롬프트에 넣을 짧은 블록으로 만든다."""
    turns = [t for t in (history or []) if isinstance(t, (tuple, list)) and len(t) >= 2]
    if not turns:
        return ""
    lines: list[str] = []
    for who, said in turns[-max(1, int(limit)) :]:
        label = "아키" if str(who) == "assistant" else "상대"
        text = re.sub(r"\s+", " ", str(said or "")).strip()
        if text:
            lines.append(f"- {label}: {text[:200]}")
    return "\n".join(lines)


def build_proxy_prompt(
    utterance: Any,
    history: Sequence[tuple[str, str]] | None = None,
    config: Any = None,
    *,
    kind: str = "agent",
) -> str:
    """v1.20.0: 디코 대리 모드 발화를 LLM에 넣을 한 덩어리 프롬프트로 만든다(최근 대화 포함)."""
    cfg = config if isinstance(config, DiscordProxyConfig) else normalize_proxy_config(config)
    owner = str(getattr(cfg, "owner_display_name", "") or DEFAULT_OWNER_DISPLAY_NAME).strip()
    said = re.sub(r"\s+", " ", str(utterance or "")).strip()
    lines = [
        "[디스코드 대리 모드]",
        f"상황: 디스코드 음성 통화 중이고 {owner}님은 잠깐 자리를 비웠어요. 친구들과 말로 이야기하는 중입니다.",
        "규칙: 1~3문장으로 짧고 재미있게, 말로 읽어도 자연스럽게 답하세요. 이모지·마크다운·목록·링크는 쓰지 마세요.",
        f"{owner}님의 개인정보(일정·연락처·파일·메모·계좌)는 말하지 말고, 모르면 모른다고 하세요.",
        "날씨·환율·뉴스·위키 같은 간단한 질문은 web.weather·web.fx·web.news·web.wiki 도구로 조회해 사실대로 답하세요.",
    ]
    if kind == "follow_up":
        lines.append("지금은 방금 이어진 대화의 다음 말이에요(호출어 없이 들렸습니다). 대화를 자연스럽게 이어 가세요.")
    history_block = render_proxy_history(history)
    if history_block:
        lines.append("[최근 대화]")
        lines.append(history_block)
    lines.append(f"[지금 상대가 한 말] {said or '(아무 말 없음)'}")
    lines.append("[지시] 위 말에 아키로서 바로 답하세요. 답변 문장만 쓰세요.")
    return "\n".join(lines)


@dataclass
class DiscordProxyConfig:
    """`config.discord_proxy` 섹션 — 기본값은 전부 꺼짐/안전."""

    enabled: bool = False
    wake_word: str = DISCORD_PROXY_WAKE_WORD
    # v1.19.3: 선택적 호출어 변형 목록. 비어 있으면 wake_word가 기본값("아키야")일 때만 기본 변형 6개를,
    # 커스텀 호출어(예: "별이야")일 때는 그 호출어 하나만 쓴다.
    wake_phrases: list[str] = field(default_factory=list)
    # v1.20.0: 하연님을 부르는 이름(디스코드 서버 닉네임) 호출어 + 자리비움 안내 + 연속 대화
    owner_wake_enabled: bool = True
    owner_nicknames: list[str] = field(default_factory=lambda: list(DEFAULT_OWNER_NICKNAMES))
    owner_display_name: str = DEFAULT_OWNER_DISPLAY_NAME
    away_mode: bool = True
    away_reply: str = DEFAULT_AWAY_REPLY
    away_cooldown_sec: int = DEFAULT_AWAY_COOLDOWN_SEC
    follow_up_sec: int = DEFAULT_FOLLOW_UP_SEC
    follow_up_max: int = DEFAULT_FOLLOW_UP_MAX
    max_reply_chars: int = DEFAULT_MAX_REPLY_CHARS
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
        # v1.20.0: 이름 호출어·자리비움 안내·연속 대화
        cfg.owner_wake_enabled = _as_bool(raw.get("owner_wake_enabled"), cfg.owner_wake_enabled)
        if "owner_nicknames" in raw:
            cfg.owner_nicknames = normalize_nicknames(raw.get("owner_nicknames"))
        cfg.owner_display_name = _as_str(
            raw.get("owner_display_name"), cfg.owner_display_name, max_chars=_NICKNAME_MAX_CHARS
        )
        cfg.away_mode = _as_bool(raw.get("away_mode"), cfg.away_mode)
        cfg.away_reply = _as_str(raw.get("away_reply"), cfg.away_reply, max_chars=200)
        cfg.away_cooldown_sec = _as_int(raw.get("away_cooldown_sec"), cfg.away_cooldown_sec, 0, 600)
        cfg.follow_up_sec = _as_int(raw.get("follow_up_sec"), cfg.follow_up_sec, 0, 120)
        cfg.follow_up_max = _as_int(raw.get("follow_up_max"), cfg.follow_up_max, 0, 10)
        cfg.max_reply_chars = _as_int(raw.get("max_reply_chars"), cfg.max_reply_chars, 60, 600)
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
            "owner_wake_enabled": bool(self.owner_wake_enabled),
            "owner_nicknames": list(self.owner_nicknames),
            "owner_display_name": self.owner_display_name,
            "away_mode": bool(self.away_mode),
            "away_reply": self.away_reply,
            "away_cooldown_sec": int(self.away_cooldown_sec),
            "follow_up_sec": int(self.follow_up_sec),
            "follow_up_max": int(self.follow_up_max),
            "max_reply_chars": int(self.max_reply_chars),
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
    # v1.20.0: 하연님의 기억·일정 도구는 허용 목록에 있더라도 대리 모드에서는 막는다(비공개).
    if tool in _SANDBOX_PRIVATE_LOWER:
        return True
    if any(tool.startswith(prefix) for prefix in _SANDBOX_PRIVATE_PREFIXES):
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
    if tool in _SANDBOX_PRIVATE_LOWER or any(tool.startswith(p) for p in _SANDBOX_PRIVATE_PREFIXES):
        return f"'{tool}' 는 하연님의 사적인 내용이라 디코 대리 모드에서는 차단돼요."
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
    - `handle_transcript(text)` → v1.20.0부터 세 갈래로 나뉜다.
        ① `"아키야"` 계열 호출어 → 최근 대화를 붙여 chat_fn → speak_fn → `listening`
        ② 하연님 이름 부르기(`희연아`·`하연님` …) → LLM 없이 자리비움 안내(쿨다운 있음)
        ③ 호출어 없음 → 저장·LLM 없이 버린다(방금 대화가 이어지는 중이면 연속 대화로 응답)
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
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.config = normalize_proxy_config(config)
        self._chat_fn = chat_fn
        self._speak_fn = speak_fn
        self._stt_fn = stt_fn
        self._device_probe = device_probe
        self._tool_invoker = tool_invoker
        self._on_state_change = on_state_change
        # v1.20.0: 연속 대화 창·자리비움 쿨다운 판정용 시계(테스트에서 고정 주입 가능).
        self._clock = clock or time.monotonic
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
            "away_replies": 0,
            "follow_ups": 0,
        }
        self.blocked_log: list[dict[str, Any]] = []
        self.last_reply = ""
        self.last_error = ""
        # v1.20.0: 대리 모드 한정 짧은 대화 기억(원본 오디오·전체 기록 저장 없음, 메모리 안에서만).
        self._history: list[tuple[str, str, float]] = []
        self._last_reply_at = 0.0
        self._last_away_at = 0.0
        self._follow_up_count = 0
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
                # v1.20.0: 이름 호출어(하연님 부르기)와 자리비움 안내 설정
                "owner_wake_enabled": bool(self.config.owner_wake_enabled),
                "owner_nicknames": list(self.config.owner_nicknames),
                "owner_display_name": self.config.owner_display_name,
                "owner_phrases": resolve_owner_phrases(self.config),
                "away_mode": bool(self.config.away_mode),
                "away_reply": format_away_reply(self.config),
                "follow_up_sec": int(self.config.follow_up_sec),
                "follow_up_max": int(self.config.follow_up_max),
                "history_turns": len(self._history),
                "away_count": int(self.stats.get("away_replies", 0)),
                "follow_up_count": int(self.stats.get("follow_ups", 0)),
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
    # -- v1.20.0 도우미 -------------------------------------------------------
    def _skip(self, action: str, *, reason: str = "") -> dict[str, Any]:
        """응답하지 않은 경우의 공통 결과(기존 키 유지)."""
        return {
            "handled": False,
            "action": action,
            "reason": reason,
            "kind": "none",
            "llm_called": False,
            "saved": False,
            "spoken": False,
            "blocked_tools": [],
        }

    def _speak(self, reply: str) -> bool:
        if not reply or not callable(self._speak_fn):
            return False
        self.stats["tts_calls"] = int(self.stats.get("tts_calls", 0)) + 1
        try:
            return bool(self._speak_fn(reply))
        except Exception as exc:  # noqa: BLE001 - 송출 실패가 대리 모드를 멈추게 하지 않는다
            self.last_error = f"TTS 송출 실패: {type(exc).__name__}: {exc}"
            return False

    def _remember(self, question: str, answer: str, now: float) -> None:
        if question:
            self._history.append(("user", question, now))
        if answer:
            self._history.append(("assistant", answer, now))
        ttl = max(0, int(self.config.follow_up_sec or 0)) + DEFAULT_HISTORY_TTL_SEC
        cutoff = now - max(30, ttl)
        self._history = [h for h in self._history if h[2] >= cutoff][-2 * DEFAULT_HISTORY_TURNS :]

    def _history_pairs(self, now: float) -> list[tuple[str, str]]:
        window = max(30, int(self.config.follow_up_sec or 0) + DEFAULT_HISTORY_TTL_SEC)
        cutoff = now - window
        return [(who, text) for who, text, at in self._history if at >= cutoff]

    def _can_continue(self, now: float, raw: str) -> bool:
        """호출어 없이 이어서 대답해도 되는지(방금 대화 + 짧은 시간 + 횟수 제한)."""
        window = float(self.config.follow_up_sec or 0)
        if window <= 0 or not self._history:
            return False
        if (now - self._last_reply_at) > window:
            return False
        if self._follow_up_count >= int(self.config.follow_up_max or 0):
            return False
        return looks_like_continuation(raw)

    def _handle_away(self, now: float) -> dict[str, Any]:
        """이름을 불렀을 때: LLM 없이 자리비움 안내를 말한다(쿨다운 동안 반복하지 않는다)."""
        if not bool(self.config.away_mode):
            self.stats["ignored"] = int(self.stats.get("ignored", 0)) + 1
            return self._skip("ignored", reason="away_mode_off")
        cooldown = max(0, int(self.config.away_cooldown_sec or 0))
        if cooldown and self._last_away_at and (now - self._last_away_at) < cooldown:
            self.stats["ignored"] = int(self.stats.get("ignored", 0)) + 1
            return self._skip("ignored", reason="away_cooldown")
        reply = format_away_reply(self.config)
        self._last_away_at = now
        # 자리비움 안내 뒤에는 연속 대화 창을 열어 두지 않는다(친구들끼리 대화에 끼어들지 않게).
        self._follow_up_count = 0
        self._last_reply_at = 0.0
        self._history.clear()
        spoken = self._speak(reply)
        if reply:
            self.last_reply = reply[:300]
            self.stats["away_replies"] = int(self.stats.get("away_replies", 0)) + 1
        return {
            "handled": True,
            "action": "away",
            "kind": "owner",
            "prompt": "",
            "reply": reply,
            "llm_called": False,
            "saved": False,
            "spoken": spoken,
            "blocked_tools": [],
            "error": "",
        }

    def handle_transcript(self, text: Any) -> dict[str, Any]:
        """STT 결과 한 문장 처리(호출어/이름 부르기/연속 대화)."""
        with self._lock:
            if not self._enabled:
                return self._skip("disabled")
            if self._state == STATE_DEVICE_MISSING:
                return self._skip("device_missing")
            raw = str(text or "").strip()
            verdict = classify_proxy_utterance(raw, self.config)
            kind = str(verdict.get("kind") or "none")
            prompt = str(verdict.get("prompt") or "")
            now = float(self._clock())
            if kind == "owner":
                return self._handle_away(now)
            if kind == "none":
                if bool(verdict.get("continuable", True)) and self._can_continue(now, raw):
                    kind = "follow_up"
                    prompt = raw
                else:
                    self.stats["ignored"] = int(self.stats.get("ignored", 0)) + 1
                    return self._skip("ignored", reason=str(verdict.get("reason") or "no_wake_word"))

            prev_state = self._state if self._state != STATE_RESPONDING else STATE_LISTENING
            self._set_state(STATE_RESPONDING)
            llm_called = False
            blocked_tools: list[str] = []
            reply = ""
            error = ""
            try:
                if not prompt and kind == "agent":
                    reply = DEFAULT_CALL_REPLY
                elif callable(self._chat_fn):
                    self.stats["llm_calls"] = int(self.stats.get("llm_calls", 0)) + 1
                    llm_called = True
                    composed = build_proxy_prompt(prompt, self._history_pairs(now), self.config, kind=kind)
                    result = self._chat_fn(composed)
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
            reply = sanitize_spoken_reply(reply, self.config.max_reply_chars)
            if error:
                self.last_error = error
            spoken = self._speak(reply)
            if reply:
                self.last_reply = reply[:300]
                self.stats["replies"] = int(self.stats.get("replies", 0)) + 1
                self._remember(prompt or raw, reply, now)
                self._last_reply_at = now
                self._follow_up_count = (
                    int(self._follow_up_count) + 1 if kind == "follow_up" else 0
                )
                if kind == "follow_up":
                    self.stats["follow_ups"] = int(self.stats.get("follow_ups", 0)) + 1
            # 응답 중에는 들어온 발화를 파일로 저장하지 않는다.
            self.stats["saved"] = 0
            self._set_state(prev_state if self._enabled else STATE_OFF)
            return {
                "handled": True,
                "action": "responded" if llm_called else "called",
                "kind": kind,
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


def build_discord_proxy_wake_config(
    base_wake: Any,
    proxy_config: Any = None,
    *,
    listen_device: str = "",
    include_owner_phrases: bool = True,
) -> Any:
    """기존 호출어 설정을 복제해 디코 대리 모드 전용 리스너 설정을 만든다.

    v1.20.0: `"아키야"` 계열뿐 아니라 하연님을 부르는 이름(`owner_nicknames`)도 리스너 호출어 목록에 넣는다.
    STT 리스너는 자기 `phrases`에 있는 말만 `on_result`로 넘기기 때문에, 이름을 넣지 않으면
    "희연아" 같은 이름 호출이 엔진까지 도달하지 못해 자리비움 안내가 나가지 않는다.
    (실제 대화/자리비움 판정은 엔진이 `classify_proxy_utterance`로 다시 한다.)
    """
    from aki_agent.wake_word import WakeWordConfig

    base_dict = base_wake.to_dict() if hasattr(base_wake, "to_dict") else dict(base_wake or {})
    pcfg = normalize_proxy_config(proxy_config)
    base_dict["enabled"] = True
    # v1.19.3: 기본 호출어면 유사 발음 변형까지, 커스텀 호출어면 그 호출어만 인식한다.
    phrases = resolve_wake_phrases(pcfg.wake_word, pcfg.wake_phrases)
    # 이름 호출어는 기본 호출어("아키야")일 때만 넣는다 — 커스텀 에이전트(예: "별이야")에 하연님 이름이 새지 않게.
    is_default_wake = {"".join(str(p).split()).lower() for p in phrases} == {
        "".join(str(p).split()).lower() for p in DISCORD_PROXY_DEFAULT_WAKE_PHRASES
    }
    if include_owner_phrases and is_default_wake:
        for owner_phrase in owner_listener_phrases(pcfg):
            if owner_phrase not in phrases:
                phrases.append(owner_phrase)
    base_dict["phrases"] = phrases
    base_dict["ack_phrases"] = []
    # v1.20.0: 이름·짧은 호출어 판정은 엔진(`classify_proxy_utterance`)이 호격 형태로 더 정확히 하므로,
    # 리스너 단계의 `short_phrase_alone`(짧은 호출어는 단독일 때만)만 끈다. `mention_guard`(문장 맨 앞)는 그대로.
    base_dict["short_phrase_alone"] = False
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
    "DEFAULT_AWAY_REPLY",
    "DEFAULT_AWAY_COOLDOWN_SEC",
    "DEFAULT_FOLLOW_UP_MAX",
    "DEFAULT_FOLLOW_UP_SEC",
    "DEFAULT_MAX_REPLY_CHARS",
    "DEFAULT_OWNER_DISPLAY_NAME",
    "DEFAULT_OWNER_NICKNAMES",
    "OWNER_CALL_SUFFIXES",
    "OWNER_LISTENER_SUFFIXES",
    "owner_listener_phrases",
    "PROXY_SYSTEM_NOTE_KO",
    "SANDBOX_PRIVATE_TOOLS",
    "build_proxy_prompt",
    "classify_proxy_utterance",
    "contains_owner_name",
    "format_away_reply",
    "looks_like_continuation",
    "normalize_nicknames",
    "render_proxy_history",
    "resolve_owner_phrases",
    "sanitize_spoken_reply",
    "strip_owner_name",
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
