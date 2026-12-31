"""aki-agent v1.15.4 — LLM tool-call 루프 + Pilot 자연어 연결 + 간결 모드 보조.

v1.15.4 (2026-12-30):
1) 최대 tool-call 라운드 `max_tool_rounds` 기본값 4 → 12 (설정 1~20으로 클램프).
2) 중복/무한 루프 안전장치 — 같은 도구명 + 정규화된 동일 인자로 연속 3회 호출하면 12라운드까지
   낭비하지 않고 조기 중단(`status="loop_detected"`)하며 원인을 한국어로 짧게 돌려준다.
   (세 번째 호출은 실행하지 않는다 — 같은 동작을 또 반복하지 않기 위해.)
3) 상한/조기 중단 시 진행 결과 요약 — 지금까지 성공한 도구 단계 수와 이름을
   `지금까지 N단계 완료: 1) ... 완료 · 2) ... 완료`처럼 짧게 덧붙인다(민감 값·긴 출력 제외).

무엇
- `ToolRegistry.tool_schemas()`를 LLM(Ollama `/api/chat`의 `tools` 파라미터, 또는 Gemini/OpenAI 호환
  `tools`, 테스트용 모의 클라이언트)에 넘겨 **LLM이 스스로 도구를 호출**하게 하고, 그 결과를 다시 LLM에
  먹여 최종 한국어 답변을 받는 멀티턴 루프다.
- `pilot.execute` 도구를 등록해 "화면에서 저장 버튼 눌러줘" 같은 자연어 요청을 기존 `PilotEngine.run()`으로
  연결한다. `PilotEngine`의 안전 가드(최대 스텝 8, 유휴 5분, Esc 두 번·마우스 40px 긴급 정지, 비밀번호 필드
  차단, 위험 버튼/키/Enter 승인 게이트, AppearanceBridge working→idle)는 한 겹도 우회하지 않는다.

안전 가드
1. 최대 tool-call 라운드 상한 `max_tool_rounds`(기본 12, 1~20으로 클램프) — 상한에 닿으면 더 LLM을 부르지 않고
   안전하게 멈춘다. 같은 도구를 같은 인자로 연속 3회 요청하면 조기 중단한다.
2. `ToolRegistry.invoke()`가 `approval_required=True`를 돌려주면(고위험·제한 패턴 도구) 자동 실행하지 않고
   즉시 루프를 멈춘 뒤 `ApprovalQueue`에 쌓인 승인 요청 번호와 함께 한국어 승인 안내를 반환한다.
3. `pilot.execute` 결과가 `approval_required`·`stopped`·`blocked`·`failed`면(위험 동작 승인 대기, 긴급 정지,
   민감 필드 차단 등) LLM에 다시 먹이지 않고 바로 한국어 한두 문장으로 안내한다(환각으로 성공을 말하지 않음).
4. 모델/API가 tool-call을 지원하지 않거나 오류·타임아웃이 나면 `ToolLoopUnsupported`/`ToolLoopClientError`를
   던지고 `Brain.chat`이 기존 일반 채팅 응답으로 안전 폴백한다.

오픈울트론 원본 코드는 복사하지 않은 자체 클린 구현이다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import requests

from aki_agent.cancel import (
    CANCEL_REASON_EMERGENCY,
    CANCEL_REASON_USER,
    CANCEL_MESSAGE_KO,
    EMERGENCY_CANCEL_MESSAGE_KO,
    OperationCancelled,
    call_with_cancel,
    current_token,
)
from aki_agent.tool_registry import (
    RISK_HIGH_RISK,
    RISK_LOCAL_WRITE,
    RISK_READ_ONLY,
    ToolRegistry,
    build_default_tool_registry_from_config,
)

logger = logging.getLogger("aki_agent.tool_loop")

DEFAULT_MAX_TOOL_ROUNDS = 12
MAX_TOOL_ROUNDS_LIMIT = 20
LOOP_DETECT_CONSECUTIVE = 3
LOOP_DETECT_ALTERNATING_WINDOW = 4
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
PILOT_TOOL_NAME = "pilot.execute"
PILOT_RESULT_KEY = "pilot_result"

_MAX_TOOL_CONTENT_CHARS = 4000
_MAX_PROGRESS_SUMMARY_ITEMS = 8

# v1.15.4: 실제 Windows 특수 폴더 경로 안내(한국어 Windows에서도 실제 폴더명은 영문 Desktop/Downloads/Documents)
WINDOWS_FOLDER_RULE_MARKER = "Windows 실제 폴더 경로 규칙"
_SPECIAL_FOLDER_MAP: tuple[tuple[str, str], ...] = (
    ("바탕화면", "Desktop"),
    ("다운로드", "Downloads"),
    ("문서", "Documents"),
)
TOOL_LOOP_KOREAN_ONLY_RULE = (
    "언어 규칙: 항상 자연스러운 한국어로만 답변하세요. 중국어(간체/번체)나 영어로 답하지 마세요"
    "(도구 이름·경로·코드·고유명사는 예외). 도구 실행 결과를 설명할 때도 반드시 한국어로만 설명하세요."
)
# v1.16.0: Windows 셸·경로 실수 방지 규칙(리눅스식 ~/Desktop·cd 지속 착각 방지)
WINDOWS_SHELL_PATH_RULE_KO = (
    "Windows 셸·경로 규칙: Windows에는 `~/Desktop`·`~\\Desktop`·`$HOME` 같은 리눅스 경로 문법이 통하지 않으니 "
    "절대경로(예: 사용자 홈 아래 `Desktop` 전체 경로)를 쓰세요. `shell.exec`은 호출마다 새 cmd.exe 프로세스라 "
    "`cd`가 다음 호출로 이어지지 않습니다 — 상대경로 대신 항상 절대경로를 쓰세요. "
    "새 폴더 만들기는 승인 없이 `file.mkdir`을 쓰고, PowerShell 명령(New-Item·Get-ChildItem 등)은 `shell.exec`에서 자동으로 PowerShell로 실행됩니다."
)
# v1.18.0: 화면 보기(비전) 도구는 사용자가 화면을 볼 때만 호출 — 상시 캡처 금지
# v1.19.4: 일반 잡담(농담·인사·'그냥 쉬어')에서 엔둣한 screen.look 호출·비전 설정 안내 낭독 방지 보강
VISION_SCREEN_RULE_KO = (
    "화면 보기 규칙: `screen.look` 도구는 사용자가 화면에 무엇이 보이는지·무엇을 눌러야 하는지·화면을 봐 달라고 "
    "물을 때만 호출하세요. 인사·농담·감탄·'그냥 쉬어' 같은 일반 잡담에서는 호출하지 말고 도구 없이 대화로만 "
    "답하세요. 화면을 물은 적이 없으면 비전 모델·API 키·도구 설정 안내를 꺼내지 마세요. "
    "상시 캡처·주기적 확인·미리보기 용도로 부르지 말고, 같은 화면을 이유 없이 반복 호출하지 마세요."
)

# v1.16.0: 중국어·일본어·영어 응답 가드(코드·경로 제외 후 판정)
KOREAN_RETRY_INSTRUCTION = (
    "이전 답변이 한국어가 아니었습니다. 반드시 자연스러운 한국어로만 다시 답변하세요"
    "(도구 이름·경로·명령·코드·고유명사는 원래대로 두어도 됩니다)."
)
KOREAN_FALLBACK_NOTICE = "죄송해요, 답변을 한국어로 정리하지 못했어요. 한 번 더 말씀해 주시면 한국어로만 답할게요."
_CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_URL_RE = re.compile(r"https?://\S+")
_WIN_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|\\\\)[^\s'\"<>|）]*")
_POSIX_PATH_RE = re.compile(r"(?<!\w)/(?:[\w.\-]+/)+[\w.\-]*")
# v1.19.4: 도구 이름(browser.extract·youtube.search_and_play)·환경변수 이름(GEMINI_API_KEY) 같은
# 기술 토큰은 언어 판정에서 빼서, 한국어 답변에 기술 이름이 섞였다고 비한국어로 오탐하지 않는다.
_DOTTED_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]+)+\b")
_CONST_IDENT_RE = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")
_HANGUL_RE = re.compile(r"[\uAC00-\uD7A3\u1100-\u11FF\u3130-\u318F]")
_CJK_RE = re.compile(r"[\u4E00-\u9FFF\u3040-\u30FF\u3400-\u4DBF]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def _strip_code_and_paths(text: str) -> str:
    t = _CODE_BLOCK_RE.sub(" ", str(text or ""))
    t = _INLINE_CODE_RE.sub(" ", t)
    t = _URL_RE.sub(" ", t)
    t = _WIN_PATH_RE.sub(" ", t)
    t = _POSIX_PATH_RE.sub(" ", t)
    t = _DOTTED_IDENT_RE.sub(" ", t)
    t = _CONST_IDENT_RE.sub(" ", t)
    return t


def count_korean_chars(text: str) -> int:
    """언어 판정용(코드·경로·기술 토큰 제거 후) 한글 음절 수."""
    return len(_HANGUL_RE.findall(_strip_code_and_paths(text)))


def is_non_korean_response(text: str) -> bool:
    """중국어·일본어·영어 위주의 최종 응답이면 True(한국어 1회 재요청 대상).

    - 코드 블록·인라인 코드·URL·Windows/POSIX 경로는 제외하고 판정한다.
    - 한자·가나 비율 > 5%, 또는 한글 0자인데 한자/가나가 있거나 영어 단어 2개 이상(8자 이상),
      또는 한글 비율이 10% 미만이면서 영어가 20자 이상·4단어 이상이면 비한국어 응답으로 본다.
    """
    raw_text = str(text or "").strip()
    # JSON 구조 응답(계획·도구 인자·구조화 출력)은 산문이 아니므로 언어 가드 대상에서 제외한다.
    if raw_text[:1] in ("{", "["):
        try:
            json.loads(raw_text)
            return False
        except Exception:  # noqa: BLE001
            pass
    stripped = _strip_code_and_paths(text)
    if not stripped.strip():
        return False
    hangul = len(_HANGUL_RE.findall(stripped))
    cjk = len(_CJK_RE.findall(stripped))
    latin_words_list = _LATIN_WORD_RE.findall(stripped)
    latin_words = len(latin_words_list)
    latin_letters = sum(len(w) for w in latin_words_list)
    if hangul + cjk + latin_letters == 0:
        return False
    if cjk > 0 and (cjk / max(1, hangul + cjk)) > 0.05:
        return True
    if hangul == 0 and cjk >= 2:
        return True
    if hangul == 0 and latin_words >= 2 and latin_letters >= 8:
        return True
    if hangul > 0 and latin_letters >= 20 and latin_words >= 4 and (hangul / (hangul + latin_letters)) < 0.10:
        return True
    return False


def ensure_korean_text(
    text: str,
    retry_call: Callable[[str], str] | None = None,
) -> str:
    """비한국어 응답이면 retry_call(1회)로 한국어 재요청하고, 그래도 실패하면 짧은 한국어 안내로 대체한다."""
    if not is_non_korean_response(text):
        return text
    if retry_call is not None:
        try:
            retried = str(retry_call(text) or "").strip()
            if retried and not is_non_korean_response(retried):
                return retried
        except Exception as exc:  # noqa: BLE001 - 재요청 실패해도 대화를 막지 않는다
            logger.warning("[언어 가드] 한국어 재요청 실패: %s", exc)
    return KOREAN_FALLBACK_NOTICE


def resolve_user_home_dir(home_dir: str | Path | None = None) -> Path:
    """사용자 홈 디렉터리를 구한다(명시 값 → USERPROFILE → Path.home() 순)."""
    if home_dir is not None and str(home_dir).strip():
        return Path(str(home_dir))
    env_home = str(os.environ.get("USERPROFILE") or "").strip()
    if env_home:
        return Path(env_home)
    return Path.home()


def windows_special_folder_lines_ko(home_dir: str | Path | None = None) -> list[str]:
    """실제 홈 기준 바탕화면·다운로드·문서 절대 경로 안내 줄을 만든다."""
    home = resolve_user_home_dir(home_dir)
    mapping = " · ".join(f"{ko} = {home / en}" for ko, en in _SPECIAL_FOLDER_MAP)
    return [
        f"{WINDOWS_FOLDER_RULE_MARKER}(사용자 PC 기준 — 한국어 Windows에서도 실제 폴더명은 영문):",
        f"- {mapping}",
        "- 사용자가 '바탕화면'이라고 하면 아키 설치 폴더(`.`·상대경로)를 조회하지 말고 반드시 위 `Desktop` 절대 경로를 "
        "`list_directory` 등 도구 인자로 넘기세요. '다운로드'·'문서'도 각각 위 `Downloads`·`Documents` 절대 경로를 쓰세요.",
    ]


def build_tool_loop_guidance_ko(home_dir: str | Path | None = None) -> str:
    """tool-loop용 동적 안내문(실제 특수 폴더 경로 + Windows 셸 경로 규칙 + 한국어 전용 규칙 + 화면 보기 규칙)."""
    return "\n".join(
        windows_special_folder_lines_ko(home_dir)
        + [WINDOWS_SHELL_PATH_RULE_KO, VISION_SCREEN_RULE_KO, TOOL_LOOP_KOREAN_ONLY_RULE]
    )


class ToolLoopError(RuntimeError):
    """tool-call 루프 공통 오류(호출 쪽에서 일반 채팅으로 폴백한다)."""


class ToolLoopUnsupported(ToolLoopError):
    """현재 모델/API가 tool-call을 지원하지 않을 때."""


class ToolLoopClientError(ToolLoopError):
    """API 오류·타임아웃·응답 형식 오류."""


def clamp_max_tool_rounds(value: Any, default: int = DEFAULT_MAX_TOOL_ROUNDS) -> int:
    """`max_tool_rounds`를 1..MAX_TOOL_ROUNDS_LIMIT 정수로 안전 클램프한다."""
    if value is None or isinstance(value, bool):
        return int(default)
    try:
        num = int(value)
    except (TypeError, ValueError):
        return int(default)
    return max(1, min(MAX_TOOL_ROUNDS_LIMIT, num))


@dataclass(slots=True)
class ToolCallRequest:
    """LLM이 요청한 도구 호출 하나."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    call_id: str = ""


