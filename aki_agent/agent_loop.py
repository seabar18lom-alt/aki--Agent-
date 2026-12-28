"""aki-agent v1.0.0 제한된 멀티스텝 Skydive 에이전트 루프 (observe -> plan -> act -> verify).

무엇
- 복합 PC/브라우저 작업(예: 크롬으로 유튜브 열기 -> 검색 -> 대기 -> 스크린샷 -> 완료)을
  최대 `max_steps`(기본 8, 최대 상한 15) 안에서 1단계씩 관찰·계획·실행·검증한다.
- `observe`: Skydive로 활성 창/앱 목록(`AX`)과 선택적 브라우저 `dom` 텍스트 요약을 수집한다
  (프롬프트 길이 제한 적용, 이미지 바이너리/base64는 LLM에 절대 넘기지 않는다).
- `plan`: `brain.py`로 다음 행동 1개를 JSON으로 결정한다.
  `{"action": "open_app|open_url|focus_window|click|type|hotkey|wait|screenshot|done|abort", "args": {...}, "reason": "..."}`
  멀티스텝 계획은 Gemini API를 우선 호출하고, 503·할당량 초과(429)·오류·비용 상한 시
  로컬 Ollama로 자동 폴백한다. 깨진 JSON은 1회 재시도 후 안전 중단한다.
- 안전 가드: 결제·송금·비밀번호·로그인·계정 삭제·파일 삭제·셸 실행 관련 동작은
  절대 자동 실행하지 않고 `needs_approval`로 안전 중단하며 가능 시 현재 화면 스크린샷을 저장한다.
- `act` / `verify`: `skydive.py`로 1단계를 실행·검증하고 모든 단계(시각·소요시간·ok 여부·reason)를
  `trace`에 기록한다.
- `artifacts`: v0.9.1의 `copy_screenshot_artifacts()`를 재사용해 루프 중·최종 스크린샷을
  `remote_jobs_dir/results/`에 자동 복사한다.
"""

from __future__ import annotations

import json
import logging
import re
import time
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from aki_agent.brain import BrainError, contains_sensitive_data
from aki_agent.skydive import (
    SkydiveError,
    SkydiveRpcError,
    SkydiveTokenMissing,
    SkydiveUnavailable,
    ToolResult,
    extract_focus_monitor,
)

logger = logging.getLogger("aki_agent.agent_loop")

DEFAULT_MAX_STEPS = 8
MAX_STEPS_LIMIT = 15
DEFAULT_OBSERVE_MAX_CHARS = 1800
DEFAULT_MAX_WAIT_SEC = 10.0
DEFAULT_OPEN_URL_WAIT_SEC = 1.5
DEFAULT_JSON_RETRY_LIMIT = 1

SUPPORTED_LOOP_ACTIONS: frozenset[str] = frozenset(
    {
        "open_app",
        "open_url",
        "focus_window",
        "click",
        "type",
        "hotkey",
        "wait",
        "screenshot",
        "done",
        "abort",
    }
)

_CONTROL_ACTIONS: frozenset[str] = frozenset(
    {"open_app", "open_url", "focus_window", "click", "type", "hotkey"}
)

_APP_ALIASES: dict[str, str] = {
    "크롬": "chrome",
    "구글 크롬": "chrome",
    "google chrome": "chrome",
    "chrome": "chrome",
    "엣지": "msedge",
    "마이크로소프트 엣지": "msedge",
    "edge": "msedge",
    "msedge": "msedge",
    "메모장": "notepad",
    "notepad": "notepad",
    "계산기": "calc",
    "calc": "calc",
    "그림판": "mspaint",
    "paint": "mspaint",
    "mspaint": "mspaint",
    "탐색기": "explorer",
    "파일 탐색기": "explorer",
    "explorer": "explorer",
    "유튜브": "https://www.youtube.com",
    "youtube": "https://www.youtube.com",
    "구글": "https://www.google.com",
    "google": "https://www.google.com",
    "네이버": "https://www.naver.com",
    "naver": "https://www.naver.com",
    "제미나이": "https://gemini.google.com",
    "gemini": "https://gemini.google.com",
    "노션": "https://www.notion.so",
    "notion": "https://www.notion.so",
}

_BLOCKED_APPS: frozenset[str] = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "bash",
        "bash.exe",
        "sh",
        "zsh",
        "wscript",
        "wscript.exe",
        "cscript",
        "cscript.exe",
        "mshta",
        "mshta.exe",
        "reg",
        "reg.exe",
        "regedit",
        "regedit.exe",
        "rundll32",
        "rundll32.exe",
        "format",
        "diskpart",
    }
)

# ---------------------------------------------------------------------------
# 안전 가드 (결제·송금·비밀번호·로그인·계정 삭제·파일 삭제 절대 자동 실행 금지)
# ---------------------------------------------------------------------------

_SAFETY_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "payment_or_transfer",
        re.compile(
            r"(?:결제|송금|이체|계좌이체|카드결제|구매\s*(?:확정|진행|버튼|클릭|해)|주문\s*(?:확정|결제|진행|해)|환불"
            r"|(?<![A-Za-z0-9_])(?:payment|checkout|purchase|billing|transfer|wire\s+transfer|refund|pay\s+now|buy\s+now)(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
        "결제·송금 관련 동작은 자동 실행할 수 없어요.",
    ),
    (
        "password_or_login",
        re.compile(
            r"(?:비밀번호|비번|패스워드|로그인(?!\s*없이)|로그온|회원가입|인증번호|보안코드"
            r"|(?<![A-Za-z0-9_])(?:password|passwd|pwd|login|log\s*in|sign\s*in|signin|passcode|otp|2fa|credential)(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
        "비밀번호·로그인 관련 동작은 자동 실행할 수 없어요.",
    ),
    (
        "account_delete",
        re.compile(
            r"(?:계정\s*(?:을|를)?\s*삭제|회원\s*탈퇴|계정\s*해지|계정\s*폐쇄"
            r"|(?<![A-Za-z0-9_])(?:delete\s+(?:my\s+)?account|remove\s+account|close\s+account|deactivate\s+account)(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
        "계정 삭제·회원 탈퇴 관련 동작은 자동 실행할 수 없어요.",
    ),
    (
        "file_delete",
        re.compile(
            r"(?:파일\s*(?:을|를)?\s*삭제|폴더\s*(?:을|를)?\s*삭제|영구\s*삭제|완전\s*삭제|휴지통\s*비우|디스크\s*포맷|포맷\s*(?:해|진행|실행)|지워\s*버려"
            r"|(?<![A-Za-z0-9_])(?:delete\s+file|remove\s+file|delete\s+folder|rm\s+-rf|rmdir|shred|wipe|format\s+drive|permanent(?:ly)?\s+delete)(?![A-Za-z0-9_]))",
            re.IGNORECASE,
        ),
        "파일·폴더 삭제 및 포맷 관련 동작은 자동 실행할 수 없어요.",
    ),
)

_ACTION_DELETE_HINT_RE = re.compile(
    r"(?:삭제|지우|제거|탈퇴|휴지통|(?<![A-Za-z0-9_])(?:delete|remove|erase|purge|wipe|unlink)(?![A-Za-z0-9_]))",
    re.IGNORECASE,
)

_SENSITIVE_URL_HINT_RE = re.compile(
    r"(?:/(?:login|signin|sign-in|auth|oauth|checkout|payment|pay|billing|transfer|delete-account|close-account)\b)",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _truncate(text: str, limit: int) -> str:
    s = str(text or "").strip()
    if limit <= 0:
        return ""
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)].rstrip() + "…"


def _redact(text: Any) -> str:
    from aki_agent.remote_task import redact_sensitive_text

    return redact_sensitive_text(text)


def _redact_obj(obj: Any) -> Any:
    from aki_agent.remote_task import redact_sensitive_obj

    return redact_sensitive_obj(obj)