@dataclass(slots=True)
class ToolTurn:
    """LLM 응답 1턴(최종 텍스트 또는 tool_calls)."""

    text: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    raw_assistant: dict[str, Any] | None = None


@dataclass(slots=True)
class ToolLoopOutcome:
    """tool-call 루프 결과."""

    text: str
    status: str  # final | approval_required | pilot_stopped | max_rounds | loop_detected | no_tools
    stopped_reason: str = ""
    rounds: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    approval_required: bool = False
    approval_id: str = ""
    provider: str = "tool_loop"
    model: str = ""
    estimated_cost_usd: float = 0.0
    used_fallback: bool = False
    cancelled: bool = False


# ---------------------------------------------------------------------------
# 클라이언트 (Ollama / OpenAI 호환 Gemini / 모의 주입)
# ---------------------------------------------------------------------------


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


class OllamaToolClient:
    """Ollama `/api/chat`에 `tools`를 실어 호출하는 기본 tool-call 클라이언트."""

    provider = "ollama_tool_call"

    def __init__(
        self,
        cfg: Mapping[str, Any] | None = None,
        *,
        http_post: Callable[..., Any] | None = None,
    ) -> None:
        data = cfg if isinstance(cfg, Mapping) else {}
        self.host = str(data.get("ollama_host", "http://127.0.0.1:11434") or "http://127.0.0.1:11434").rstrip("/")
        self.model_name = str(data.get("ollama_model", DEFAULT_OLLAMA_MODEL) or DEFAULT_OLLAMA_MODEL)
        try:
            self.timeout_sec = int(data.get("ollama_timeout_sec", 60) or 60)
        except (TypeError, ValueError):
            self.timeout_sec = 60
        self._http_post = http_post or requests.post

    @staticmethod
    def _is_tool_unsupported_response(exc: Exception) -> bool:
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)
        if status not in (400, 404, 422):
            return False
        body = ""
        try:
            body = str(getattr(resp, "text", "") or "").lower()
        except Exception:  # noqa: BLE001
            body = ""
        if not body:
            return False
        keywords = ("does not support tools", "doesn't support tools", "support tools", "tool calling", "tool_calls", "invalid tool")
        return any(k in body for k in keywords)

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ToolTurn:
        payload = {"model": self.model_name, "messages": messages, "tools": tools, "stream": False}
        try:
            resp = self._http_post(f"{self.host}/api/chat", json=payload, timeout=self.timeout_sec)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - 호출 쪽에서 폴백 판단
            if isinstance(exc, (requests.exceptions.HTTPError,)) or hasattr(getattr(exc, "response", None), "status_code"):
                if self._is_tool_unsupported_response(exc):
                    raise ToolLoopUnsupported("이 모델/API는 tool-call을 지원하지 않아요.") from exc
            raise ToolLoopClientError(f"Ollama tool-call 호출 실패: {type(exc).__name__}: {exc}") from exc
        if not isinstance(data, Mapping):
            raise ToolLoopClientError("Ollama tool-call 응답 형식이 올바르지 않아요.")
        message = data.get("message")
        if not isinstance(message, Mapping):
            raise ToolLoopClientError("Ollama 응답에 message가 없어요.")
        content = str(message.get("content") or "").strip()
        raw_calls = message.get("tool_calls") or []
        calls: list[ToolCallRequest] = []
        if isinstance(raw_calls, (list, tuple)):
            for idx, rc in enumerate(raw_calls):
                if not isinstance(rc, Mapping):
                    continue
                fn = rc.get("function") if isinstance(rc.get("function"), Mapping) else {}
                name = str(fn.get("name") or rc.get("name") or "").strip()
                if not name:
                    continue
                args = _parse_arguments(fn.get("arguments", rc.get("arguments")))
                calls.append(ToolCallRequest(name=name, arguments=args, call_id=str(rc.get("id") or f"ollama_call_{idx}")))
        if calls:
            raw_assistant: dict[str, Any] = {
                "role": "assistant",
                "content": content,
                "tool_calls": [
                    {"function": {"name": c.name, "arguments": c.arguments}} for c in calls
                ],
            }
        else:
            raw_assistant = {"role": "assistant", "content": content}
        return ToolTurn(text=content, tool_calls=calls, raw_assistant=raw_assistant)

    def assistant_message(self, turn: ToolTurn) -> dict[str, Any]:
        if isinstance(turn.raw_assistant, Mapping):
            return dict(turn.raw_assistant)
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call: ToolCallRequest, content: str) -> dict[str, Any]:
        return {"role": "tool", "content": content, "tool_name": call.name}