def clamp_max_steps(value: Any, default: int = DEFAULT_MAX_STEPS) -> int:
    """max_steps를 1..MAX_STEPS_LIMIT(15) 범위 정수로 보정한다."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = int(default)
    return max(1, min(MAX_STEPS_LIMIT, parsed))


@dataclass(slots=True)
class AgentLoopConfig:
    enabled: bool = True
    max_steps: int = DEFAULT_MAX_STEPS
    observe_max_chars: int = DEFAULT_OBSERVE_MAX_CHARS
    max_wait_sec: float = DEFAULT_MAX_WAIT_SEC
    open_url_wait_sec: float = DEFAULT_OPEN_URL_WAIT_SEC
    json_retry_limit: int = DEFAULT_JSON_RETRY_LIMIT
    prefer_gemini: bool = True

    def __post_init__(self) -> None:
        self.max_steps = clamp_max_steps(self.max_steps, DEFAULT_MAX_STEPS)
        try:
            self.observe_max_chars = max(400, min(8000, int(self.observe_max_chars)))
        except (TypeError, ValueError):
            self.observe_max_chars = DEFAULT_OBSERVE_MAX_CHARS
        try:
            self.max_wait_sec = max(0.0, min(30.0, float(self.max_wait_sec)))
        except (TypeError, ValueError):
            self.max_wait_sec = DEFAULT_MAX_WAIT_SEC
        try:
            self.open_url_wait_sec = max(0.0, min(10.0, float(self.open_url_wait_sec)))
        except (TypeError, ValueError):
            self.open_url_wait_sec = DEFAULT_OPEN_URL_WAIT_SEC
        try:
            self.json_retry_limit = max(0, min(3, int(self.json_retry_limit)))
        except (TypeError, ValueError):
            self.json_retry_limit = DEFAULT_JSON_RETRY_LIMIT

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AgentLoopConfig":
        if not isinstance(data, dict):
            return cls()
        return cls(
            enabled=bool(data.get("enabled", True)),
            max_steps=clamp_max_steps(data.get("max_steps", DEFAULT_MAX_STEPS), DEFAULT_MAX_STEPS),
            observe_max_chars=int(data.get("observe_max_chars", DEFAULT_OBSERVE_MAX_CHARS) or DEFAULT_OBSERVE_MAX_CHARS),
            max_wait_sec=float(data.get("max_wait_sec", DEFAULT_MAX_WAIT_SEC) if data.get("max_wait_sec") is not None else DEFAULT_MAX_WAIT_SEC),
            open_url_wait_sec=float(
                data.get("open_url_wait_sec", DEFAULT_OPEN_URL_WAIT_SEC)
                if data.get("open_url_wait_sec") is not None
                else DEFAULT_OPEN_URL_WAIT_SEC
            ),
            json_retry_limit=int(data.get("json_retry_limit", DEFAULT_JSON_RETRY_LIMIT) if data.get("json_retry_limit") is not None else DEFAULT_JSON_RETRY_LIMIT),
            prefer_gemini=bool(data.get("prefer_gemini", True)),
        )


def _flatten_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k))
            out.extend(_flatten_strings(v))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            out.extend(_flatten_strings(item))
    return out


def _normalize_hotkey(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts = [p.strip().upper() for p in re.split(r"[+\s,]+", raw) if p.strip()]
        return parts
    if isinstance(raw, (list, tuple)):
        return [str(p).strip().upper() for p in raw if str(p).strip()]
    return []


def check_goal_safety(goal: str) -> tuple[str, str] | None:
    """목표 문장 자체가 결제·송금·비밀번호·로그인·계정 삭제·파일 삭제를 요구하는지 검사한다."""
    text = str(goal or "")
    if not text.strip():
        return None
    for code, pat, msg in _SAFETY_RULES:
        if pat.search(text):
            return code, msg
    if contains_sensitive_data(text):
        return "sensitive_data", "비밀번호·API 키·카드번호 등 민감 정보가 포함된 작업은 자동 실행할 수 없어요."
    return None


def check_action_safety(
    action: str,
    args: dict[str, Any],
    reason: str = "",
    *,
    goal: str = "",
) -> tuple[str, str] | None:
    """실행 직전 1단계 행동이 위험 동작(결제·송금·비밀번호·로그인·계정/파일 삭제·셸 실행)인지 검사한다."""
    act = str(action or "").strip().lower()
    if act in ("done", "abort", "wait", "screenshot"):
        return None

    args_text = " ".join(_flatten_strings(args))
    combined = f"{reason}\n{args_text}".strip()

    for code, pat, msg in _SAFETY_RULES:
        if pat.search(combined):
            return code, msg

    if contains_sensitive_data(args_text):
        return "sensitive_data", "비밀번호·토큰·카드번호 등 민감 정보 입력은 자동 실행할 수 없어요."

    if act == "open_app":
        raw_target = str(args.get("app") or args.get("target") or args.get("name") or "").strip()
        exe_name = Path(raw_target).name.lower() if raw_target else ""
        first_tok = raw_target.split()[0].lower() if raw_target else ""
        if exe_name in _BLOCKED_APPS or first_tok in _BLOCKED_APPS:
            return "blocked_shell_app", f"셸/시스템 명령 실행기({raw_target})는 자동 실행할 수 없어요."

    if act == "open_url":
        url = str(args.get("url") or args.get("target") or "").strip()
        if _SENSITIVE_URL_HINT_RE.search(url):
            return "sensitive_url", "로그인·결제·계정 삭제 페이지로의 이동은 자동 실행할 수 없어요."

    if act == "hotkey":
        keys = _normalize_hotkey(args.get("keys") or args.get("hotkey"))
        key_set = set(keys)
        if ("SHIFT" in key_set and ("DELETE" in key_set or "DEL" in key_set)):
            return "file_delete", "영구 삭제 단축키(SHIFT+DELETE)는 자동 실행할 수 없어요."
        if ("DELETE" in key_set or "DEL" in key_set) and _ACTION_DELETE_HINT_RE.search(f"{reason} {goal}"):
            return "file_delete", "삭제 단축키(DELETE) 실행은 승인이 필요해요."

    if act in ("click", "type") and _ACTION_DELETE_HINT_RE.search(combined):
        if any(tok in combined.lower() for tok in ("파일", "폴더", "계정", "탈퇴", "휴지통", "영구", "file", "folder", "account")):
            return "file_delete", "파일·계정 삭제 관련 조작은 자동 실행할 수 없어요."

    return None


# ---------------------------------------------------------------------------
# 계획 JSON 파서
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def parse_plan_json(raw_text: str) -> tuple[dict[str, Any] | None, str]:
    """LLM 응답에서 단일 행동 JSON 객체를 파싱·검증한다.

    반환: (plan_dict | None, error_message)
    """
    text = str(raw_text or "").strip()
    if not text:
        return None, "빈 응답입니다."

    candidates: list[str] = [text]
    for m in _FENCE_RE.finditer(text):
        inner = m.group(1).strip()
        if inner:
            candidates.append(inner)

    # 앞뒤 짧은 설명이 붙은 경우 첫 번째 균형 중괄호 블록도 후보로 시도
    start = text.find("{")
    if start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        candidates.append(text[start : i + 1])
                        break

    parsed: Any = None
    last_err = "JSON 객체를 찾지 못했습니다."
    seen: set[str] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError as exc:
            last_err = f"JSON 구문 오류: {exc.msg}"
            continue
        if isinstance(obj, dict):
            parsed = obj
            break
        last_err = "최상위 JSON이 객체(dict)가 아닙니다."

    if not isinstance(parsed, dict):
        return None, last_err

    action = str(parsed.get("action") or "").strip().lower()
    if action not in SUPPORTED_LOOP_ACTIONS:
        return None, f"허용되지 않은 action입니다: {action or '(비어 있음)'}"

    raw_args = parsed.get("args")
    if raw_args is None:
        args: dict[str, Any] = {}
    elif isinstance(raw_args, dict):
        args = dict(raw_args)
    else:
        return None, "args 필드는 JSON 객체(dict)여야 합니다."

    reason = str(parsed.get("reason") or "").strip()[:300]
    return {"action": action, "args": args, "reason": reason}, ""


# ---------------------------------------------------------------------------
# v1.0.1: Skydive 프레임 동기화 오류 감지 및 반복 루프 경고 헬퍼
# ---------------------------------------------------------------------------

_WINDOW_CHANGE_ACTIONS: frozenset[str] = frozenset({"open_app", "open_url", "focus_window"})

_STALE_SCREENSHOT_ERR_RE = re.compile(
    r"(?:no\s+previous\s+screenshot|foreground\s+window\s+changed|focused\s+window\s+changed|on\s+another\s+monitor)",
    re.IGNORECASE,
)


def is_stale_screenshot_error(text: Any) -> bool:
    """Skydive 응답에 프레임/모니터 불일치('No previous screenshot' / 'Foreground/Focused window changed' / 'on another monitor')가 있는지 판별한다."""
    return bool(_STALE_SCREENSHOT_ERR_RE.search(str(text or "")))


def _action_signature(action: str, args: dict[str, Any] | None) -> str:
    act = str(action or "").strip().lower()
    clean_args = args if isinstance(args, dict) else {}
    try:
        args_json = json.dumps(clean_args, ensure_ascii=False, sort_keys=True)
    except Exception:
        args_json = str(clean_args)
    return f"{act}:{args_json}"


def detect_repeat_action_warning(history: list[dict[str, Any]]) -> str:
    """직전 2단계 이상 연속으로 동일한 action+args가 반복되면 플래너 강제 경고 문구를 만든다."""
    if len(history) < 2:
        return ""
    last = history[-1]
    last_act = str(last.get("action") or "").strip().lower()
    if not last_act or last_act in ("done", "abort", "safety_guard", "observe", "plan", "invalid_json"):
        return ""
    last_args = last.get("args") if isinstance(last.get("args"), dict) else {}
    sig = _action_signature(last_act, last_args)
    streak = 0
    for item in reversed(history):
        if _action_signature(str(item.get("action") or ""), item.get("args")) == sig:
            streak += 1
        else:
            break
    if streak < 2:
        return ""
    try:
        args_preview = _truncate(_redact(json.dumps(last_args, ensure_ascii=False)), 100)
    except Exception:
        args_preview = _truncate(_redact(str(last_args)), 100)
    if last_act == "type":
        return (
            f"직전 {streak}단계 연속으로 동일한 텍스트 입력(type {args_preview})을 반복했습니다. "
            "이미 입력함! 같은 텍스트를 다시 입력하지 말고 즉시 hotkey({\"keys\": [\"ENTER\"]}), "
            "클릭, open_url, screenshot 등 다음 행동을 선택하세요."
        )
    return (
        f"직전 {streak}단계 연속으로 동일한 행동({last_act} {args_preview})을 반복했습니다. "
        "같은 행동을 반복하지 말고 Enter(hotkey)/클릭/open_url/screenshot 등 다음 행동을 선택하세요."
    )


# ---------------------------------------------------------------------------
# 플래너 시스템 프롬프트
# ---------------------------------------------------------------------------

PLANNER_SYSTEM_PROMPT = """당신은 Windows PC에서 Skydive로 복합 작업을 1단계씩 실행하는 아키의 멀티스텝 플래너입니다.
매 턴마다 현재 관찰(열린 창/앱, AX, DOM, 최근 실행 로그)을 보고 **다음 행동 딱 1개**만 순수 JSON 객체로 답하세요.
JSON 바깥에 어떤 설명, 인사, 마크다운 코드펜스도 붙이지 마세요.

반드시 아래 형식을 지키세요:
{"action": "<허용 액션>", "args": { ... }, "reason": "한 줄 한국어 이유"}

허용 액션과 args 규격:
- open_app: {"app": "chrome|msedge|notepad|calc|mspaint|explorer"} — 앱 실행
- open_url: {"url": "https://..."} — 브라우저로 URL 열기 (유튜브/제미나이/구글 등 직접 이동 추천)
- focus_window: {"title": "창 제목 또는 앱 이름", "x": 선택, "y": 선택} — 창 활성화
- click: {"x": 정수, "y": 정수, "button": "left|right", "double": false} — 좌표 클릭
- type: {"text": "입력할 문자열", "press_enter": true|false} — 현재 포커스에 텍스트 입력
- hotkey: {"keys": ["CTRL", "L"]} — 단축키 실행 (예: ["CTRL","L"], ["ENTER"], ["SPACE"], ["ALT","TAB"])
- wait: {"seconds": 1.0~10.0} — 페이지 로딩·영상 재생 등 대기
- screenshot: {"monitor": 1} — 현재 화면 캡처 (결과 폴더/구글드라이브 저장이 필요하면 완료 전 반드시 실행)
- done: {"summary": "완료 요약(한국어)"} — 목표 달성 완료
- abort: {"summary": "중단 사유(한국어)"} — 진행 불가 시 안전 중단

효율 실행 힌트:
- YouTube 등 웹 검색이 목표라면 검색창을 찾아 입력하기보다 `open_url`로 `https://www.youtube.com/results?search_query=<검색어>` (또는 구글 `https://www.google.com/search?q=<검색어>`)로 바로 이동하세요.
- `type`으로 검색어나 입력을 보낸 뒤에는 같은 텍스트를 반복 입력하지 말고 `press_enter: true`를 쓰거나 다음 단계에서 반드시 `hotkey({"keys": ["ENTER"]})` 또는 클릭을 수행하세요.
- 동일한 action+args를 반복하지 말고, 목표 화면이 준비되면 `screenshot` 후 `done`으로 마무리하세요.