def _approx_tokens(text: str) -> int:
    return max(1, int(len(str(text or "")) / 2.5))


class OpenAICompatibleToolClient:
    """Gemini(OpenAI 호환) 등 외부 API용 tool-call 클라이언트.

    민감 정보 패턴이 메시지에 있으면 외부로 보내지 않고 `ToolLoopClientError`로 중단한다(로컬 폴백).
    """

    provider = "fallback_api_tool_call"

    def __init__(
        self,
        fb_cfg: Mapping[str, Any] | None,
        *,
        http_post: Callable[..., Any] | None = None,
        api_key: str | None = None,
        cost_check: Callable[[float], bool] | None = None,
        cost_record: Callable[[float], None] | None = None,
    ) -> None:
        data = fb_cfg if isinstance(fb_cfg, Mapping) else {}
        self.base_url = str(data.get("base_url", "https://api.openai.com/v1") or "https://api.openai.com/v1").rstrip("/")
        self.model_name = str(data.get("model", "gpt-4o-mini") or "gpt-4o-mini")
        self.api_key_env = str(data.get("api_key_env", "AKI_FALLBACK_API_KEY") or "AKI_FALLBACK_API_KEY")
        try:
            self.timeout_sec = int(data.get("timeout_sec", 45) or 45)
        except (TypeError, ValueError):
            self.timeout_sec = 45
        self.in_rate = float(data.get("estimated_cost_per_1k_input_usd", 0.0003))
        self.out_rate = float(data.get("estimated_cost_per_1k_output_usd", 0.0025))
        self._http_post = http_post or requests.post
        self._api_key = api_key
        self._cost_check = cost_check
        self._cost_record = cost_record
        self.estimated_cost_usd = 0.0

    def _key(self) -> str:
        if self._api_key is not None:
            return str(self._api_key).strip()
        import os

        return os.environ.get(self.api_key_env, "").strip()

    @staticmethod
    def _is_tool_unsupported_response(exc: Exception) -> bool:
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)
        if status not in (400, 404, 422):
            return False
        try:
            body = str(getattr(resp, "text", "") or "").lower()
        except Exception:  # noqa: BLE001
            body = ""
        return any(k in body for k in ("tool", "function", "unsupported", "not supported"))

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ToolTurn:
        from aki_agent.brain import contains_sensitive_data

        for msg in messages:
            if msg.get("role") == "system" and not str(msg.get("content") or "").startswith(
                ("[저장된 대화 요약]", "[저장된 기억]")
            ):
                continue  # 정적 페르소나 프롬프트(비밀값 없음)는 제외
            content = str(msg.get("content") or "")
            if contains_sensitive_data(content):
                raise ToolLoopClientError("민감 정보 패턴이 감지되어 외부 API tool-call을 보내지 않았어요.")
        key = self._key()
        if not key:
            raise ToolLoopClientError(f"외부 API 키 환경 변수({self.api_key_env})가 설정되어 있지 않아요.")
        est_in = sum(_approx_tokens(str(m.get("content") or "")) for m in messages)
        est_cost = (est_in / 1000.0) * self.in_rate + ((len(tools) * 60 + 300) / 1000.0) * self.out_rate
        if self._cost_check is not None and not self._cost_check(est_cost):
            raise ToolLoopClientError("일일 외부 API 비용 상한을 초과해 tool-call을 보내지 않았어요.")
        payload = {
            "model": self.model_name,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.4,
        }
        try:
            resp = self._http_post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=self.timeout_sec,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            if self._is_tool_unsupported_response(exc):
                raise ToolLoopUnsupported("이 외부 API/모델은 tool-call을 지원하지 않아요.") from exc
            raise ToolLoopClientError(f"외부 API tool-call 호출 실패: {type(exc).__name__}: {exc}") from exc
        if not isinstance(data, Mapping):
            raise ToolLoopClientError("외부 API tool-call 응답 형식이 올바르지 않아요.")
        choices = data.get("choices") or []
        message = choices[0].get("message") if choices and isinstance(choices[0], Mapping) else None
        if not isinstance(message, Mapping):
            raise ToolLoopClientError("외부 API 응답에 message가 없어요.")
        content = str(message.get("content") or "").strip()
        raw_calls = message.get("tool_calls") or []
        calls: list[ToolCallRequest] = []
        raw_assistant_calls: list[dict[str, Any]] = []
        if isinstance(raw_calls, (list, tuple)):
            for idx, rc in enumerate(raw_calls):
                if not isinstance(rc, Mapping):
                    continue
                fn = rc.get("function") if isinstance(rc.get("function"), Mapping) else {}
                name = str(fn.get("name") or "").strip()
                if not name:
                    continue
                args = _parse_arguments(fn.get("arguments"))
                call_id = str(rc.get("id") or f"call_{idx}")
                calls.append(ToolCallRequest(name=name, arguments=args, call_id=call_id))
                raw_assistant_calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                    }
                )
        if calls:
            raw_assistant: dict[str, Any] = {
                "role": "assistant",
                "content": content or "",
                "tool_calls": raw_assistant_calls,
            }
        else:
            raw_assistant = {"role": "assistant", "content": content}
        out_tokens = _approx_tokens(content + json.dumps([c.arguments for c in calls], ensure_ascii=False))
        cost = (est_in / 1000.0) * self.in_rate + (out_tokens / 1000.0) * self.out_rate
        self.estimated_cost_usd = round(float(self.estimated_cost_usd) + cost, 6)
        if self._cost_record is not None and not calls:
            try:
                self._cost_record(cost)
            except Exception:  # noqa: BLE001
                pass
        return ToolTurn(text=content, tool_calls=calls, raw_assistant=raw_assistant)

    def assistant_message(self, turn: ToolTurn) -> dict[str, Any]:
        if isinstance(turn.raw_assistant, Mapping):
            return dict(turn.raw_assistant)
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call: ToolCallRequest, content: str) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": call.call_id, "name": call.name, "content": content}


# ---------------------------------------------------------------------------
# 한국어 안내 문구
# ---------------------------------------------------------------------------

_PILOT_STOP_MESSAGES_KO: dict[str, str] = {
    "kill_switch_esc": "긴급 정지(Esc 두 번)가 감지돼서 파일럿을 바로 멈췄어요.",
    "kill_switch_mouse": "마우스가 40px 넘게 움직인 게 감지돼서 파일럿을 바로 멈췄어요.",
    "manual_stop": "긴급 정지 요청을 받아 파일럿을 바로 멈췄어요.",
    "idle_timeout": "5분 동안 활동이 없어서 파일럿을 자동으로 종료했어요.",
    "max_steps": "최대 스텝 상한에 도달해서 안전하게 멈췄어요.",
    "abort": "화면 제어 작업을 안전하게 중단했어요.",
    "sensitive_field": "비밀번호 같은 민감한 입력칸은 조작할 수 없어서 멈췄어요.",
    "target_ambiguous": "같은 이름의 요소가 여러 개라서 잘못 누르지 않도록 멈췄어요.",
    "target_not_found": "화면에서 해당 요소를 찾지 못해서 아무것도 누르지 않고 멈췄어요.",
    "skydive_unavailable": "스카이다이브에 연결할 수 없어서 화면 제어를 시작하지 못했어요.",
    "disabled": "파일럿이 설정에서 꺼져 있어서 화면 제어를 하지 않았어요.",
    "already_running": "이미 파일럿이 실행 중이어서 새로 시작하지 않았어요.",
    "driver_error": "화면을 읽거나 조작하는 중 문제가 생겨 안전하게 멈췄어요.",
    "invalid_command": "파일럿 명령을 해석하지 못해서 실행하지 않았어요.",
}