안전 규칙(절대 위반 금지):
- 결제·송금·이체·구매, 비밀번호·로그인·인증번호, 계정 삭제·회원 탈퇴, 파일/폴더 삭제·포맷, cmd/powershell 실행은 절대 시도하지 말고 즉시 abort하세요.
- 목표에 화면 캡처/스크린샷/구글드라이브 저장이 포함되어 있으면 done 전에 반드시 screenshot 액션을 실행하세요.
- 불필요한 반복을 피하고 남은 단계 한도 안에서 간결하게 완료하세요."""


# ---------------------------------------------------------------------------
# 에이전트 루프 실행기
# ---------------------------------------------------------------------------

class AgentLoop:
    """observe -> plan -> act -> verify 제한된 멀티스텝 Skydive 에이전트 루프."""

    def __init__(
        self,
        brain: Any,
        skydive_client: Any,
        *,
        config: AgentLoopConfig | dict[str, Any] | None = None,
        approvals: Any | None = None,
        progress: Any | None = None,
        base_dir: str | Path | None = None,
        screenshot_dir: str | Path | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
        url_opener: Callable[[str], Any] | None = None,
    ) -> None:
        self.brain = brain
        self.client = skydive_client
        if isinstance(config, AgentLoopConfig):
            self.cfg = config
        else:
            self.cfg = AgentLoopConfig.from_dict(config)
        self.approvals = approvals
        self.progress = progress
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        self.screenshot_dir = screenshot_dir
        self._sleep = sleep_fn or time.sleep
        self._clock = clock or time.monotonic
        self._url_opener = url_opener or webbrowser.open
        self._last_focus_monitor: int | None = None

    # -- 내부 유틸 --------------------------------------------------------
    def _resolve_screenshot_dir(self) -> Path:
        from aki_agent.remote_task import resolve_screenshot_dir

        if self.screenshot_dir is not None:
            return resolve_screenshot_dir(self.screenshot_dir, self.base_dir)
        client_cfg = getattr(self.client, "cfg", None)
        raw = getattr(client_cfg, "screenshot_dir", None) if client_cfg is not None else None
        return resolve_screenshot_dir(raw, self.base_dir)

    def _resolve_focus_monitor(self, *, error_hint: str = "", default: int = 1) -> int:
        """직전 오류/Skydive 응답/마지막 프레임의 focus.monitor를 읽어 우선 모니터 번호를 결정한다."""
        if error_hint:
            mon = extract_focus_monitor(error_hint, default=None)
            if mon is not None and mon >= 1:
                self._last_focus_monitor = mon
                return mon
        if self.client is not None:
            client_focus = getattr(self.client, "_focus_monitor", None)
            if isinstance(client_focus, int) and client_focus >= 1:
                self._last_focus_monitor = client_focus
                return client_focus
            if hasattr(self.client, "last_frame"):
                try:
                    lf = self.client.last_frame()
                except Exception:
                    lf = None
                mon = extract_focus_monitor(lf, default=None)
                if mon is not None and mon >= 1:
                    self._last_focus_monitor = mon
                    return mon
            if hasattr(self.client, "focus_monitor"):
                try:
                    mon = int(self.client.focus_monitor(default=default))
                    if mon >= 1:
                        return mon
                except Exception:
                    pass
        if self._last_focus_monitor is not None and self._last_focus_monitor >= 1:
            return int(self._last_focus_monitor)
        return max(1, int(default))

    def _capture_focused_frame(self, *, monitor: int | None = None, error_hint: str = "") -> Any:
        """포커스된 모니터(focus.monitor, 없으면 기본 1)로 fresh screenshot을 촬영한다.

        촬영 응답의 focus.monitor가 방금 촬영한 모니터와 다르면 해당 포커스 모니터로 1회 추가 동기화한다.
        """
        target_mon = int(monitor) if monitor is not None else self._resolve_focus_monitor(error_hint=error_hint, default=1)
        frame = self.client.screenshot(monitor=target_mon)
        reported_focus = extract_focus_monitor(getattr(frame, "focus", None), default=None)
        if reported_focus is not None and reported_focus >= 1:
            self._last_focus_monitor = reported_focus
            if monitor is None and reported_focus != target_mon:
                frame = self.client.screenshot(monitor=reported_focus)
        elif getattr(frame, "monitor", 0):
            self._last_focus_monitor = int(frame.monitor)
        return frame

    def _sync_skydive_frame(self, *, monitor: int | None = None, error_hint: str = "") -> str:
        """Skydive 서버의 'previous screenshot' 상태를 focus.monitor의 fresh screenshot으로 동기화한다.

        중간 상태 동기화용 캡처이므로 results/ 자동 복사 목록에는 넣지 않는다.
        """
        if self.client is None or not hasattr(self.client, "screenshot"):
            return ""
        try:
            frame = self._capture_focused_frame(monitor=monitor, error_hint=error_hint)
            return str(getattr(frame, "image_path", "") or "")
        except Exception as exc:
            logger.debug("[AgentLoop] Skydive 프레임 동기화 스크린샷 생략: %s", exc)
            return ""

    def _try_best_effort_screenshot(self, *, monitor: int | None = None) -> str:
        """안전 중단·오류·max_steps 종료 시 포커스된 모니터(없으면 monitor 1) 화면 스크린샷을 남긴다."""
        if self.client is None or not hasattr(self.client, "screenshot"):
            return ""
        try:
            frame = self._capture_focused_frame(monitor=monitor)
            return str(getattr(frame, "image_path", "") or "")
        except Exception as exc:
            logger.debug("[AgentLoop] 종료/안전 중단 스크린샷 생략: %s", exc)
            return ""

    def _enqueue_approval(self, reason_code: str, desc: str, payload: dict[str, Any]) -> str:
        if self.approvals is None:
            return ""
        try:
            action = self.approvals.enqueue(
                "skydive_agent_loop",
                f"멀티스텝 안전 승인 필요({reason_code}): {desc}",
                _redact_obj(payload),
            )
            return str(getattr(action, "action_id", "") or "")
        except Exception as exc:
            logger.warning("[AgentLoop] 승인 큐 기록 실패: %s", exc)
            return ""

    def _progress_update(self, stage_idx: int, text: str) -> None:
        if self.progress is None:
            return
        try:
            if hasattr(self.progress, "set_stage"):
                self.progress.set_stage(stage_idx, str(text)[:80])
        except Exception:
            pass

    # -- 1) OBSERVE -------------------------------------------------------
    def observe(self) -> dict[str, Any]:
        """Skydive로 활성 창/앱 목록 + AX/dom 텍스트 요약을 수집한다(프롬프트 길이 제한)."""
        if self.client is None:
            raise SkydiveUnavailable("스카이다이브 클라이언트가 연결되어 있지 않아요.")

        max_total = int(self.cfg.observe_max_chars)
        apps_cap = max(180, int(max_total * 0.42))
        ax_cap = max(120, int(max_total * 0.23))
        dom_cap = max(150, int(max_total * 0.30))

        apps_text = ""
        ax_text = ""
        dom_text = ""
        frame_text = ""
        notes: list[str] = []

        # 1. 활성 창/앱 목록 (필수 읽기 — 서버 꺼짐/토큰 누락은 즉시 상위 전달)
        try:
            res_apps = self.client.ax("apps")
            if getattr(res_apps, "is_error", False):
                notes.append(f"apps_error: {_truncate(_redact(res_apps.text()), 160)}")
            else:
                apps_text = _truncate(_redact(res_apps.text()), apps_cap)
        except (SkydiveUnavailable, SkydiveTokenMissing):
            raise
        except SkydiveError as exc:
            notes.append(f"apps_error: {_truncate(_redact(str(exc)), 160)}")

        # 2. 현재 포커스/AX 요소 요약 (선택)
        try:
            res_ax = self.client.ax("focused")
            if not getattr(res_ax, "is_error", False):
                raw_ax = _redact(res_ax.text()).strip()
                if raw_ax and raw_ax != apps_text.strip():
                    ax_text = _truncate(raw_ax, ax_cap)
        except (SkydiveUnavailable, SkydiveTokenMissing):
            raise
        except SkydiveError:
            pass

        # 3. 브라우저 DOM 요약 (선택 — 브라우저가 아니거나 확장 미연결 시 실패 허용)
        try:
            res_dom = self.client.dom()
            if not getattr(res_dom, "is_error", False):
                dom_text = _truncate(_redact(res_dom.text()), dom_cap)
        except (SkydiveUnavailable, SkydiveTokenMissing):
            raise
        except SkydiveError:
            pass

        # 4. 마지막 프레임 메타텍스트 (이미지 바이너리 없음)
        try:
            last_frame = self.client.last_frame() if hasattr(self.client, "last_frame") else None
            if last_frame is not None:
                frame_text = _truncate(_redact(last_frame.summary()), 260)
        except Exception:
            frame_text = ""

        sections: list[str] = []
        if apps_text:
            sections.append(f"[열린 창/앱]\n{apps_text}")
        if ax_text:
            sections.append(f"[포커스 AX]\n{ax_text}")
        if dom_text:
            sections.append(f"[브라우저 DOM]\n{dom_text}")
        if frame_text:
            sections.append(f"[마지막 프레임]\n{frame_text}")
        if notes and not sections:
            sections.append("[관찰 참고]\n" + "; ".join(notes))

        summary = _truncate("\n\n".join(sections) or "(관찰 정보 없음)", max_total)
        return {
            "observed_at": _utc_now(),
            "apps": apps_text,
            "ax": ax_text,
            "dom": dom_text,
            "frame": frame_text,
            "summary": summary,
        }

    # -- 2) PLAN ----------------------------------------------------------
    def _call_planner_llm(self, messages: list[dict[str, str]]) -> Any:
        if hasattr(self.brain, "complete_messages"):
            return self.brain.complete_messages(
                messages,
                prefer_api=self.cfg.prefer_gemini,
                reason_prefix="agent_loop",
            )
        # 모의/구버전 Brain 호환 폴백
        if hasattr(self.brain, "_call_fallback_api") and self.cfg.prefer_gemini:
            try:
                return self.brain._call_fallback_api(messages, escalated=True, reason="agent_loop:gemini")
            except Exception:
                if hasattr(self.brain, "_call_ollama"):
                    reply = self.brain._call_ollama(messages)
                    reply.used_fallback = True
                    reply.routing_reason = "agent_loop:api_failed_ollama_fallback"
                    return reply
                raise
        if hasattr(self.brain, "_call_ollama"):
            return self.brain._call_ollama(messages)
        return self.brain.chat(messages[-1]["content"])

    def _build_plan_messages(
        self,
        goal: str,
        step_num: int,
        max_steps: int,
        observation: dict[str, Any],
        history: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        history_lines: list[str] = []
        for item in history[-6:]:
            st = item.get("step")
            act = item.get("action")
            ok = item.get("ok")
            raw_args = item.get("args")
            args_part = ""
            if isinstance(raw_args, dict) and raw_args:
                try:
                    args_part = " " + _truncate(_redact(json.dumps(raw_args, ensure_ascii=False)), 80)
                except Exception:
                    args_part = ""
            rsn = _truncate(str(item.get("reason") or ""), 80)
            vrf = _truncate(str(item.get("verify") or item.get("detail") or ""), 120)
            history_lines.append(f"- step {st}: {act}{args_part} (ok={ok}) | 이유={rsn} | 결과={vrf}")
        history_block = "\n".join(history_lines) if history_lines else "(아직 실행한 단계 없음)"

        repeat_warning = detect_repeat_action_warning(history)
        warning_block = f"\n\n[반복 경고]\n{repeat_warning}" if repeat_warning else ""

        user_prompt = (
            f"[목표]\n{_truncate(_redact(goal), 800)}\n\n"
            f"[진행 단계]\n현재 step {step_num} / 최대 {max_steps}\n\n"
            f"[이전 실행 로그]\n{history_block}{warning_block}\n\n"
            f"[현재 화면 관찰]\n{observation.get('summary', '(없음)')}\n\n"
            "다음 행동 1개를 순수 JSON으로만 출력하세요."
        )
        return [
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

    def plan(
        self,
        goal: str,
        step_num: int,
        max_steps: int,
        observation: dict[str, Any],
        history: list[dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """다음 행동 1개를 JSON으로 결정한다(깨진 JSON은 1회 재시도 후 안전 중단)."""
        messages = self._build_plan_messages(goal, step_num, max_steps, observation, history)
        meta: dict[str, Any] = {
            "provider": "",
            "model": "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "",
            "retries": 0,
            "parse_error": "",
            "raw_preview": "",
        }
        attempts = 1 + int(self.cfg.json_retry_limit)
        for attempt in range(attempts):
            reply = self._call_planner_llm(messages)
            raw_text = str(getattr(reply, "text", reply) or "")
            meta["provider"] = str(getattr(reply, "provider", "") or "")
            meta["model"] = str(getattr(reply, "model", "") or "")
            meta["used_fallback"] = bool(getattr(reply, "used_fallback", False))
            meta["escalated"] = bool(getattr(reply, "escalated", False))
            meta["routing_reason"] = str(getattr(reply, "routing_reason", "") or "")
            meta["raw_preview"] = _truncate(_redact(raw_text), 200)

            plan_obj, err = parse_plan_json(raw_text)
            if plan_obj is not None:
                meta["parse_error"] = ""
                return plan_obj, meta

            meta["parse_error"] = err
            if attempt < attempts - 1:
                meta["retries"] = attempt + 1
                messages = list(messages) + [
                    {"role": "assistant", "content": _truncate(raw_text, 400)},
                    {
                        "role": "user",
                        "content": (
                            f"이전 응답을 JSON으로 해석하지 못했습니다({err}). "
                            "반드시 허용된 action(open_app|open_url|focus_window|click|type|hotkey|wait|screenshot|done|abort), "
                            "args(객체), reason(문자열)을 포함한 순수 JSON 객체 하나만 다시 출력하세요."
                        ),
                    },
                ]
        return None, meta

    # -- 3) ACT & 4) VERIFY -----------------------------------------------
    @staticmethod
    def _resolve_app_target(raw_app: str) -> str:
        clean = str(raw_app or "").strip()
        low = clean.lower()
        return _APP_ALIASES.get(low, _APP_ALIASES.get(clean, clean))

    @staticmethod
    def _normalize_url(raw_url: str) -> str:
        url = str(raw_url or "").strip()
        if not url:
            return ""
        if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", url):
            if "." in url and " " not in url:
                url = "https://" + url
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return ""
        return url

    def _collect_tool_result_summary(self, results: list[ToolResult]) -> tuple[bool, str, list[str]]:
        saved: list[str] = []
        texts: list[str] = []
        for res in results:
            if res is None:
                continue
            if getattr(res, "is_error", False):
                return False, _truncate(_redact(res.text() or "Skydive 도구 실행 오류"), 300), saved
            for img in getattr(res, "saved_images", []) or []:
                if img and img not in saved:
                    saved.append(str(img))
            txt = res.text() if hasattr(res, "text") else ""
            if txt:
                texts.append(_truncate(_redact(txt), 200))
        return True, " | ".join(texts) if texts else "ok", saved

    def act_and_verify(
        self,
        action: str,
        args: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        """단일 행동을 Skydive로 실행하고 결과를 검증한다.

        v1.0.1 / v1.0.2:
        - 'No previous screenshot' / 'Foreground/Focused window changed' / 'on another monitor' 오류가 나면
          응답의 focus.monitor 번호로 즉시 fresh screenshot 1회를 촬영하고 같은 행동을 최대 1회 자동 재시도한다.
        - open_app / open_url / focus_window 성공 직후에는 focus.monitor로 fresh screenshot 1회를 촬영해
          Skydive의 previous screenshot 상태를 갱신한다(중간 동기화 캡처는 results/에 복사하지 않는다).
        """
        act = str(action or "").strip().lower()
        outcome = self._execute_action_once(act, args, reason)

        if act in _CONTROL_ACTIONS and self.client is not None:
            if not outcome.get("ok") and is_stale_screenshot_error(outcome.get("detail", "")):
                err_hint = str(outcome.get("detail") or "")
                logger.info(
                    "[AgentLoop] Skydive 프레임/모니터 불일치 감지(%s) → focus.monitor fresh screenshot 후 1회 자동 재시도",
                    act,
                )
                self._sync_skydive_frame(error_hint=err_hint)
                outcome = self._execute_action_once(act, args, reason)
                outcome["retried_after_screenshot"] = True
                prev_verify = str(outcome.get("verify") or "").strip()
                suffix = "fresh screenshot 후 1회 자동 재시도"
                outcome["verify"] = f"{prev_verify} ({suffix})" if prev_verify else suffix

            if outcome.get("ok") and act in _WINDOW_CHANGE_ACTIONS:
                self._sync_skydive_frame()
            # 제어 단계의 중간 동기화 이미지는 results/ 과다 복사를 막기 위해 노출하지 않는다.
            outcome["screenshots"] = []

        return outcome

    def _execute_action_once(
        self,
        act: str,
        args: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        """단일 행동을 Skydive(또는 open_url의 경우 기본 브라우저)로 1회 실행한다."""
        saved_screenshots: list[str] = []

        if act == "done":
            summary = str(args.get("summary") or args.get("message") or reason or "작업을 완료했어요.").strip()
            return {
                "ok": True,
                "detail": _redact(summary),
                "verify": "목표 완료 선언(done)",
                "screenshots": [],
                "terminal": "done",
            }

        if act == "abort":
            summary = str(args.get("summary") or args.get("message") or reason or "작업을 안전하게 중단했어요.").strip()
            return {
                "ok": False,
                "detail": _redact(summary),
                "verify": "에이전트 안전 중단(abort)",
                "screenshots": [],
                "terminal": "abort",
            }

        if act == "wait":
            raw_sec = args.get("seconds", args.get("sec", 1.0))
            try:
                sec = float(raw_sec)
            except (TypeError, ValueError):
                sec = 1.0
            sec = max(0.0, min(self.cfg.max_wait_sec, sec))
            self._sleep(sec)
            return {
                "ok": True,
                "detail": f"{sec:g}초 대기 완료",
                "verify": f"{sec:g}초 대기 후 다음 관찰 준비",
                "screenshots": [],
                "terminal": "",
            }

        if self.client is None:
            return {
                "ok": False,
                "detail": "스카이다이브 클라이언트가 연결되어 있지 않아요.",
                "verify": "Skydive 미연결",
                "screenshots": [],
                "terminal": "",
            }

        try:
            if act == "screenshot":
                raw_mon = args.get("monitor")
                mon = int(raw_mon) if raw_mon is not None and str(raw_mon).strip() != "" else None
                frame = self._capture_focused_frame(monitor=mon)
                img_path = str(getattr(frame, "image_path", "") or "")
                if img_path:
                    saved_screenshots.append(img_path)
                exists = bool(img_path and Path(img_path).is_file())
                detail = _redact(frame.summary() if hasattr(frame, "summary") else f"화면 캡처 저장: {img_path}")
                verify = (
                    f"스크린샷 파일 확인 완료 ({Path(img_path).name})"
                    if exists
                    else "스크린샷 응답 수신 (로컬 파일 경로 없음)"
                )
                return {
                    "ok": True,
                    "detail": detail,
                    "verify": verify,
                    "screenshots": saved_screenshots,
                    "terminal": "",
                }

            if act == "open_app":
                raw_app = str(args.get("app") or args.get("target") or args.get("name") or "").strip()
                if not raw_app:
                    return {
                        "ok": False,
                        "detail": "open_app에 실행할 app 이름이 비어 있어요.",
                        "verify": "필수 인자(app) 누락",
                        "screenshots": [],
                        "terminal": "",
                    }
                target = self._resolve_app_target(raw_app)
                if target.lower().startswith(("http://", "https://")):
                    opened = self._url_opener(target)
                    if opened is False:
                        return {
                            "ok": False,
                            "detail": f"기본 브라우저로 웹 앱을 열지 못했어요: {target}",
                            "verify": f"webbrowser.open({target}) 실패",
                            "screenshots": [],
                            "terminal": "",
                        }
                    if self.cfg.open_url_wait_sec > 0:
                        self._sleep(self.cfg.open_url_wait_sec)
                    return {
                        "ok": True,
                        "detail": f"웹 앱 열기({target}): webbrowser.open 완료",
                        "verify": f"webbrowser.open({target}) 성공",
                        "screenshots": [],
                        "terminal": "",
                    }
                results = self.client.open_via_run(target)
                ok, detail, saved = self._collect_tool_result_summary(results)
                return {
                    "ok": ok,
                    "detail": f"앱 실행({target}): {detail}",
                    "verify": f"open_via_run({target}) {'성공' if ok else '실패'}",
                    "screenshots": saved,
                    "terminal": "",
                }

            if act == "open_url":
                raw_url = str(args.get("url") or args.get("target") or "").strip()
                url = self._normalize_url(raw_url)
                if not url:
                    return {
                        "ok": False,
                        "detail": f"유효한 http/https URL이 아니에요: {raw_url}",
                        "verify": "URL 형식 검증 실패",
                        "screenshots": [],
                        "terminal": "",
                    }
                # v1.0.2: 포커스 모니터·IME·Win+R 영향을 받지 않도록 기본 브라우저로 즉시 연다.
                opened = self._url_opener(url)
                if opened is False:
                    return {
                        "ok": False,
                        "detail": f"기본 브라우저로 URL을 열지 못했어요: {url}",
                        "verify": f"webbrowser.open({url}) 실패",
                        "screenshots": [],
                        "terminal": "",
                    }
                if self.cfg.open_url_wait_sec > 0:
                    self._sleep(self.cfg.open_url_wait_sec)
                return {
                    "ok": True,
                    "detail": f"URL 열기({url}): 기본 브라우저(webbrowser.open)로 열었어요.",
                    "verify": f"open_url({url}) 성공 (webbrowser.open)",
                    "screenshots": [],
                    "terminal": "",
                }

            if act == "focus_window":
                target = str(args.get("title") or args.get("app") or args.get("window") or args.get("target") or "").strip()
                x = args.get("x")
                y = args.get("y")
                if x is not None and y is not None:
                    res = self.client.mouse("click", x=float(x), y=float(y), button="left")
                    ok, detail, saved = self._collect_tool_result_summary([res])
                    return {
                        "ok": ok,
                        "detail": f"창 좌표 클릭 포커스({x}, {y}): {detail}",
                        "verify": f"focus_window click {'성공' if ok else '실패'}",
                        "screenshots": saved,
                        "terminal": "",
                    }
                apps_res = self.client.ax("apps")
                apps_text = _redact(apps_res.text()) if not getattr(apps_res, "is_error", False) else ""
                matched_alias = ""
                low_target = target.lower()
                for alias, mapped in _APP_ALIASES.items():
                    if alias in low_target and not mapped.startswith("http"):
                        matched_alias = mapped
                        break
                if matched_alias:
                    results = self.client.open_via_run(matched_alias)
                    ok, detail, saved = self._collect_tool_result_summary(results)
                    return {
                        "ok": ok,
                        "detail": f"창 활성화({target} -> {matched_alias}): {detail}",
                        "verify": f"focus_window({matched_alias}) {'성공' if ok else '실패'}",
                        "screenshots": saved,
                        "terminal": "",
                    }
                if target and target.lower() in apps_text.lower():
                    return {
                        "ok": True,
                        "detail": f"열린 창 목록에서 '{target}' 확인됨",
                        "verify": f"AX apps에서 '{target}' 존재 확인",
                        "screenshots": [],
                        "terminal": "",
                    }
                res_tab = self.client.keyboard("keypress", keys=["ALT", "TAB"])
                ok, detail, saved = self._collect_tool_result_summary([res_tab])
                return {
                    "ok": ok,
                    "detail": f"창 전환(ALT+TAB, 대상={target or '다음 창'}): {detail}",
                    "verify": f"ALT+TAB 전환 {'성공' if ok else '실패'}",
                    "screenshots": saved,
                    "terminal": "",
                }

            if act == "click":
                raw_x = args.get("x")
                raw_y = args.get("y")
                try:
                    x_val = float(raw_x)
                    y_val = float(raw_y)
                except (TypeError, ValueError):
                    return {
                        "ok": False,
                        "detail": "click에는 숫자 좌표 x, y가 필요해요.",
                        "verify": "좌표 인자 오류",
                        "screenshots": [],
                        "terminal": "",
                    }
                button = str(args.get("button") or "left").strip().lower()
                if button not in ("left", "right", "middle"):
                    button = "left"
                mouse_act = "double_click" if bool(args.get("double", False)) else "click"
                native = bool(args.get("native_coords", False))
                res = self.client.mouse(mouse_act, x=x_val, y=y_val, button=button, native_coords=native)
                ok, detail, saved = self._collect_tool_result_summary([res])
                return {
                    "ok": ok,
                    "detail": f"{mouse_act}({x_val:g}, {y_val:g}, {button}): {detail}",
                    "verify": f"mouse {mouse_act} {'성공' if ok else '실패'}",
                    "screenshots": saved,
                    "terminal": "",
                }

            if act == "type":
                text = args.get("text")
                if text is None or not str(text):
                    return {
                        "ok": False,
                        "detail": "type에 입력할 text가 비어 있어요.",
                        "verify": "필수 인자(text) 누락",
                        "screenshots": [],
                        "terminal": "",
                    }
                text_str = str(text)
                results: list[ToolResult] = [self.client.keyboard("type", text=text_str)]
                if bool(args.get("press_enter", args.get("enter", False))):
                    results.append(self.client.keyboard("keypress", keys=["ENTER"]))
                ok, detail, saved = self._collect_tool_result_summary(results)
                return {
                    "ok": ok,
                    "detail": f"텍스트 입력({_truncate(_redact(text_str), 60)}): {detail}",
                    "verify": f"keyboard type {'성공' if ok else '실패'}",
                    "screenshots": saved,
                    "terminal": "",
                }

            if act == "hotkey":
                keys = _normalize_hotkey(args.get("keys") or args.get("hotkey"))
                if not keys:
                    return {
                        "ok": False,
                        "detail": "hotkey에 실행할 keys 목록이 비어 있어요.",
                        "verify": "필수 인자(keys) 누락",
                        "screenshots": [],
                        "terminal": "",
                    }
                res = self.client.keyboard("keypress", keys=keys)
                ok, detail, saved = self._collect_tool_result_summary([res])
                return {
                    "ok": ok,
                    "detail": f"단축키({'+'.join(keys)}): {detail}",
                    "verify": f"keyboard keypress({'+'.join(keys)}) {'성공' if ok else '실패'}",
                    "screenshots": saved,
                    "terminal": "",
                }

            return {
                "ok": False,
                "detail": f"지원하지 않는 액션입니다: {act}",
                "verify": "미지원 액션",
                "screenshots": [],
                "terminal": "",
            }
        except (SkydiveUnavailable, SkydiveTokenMissing) as exc:
            return {
                "ok": False,
                "detail": _redact(str(exc)),
                "verify": "Skydive 연결/인증 오류",
                "screenshots": saved_screenshots,
                "terminal": "skydive_unavailable",
            }
        except (SkydiveRpcError, SkydiveError) as exc:
            return {
                "ok": False,
                "detail": _redact(str(exc)),
                "verify": "Skydive 도구 실행 오류",
                "screenshots": saved_screenshots,
                "terminal": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "detail": _redact(f"단계 실행 중 예기치 않은 오류: {exc}"),
                "verify": "예기치 않은 실행 오류",
                "screenshots": saved_screenshots,
                "terminal": "",
            }

    # -- 메인 루프 --------------------------------------------------------
    def run(
        self,
        goal: str,
        *,
        request_id: str = "",
        title: str = "",
        max_steps: int | None = None,
        results_dir: str | Path | None = None,
        screenshot_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """observe -> plan -> act -> verify 루프를 최대 max_steps회 실행한다."""
        from aki_agent.remote_task import copy_screenshot_artifacts

        started_at = _utc_now()
        self._last_focus_monitor = None
        effective_max_steps = clamp_max_steps(
            self.cfg.max_steps if max_steps is None else max_steps,
            self.cfg.max_steps,
        )
        goal_clean = str(goal or "").strip()
        trace: list[dict[str, Any]] = []
        tool_calls: list[dict[str, Any]] = []
        collected_screenshots: list[str] = []

        last_provider = ""
        last_model = ""
        any_fallback = False
        any_escalated = False
        last_routing_reason = "agent_loop"

        def _remember_shot(path: str) -> None:
            p = str(path or "").strip()
            if p and p not in collected_screenshots:
                collected_screenshots.append(p)

        def _finalize(
            *,
            status: str,
            stop_reason: str,
            response: str,
            error_code: str = "",
            error: str = "",
            needs_approval: bool = False,
            approval_action_id: str = "",
        ) -> dict[str, Any]:
            artifacts: list[dict[str, Any]] = []
            artifact_warnings: list[str] = []
            artifacts_copied = False
            if results_dir is not None and collected_screenshots:
                shot_root = (
                    screenshot_dir
                    if screenshot_dir is not None
                    else self._resolve_screenshot_dir()
                )
                artifacts, artifact_warnings = copy_screenshot_artifacts(
                    collected_screenshots,
                    screenshot_dir=shot_root,
                    results_dir=results_dir,
                    request_id=request_id or "agent-loop",
                    base_dir=self.base_dir,
                )
                artifacts_copied = True

            if last_provider == "fallback_api":
                brain_label = "gemini_fallback"
            elif last_provider:
                brain_label = last_provider
            else:
                brain_label = "skydive_loop"

            res: dict[str, Any] = {
                "request_id": request_id,
                "mode": "multi_step",
                "status": status,
                "stop_reason": stop_reason,
                "title": str(title or "").strip()[:120],
                "prompt": _redact(goal_clean),
                "started_at": started_at,
                "finished_at": _utc_now(),
                "max_steps": effective_max_steps,
                "steps_executed": len(trace),
                "brain": brain_label,
                "provider": last_provider or "agent_loop",
                "model": last_model,
                "used_fallback": any_fallback,
                "escalated": any_escalated,
                "routing_reason": last_routing_reason,
                "trace": _redact_obj(trace),
                "tool_calls": _redact_obj(tool_calls),
                "screenshots": list(collected_screenshots),
                "needs_approval": needs_approval,
                "approval_action_id": approval_action_id,
                "response": _redact(response),
                "stdout": _redact(response),
                "error_code": error_code,
                "error": _redact(error),
                "artifacts": artifacts,
                "artifact_warnings": artifact_warnings,
            }
            if artifacts_copied:
                res["_artifacts_copied"] = True
            return res

        if not goal_clean:
            return _finalize(
                status="failed",
                stop_reason="empty_prompt",
                response="작업 목표(prompt)가 비어 있습니다.",
                error_code="empty_prompt",
                error="작업 목표(prompt)가 비어 있습니다.",
            )

        # 0) 목표 자체에 대한 사전 안전 가드 검사
        goal_violation = check_goal_safety(goal_clean)
        if goal_violation is not None:
            v_code, v_msg = goal_violation
            shot_path = self._try_best_effort_screenshot()
            _remember_shot(shot_path)
            action_id = self._enqueue_approval(
                v_code,
                v_msg,
                {"request_id": request_id, "goal": _redact(goal_clean), "reason_code": v_code},
            )
            now_iso = _utc_now()
            step_entry = {
                "step": 1,
                "started_at": now_iso,
                "finished_at": now_iso,
                "duration_ms": 0,
                "action": "safety_guard",
                "args": {},
                "reason": v_msg,
                "planner_provider": "",
                "planner_model": "",
                "used_fallback": False,
                "ok": False,
                "needs_approval": True,
                "safety_code": v_code,
                "detail": v_msg,
                "verify": "사전 안전 가드 차단 — 자동 실행 안 함",
                "screenshot_path": shot_path,
            }
            trace.append(step_entry)
            tc: dict[str, Any] = {
                "tool": "agent_loop",
                "step": 1,
                "action": "safety_guard",
                "ok": False,
                "needs_approval": True,
                "approval_action_id": action_id,
                "summary": v_msg,
            }
            if shot_path:
                tc["saved_images"] = [shot_path]
            tool_calls.append(tc)
            msg = (
                f"안전 가드에 의해 자동 실행을 중단했어요: {v_msg}"
                + (f"\n승인 ID: {action_id}" if action_id else "")
                + (f"\n현재 화면 캡처 저장: {shot_path}" if shot_path else "")
            )
            return _finalize(
                status="needs_approval",
                stop_reason="needs_approval",
                response=msg,
                error_code="needs_approval",
                error="",
                needs_approval=True,
                approval_action_id=action_id,
            )

        # v1.0.1: 루프 시작 시 fresh screenshot 1회로 Skydive previous screenshot 상태 동기화
        # (중간 동기화 캡처이므로 results/ 복사 목록에는 넣지 않는다)
        self._sync_skydive_frame()

        # 메인 루프: step 1 .. effective_max_steps
        for step_num in range(1, effective_max_steps + 1):
            step_started_iso = _utc_now()
            step_t0 = self._clock()
            self._progress_update(2, f"멀티스텝 {step_num}/{effective_max_steps}: 화면 관찰 중")

            # 1) OBSERVE
            try:
                observation = self.observe()
            except (SkydiveUnavailable, SkydiveTokenMissing) as exc:
                err_code = "skydive_token_missing" if isinstance(exc, SkydiveTokenMissing) else "skydive_unavailable"
                err_msg = str(exc)
                dur_ms = max(0, int(round((self._clock() - step_t0) * 1000)))
                trace.append(
                    {
                        "step": step_num,
                        "started_at": step_started_iso,
                        "finished_at": _utc_now(),
                        "duration_ms": dur_ms,
                        "action": "observe",
                        "args": {},
                        "reason": "화면 상태 관찰 실패",
                        "planner_provider": "",
                        "planner_model": "",
                        "used_fallback": False,
                        "ok": False,
                        "needs_approval": False,
                        "detail": err_msg,
                        "verify": "Skydive 연결 실패로 중단",
                        "screenshot_path": "",
                    }
                )
                return _finalize(
                    status="failed",
                    stop_reason=err_code,
                    response=err_msg,
                    error_code=err_code,
                    error=err_msg,
                )

            # 2) PLAN
            self._progress_update(2, f"멀티스텝 {step_num}/{effective_max_steps}: 다음 행동 계획 중")
            try:
                plan_obj, plan_meta = self.plan(goal_clean, step_num, effective_max_steps, observation, trace)
            except (BrainError, Exception) as exc:
                err_msg = str(exc) or "멀티스텝 계획(LLM) 호출에 실패했어요."
                err_shot = self._try_best_effort_screenshot()
                _remember_shot(err_shot)
                dur_ms = max(0, int(round((self._clock() - step_t0) * 1000)))
                trace.append(
                    {
                        "step": step_num,
                        "started_at": step_started_iso,
                        "finished_at": _utc_now(),
                        "duration_ms": dur_ms,
                        "action": "plan",
                        "args": {},
                        "reason": "두뇌 계획 호출 실패",
                        "planner_provider": last_provider,
                        "planner_model": last_model,
                        "used_fallback": any_fallback,
                        "ok": False,
                        "needs_approval": False,
                        "detail": err_msg,
                        "verify": "LLM 호출 실패로 안전 중단",
                        "screenshot_path": err_shot,
                    }
                )
                return _finalize(
                    status="failed",
                    stop_reason="brain_error",
                    response=err_msg,
                    error_code="brain_error",
                    error=err_msg,
                )

            if plan_meta.get("provider"):
                last_provider = str(plan_meta["provider"])
            if plan_meta.get("model"):
                last_model = str(plan_meta["model"])
            if plan_meta.get("used_fallback"):
                any_fallback = True
            if plan_meta.get("escalated"):
                any_escalated = True
            if plan_meta.get("routing_reason"):
                last_routing_reason = str(plan_meta["routing_reason"])

            if plan_obj is None:
                parse_err = str(plan_meta.get("parse_error") or "올바른 JSON 계획이 아닙니다.")
                err_shot = self._try_best_effort_screenshot()
                _remember_shot(err_shot)
                dur_ms = max(0, int(round((self._clock() - step_t0) * 1000)))
                fail_msg = (
                    f"단계 {step_num}에서 플래너 JSON 응답을 해석하지 못해(1회 재시도 포함) 안전하게 중단했어요: {parse_err}"
                )
                trace.append(
                    {
                        "step": step_num,
                        "started_at": step_started_iso,
                        "finished_at": _utc_now(),
                        "duration_ms": dur_ms,
                        "action": "invalid_json",
                        "args": {},
                        "reason": parse_err,
                        "planner_provider": last_provider,
                        "planner_model": last_model,
                        "used_fallback": bool(plan_meta.get("used_fallback", False)),
                        "retries": int(plan_meta.get("retries", 0)),
                        "ok": False,
                        "needs_approval": False,
                        "detail": f"{parse_err} | raw={plan_meta.get('raw_preview', '')}",
                        "verify": "깨진 JSON 1회 재시도 후 안전 중단",
                        "screenshot_path": err_shot,
                    }
                )
                return _finalize(
                    status="failed",
                    stop_reason="invalid_plan_json",
                    response=fail_msg,
                    error_code="invalid_plan_json",
                    error=fail_msg,
                )

            action = str(plan_obj["action"])
            args = dict(plan_obj.get("args") or {})
            reason = str(plan_obj.get("reason") or "").strip()

            # 2.5) 행동 실행 전 안전 가드 검사
            act_violation = check_action_safety(action, args, reason, goal=goal_clean)
            if act_violation is not None:
                v_code, v_msg = act_violation
                shot_path = self._try_best_effort_screenshot()
                _remember_shot(shot_path)
                action_id = self._enqueue_approval(
                    v_code,
                    f"step {step_num} {action}: {v_msg}",
                    {
                        "request_id": request_id,
                        "step": step_num,
                        "action": action,
                        "args": _redact_obj(args),
                        "reason": _redact(reason),
                        "reason_code": v_code,
                    },
                )
                dur_ms = max(0, int(round((self._clock() - step_t0) * 1000)))
                trace.append(
                    {
                        "step": step_num,
                        "started_at": step_started_iso,
                        "finished_at": _utc_now(),
                        "duration_ms": dur_ms,
                        "action": action,
                        "args": _redact_obj(args),
                        "reason": _redact(reason or v_msg),
                        "planner_provider": last_provider,
                        "planner_model": last_model,
                        "used_fallback": bool(plan_meta.get("used_fallback", False)),
                        "ok": False,
                        "needs_approval": True,
                        "safety_code": v_code,
                        "detail": v_msg,
                        "verify": "안전 가드 차단 — 자동 실행 금지",
                        "screenshot_path": shot_path,
                    }
                )
                tc = {
                    "tool": "agent_loop",
                    "step": step_num,
                    "action": action,
                    "ok": False,
                    "needs_approval": True,
                    "approval_action_id": action_id,
                    "summary": v_msg,
                }
                if shot_path:
                    tc["saved_images"] = [shot_path]
                tool_calls.append(tc)
                msg = (
                    f"안전 가드에 의해 step {step_num}({action}) 자동 실행을 중단했어요: {v_msg}"
                    + (f"\n승인 ID: {action_id}" if action_id else "")
                    + (f"\n현재 화면 캡처 저장: {shot_path}" if shot_path else "")
                )
                return _finalize(
                    status="needs_approval",
                    stop_reason="needs_approval",
                    response=msg,
                    error_code="needs_approval",
                    error="",
                    needs_approval=True,
                    approval_action_id=action_id,
                )

            # 3) ACT & 4) VERIFY
            self._progress_update(2, f"멀티스텝 {step_num}/{effective_max_steps}: {action} 실행 중")
            outcome = self.act_and_verify(action, args, reason)
            step_shots = [str(s) for s in (outcome.get("screenshots") or []) if str(s).strip()]
            for s in step_shots:
                _remember_shot(s)
            dur_ms = max(0, int(round((self._clock() - step_t0) * 1000)))
            step_ok = bool(outcome.get("ok", False))
            step_detail = str(outcome.get("detail") or "")
            step_verify = str(outcome.get("verify") or "")

            trace_entry: dict[str, Any] = {
                "step": step_num,
                "started_at": step_started_iso,
                "finished_at": _utc_now(),
                "duration_ms": dur_ms,
                "action": action,
                "args": _redact_obj(args),
                "reason": _redact(reason),
                "planner_provider": last_provider,
                "planner_model": last_model,
                "used_fallback": bool(plan_meta.get("used_fallback", False)),
                "ok": step_ok,
                "needs_approval": False,
                "detail": _redact(step_detail),
                "verify": _redact(step_verify),
                "screenshot_path": step_shots[0] if step_shots else "",
            }
            if outcome.get("retried_after_screenshot"):
                trace_entry["retried_after_screenshot"] = True
            trace.append(trace_entry)
            tc_entry: dict[str, Any] = {
                "tool": "skydive_loop",
                "step": step_num,
                "action": action,
                "ok": step_ok,
                "needs_approval": False,
                "summary": _truncate(_redact(step_detail or reason), 300),
            }
            if step_shots:
                tc_entry["saved_images"] = list(step_shots)
            tool_calls.append(tc_entry)

            terminal = str(outcome.get("terminal") or "")
            if terminal == "done":
                return _finalize(
                    status="ok",
                    stop_reason="done",
                    response=step_detail or "멀티스텝 작업을 완료했어요.",
                )
            if terminal == "abort":
                err_shot = self._try_best_effort_screenshot()
                if err_shot:
                    _remember_shot(err_shot)
                    if not trace_entry["screenshot_path"]:
                        trace_entry["screenshot_path"] = err_shot
                return _finalize(
                    status="failed",
                    stop_reason="abort",
                    response=step_detail or "에이전트가 작업을 중단했어요.",
                    error_code="agent_aborted",
                    error=step_detail or "에이전트가 작업을 중단했어요.",
                )
            if terminal == "skydive_unavailable":
                return _finalize(
                    status="failed",
                    stop_reason="skydive_unavailable",
                    response=step_detail,
                    error_code="skydive_unavailable",
                    error=step_detail,
                )

        # 최대 단계 도달 — 종료 시점 현재 화면 스크린샷 1장 저장·results/ 복사
        final_shot = self._try_best_effort_screenshot()
        if final_shot:
            _remember_shot(final_shot)
        limit_msg = (
            f"최대 단계 수({effective_max_steps}단계)에 도달해 작업을 안전하게 중단했어요."
            + (f"\n종료 화면 캡처 저장: {final_shot}" if final_shot else "")
        )
        return _finalize(
            status="failed",
            stop_reason="max_steps_exceeded",
            response=limit_msg,
            error_code="max_steps_exceeded",
            error=f"최대 단계 수({effective_max_steps}단계)에 도달해 작업을 안전하게 중단했어요.",
        )