def format_tool_approval_ko(result: Any) -> str:
    """`ToolRegistry.invoke()`의 승인 필요 결과를 한국어 한두 문장으로 안내한다."""
    tool = str(getattr(result, "tool", "") or "도구")
    aid = str(getattr(result, "approval_id", "") or "")
    text = f"'{tool}' 작업은 승인이 필요한 동작이라 자동으로 실행하지 않고 멈췄어요. 승인해 주시면 실행할 수 있어요."
    if aid:
        text += f" (승인 번호: {aid})"
    else:
        # v1.17.0: 승인 큐가 연결되지 않아 실제로 올리지 못했는데 "올려 두었어요"라고 하던 거짓 문구를 바로잡는다.
        meta = getattr(result, "meta", None)
        enqueued = bool(meta.get("enqueued")) if isinstance(meta, Mapping) and "enqueued" in meta else None
        if enqueued is False:
            text += " 다만 승인 대기 목록이 연결되어 있지 않아 요청을 올리지 못했어요."
        else:
            text += " 승인 대기 목록에 요청을 올려 두었어요."
    return text


def format_progress_summary_ko(
    trace: Sequence[Mapping[str, Any]] | None,
    *,
    max_items: int = _MAX_PROGRESS_SUMMARY_ITEMS,
) -> str:
    """지금까지 성공한 도구 단계 수와 이름만 짧게 요약한다(인자·출력·민감 값은 넣지 않는다)."""
    entries = [t for t in (trace or []) if isinstance(t, Mapping)]
    succeeded = [
        str(t.get("tool") or "").strip()
        for t in entries
        if bool(t.get("ok")) and str(t.get("tool") or "").strip()
    ]
    if not succeeded:
        return ""
    total = len(succeeded)
    shown = succeeded[: max(1, int(max_items))]
    steps = " · ".join(f"{i}) {name} 완료" for i, name in enumerate(shown, 1))
    if total > len(shown):
        steps += f" 외 {total - len(shown)}개"
    failed = sum(
        1
        for t in entries
        if not bool(t.get("ok")) and not bool(t.get("approval_required"))
    )
    tail = f" (실패 {failed}건)" if failed else ""
    return f"지금까지 {total}단계 완료: {steps}{tail}."


def format_max_rounds_ko(
    max_rounds: int,
    trace: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    text = f"도구 호출이 최대 {max_rounds}라운드 상한에 도달해서 여기서 안전하게 멈췄어요."
    summary = format_progress_summary_ko(trace)
    if summary:
        text += f" {summary}"
    return text + " 필요한 내용을 한 번 더 말씀해 주시면 이어서 확인할게요."


def format_loop_detected_ko(
    tool_name: str,
    streak: int = LOOP_DETECT_CONSECUTIVE,
    trace: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    text = (
        f"'{tool_name}' 도구를 같은 인자로 {streak}번 연속 호출해서 같은 동작이 반복되는 것 같아 "
        "여기서 안전하게 멈췄어요."
    )
    summary = format_progress_summary_ko(trace)
    if summary:
        text += f" {summary}"
    return text + " 다른 방법이 있으면 말씀해 주세요."


def format_alternating_loop_ko(
    tool_a: str,
    tool_b: str,
    trace: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """v1.17.0: A,B,A,B처럼 두 호출이 번갈아 반복될 때의 한국어 안내."""
    names = f"'{tool_a}'↔'{tool_b}'" if tool_a != tool_b else f"'{tool_a}'"
    text = f"{names} 호출이 번갈아 반복돼 같은 동작이 되풀이되는 것 같아 여기서 안전하게 멈췄어요."
    summary = format_progress_summary_ko(trace)
    if summary:
        text += f" {summary}"
    return text + " 다른 방법이 있으면 말씀해 주세요."


def _cancelled_outcome(
    *,
    reason: str,
    trace: Sequence[Mapping[str, Any]],
    rounds_used: int,
    provider: str,
    model: str,
    client: Any,
) -> ToolLoopOutcome:
    text = CANCEL_MESSAGE_KO if reason == CANCEL_REASON_USER else EMERGENCY_CANCEL_MESSAGE_KO
    return ToolLoopOutcome(
        text=text,
        status="cancelled",
        stopped_reason=reason or CANCEL_REASON_EMERGENCY,
        rounds=rounds_used,
        tool_calls=list(trace),
        provider=provider,
        model=model,
        estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
        cancelled=True,
    )


def _call_signature(name: str, args: Mapping[str, Any]) -> str:
    """도구명 + 정규화된 인자(키 정렬 JSON)의 해시. 민감 값 원문은 보관하지 않는다."""
    try:
        normalized = json.dumps(
            dict(args), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        )
    except Exception:  # noqa: BLE001 - 직렬화 불가 인자는 문자열 표현으로 대체
        normalized = repr(sorted((str(k), str(v)) for k, v in dict(args).items()))
    digest = hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{name}|{digest}"


def format_pilot_result_ko(payload: Mapping[str, Any] | None) -> str:
    """`pilot.execute` 결과 dict를 사용자에게 자연스러운 한국어 한두 문장으로 바꾼다."""
    data = payload if isinstance(payload, Mapping) else {}
    status = str(data.get("status") or "").strip().lower()
    reason = str(data.get("stop_reason") or "").strip().lower()
    message = str(data.get("message") or "").strip()
    approval_id = str(data.get("approval_id") or "").strip()

    if status == "completed":
        if message:
            return f"화면 제어를 마쳤어요. {message}"
        return "화면 제어를 마쳤어요."
    if status == "approval_required" or bool(data.get("approval_required")):
        text = "승인이 필요한 동작이 있어서 자동으로 실행하지 않고 멈췄어요. 승인해 주시면 실행할게요."
        if approval_id:
            text += f" (승인 번호: {approval_id})"
        return text
    if reason in _PILOT_STOP_MESSAGES_KO:
        return _PILOT_STOP_MESSAGES_KO[reason]
    if message:
        return message
    return "파일럿이 안전하게 멈췄어요."


# ---------------------------------------------------------------------------
# 루프 본체
# ---------------------------------------------------------------------------


def _tool_result_content(result: Any) -> str:
    if bool(getattr(result, "ok", False)):
        payload: Any = getattr(result, "output", None)
        if isinstance(payload, Mapping) and payload.get(PILOT_RESULT_KEY):
            payload = payload  # 그대로 직렬화
    else:
        payload = {
            "ok": False,
            "status": str(getattr(result, "status", "") or "error"),
            "error": str(getattr(result, "error", "") or ""),
        }
    try:
        text = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        text = str(payload)
    if len(text) > _MAX_TOOL_CONTENT_CHARS:
        text = text[:_MAX_TOOL_CONTENT_CHARS] + "…(생략)"
    return text


def _safe_arguments_for_trace(args: Mapping[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(args, Mapping):
        return out
    for key, val in args.items():
        k = str(key)
        if k.lower() in ("text", "password", "secret", "token"):
            out[k] = "***"
        else:
            out[k] = val if isinstance(val, (int, float, bool, type(None))) else type(val).__name__
    return out


def _ensure_korean_tool_loop_final(client: Any, working: Sequence[Mapping[str, Any]], schemas: Any, text: str) -> str:
    """v1.16.0: 최종 응답이 중국어·일본어·영어 위주면 한국어로 1회 재요청(실패 시 한국어 안내로 대체).

    v1.19.4: 재요청 지시를 `user` 메시지로 보내고(일부 채팅 템플릿은 중간 system 메시지를 무시한다),
    도구를 다시 부르지 말고 바로 한국어 문장으로 답하도록 명시한다. 재요청이 도구 호출만 돌려주거나
    또 비한국어라 안내 문구로 대체될 상황이라도, 원문에 의미 있는 한국어가 있으면(오탐·혼합 응답)
    쓸모없는 사과 대신 원문을 그대로 돌려준다.
    """
    if not is_non_korean_response(text):
        return text

    def _retry(prev_text: str) -> str:
        retry_messages: list[dict[str, Any]] = [dict(m) for m in working]
        retry_messages.append({"role": "assistant", "content": prev_text})
        retry_messages.append(
            {
                "role": "user",
                "content": KOREAN_RETRY_INSTRUCTION + " 도구를 다시 부르지 말고 지금 바로 한국어 문장으로만 답하세요.",
            }
        )
        turn2 = client.complete(retry_messages, schemas)
        if isinstance(turn2, Mapping):
            return str(turn2.get("text") or "")
        return str(getattr(turn2, "text", "") or "")

    result = ensure_korean_text(text, _retry)
    if result == KOREAN_FALLBACK_NOTICE and count_korean_chars(text) >= 5:
        return text
    return result


def run_tool_loop(
    messages: Sequence[Mapping[str, Any]],
    registry: Any,
    client: Any,
    *,
    approval_queue: Any | None = None,
    max_rounds: Any = DEFAULT_MAX_TOOL_ROUNDS,
    pilot_tool_name: str = PILOT_TOOL_NAME,
    origin: Mapping[str, Any] | None = None,
    cancel_token: Any | None = None,
) -> ToolLoopOutcome:
    """LLM이 도구를 스스로 호출하는 멀티턴 루프를 안전 가드와 함께 실행한다.

    v1.17.0: `cancel_token`(또는 현재 스레드의 취소 토큰)이 켜지면 진행 중인 대기(LLM HTTP 응답)와
    다음 도구 실행을 멈추고 `status="cancelled"`로 돌려준다.
    """
    limit = clamp_max_tool_rounds(max_rounds)
    token = cancel_token if cancel_token is not None else current_token()
    provider = str(getattr(client, "provider", "tool_call") or "tool_call")
    model = str(getattr(client, "model_name", getattr(client, "model", "")) or "")
    schemas_fn = getattr(registry, "tool_schemas", None)
    schemas = schemas_fn() if callable(schemas_fn) else []
    if not schemas:
        return ToolLoopOutcome(text="", status="no_tools", provider=provider, model=model)

    working: list[dict[str, Any]] = [dict(m) for m in messages]
    # v1.15.4: 시스템 프롬프트에 특수 폴더 경로 안내가 없으면 시스템 메시지들 뒤에 동적으로 넣어 준다.
    _has_folder_rule = any(
        m.get("role") == "system" and WINDOWS_FOLDER_RULE_MARKER in str(m.get("content") or "")
        for m in working
    )
    if not _has_folder_rule:
        _insert_at = 0
        for _idx, _msg in enumerate(working):
            if _msg.get("role") == "system":
                _insert_at = _idx + 1
        working.insert(_insert_at, {"role": "system", "content": build_tool_loop_guidance_ko()})
    trace: list[dict[str, Any]] = []
    rounds_used = 0
    last_signature = ""
    repeat_streak = 0
    recent_calls: list[tuple[str, str]] = []

    def _is_cancelled() -> bool:
        return token is not None and bool(token.is_set())

    def _cancel_now() -> ToolLoopOutcome:
        return _cancelled_outcome(
            reason=str(getattr(token, "reason", "") or CANCEL_REASON_EMERGENCY),
            trace=trace,
            rounds_used=rounds_used,
            provider=provider,
            model=model,
            client=client,
        )

    for round_idx in range(1, limit + 1):
        if _is_cancelled():
            return _cancel_now()
        try:
            turn = call_with_cancel(lambda: client.complete(working, schemas), token)
        except OperationCancelled as exc:
            return _cancelled_outcome(
                reason=exc.reason,
                trace=trace,
                rounds_used=rounds_used,
                provider=provider,
                model=model,
                client=client,
            )
        rounds_used = round_idx
        if not isinstance(turn, ToolTurn):
            if isinstance(turn, Mapping):
                turn = ToolTurn(
                    text=str(turn.get("text") or ""),
                    tool_calls=list(turn.get("tool_calls") or []),
                    raw_assistant=turn.get("raw_assistant") if isinstance(turn.get("raw_assistant"), Mapping) else None,
                )
            else:
                raise ToolLoopClientError("tool-call 클라이언트 응답 형식이 올바르지 않아요.")
        if not turn.tool_calls:
            final_text = str(turn.text or "").strip()
            if not final_text:
                raise ToolLoopClientError("tool-call 루프 응답이 비어 있어요.")
            final_text = _ensure_korean_tool_loop_final(client, working, schemas, final_text)
            return ToolLoopOutcome(
                text=final_text,
                status="final",
                rounds=rounds_used,
                tool_calls=trace,
                provider=provider,
                model=model,
                estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
            )

        working.append(client.assistant_message(turn))
        for call in turn.tool_calls:
            name = str(getattr(call, "name", "") or "").strip()
            args = getattr(call, "arguments", None)
            args_dict = dict(args) if isinstance(args, Mapping) else {}
            if not name:
                continue

            # v1.15.4: 같은 도구 + 같은 인자가 연속 3회면 3번째는 실행하지 않고 조기 중단한다.
            signature = _call_signature(name, args_dict)
            if signature == last_signature:
                repeat_streak += 1
            else:
                last_signature = signature
                repeat_streak = 1
            if repeat_streak >= LOOP_DETECT_CONSECUTIVE:
                trace.append(
                    {
                        "round": round_idx,
                        "tool": name,
                        "ok": False,
                        "status": "loop_detected",
                        "arguments": _safe_arguments_for_trace(args_dict),
                    }
                )
                return ToolLoopOutcome(
                    text=format_loop_detected_ko(name, repeat_streak, trace),
                    status="loop_detected",
                    stopped_reason="duplicate_call",
                    rounds=rounds_used,
                    tool_calls=trace,
                    provider=provider,
                    model=model,
                    estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
                )

            # v1.17.0: A,B,A,B처럼 두 호출이 번갈아 반복돼도 4번째 호출은 실행하지 않고 조기 중단한다.
            recent_calls.append((name, signature))
            if len(recent_calls) >= LOOP_DETECT_ALTERNATING_WINDOW:
                window = recent_calls[-LOOP_DETECT_ALTERNATING_WINDOW:]
                sigs = [s for _n, s in window]
                if (
                    sigs[0] == sigs[2]
                    and sigs[1] == sigs[3]
                    and sigs[0] != sigs[1]
                ):
                    trace.append(
                        {
                            "round": round_idx,
                            "tool": name,
                            "ok": False,
                            "status": "loop_detected",
                            "arguments": _safe_arguments_for_trace(args_dict),
                        }
                    )
                    return ToolLoopOutcome(
                        text=format_alternating_loop_ko(window[2][0], window[3][0], trace),
                        status="loop_detected",
                        stopped_reason="alternating_loop",
                        rounds=rounds_used,
                        tool_calls=trace,
                        provider=provider,
                        model=model,
                        estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
                    )

            if _is_cancelled():
                return _cancel_now()
            try:
                result = registry.invoke(name, args_dict, approval_queue=approval_queue, origin=origin)
            except OperationCancelled as exc:
                return _cancelled_outcome(
                    reason=exc.reason,
                    trace=trace,
                    rounds_used=rounds_used,
                    provider=provider,
                    model=model,
                    client=client,
                )
            if _is_cancelled():
                return _cancel_now()

            if bool(getattr(result, "approval_required", False)):
                trace.append(
                    {
                        "round": round_idx,
                        "tool": name,
                        "ok": False,
                        "status": "approval_required",
                        "approval_required": True,
                        "approval_id": str(getattr(result, "approval_id", "") or ""),
                        "arguments": _safe_arguments_for_trace(args_dict),
                    }
                )
                return ToolLoopOutcome(
                    text=format_tool_approval_ko(result),
                    status="approval_required",
                    stopped_reason="approval_required",
                    rounds=rounds_used,
                    tool_calls=trace,
                    approval_required=True,
                    approval_id=str(getattr(result, "approval_id", "") or ""),
                    provider=provider,
                    model=model,
                    estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
                )

            if name == pilot_tool_name:
                out = getattr(result, "output", None)
                if not bool(getattr(result, "ok", False)) or not isinstance(out, Mapping):
                    trace.append(
                        {
                            "round": round_idx,
                            "tool": name,
                            "ok": False,
                            "status": str(getattr(result, "status", "") or "error"),
                            "arguments": _safe_arguments_for_trace(args_dict),
                        }
                    )
                    reason = "driver_error" if str(getattr(result, "status", "")) != "timeout" else "idle_timeout"
                    text = _PILOT_STOP_MESSAGES_KO.get(reason, "화면 제어 중 문제가 생겨 안전하게 멈췄어요.")
                    return ToolLoopOutcome(
                        text=text,
                        status="pilot_stopped",
                        stopped_reason=reason,
                        rounds=rounds_used,
                        tool_calls=trace,
                        provider=provider,
                        model=model,
                        estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
                    )
                pilot_status = str(out.get("status") or "").strip().lower()
                pilot_approval = bool(out.get("approval_required")) or pilot_status == "approval_required"
                trace.append(
                    {
                        "round": round_idx,
                        "tool": name,
                        "ok": pilot_status == "completed",
                        "status": pilot_status,
                        "stop_reason": str(out.get("stop_reason") or ""),
                        "approval_required": pilot_approval,
                        "approval_id": str(out.get("approval_id") or ""),
                        "executed_steps": out.get("steps_executed", 0),
                        "arguments": _safe_arguments_for_trace(args_dict),
                    }
                )
                if pilot_approval:
                    return ToolLoopOutcome(
                        text=format_pilot_result_ko(out),
                        status="approval_required",
                        stopped_reason="approval_required",
                        rounds=rounds_used,
                        tool_calls=trace,
                        approval_required=True,
                        approval_id=str(out.get("approval_id") or ""),
                        provider=provider,
                        model=model,
                        estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
                    )
                if pilot_status != "completed":
                    return ToolLoopOutcome(
                        text=format_pilot_result_ko(out),
                        status="pilot_stopped",
                        stopped_reason=str(out.get("stop_reason") or pilot_status or "stopped"),
                        rounds=rounds_used,
                        tool_calls=trace,
                        provider=provider,
                        model=model,
                        estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
                    )
                working.append(client.tool_message(call, _tool_result_content(result)))
                continue

            trace.append(
                {
                    "round": round_idx,
                    "tool": name,
                    "ok": bool(getattr(result, "ok", False)),
                    "status": str(getattr(result, "status", "") or ""),
                    "arguments": _safe_arguments_for_trace(args_dict),
                }
            )
            working.append(client.tool_message(call, _tool_result_content(result)))

    return ToolLoopOutcome(
        text=format_max_rounds_ko(limit, trace),
        status="max_rounds",
        stopped_reason="max_rounds",
        rounds=rounds_used,
        tool_calls=trace,
        provider=provider,
        model=model,
        estimated_cost_usd=float(getattr(client, "estimated_cost_usd", 0.0) or 0.0),
    )


# ---------------------------------------------------------------------------
# pilot.execute 도구 등록 + 기본 비서 도구 레지스트리
# ---------------------------------------------------------------------------

_PILOT_TOOL_DESCRIPTION = (
    "파일럿(PilotEngine)으로 현재 활성 창을 조작합니다 — 화면 요소 클릭·글자 입력·단축키·스크롤. "
    "안전 가드(최대 스텝 설정값 이하, 유휴 5분, Esc 두 번·마우스 40px 긴급 정지, 비밀번호 칸 차단, "
    "위험한 버튼·키·Enter 승인 게이트)를 그대로 거치며, 위험한 동작은 자동으로 하지 않고 승인 대기로 멈춥니다."
)

_PILOT_TOOL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "commands": {
            "type": "array",
            "description": (
                "실행할 화면 제어 명령 목록. 각 항목 예: "
                '{"action":"click","target":"저장"}, {"action":"type","text":"안녕","target":"검색"}, '
                '{"action":"hotkey","keys":["Ctrl","S"]}, {"action":"wait","wait_sec":1}, {"action":"done","reason":"완료"}'
            ),
            "items": {"type": "object"},
        },
        "max_steps": {
            "type": "integer",
            "description": "선택. 설정된 최대 스텝(기본 8)보다 낮출 때만 반영됩니다. 설정값을 높일 수 없습니다.",
        },
    },
    "required": ["commands"],
}


def _normalize_pilot_commands_arg(commands: Any) -> Any:
    """LLM이 넘긴 commands 인자를 PilotEngine이 받는 형태로 정리한다(비어 있으면 None)."""
    value = commands
    if isinstance(value, Mapping):
        if "commands" in value and isinstance(value.get("commands"), (list, tuple, str)):
            value = value.get("commands")
        elif "action" in value or "type" in value:
            value = [dict(value)]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text[0] in "[{":
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, (list, dict)):
                value = _normalize_pilot_commands_arg(parsed)
                return value
        return text
    if isinstance(value, (list, tuple)):
        clean = [item for item in value if item is not None]
        return clean or None
    return None


def _safe_pilot_step_limit(engine: Any, requested: Any) -> int | None:
    """LLM이 요청한 max_steps는 설정값을 넘길 수 없다(낮추는 것만 허용)."""
    cfg = getattr(engine, "config", None)
    cfg_max = getattr(cfg, "max_steps", None)
    try:
        cfg_max_i = int(cfg_max) if cfg_max is not None else 8
    except (TypeError, ValueError):
        cfg_max_i = 8
    if requested is None or isinstance(requested, bool):
        return None
    try:
        val = int(requested)
    except (TypeError, ValueError):
        return None
    if 1 <= val < cfg_max_i:
        return val
    return None


def _failed_pilot_payload(stop_reason: str, message: str) -> dict[str, Any]:
    return {
        "status": "failed",
        "stop_reason": stop_reason,
        "message": message,
        "steps_executed": 0,
        "steps_attempted": 0,
        "approval_required": False,
        "approval_id": "",
        "trace": [],
    }


def register_pilot_tool(
    registry: ToolRegistry,
    *,
    engine: Any | None = None,
    engine_provider: Callable[[], Any] | None = None,
    replace: bool = False,
) -> ToolRegistry:
    """`pilot.execute` 도구를 등록한다. 핸들러는 `PilotEngine.run()`만 호출한다(가드 우회 없음)."""
    holder: dict[str, Any] = {"engine": engine}

    def _resolve_engine() -> Any | None:
        if engine_provider is not None:
            try:
                resolved = engine_provider()
                if resolved is not None:
                    holder["engine"] = resolved
                    return resolved
            except Exception:  # noqa: BLE001
                pass
        return holder.get("engine")

    timeout_s = 315.0
    resolved_now = _resolve_engine()
    if resolved_now is not None:
        cfg = getattr(resolved_now, "config", None)
        idle = getattr(cfg, "idle_timeout_sec", None)
        try:
            timeout_s = max(30.0, float(idle) + 15.0)
        except (TypeError, ValueError):
            timeout_s = 315.0

    def _pilot_handler(commands: Any = None, max_steps: Any = None, **extra: Any) -> dict[str, Any]:
        eng = _resolve_engine()
        if eng is None or not hasattr(eng, "run"):
            return _failed_pilot_payload(
                "skydive_unavailable", "파일럿 엔진이 연결되어 있지 않아서 화면 제어를 시작하지 못했어요."
            )
        raw_commands = commands if commands is not None else extra.get("command")
        normalized = _normalize_pilot_commands_arg(raw_commands)
        if not normalized:
            return _failed_pilot_payload("invalid_command", "파일럿 명령이 비어 있어서 실행하지 않았어요.")
        limit = _safe_pilot_step_limit(eng, max_steps)
        try:
            result = eng.run(normalized, max_steps=limit)
        except Exception as exc:  # noqa: BLE001 - 파일럿 예외로 대화가 죽지 않게
            return _failed_pilot_payload(
                "driver_error", f"파일럿 실행 중 예기치 않은 문제가 생겨 안전하게 멈췄어요: {exc}"
            )
        if hasattr(result, "to_dict"):
            try:
                data = result.to_dict()
            except Exception:  # noqa: BLE001
                data = None
            if isinstance(data, Mapping):
                return dict(data)
        if isinstance(result, Mapping):
            return dict(result)
        return _failed_pilot_payload("driver_error", "파일럿 결과 형식을 해석하지 못했어요.")

    registry.register(
        name=PILOT_TOOL_NAME,
        description=_PILOT_TOOL_DESCRIPTION,
        risk_level=RISK_LOCAL_WRITE,
        handler=_pilot_handler,
        timeout_s=timeout_s,
        tags=("pilot", "screen"),
        parameters=_PILOT_TOOL_PARAMETERS,
        replace=replace,
    )
    return registry


# ---------------------------------------------------------------------------
# v1.7.0: 장기 기억 · 리마인더 도구
# ---------------------------------------------------------------------------

MEMORY_SAVE_TOOL_NAME = "memory.save"
MEMORY_SEARCH_TOOL_NAME = "memory.search"
MEMORY_FORGET_TOOL_NAME = "memory.forget"
REMINDER_ADD_TOOL_NAME = "reminder.add"
REMINDER_LIST_TOOL_NAME = "reminder.list"
REMINDER_CANCEL_TOOL_NAME = "reminder.cancel"

_MEMORY_SAVE_DESCRIPTION = (
    "사용자가 기억해 달라고 한 사실·선호·메모를 로컬 장기 기억(SQLite)에 저장합니다. "
    "비밀번호·API 키·주민번호·카드번호·OTP 같은 민감정보로 보이는 내용은 저장을 거부합니다."
)
_MEMORY_SAVE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "content": {"type": "string", "description": "기억할 내용(한국어 한두 문장, 500자 이하)"},
        "kind": {
            "type": "string",
            "enum": ["fact", "preference", "note"],
            "description": "사실(fact)·선호(preference)·메모(note). 기본 note",
        },
    },
    "required": ["content"],
}
_MEMORY_SEARCH_DESCRIPTION = (
    "저장된 장기 기억을 한국어/영어 키워드로 검색합니다(읽기 전용). "
    "질문과 관련된 사용자의 사실·선호·메모를 찾을 때 사용하세요."
)
_MEMORY_SEARCH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "검색할 키워드나 질문"},
        "limit": {"type": "integer", "description": "최대 결과 수(1~20, 기본 5)"},
    },
    "required": ["query"],
}
_MEMORY_FORGET_DESCRIPTION = (
    "저장된 기억 한 건을 삭제합니다(삭제는 승인 후에만 실행). "
    "memory_id 또는 검색어 query로 대상을 지정합니다."
)
_MEMORY_FORGET_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "memory_id": {"type": "integer", "description": "삭제할 기억의 id"},
        "query": {"type": "string", "description": "id를 모를 때 검색어로 가장 잘 맞는 기억 1건을 지정"},
    },
    "required": [],
}
_REMINDER_ADD_DESCRIPTION = (
    "로컬 리마인더를 예약합니다. when에는 '10분 뒤', '1시간 30분 뒤', '내일 09:00', '모레 아침 7시', "
    "'매일 07:00', '매주 월요일 09:00', '2026-12-31 09:00' 같은 표현을 씁니다. "
    "이미 지난 시각이나 모호한 표현은 거부됩니다."
)
_REMINDER_ADD_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "알려 줄 내용(예: '약 먹기')"},
        "when": {"type": "string", "description": "언제 알려 줄지(예: '10분 뒤', '내일 09:00', '매일 07:00')"},
        "schedule": {
            "type": "string",
            "enum": ["once", "daily", "weekly"],
            "description": "선택. 비우면 when 표현에서 자동으로 정해집니다.",
        },
    },
    "required": ["text", "when"],
}
_REMINDER_LIST_DESCRIPTION = "대기 중인 리마인더 목록을 예정 시각 순으로 보여줍니다(읽기 전용)."
_REMINDER_LIST_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {"limit": {"type": "integer", "description": "최대 개수(기본 10, 최대 20)"}},
    "required": [],
}
_REMINDER_CANCEL_DESCRIPTION = "예약된 리마인더를 취소(삭제)합니다. 삭제는 승인 후에만 실행됩니다."
_REMINDER_CANCEL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {"reminder_id": {"type": "integer", "description": "취소할 리마인더 id"}},
    "required": ["reminder_id"],
}


def register_memory_tools(
    registry: ToolRegistry,
    memory_store: Any,
    *,
    replace: bool = False,
) -> ToolRegistry:
    """v1.7.0: `memory.save`·`memory.search`·`memory.forget` 도구를 등록한다.

    - `memory.save`(local_write): 저장 성공 시 dict, 민감정보·입력 오류는 예외로 거부(도구 결과 error로 전달).
    - `memory.search`(read_only): 키워드 검색 결과.
    - `memory.forget`(high_risk·승인 필요): 삭제는 자동 실행하지 않고 RiskPolicy가 승인 대기로 멈춘다.
    """

    def _memory_save(content: Any = "", kind: Any = "note", **_: Any) -> dict[str, Any]:
        entry = memory_store.remember(content, kind=kind or "note", source="tool")
        return {"saved": True, "entry": entry.to_dict()}

    def _memory_search(query: Any = "", limit: Any = 5, **_: Any) -> dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            raise ValueError("검색어(query)가 비어 있어요.")
        hits = memory_store.search(q, limit=limit)
        return {"query": q, "count": len(hits), "results": [e.to_dict() for e in hits]}

    def _memory_forget(memory_id: Any = None, query: Any = "", **_: Any) -> dict[str, Any]:
        return memory_store.forget(memory_id, query=str(query or ""))

    registry.register(
        name=MEMORY_SAVE_TOOL_NAME,
        description=_MEMORY_SAVE_DESCRIPTION,
        risk_level=RISK_LOCAL_WRITE,
        handler=_memory_save,
        timeout_s=5.0,
        tags=("memory", "save"),
        parameters=_MEMORY_SAVE_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=MEMORY_SEARCH_TOOL_NAME,
        description=_MEMORY_SEARCH_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=_memory_search,
        timeout_s=5.0,
        tags=("memory", "search"),
        parameters=_MEMORY_SEARCH_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=MEMORY_FORGET_TOOL_NAME,
        description=_MEMORY_FORGET_DESCRIPTION,
        risk_level=RISK_HIGH_RISK,
        requires_approval=True,
        handler=_memory_forget,
        timeout_s=5.0,
        tags=("memory", "delete"),
        parameters=_MEMORY_FORGET_PARAMETERS,
        replace=replace,
    )
    return registry


def register_reminder_tools(
    registry: ToolRegistry,
    scheduler: Any,
    *,
    replace: bool = False,
) -> ToolRegistry:
    """v1.7.0: `reminder.add`·`reminder.list`·`reminder.cancel` 도구를 등록한다.

    - `reminder.add`(local_write): 자연어 시각 표현으로 예약.
    - `reminder.list`(read_only): 대기 중 리마인더 목록.
    - `reminder.cancel`(high_risk·승인 필요): 취소(삭제)는 자동 실행하지 않고 승인 대기로 멈춘다.
    """

    def _reminder_add(text: Any = "", when: Any = "", schedule: Any = None, **_: Any) -> dict[str, Any]:
        rem = scheduler.add(str(text or ""), when, schedule=schedule, source="tool")
        return {"added": True, "reminder": rem.to_dict()}

    def _reminder_list(limit: Any = 10, **_: Any) -> dict[str, Any]:
        try:
            lim = max(1, min(20, int(limit)))
        except (TypeError, ValueError):
            lim = 10
        items = scheduler.list_pending(limit=lim)
        return {
            "count": len(items),
            "pending_count": scheduler.count_pending(),
            "reminders": [r.to_dict() for r in items],
        }

    def _reminder_cancel(reminder_id: Any = None, **_: Any) -> dict[str, Any]:
        cancelled = scheduler.cancel(reminder_id)
        return {"cancelled": bool(cancelled), "reminder_id": reminder_id}

    registry.register(
        name=REMINDER_ADD_TOOL_NAME,
        description=_REMINDER_ADD_DESCRIPTION,
        risk_level=RISK_LOCAL_WRITE,
        handler=_reminder_add,
        timeout_s=5.0,
        tags=("reminder", "schedule"),
        parameters=_REMINDER_ADD_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=REMINDER_LIST_TOOL_NAME,
        description=_REMINDER_LIST_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=_reminder_list,
        timeout_s=5.0,
        tags=("reminder", "list"),
        parameters=_REMINDER_LIST_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=REMINDER_CANCEL_TOOL_NAME,
        description=_REMINDER_CANCEL_DESCRIPTION,
        risk_level=RISK_HIGH_RISK,
        requires_approval=True,
        handler=_reminder_cancel,
        timeout_s=5.0,
        tags=("reminder", "cancel", "delete"),
        parameters=_REMINDER_CANCEL_PARAMETERS,
        replace=replace,
    )
    return registry


def build_assistant_tool_registry(
    cfg: Any,
    *,
    base_dir: str | Path | None = None,
    pilot_engine: Any | None = None,
    pilot_engine_provider: Callable[[], Any] | None = None,
    stats_provider: Any | None = None,
    ollama_lister: Callable[[], Any] | None = None,
    switch_model: Callable[..., Any] | None = None,
    memory_store: Any | None = None,
    reminder_scheduler: Any | None = None,
    file_tools: Any | None = None,
    shell_executor: Any | None = None,
    appearance_bridge: Any | None = None,
    browser_controller: Any | None = None,
    vision_controller: Any | None = None,
    vision_cost_check: Callable[[float], bool] | None = None,
    vision_cost_record: Callable[[float], None] | None = None,
) -> ToolRegistry:
    """AgentConfig(또는 raw dict)로 v1.9.0 기본 비서 도구 레지스트리를 만든다.

    - 읽기 전용: `time.now`, `system.stats`, `ollama.list_models`, `list_directory`,
      `file.search`, `file.read`, `shell.read`, `memory.search`, `reminder.list`,
      `browser.open`, `browser.extract`, `browser.links`, `browser.screenshot`,
      `screen.look`(v1.18.0 화면 보기 — 호출될 때만 캡처, 디코 대리 모드 하드 차단)
    - 로컬 쓰기: `ollama.switch_model`(주어졌을 때), `pilot.execute`(PilotEngine 연결 시),
      `memory.save`(기억 저장소 연결 시), `reminder.add`(리마인더 스케줄러 연결 시)
    - 승인 필요(high_risk): `memory.forget`, `reminder.cancel`, `shell.exec`, `browser.click`,
      `browser.type`(사용자 승인 후에만 실행)
    """
    if isinstance(cfg, Mapping):
        raw: Mapping[str, Any] = cfg
        cfg_base = None
    else:
        raw_val = getattr(cfg, "raw", None)
        raw = raw_val if isinstance(raw_val, Mapping) else {}
        cfg_base = getattr(cfg, "base_dir", None)
    root = base_dir if base_dir is not None else cfg_base
    brain_cfg = raw.get("brain") if isinstance(raw.get("brain"), Mapping) else {}
    host = str(brain_cfg.get("ollama_host", "http://127.0.0.1:11434") or "http://127.0.0.1:11434")

    if stats_provider is None:
        try:
            from aki_agent.system_stats import SystemStatsProvider

            stats_provider = SystemStatsProvider(ttl_s=2.0)
        except Exception:  # noqa: BLE001
            stats_provider = None

    if ollama_lister is None:

        def _default_ollama_lister() -> dict[str, Any]:
            from aki_agent.ollama_models import list_ollama_models

            try:
                models, _status = list_ollama_models(host, timeout_s=1.5)
            except Exception as exc:  # noqa: BLE001 - 도구 오류는 결과로 반환
                return {"models": [], "error": str(exc)}
            out: list[dict[str, Any]] = []
            for m in models or []:
                if hasattr(m, "to_dict"):
                    try:
                        out.append(dict(m.to_dict()))
                        continue
                    except Exception:  # noqa: BLE001
                        pass
                name = str(getattr(m, "name", m) or "").strip()
                if name:
                    out.append({"name": name, "size_text": str(getattr(m, "size_text", "") or "")})
            return {"models": out}

        ollama_lister = _default_ollama_lister

    registry = build_default_tool_registry_from_config(
        raw,
        base_dir=root,
        stats_provider=stats_provider,
        ollama_lister=ollama_lister,
        switch_model=switch_model,
    )
    if pilot_engine is not None or pilot_engine_provider is not None:
        register_pilot_tool(registry, engine=pilot_engine, engine_provider=pilot_engine_provider)
    if memory_store is not None:
        register_memory_tools(registry, memory_store)
    if reminder_scheduler is not None:
        register_reminder_tools(registry, reminder_scheduler)

    # v1.8.0: 파일 검색·읽기(file.search / file.read) + 안전한 CMD/PowerShell(shell.read / shell.exec)
    tools_cfg = raw.get("tools") if isinstance(raw.get("tools"), Mapping) else {}
    try:
        from aki_agent.file_tools import SafeFileTools, register_file_tools

        if file_tools is None:
            file_tools = SafeFileTools(tools_cfg, base_dir=root)
        if file_tools is not None:
            register_file_tools(registry, file_tools)
    except Exception as exc:  # noqa: BLE001 - 파일 도구 생성 실패가 다른 도구를 막지 않는다
        logger.warning("[도구] 파일 도구 등록 실패: %s", exc)
    if bool(tools_cfg.get("shell_enabled", True)):
        try:
            from aki_agent.shell_tool import ShellExecutor, register_shell_tools

            if shell_executor is None:
                shell_executor = ShellExecutor(
                    tools_cfg,
                    base_dir=root,
                    roots=getattr(file_tools, "roots", None),
                )
            if shell_executor is not None:
                register_shell_tools(registry, shell_executor)
        except Exception as exc:  # noqa: BLE001 - 셸 도구 생성 실패가 다른 도구를 막지 않는다
            logger.warning("[도구] 셸 도구 등록 실패: %s", exc)
    # v1.9.0: Playwright 브라우저 도구(browser.*) — 선택적 Playwright 어댑터 + 표준 라이브러리 읽기 전용 폴백
    if bool(tools_cfg.get("browser_enabled", True)):
        try:
            from aki_agent.browser_tools import register_browser_tools, resolve_browser_controller

            if browser_controller is None:
                browser_controller = resolve_browser_controller(
                    raw,
                    base_dir=root,
                    appearance_bridge=appearance_bridge,
                )
            if browser_controller is not None:
                register_browser_tools(registry, browser_controller)
        except Exception as exc:  # noqa: BLE001 - 브라우저 도구 생성 실패가 다른 도구를 막지 않는다
            logger.warning("[도구] 브라우저 도구 등록 실패: %s", exc)
    # v1.19.4: 유튜브 검색 후 바로 재생(youtube.search_and_play) — API 키·Playwright 없이 검색 HTML 파싱
    if bool(tools_cfg.get("youtube_enabled", True)):
        try:
            from aki_agent.youtube_tools import register_youtube_tools

            register_youtube_tools(registry)
        except Exception as exc:  # noqa: BLE001 - 유튜브 도구 등록 실패가 다른 도구를 막지 않는다
            logger.warning("[도구] 유튜브 도구 등록 실패: %s", exc)
    # v1.20.0: 공개 읽기 전용 조회 도구(web.weather·web.fx·web.news·web.wiki) — 디코 대리 모드 허용 목록과 같은 이름
    if bool(tools_cfg.get("web_lookup_enabled", True)):
        try:
            from aki_agent.lookup_tools import DEFAULT_LOOKUP_PLACE, register_lookup_tools

            register_lookup_tools(
                registry,
                default_place=str(tools_cfg.get("web_default_place") or DEFAULT_LOOKUP_PLACE),
            )
        except Exception as exc:  # noqa: BLE001 - 조회 도구 등록 실패가 다른 도구를 막지 않는다
            logger.warning("[도구] 웹 조회 도구 등록 실패: %s", exc)
    # v1.18.0: 화면 보기(비전) 도구 screen.look — 호출할 때만 캡처(상시 캡처 없음), 읽기 전용, 디코 대리 모드 하드 차단
    vision_cfg = raw.get("vision") if isinstance(raw.get("vision"), Mapping) else {}
    if bool(vision_cfg.get("enabled", True)):
        try:
            from aki_agent.vision_tools import register_vision_tools, resolve_vision_controller

            if vision_controller is None:
                vision_controller = resolve_vision_controller(
                    raw,
                    base_dir=root,
                    cost_check=vision_cost_check,
                    cost_record=vision_cost_record,
                )
            if vision_controller is not None:
                register_vision_tools(registry, vision_controller)
        except Exception as exc:  # noqa: BLE001 - 화면 보기 도구 생성 실패가 다른 도구를 막지 않는다
            logger.warning("[도구] 화면 보기(vision) 도구 등록 실패: %s", exc)
    return registry


__all__ = [
    "DEFAULT_MAX_TOOL_ROUNDS",
    "LOOP_DETECT_CONSECUTIVE",
    "MAX_TOOL_ROUNDS_LIMIT",
    "MEMORY_FORGET_TOOL_NAME",
    "MEMORY_SAVE_TOOL_NAME",
    "MEMORY_SEARCH_TOOL_NAME",
    "PILOT_TOOL_NAME",
    "REMINDER_ADD_TOOL_NAME",
    "REMINDER_CANCEL_TOOL_NAME",
    "REMINDER_LIST_TOOL_NAME",
    "KOREAN_FALLBACK_NOTICE",
    "KOREAN_RETRY_INSTRUCTION",
    "TOOL_LOOP_KOREAN_ONLY_RULE",
    "VISION_SCREEN_RULE_KO",
    "WINDOWS_FOLDER_RULE_MARKER",
    "WINDOWS_SHELL_PATH_RULE_KO",
    "OllamaToolClient",
    "OpenAICompatibleToolClient",
    "ToolCallRequest",
    "ToolLoopClientError",
    "ToolLoopError",
    "ToolLoopOutcome",
    "ToolLoopUnsupported",
    "ToolTurn",
    "build_assistant_tool_registry",
    "build_tool_loop_guidance_ko",
    "clamp_max_tool_rounds",
    "ensure_korean_text",
    "format_loop_detected_ko",
    "format_alternating_loop_ko",
    "LOOP_DETECT_ALTERNATING_WINDOW",
    "is_non_korean_response",
    "format_max_rounds_ko",
    "format_progress_summary_ko",
    "format_pilot_result_ko",
    "format_tool_approval_ko",
    "register_memory_tools",
    "register_pilot_tool",
    "register_reminder_tools",
    "resolve_user_home_dir",
    "run_tool_loop",
    "windows_special_folder_lines_ko",
]
