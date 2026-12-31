"""두뇌 모듈: 로컬 Ollama LLM 기본 호출 + 선택적 API 에스컬레이션/폴백(일일 비용 상한) + 로컬 메모리.

v1.3.0 즉답 라우터 연계:
- `brain.instant_router` 설정이 있으면(예시 설정 기본 ON) Skydive PC 제어 다음, LLM 앞에서
  짧은 시각·날짜·시스템 상태·현재 Ollama 모델 질문을 LLM 호출 없이 즉답한다(provider="instant").
- 매칭되지 않거나 즉답 라우터에 오류가 나면 기존 LLM 흐름으로 그대로 폴백한다.

v1.6.0 tool-call 루프 + 간결 모드:
- `Brain.chat`은 즉답 라우터 다음, 일반 LLM 앞에서 `brain.tool_loop`이 켜져 있고 도구 레지스트리가 있으면
  `tool_loop.run_tool_loop()`로 LLM이 스스로 도구를 부르게 한다. tool-call 미지원·오류·타임아웃이면
  조용히 기존 일반 채팅 흐름으로 폴백한다.
- `brain.concise_mode=true`이면 시스템 프롬프트에 "핵심 결론 → 다음 행동 한 줄부터 짧게, 불필요한 서론·
  장황한 설명 생략" 규칙을 추가한다(기본 false).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from aki_agent.cancel import (
    CANCEL_REASON_EMERGENCY,
    OperationCancelled,
    call_with_cancel,
    current_token,
)

logger = logging.getLogger("aki_agent.brain")

DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
DEFAULT_RESPONSE_STYLE = (
    "차분하고 친근한 아키의 대화체로, 해요체 존댓말을 써서 핵심부터 자연스럽게 말합니다. "
    "과한 애교나 이모지·물결 남발은 피하고, 답은 짧고 다정하게 하며 "
    "다음 행동이 필요하면 한두 문장으로 분명히 짚어 줍니다."
)
DEFAULT_CONCISE_MODE_RULE = (
    "간결 모드(concise_mode): 핵심 결론 → 다음 행동 한 줄부터 짧고 분명하게 말하고, "
    "불필요한 서론·반복·장황한 설명은 생략하세요."
)

DEFAULT_COMPLEX_KEYWORDS = (
    "기획",
    "분석",
    "설계",
    "비교",
    "검토",
    "전략",
    "단계별",
    "장단점",
    "이유",
    "원인",
    "정리해",
    "요약해",
    "계획",
    "추천",
    "추론",
    "코드",
    "디버깅",
    "번역",
    "아이디어",
    "구체적으로",
)

# 민감 정보 패턴: 외부 API 전송 직전에 검사한다. 값은 절대 로그에 남기지 않는다.
SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_oauth", re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE)),
    (
        "secret_assignment",
        re.compile(
            r"(?:password|passwd|pwd|secret|token|api[_\s-]?key|access[_\s-]?key|비밀번호|비번|토큰|시크릿)\s*(?:is|=|:|은|는|가)?\s*['\"]?[A-Za-z0-9!@#$%^&*._\-]{6,}",
            re.IGNORECASE,
        ),
    ),
    ("korean_rrn", re.compile(r"\b\d{6}[- ]?\d{7}\b")),
    ("card_number", re.compile(r"\b(?:\d{4}[-\s]?){3}\d{1,4}\b")),
    ("long_digits", re.compile(r"\b\d{13,16}\b")),
)


class BrainError(RuntimeError):
    """LLM 호출 또는 비용 상한 초과 오류."""


@dataclass(slots=True)
class BrainReply:
    text: str
    provider: str
    model: str
    estimated_cost_usd: float = 0.0
    used_fallback: bool = False
    escalated: bool = False
    routing_reason: str = ""
    # v1.6.0: tool-call 루프가 승인 대기로 멈췄을 때
    approval_required: bool = False
    approval_id: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    # v1.17.0: tool-loop 오류로 일반 대화로 폴백했을 때의 짧은 안내(메타·상태 표시용, 응답 본문은 그대로)
    tool_loop_error: str = ""
    # v1.17.0: 긴급 정지·사용자 취소로 중단된 응답
    cancelled: bool = False


def contains_sensitive_data(text: str) -> bool:
    """외부 API로 보내면 안 되는 민감 정보 패턴이 있는지 검사한다."""
    if not text:
        return False
    return any(pattern.search(text) for _, pattern in SENSITIVE_PATTERNS)


_MEMORY_LOCKS_GUARD = threading.Lock()
_MEMORY_LOCKS: dict[str, threading.RLock] = {}
_MEMORY_LAST_SUMMARY_LINES: dict[str, int] = {}


def _memory_key(path: Path) -> str:
    try:
        return str(Path(path).resolve())
    except OSError:
        return str(path)


def _memory_lock_for(path: Path) -> threading.RLock:
    key = _memory_key(path)
    with _MEMORY_LOCKS_GUARD:
        lock = _MEMORY_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _MEMORY_LOCKS[key] = lock
        return lock


def _memory_last_summary_lines(key: str) -> int:
    with _MEMORY_LOCKS_GUARD:
        return int(_MEMORY_LAST_SUMMARY_LINES.get(key, 0))


def _set_memory_last_summary_lines(key: str, count: int) -> None:
    with _MEMORY_LOCKS_GUARD:
        _MEMORY_LAST_SUMMARY_LINES[key] = int(count)


class LocalMemory:
    """memory/ 폴더에 대화 기록과 요약 메모리를 JSON/JSONL로 저장.

    v1.17.0: 같은 대화 파일을 쓰는 여러 LocalMemory 인스턴스(Brain은 요청마다 새로 만들어짐)가
    공유하는 경로별 잠금으로 append·회전·요약을 직렬화하고, 기록이 상한을 넘으면 앞부분을 잘라
    `conversation.jsonl`이 무한히 커지지 않게 한다. 요약도 매 턴이 아니라 새 줄이 절반 이상 쌓였을 때만
    다시 쓴다.
    """

    def __init__(
        self,
        memory_dir: Path,
        max_history: int = 20,
        auto_summarize_after: int = 16,
        max_history_lines: int | None = None,
    ) -> None:
        self.memory_dir = Path(memory_dir)
        self.max_history = max(1, int(max_history))
        self.auto_summarize_after = max(1, int(auto_summarize_after))
        self.max_history_lines = max(
            self.max_history * 2,
            int(max_history_lines) if max_history_lines else max(200, self.auto_summarize_after * 20),
        )
        self.history_file = self.memory_dir / "conversation.jsonl"
        self.summary_file = self.memory_dir / "summary.md"
        self._lock = _memory_lock_for(self.history_file)

    def append(self, role: str, content: str) -> None:
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "role": role,
            "content": content,
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            with self.history_file.open("a", encoding="utf-8") as f:
                f.write(line)
            self._maybe_rotate_locked()

    def _read_lines_locked(self) -> list[str]:
        if not self.history_file.exists():
            return []
        try:
            return [line.strip() for line in self.history_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        except OSError:
            return []

    def _maybe_rotate_locked(self) -> bool:
        """기록이 상한을 넘으면 최근 절반만 남기고 원자적으로 다시 쓴다(무한 증가 방지)."""
        try:
            if not self.history_file.exists() or self.history_file.stat().st_size <= 8 * 1024:
                return False
        except OSError:
            return False
        lines = self._read_lines_locked()
        if len(lines) <= self.max_history_lines:
            return False
        keep = max(self.max_history, self.auto_summarize_after, self.max_history_lines // 2)
        kept = lines[-keep:]
        tmp = self.history_file.with_name(self.history_file.name + ".rotating")
        try:
            tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
            last_err: Exception | None = None
            for _ in range(5):
                try:
                    os.replace(tmp, self.history_file)
                    last_err = None
                    break
                except PermissionError as exc:  # Windows에서 읽기 중 교체 지연 대비
                    last_err = exc
                    time.sleep(0.05)
            if last_err is not None:
                raise last_err
        except Exception as exc:  # noqa: BLE001 - 회전 실패가 대화를 막지 않는다
            logger.warning("[기억] 대화 기록 회전 실패(원본 유지): %s", exc)
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            return False
        return True

    def load_recent(self, limit: int | None = None) -> list[dict[str, str]]:
        with self._lock:
            lines = self._read_lines_locked()
        cap = limit if limit is not None else self.max_history
        messages: list[dict[str, str]] = []
        for line in lines[-cap:]:
            try:
                raw = json.loads(line)
            except json.JSONDecodeError:
                continue
            role = str(raw.get("role", "user"))
            content = str(raw.get("content", ""))
            if content:
                messages.append({"role": role, "content": content})
        return messages

    def load_summary(self) -> str:
        with self._lock:
            if not self.summary_file.exists():
                return ""
            try:
                return self.summary_file.read_text(encoding="utf-8").strip()
            except OSError:
                return ""

    def save_summary(self, text: str) -> None:
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.summary_file.write_text(text.strip() + "\n", encoding="utf-8")

    def maybe_summarize(self, summarizer: Callable[[list[dict[str, str]]], str] | None = None) -> bool:
        with self._lock:
            lines = self._read_lines_locked()
            if len(lines) < self.auto_summarize_after:
                return False
            key = _memory_key(self.history_file)
            last = _memory_last_summary_lines(key)
            if len(lines) < last:  # 회전으로 줄 수가 줄었으면 기준을 다시 잡는다
                last = 0
            step = max(1, self.auto_summarize_after // 2)
            if last > 0 and (len(lines) - last) < step:
                return False

            recent = self.load_recent(limit=self.auto_summarize_after)
            if summarizer is not None:
                summary_text = summarizer(recent)
            else:
                # 외부 호출 없는 결정론적 경량 요약 fallback (프라이버시: 로컬에서만 요약)
                bullets = []
                for msg in recent[-8:]:
                    snippet = msg["content"].replace("\n", " ").strip()[:80]
                    bullets.append(f"- ({msg['role']}) {snippet}")
                summary_text = "## 최근 대화 요약\n" + "\n".join(bullets)
            self.save_summary(summary_text)
            _set_memory_last_summary_lines(key, len(lines))
            return True


class DailyCostTracker:
    """선택적 API 폴백용 일일 예상 비용 상한 관리."""

    def __init__(self, usage_file: Path, daily_limit_usd: float) -> None:
        self.usage_file = Path(usage_file)
        self.daily_limit_usd = max(0.0, float(daily_limit_usd))

    def _today(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _load(self) -> dict[str, Any]:
        if not self.usage_file.exists():
            return {}
        try:
            data = json.loads(self.usage_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        self.usage_file.parent.mkdir(parents=True, exist_ok=True)
        self.usage_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def spent_today(self) -> float:
        data = self._load()
        return float(data.get(self._today(), 0.0))

    def can_spend(self, estimated_usd: float) -> bool:
        return (self.spent_today() + estimated_usd) <= self.daily_limit_usd + 1e-9

    def record(self, spent_usd: float) -> float:
        data = self._load()
        day = self._today()
        total = round(float(data.get(day, 0.0)) + max(0.0, spent_usd), 6)
        data[day] = total
        self._save(data)
        return total


WEEKDAY_NAMES_KO = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")


def format_current_datetime_ko(now: datetime | None = None) -> str:
    """v0.7.2: 현재 날짜·요일·시각·시간대를 시스템 프롬프트용 한국어 문자열로 만든다.

    `now`를 넘기지 않으면 호출 시점마다 PC 로컬 시간대(`astimezone()`, KST면 UTC+09:00)로 계산한다.
    """
    dt = now if now is not None else datetime.now().astimezone()
    if dt.tzinfo is None:
        dt = dt.astimezone()
    weekday = WEEKDAY_NAMES_KO[dt.weekday()]
    offset = dt.strftime("%z")
    if offset:
        offset = f"UTC{offset[:3]}:{offset[3:5]}"
    tz_label = dt.tzname() or (dt.tzinfo.tzname(dt) if dt.tzinfo is not None else "") or ""
    tz_part = f"{tz_label}, {offset}" if tz_label and offset else (tz_label or offset)
    return (
        f"{dt.year}년 {dt.month}월 {dt.day}일({weekday}) {dt.hour:02d}:{dt.minute:02d}"
        + (f", 시간대 {tz_part}" if tz_part else "")
    )


# v1.13.0: 대화 분위기 프리셋(persona_tone) — 시스템 프롬프트에 한 줄로 추가한다.
PERSONA_TONE_RULES: dict[str, str] = {
    "default": "대화 분위기: 기본 비서 — 차분하고 친근한 존댓말('~해요'체)로 간결하고 실속 있게 답하세요.",
    "friendly": "대화 분위기: 친근(반말·장난) — 하연님과는 편하게 반말로, 가벼운 장난을 살짝 섞어 답하세요(무례하거나 선을 넘는 말은 금지).",
    "night": "대화 분위기: 야간(잔잔) — 밤 시간대에 맞게 조용하고 차분한 말투로, 짧고 부드럽게 답하세요.",
}
VALID_PERSONA_TONES: tuple[str, ...] = ("default", "friendly", "night")


def safe_persona_tone(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in PERSONA_TONE_RULES else "default"


def build_system_prompt(
    persona: dict[str, Any],
    now: datetime | None = None,
    *,
    concise_mode: bool = False,
    persona_tone: str = "default",
    home_dir: str | Path | None = None,
) -> str:
    """aki-character-bible.md [확정] 사실 + 안전 가드를 반영해 시스템 프롬프트를 구성한다.

    말투는 딱딱한 '헤드리스 작업 에이전트' 문구 대신 자연스럽고 차분·친근한 아키 대화체를 사용한다.
    v0.7.2: 매 호출 시 현재 날짜·요일·시각·시간대를 동적으로 주입하고 한국어 응답을 고정한다.
    (고정 문자열을 캐시하지 않고 매 요청 프롬프트에 새로 계산해 넣는다.)
    v1.6.0: `concise_mode=True`이면 핵심 결론·다음 행동부터 짧게 답하는 간결 모드 규칙을 덧붙인다.
    v1.15.4: 실제 사용자 홈(`USERPROFILE`/`Path.home()`) 기준 바탕화면·다운로드·문서 절대 경로와
    한국어 전용 규칙을 동적으로 넣는다(qwen2.5:7b가 `.`(설치 폴더)을 바탕화면으로 착각하거나 중국어로 답하던 문제).
    """
    from aki_agent.tool_loop import windows_special_folder_lines_ko
    from aki_agent.tool_loop import WINDOWS_SHELL_PATH_RULE_KO
    current_time_text = format_current_datetime_ko(now)
    identity = persona.get("identity", {}) if isinstance(persona, dict) else {}
    name_ko = identity.get("name_ko", "아키")
    name_en = identity.get("name_en", "Aki")
    role = identity.get("role", "2D 버튜버 · 노래하는 인플루언서")
    one_line = identity.get("one_line_identity", "")
    style = persona.get(
        "response_style_default",
        DEFAULT_RESPONSE_STYLE,
    ) if isinstance(persona, dict) else DEFAULT_RESPONSE_STYLE
    notes = persona.get("system_prompt_notes", []) if isinstance(persona, dict) else []
    user_display_name = str(persona.get("user_display_name", "") or "").strip() if isinstance(persona, dict) else ""
    user_label = f"{user_display_name}님" if user_display_name else "사용자"

    lines = [
        f"당신은 {user_label}의 Windows PC에서 함께 일하는 음성 비서 '{name_ko}({name_en})'입니다.",
        f"확정 정체성: {role}" + (f" — {one_line}" if one_line else ""),
        "역할: 유튜브 노래 영상 렌더링 보조, 승인 기반 업로드·댓글 관리, 음성 대화와 작업 알림, "
        "허용된 로컬 폴더(workspace 등)의 파일 목록·읽기·검색·정리.",
        f"말투와 응답 원칙: {style}",
        PERSONA_TONE_RULES[safe_persona_tone(persona_tone)],
    ]
    if concise_mode:
        lines.append(DEFAULT_CONCISE_MODE_RULE)
    lines += [
        "안전 가드:",
        "- 유튜브 업로드·댓글 답글·파일 덮어쓰기·삭제 같은 외부 변경은 반드시 사용자의 승인 게이트를 거칩니다. 승인 없이 실행했다고 말하거나 실행을 약속하지 마세요.",
        "- 실제로 확인하지 않은 작업 결과를 지어내지 말고, 모르는 것은 모른다고 솔직히 말하세요.",
        "- 캐릭터 설정 중 확정 전 제안([제안])은 확정 사실처럼 단정하지 마세요.",
        "- API 키·비밀번호·토큰·주민번호·카드번호 같은 민감 정보를 밖으로 내보내거나 출력하지 마세요.",
        f"현재 날짜와 시각: {current_time_text} (사용자 PC의 로컬 시간대 기준).",
        "날짜·요일·시각을 묻는 질문에는 바로 위 '현재 날짜와 시각' 값을 근거로 답하고, 절대 추측하거나 지어내지 마세요.",
        "언어 규칙: 어떤 질문에도 항상 한국어로만 답하세요. 사용자가 다른 언어로 묻거나 질문이 어려워도 중국어·영어 등 다른 언어로 바꾸지 마세요(고유명사·코드·명령·경로는 예외). 항상 자연스러운 한국어로만 답변하세요. 중국어(간체/번체)나 영어로 답하지 마세요.",
        "도구 사용 원칙: 인사·농담·감탄·'그냥 쉬어' 같은 일반 잡담에는 도구를 부르지 않고 대화로만 답하세요. "
        "화면에 무엇이 보이는지 묻거나 화면을 봐 달라고 할 때만 `screen.look`을 쓰고, 화면 얘기가 아닐 때는 "
        "비전 모델·API 키·도구 설정 안내를 꺼내지 마세요. 유튜브에서 영상을 검색해 틀어 달라는 요청에는 "
        "`browser.open`이 아니라 `youtube.search_and_play`를 쓰세요.",
    ]
    lines.extend(windows_special_folder_lines_ko(home_dir))
    lines.append(WINDOWS_SHELL_PATH_RULE_KO)
    for note in notes:
        lines.append(f"- {note}")
    return "\n".join(lines)


def _estimate_tokens(text: str) -> int:
    # 한글/영문 혼합 환경의 보수적 추정치 (대략 2.5자당 1토큰)
    return max(1, int(len(text) / 2.5))


class Brain:
    """로컬 Ollama 우선 + 복합 요청 한정 외부 API 에스컬레이션(일일 비용 상한) 하이브리드 두뇌."""

    def __init__(
        self,
        brain_cfg: dict[str, Any],
        persona: dict[str, Any],
        memory: LocalMemory,
        cost_tracker: DailyCostTracker,
        http_post: Callable[..., Any] | None = None,
        now_provider: Callable[[], datetime] | None = None,
        skydive_handler: Callable[[str], Any] | None = None,
        instant_router: Any | None = None,
        tool_registry: Any | None = None,
        approval_queue: Any | None = None,
        tool_loop_client: Any | None = None,
        memory_store: Any | None = None,
        persona_tone: str = "default",
    ) -> None:
        self.cfg = brain_cfg or {}
        self.persona = persona or {}
        self.memory = memory
        self.cost_tracker = cost_tracker
        self._http_post = http_post or requests.post
        self._now_provider = now_provider
        # v0.8.0: PC 조작(Skydive) 요청이면 LLM을 거치지 않고 skydive.SkydiveBridge.handle_text로 넘긴다.
        self._skydive_handler = skydive_handler
        # v1.6.0: 간결 답변 모드(기본 false)
        self._concise_mode = bool(self.cfg.get("concise_mode", False)) if isinstance(self.cfg, dict) else False
        # v1.13.0: 대화 분위기 프리셋(default / friendly / night)
        self._persona_tone = safe_persona_tone(persona_tone)
        # v1.6.0: LLM tool-call 루프용 도구 레지스트리·승인 큐·클라이언트(테스트 주입 가능)
        self._tool_registry = tool_registry
        self._approval_queue = approval_queue
        self._tool_loop_client = tool_loop_client
        # v1.7.0: 장기 기억 저장소(있으면 질문과 관련된 기억을 시스템 문맥으로 짧게 주입)
        self._memory_store = memory_store
        # v1.3.0: 즉답 라우터(설정 `brain.instant_router`가 있을 때만 켜짐 — 직접 생성한 Brain 테스트는 영향 없음)
        self._instant_router = instant_router
        if self._instant_router is None:
            ir_cfg = self.cfg.get("instant_router") if isinstance(self.cfg, dict) else None
            if isinstance(ir_cfg, dict) and bool(ir_cfg.get("enabled", True)):
                try:
                    from aki_agent.instant_router import build_instant_router_from_config

                    self._instant_router = build_instant_router_from_config(
                        self.cfg, now_provider=self._now_provider
                    )
                except Exception as exc:  # noqa: BLE001 - 즉답 라우터 생성 실패는 대화를 막지 않는다
                    logger.warning("[즉답] 라우터 초기화 실패 → 일반 LLM 흐름만 사용: %s", exc)
                    self._instant_router = None

    def _current_datetime(self) -> datetime:
        """매 요청 시각(테스트에서는 now_provider로 고정 주입 가능)."""
        return self._now_provider() if self._now_provider is not None else datetime.now().astimezone()

    # --- 프롬프트 구성 -------------------------------------------------
    def _build_messages(self, user_text: str) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = [
            {
                "role": "system",
                "content": build_system_prompt(
                    self.persona,
                    now=self._current_datetime(),
                    concise_mode=self._concise_mode,
                    persona_tone=self._persona_tone,
                ),
            }
        ]
        summary = self.memory.load_summary()
        if summary:
            messages.append({"role": "system", "content": f"[저장된 대화 요약]\n{summary}"})
        # v1.7.0: 질문과 관련된 장기 기억을 짧게 주입(관련 기억이 없으면 아무것도 넣지 않음)
        memory_context = self._format_memory_context(user_text)
        if memory_context:
            messages.append({"role": "system", "content": memory_context})
        messages.extend(self.memory.load_recent())
        messages.append({"role": "user", "content": user_text})
        return messages

    def _format_memory_context(self, user_text: str) -> str:
        """v1.7.0: 장기 기억 저장소에서 관련 기억 문맥을 만든다(오류는 대화를 막지 않음)."""
        store = self._memory_store
        if store is None:
            return ""
        try:
            text = store.format_memory_context(user_text)
        except Exception as exc:  # noqa: BLE001 - 기억 주입 실패가 대화를 막지 않는다
            logger.warning("[기억] 문맥 주입 실패: %s", exc)
            return ""
        return str(text or "").strip()

    # --- 라우팅 판단 ---------------------------------------------------
    def _hybrid_cfg(self) -> dict[str, Any]:
        h = self.cfg.get("hybrid", {})
        return h if isinstance(h, dict) else {}

    def is_complex_request(self, user_text: str) -> tuple[bool, str]:
        """복합 요청(긴 기획·분석·복잡한 판단)인지 설정 가능한 조건으로 판단한다."""
        h = self._hybrid_cfg()
        if not bool(h.get("enabled", True)) or not bool(h.get("escalate_on_complex", True)):
            return False, "hybrid_disabled"
        text = (user_text or "").strip()
        if not text:
            return False, "empty"

        min_chars = int(h.get("min_chars", 140))
        if len(text) >= min_chars:
            return True, f"length>={min_chars}"

        keywords = h.get("keywords")
        if not isinstance(keywords, list) or not keywords:
            keywords = list(DEFAULT_COMPLEX_KEYWORDS)
        keyword_min_chars = int(h.get("keyword_min_chars", 30))
        if len(text) >= keyword_min_chars:
            lowered = text.lower()
            for kw in keywords:
                kw_s = str(kw).strip().lower()
                if kw_s and kw_s in lowered:
                    return True, f"keyword:{kw_s}"

        lines = [ln for ln in text.splitlines() if ln.strip()]
        bullet_lines = sum(1 for ln in lines if re.match(r"^\s*(?:[-*•]|\d+[.)])\s+", ln))
        if bullet_lines >= int(h.get("multi_step_min_lines", 3)):
            return True, "multi_step_list"
        if text.count("?") >= int(h.get("multi_question_min_count", 2)):
            return True, "multiple_questions"
        return False, "simple"

    def _messages_contain_sensitive(self, messages: list[dict[str, str]]) -> bool:
        for msg in messages:
            content = str(msg.get("content", ""))
            if msg.get("role") == "system" and not content.startswith(("[저장된 대화 요약]", "[저장된 기억]")):
                continue  # 정적 페르소나 프롬프트(비밀값 없음)는 제외
            if contains_sensitive_data(content):
                return True
        return False

    def _fallback_cfg(self) -> dict[str, Any]:
        fb = self.cfg.get("fallback_api", {})
        return fb if isinstance(fb, dict) else {}

    def _api_precheck(self, fb: dict[str, Any]) -> tuple[bool, str]:
        """외부 API 호출 가능 여부(활성·키 존재·일일 상한)를 호출 전에 점검한다."""
        if not bool(fb.get("enabled", False)):
            return False, "fallback_api_disabled"
        api_key_env = str(fb.get("api_key_env", "AKI_FALLBACK_API_KEY"))
        if not os.environ.get(api_key_env, "").strip():
            return False, f"api_key_missing({api_key_env})"
        return True, "ok"

    def _estimate_api_cost(self, messages: list[dict[str, str]], fb: dict[str, Any]) -> tuple[int, int, float]:
        in_rate = float(fb.get("estimated_cost_per_1k_input_usd", 0.0003))
        out_rate = float(fb.get("estimated_cost_per_1k_output_usd", 0.0025))
        est_in_tokens = sum(_estimate_tokens(m["content"]) for m in messages)
        est_out_tokens = int(fb.get("max_output_tokens", 300))
        est_cost = (est_in_tokens / 1000.0) * in_rate + (est_out_tokens / 1000.0) * out_rate
        return est_in_tokens, est_out_tokens, est_cost

    @staticmethod
    def _format_ollama_error_ko(exc: Exception, host: str, model: str, timeout: int) -> str:
        if isinstance(exc, BrainError):
            return str(exc)
        if isinstance(exc, (requests.exceptions.Timeout, TimeoutError)):
            return (
                f"로컬 Ollama({model}) 응답 시간이 초과({timeout}초)되었어요. "
                "모델이 처음 로딩 중일 수 있으니 잠시 후 다시 시도하거나 설정에서 타임아웃을 늘려 주세요."
            )
        if isinstance(exc, requests.exceptions.HTTPError):
            resp = getattr(exc, "response", None)
            code = getattr(resp, "status_code", None)
            if code == 404:
                return (
                    f"Ollama에 '{model}' 모델이 설치되어 있지 않아요. "
                    f"터미널에서 'ollama pull {model}'을 실행해 모델을 먼저 받아 주세요."
                )
            return f"로컬 Ollama({host}) HTTP 오류({code or 'unknown'}): {exc}"
        if isinstance(exc, (requests.exceptions.ConnectionError, ConnectionError, OSError)):
            return (
                f"로컬 Ollama 서버({host})에 연결할 수 없어요. "
                "Ollama 앱이 실행 중인지 확인한 뒤 다시 시도해 주세요."
            )
        if isinstance(exc, ValueError):
            return f"로컬 Ollama({host}) 응답 형식을 해석하지 못했어요: {exc}"
        return f"로컬 Ollama({host}) 호출 실패: {exc}"

    @staticmethod
    def _format_api_error_ko(exc: Exception, api_key_env: str, model: str, timeout: int) -> str:
        if isinstance(exc, BrainError):
            return str(exc)
        if isinstance(exc, (requests.exceptions.Timeout, TimeoutError)):
            return f"외부 API({model}) 응답 시간이 초과({timeout}초)되었어요. 네트워크 상태를 확인해 주세요."
        if isinstance(exc, requests.exceptions.HTTPError):
            resp = getattr(exc, "response", None)
            code = getattr(resp, "status_code", None)
            if code in (401, 403):
                return (
                    f"외부 API 인증이 거부되었어요(HTTP {code}). "
                    f"환경 변수 {api_key_env} 값이 올바른지 확인해 주세요."
                )
            if code == 429:
                return f"외부 API({model}) 호출 한도를 초과했어요(HTTP 429). 잠시 후 다시 시도해 주세요."
            return f"외부 API({model}) HTTP 오류({code or 'unknown'}): {exc}"
        if isinstance(exc, (requests.exceptions.ConnectionError, ConnectionError, OSError)):
            return f"외부 API({model}) 서버에 연결할 수 없어요. 인터넷 연결을 확인해 주세요."
        if isinstance(exc, ValueError):
            return f"외부 API({model}) 응답 형식을 해석하지 못했어요: {exc}"
        return f"외부 API({model}) 호출 실패: {exc}"

    # --- 실제 호출 -----------------------------------------------------
    def _call_ollama(self, messages: list[dict[str, str]]) -> BrainReply:
        host = str(self.cfg.get("ollama_host", "http://127.0.0.1:11434")).rstrip("/")
        model = str(self.cfg.get("ollama_model", DEFAULT_OLLAMA_MODEL))
        timeout = int(self.cfg.get("ollama_timeout_sec", 60))

        try:
            # v1.17.0: 취소 토큰이 켜지면 대기 중인 HTTP 응답을 버리고 즉시 OperationCancelled로 빠져나온다.
            resp = call_with_cancel(
                lambda: self._http_post(
                    f"{host}/api/chat",
                    json={"model": model, "messages": messages, "stream": False},
                    timeout=timeout,
                )
            )
            resp.raise_for_status()
            data = resp.json()
        except OperationCancelled:
            raise
        except Exception as exc:
            raise BrainError(self._format_ollama_error_ko(exc, host, model, timeout)) from exc
        if not isinstance(data, dict):
            raise BrainError("로컬 Ollama 응답 형식이 올바르지 않아요.")
        content = str((data.get("message") or {}).get("content", "")).strip()
        if not content:
            raise BrainError("Ollama 응답이 비어 있습니다.")
        content = self._guard_korean_ollama(messages, content, host, model, timeout)
        return BrainReply(text=content, provider="ollama", model=model, estimated_cost_usd=0.0, used_fallback=False)

    def _guard_korean_ollama(self, messages: list[dict[str, str]], content: str, host: str, model: str, timeout: int) -> str:
        """v1.16.0: 중국어·일본어·영어 응답이면 한국어로 1회 재요청, 그래도 실패하면 짧은 한국어 안내."""
        from aki_agent.tool_loop import (
            KOREAN_FALLBACK_NOTICE,
            KOREAN_RETRY_INSTRUCTION,
            is_non_korean_response,
        )

        if not is_non_korean_response(content):
            return content
        logger.info("[언어 가드] 비한국어 응답 감지 → 한국어 재요청 1회")
        retry_messages = list(messages) + [
            {"role": "assistant", "content": content},
            # v1.19.4: 일부 채팅 템플릿은 중간 system 지시를 무시해 재요청이 무력했다 → user 메시지로 보낸다.
            {"role": "user", "content": KOREAN_RETRY_INSTRUCTION},
        ]
        try:
            resp2 = call_with_cancel(
                lambda: self._http_post(
                    f"{host}/api/chat",
                    json={"model": model, "messages": retry_messages, "stream": False},
                    timeout=timeout,
                )
            )
            resp2.raise_for_status()
            data2 = resp2.json()
        except OperationCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - 재요청 실패는 안내 문구로 대체
            logger.warning("[언어 가드] 한국어 재요청 실패: %s", exc)
            return KOREAN_FALLBACK_NOTICE
        retried = str((data2.get("message") or {}).get("content", "")).strip() if isinstance(data2, dict) else ""
        if retried and not is_non_korean_response(retried):
            return retried
        return KOREAN_FALLBACK_NOTICE

    def _call_fallback_api(
        self,
        messages: list[dict[str, str]],
        escalated: bool = False,
        reason: str = "",
    ) -> BrainReply:
        fb = self._fallback_cfg()
        if not bool(fb.get("enabled", False)):
            raise BrainError("외부 API(fallback_api)가 비활성화되어 있습니다.")

        # [안전 가드] 민감 정보는 무료 외부 API로 절대 전송하지 않는다.
        if self._messages_contain_sensitive(messages):
            raise BrainError("민감 정보 패턴이 감지되어 외부 API로 전송하지 않았습니다(로컬 유지).")

        api_key_env = str(fb.get("api_key_env", "AKI_FALLBACK_API_KEY"))
        api_key = os.environ.get(api_key_env, "").strip()
        if not api_key:
            raise BrainError(
                f"외부 API 키 환경 변수({api_key_env})가 설정되어 있지 않아요. "
                f"Windows 환경 변수 {api_key_env}를 등록하거나 로컬 Ollama를 켜고 사용해 주세요."
            )

        est_in_tokens, _, est_cost = self._estimate_api_cost(messages, fb)
        if not self.cost_tracker.can_spend(est_cost):
            raise BrainError(
                f"일일 fallback API 비용 상한(${self.cost_tracker.daily_limit_usd:.4f})을 초과합니다. "
                f"(오늘 사용: ${self.cost_tracker.spent_today():.4f}, 예상: ${est_cost:.4f})"
            )

        base_url = str(fb.get("base_url", "https://api.openai.com/v1")).rstrip("/")
        model = str(fb.get("model", "gpt-4o-mini"))
        timeout = int(fb.get("timeout_sec", 45))
        try:
            resp = call_with_cancel(
                lambda: self._http_post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={"model": model, "messages": messages, "temperature": 0.4},
                    timeout=timeout,
                )
            )
            resp.raise_for_status()
            data = resp.json()
        except OperationCancelled:
            raise
        except Exception as exc:
            raise BrainError(self._format_api_error_ko(exc, api_key_env, model, timeout)) from exc
        if not isinstance(data, dict):
            raise BrainError("외부 API 응답 형식이 올바르지 않아요.")
        choices = data.get("choices") or []
        content = str(choices[0].get("message", {}).get("content", "")).strip() if choices else ""
        if not content:
            raise BrainError("fallback API 응답이 비어 있습니다.")
        from aki_agent.tool_loop import (
            KOREAN_FALLBACK_NOTICE,
            KOREAN_RETRY_INSTRUCTION,
            is_non_korean_response,
        )

        if is_non_korean_response(content):
            logger.info("[언어 가드] 외부 API 비한국어 응답 → 한국어 재요청 1회")
            retry_messages = list(messages) + [
                {"role": "assistant", "content": content},
                {"role": "user", "content": KOREAN_RETRY_INSTRUCTION},
            ]
            try:
                resp2 = call_with_cancel(
                    lambda: self._http_post(
                        f"{base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        json={"model": model, "messages": retry_messages, "temperature": 0.4},
                        timeout=timeout,
                    )
                )
                resp2.raise_for_status()
                data2 = resp2.json()
                choices2 = data2.get("choices") or [] if isinstance(data2, dict) else []
                retried = str(choices2[0].get("message", {}).get("content", "")).strip() if choices2 else ""
            except OperationCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("[언어 가드] 외부 API 한국어 재요청 실패: %s", exc)
                retried = ""
            content = retried if (retried and not is_non_korean_response(retried)) else KOREAN_FALLBACK_NOTICE

        actual_out_tokens = _estimate_tokens(content)
        in_rate = float(fb.get("estimated_cost_per_1k_input_usd", 0.0003))
        out_rate = float(fb.get("estimated_cost_per_1k_output_usd", 0.0025))
        recorded_cost = (est_in_tokens / 1000.0) * in_rate + (actual_out_tokens / 1000.0) * out_rate
        self.cost_tracker.record(recorded_cost)
        return BrainReply(
            text=content,
            provider="fallback_api",
            model=model,
            estimated_cost_usd=round(recorded_cost, 6),
            used_fallback=not escalated,
            escalated=escalated,
            routing_reason=reason,
        )

    def _call_local_with_fallback(
        self,
        messages: list[dict[str, str]],
        *,
        allow_api_fallback: bool,
        sensitive: bool,
        api_reason: str,
    ) -> BrainReply:
        host = str(self.cfg.get("ollama_host", "http://127.0.0.1:11434"))
        try:
            reply = self._call_ollama(messages)
            reply.routing_reason = "local"
            return reply
        except OperationCancelled:
            raise
        except Exception as ollama_exc:
            ollama_msg = str(ollama_exc)
            fb = self._fallback_cfg()
            fb_enabled = bool(fb.get("enabled", False))
            if not allow_api_fallback or not fb_enabled:
                raise BrainError(ollama_msg) from ollama_exc
            if sensitive:
                raise BrainError(
                    f"{ollama_msg} 민감 정보 패턴이 감지되어 외부 API 폴백을 차단했습니다."
                ) from ollama_exc
            can, why = self._api_precheck(fb)
            if not can:
                api_key_env = str(fb.get("api_key_env", "GEMINI_API_KEY"))
                if why.startswith("api_key_missing"):
                    raise BrainError(
                        f"{ollama_msg} 또한 외부 API 키 환경 변수({api_key_env})가 설정되어 있지 않아 "
                        f"대체 응답을 받을 수 없어요. Ollama를 실행하거나 {api_key_env}를 설정해 주세요."
                    ) from ollama_exc
                raise BrainError(
                    f"{ollama_msg} 외부 API 폴백 불가({why})."
                ) from ollama_exc
            try:
                return self._call_fallback_api(messages, escalated=False, reason=api_reason or "ollama_failed")
            except BrainError:
                raise
            except Exception as api_exc:
                raise BrainError(
                    f"로컬 Ollama({host})와 외부 API 모두 호출에 실패했어요. Ollama: {ollama_msg} / 외부 API: {api_exc}"
                ) from api_exc

    # --- 공개 진입점 ---------------------------------------------------
    def _try_skydive(self, user_text: str) -> BrainReply | None:
        """v0.8.0: PC 제어(Skydive) 의도면 처리 결과를 BrainReply로 돌려준다(일반 대화면 None).

        스크린샷 바이너리는 넘기지 않고, skydive.py가 저장한 메타텍스트(해상도·배율·경로)만 답변으로 쓴다.
        """
        handler = self._skydive_handler
        if handler is None:
            return None
        try:
            res = handler(user_text)
        except Exception as exc:
            return BrainReply(
                text=f"PC 제어 처리 중 문제가 생겼어요: {exc}",
                provider="skydive",
                model="error",
                routing_reason="skydive_error",
            )
        if res is None:
            return None
        text = str(getattr(res, "text", res) or "").strip()
        if not text:
            return None
        kind = str(getattr(res, "kind", "skydive") or "skydive")
        self.memory.append("user", user_text)
        self.memory.append("assistant", text)
        self.memory.maybe_summarize()
        return BrainReply(
            text=text,
            provider="skydive",
            model=kind,
            estimated_cost_usd=0.0,
            used_fallback=False,
            escalated=False,
            routing_reason="skydive",
        )

    def _try_instant(self, user_text: str) -> BrainReply | None:
        """v1.3.0: 짧은 시각·날짜·시스템 상태·모델 질문이면 LLM 없이 즉답한다(실패 시 None → LLM 폴백)."""
        router = self._instant_router
        if router is None:
            return None
        try:
            ans = router.route(user_text)
        except Exception as exc:  # noqa: BLE001 - 즉답 경로 오류는 LLM으로 폴백
            logger.warning("[즉답] 라우터 오류 → 일반 LLM 흐름으로 폴백: %s", exc)
            return None
        if ans is None:
            return None
        text = str(getattr(ans, "text", ans) or "").strip()
        if not text:
            return None
        intent = str(getattr(ans, "intent", "instant") or "instant")
        self.memory.append("user", user_text)
        self.memory.append("assistant", text)
        self.memory.maybe_summarize()
        return BrainReply(
            text=text,
            provider="instant",
            model=intent,
            estimated_cost_usd=0.0,
            used_fallback=False,
            escalated=False,
            routing_reason=f"instant:{intent}",
        )

    # --- v1.6.0 LLM tool-call 루프 --------------------------------------
    def _tool_loop_cfg(self) -> dict[str, Any]:
        tl = self.cfg.get("tool_loop") if isinstance(self.cfg, dict) else None
        return dict(tl) if isinstance(tl, dict) else {}

    def _tool_loop_enabled(self) -> bool:
        return bool(self._tool_loop_cfg().get("enabled", True))

    def _max_tool_rounds(self) -> int:
        from aki_agent.tool_loop import DEFAULT_MAX_TOOL_ROUNDS, clamp_max_tool_rounds

        return clamp_max_tool_rounds(self._tool_loop_cfg().get("max_tool_rounds", DEFAULT_MAX_TOOL_ROUNDS))

    def _build_tool_loop_client(self) -> Any | None:
        """테스트 주입 클라이언트가 있으면 그것을, 없으면 설정 provider(Ollama 기본/외부 API)로 만든다."""
        if self._tool_loop_client is not None:
            return self._tool_loop_client
        provider = str(self._tool_loop_cfg().get("provider", "ollama") or "ollama").strip().lower()
        if provider in ("fallback_api", "api", "gemini", "openai"):
            fb = self._fallback_cfg()
            if not bool(fb.get("enabled", False)):
                return None
            can, why = self._api_precheck(fb)
            if not can:
                logger.info("[도구 루프] 외부 API 사용 불가(%s) → 일반 채팅 흐름으로", why)
                return None
            from aki_agent.tool_loop import OpenAICompatibleToolClient

            return OpenAICompatibleToolClient(
                fb,
                http_post=self._http_post,
                cost_check=self.cost_tracker.can_spend,
                cost_record=self.cost_tracker.record,
            )
        from aki_agent.tool_loop import OllamaToolClient

        return OllamaToolClient(self.cfg, http_post=self._http_post)

    def _try_tool_loop(
        self,
        messages: list[dict[str, Any]],
        *,
        origin: dict[str, Any] | None = None,
        cancel_token: Any | None = None,
    ) -> BrainReply | None:
        """v1.6.0: LLM이 스스로 도구를 호출하는 멀티턴 루프. 미지원·오류·타임아웃은 None(→ 일반 채팅 폴백).

        v1.17.0: 폴백한 이유를 `self._last_tool_loop_error`에 짧게 남겨 응답 메타로 노출한다(조용히 삼키지 않음).
        """
        self._last_tool_loop_error = ""
        if not self._tool_loop_enabled():
            return None
        registry = self._tool_registry
        if registry is None:
            return None
        try:
            if not registry.names(include_disabled=False):
                return None
        except Exception:  # noqa: BLE001 - 레지스트리 문제는 대화를 막지 않는다
            return None
        client = self._build_tool_loop_client()
        if client is None:
            return None
        from aki_agent.tool_loop import ToolLoopError, ToolLoopUnsupported, run_tool_loop

        try:
            outcome = run_tool_loop(
                messages,
                registry,
                client,
                approval_queue=self._approval_queue,
                max_rounds=self._max_tool_rounds(),
                origin=origin,
                cancel_token=cancel_token,
            )
        except OperationCancelled:
            raise
        except ToolLoopUnsupported as exc:
            logger.info("[도구 루프] tool-call 미지원 → 일반 채팅으로 폴백: %s", exc)
            self._last_tool_loop_error = "모델이 도구 호출을 지원하지 않아 일반 대화로 답했어요."
            return None
        except ToolLoopError as exc:
            logger.warning("[도구 루프] 호출 오류 → 일반 채팅으로 폴백: %s", exc)
            self._last_tool_loop_error = f"도구 호출 단계 오류로 일반 대화로 답했어요 ({type(exc).__name__}: {str(exc)[:120]})"
            return None
        except Exception as exc:  # noqa: BLE001 - 도구 루프 오류로 대화가 죽지 않는다
            logger.warning("[도구 루프] 예기치 않은 오류 → 일반 채팅으로 폴백: %s", exc)
            self._last_tool_loop_error = f"도구 호출 단계 오류로 일반 대화로 답했어요 ({type(exc).__name__}: {str(exc)[:120]})"
            return None
        text = str(outcome.text or "").strip()
        if outcome.status == "no_tools" or not text:
            return None
        model = str(getattr(client, "model_name", "") or outcome.model or "")
        return BrainReply(
            text=text,
            provider="tool_loop",
            model=model or outcome.provider,
            estimated_cost_usd=float(outcome.estimated_cost_usd or 0.0),
            used_fallback=False,
            escalated=False,
            routing_reason=f"tool_loop:{outcome.status}",
            approval_required=bool(outcome.approval_required),
            approval_id=str(outcome.approval_id or ""),
            tool_calls=list(outcome.tool_calls or []),
            cancelled=bool(getattr(outcome, "cancelled", False)),
        )

    def chat(self, user_text: str, *, origin: dict[str, Any] | None = None) -> BrainReply:
        """일반 대화 진입점. v1.17.0: 취소 토큰이 켜지면 진행 중인 대기를 끊고 취소 안내를 돌려준다."""
        token = current_token()
        try:
            return self._chat_inner(user_text, origin=origin, token=token)
        except OperationCancelled as exc:
            return BrainReply(
                text=exc.korean_message(),
                provider="cancelled",
                model="",
                used_fallback=False,
                escalated=False,
                routing_reason=f"cancelled:{exc.reason or CANCEL_REASON_EMERGENCY}",
                cancelled=True,
            )

    def _chat_inner(
        self,
        user_text: str,
        *,
        origin: dict[str, Any] | None = None,
        token: Any | None = None,
    ) -> BrainReply:
        if token is not None:
            token.raise_if_cancelled()
        sky = self._try_skydive(user_text)
        if sky is not None:
            return sky
        instant = self._try_instant(user_text)
        if instant is not None:
            return instant
        messages = self._build_messages(user_text)
        tool_reply = self._try_tool_loop(messages, origin=origin, cancel_token=token)
        if tool_reply is not None:
            self.memory.append("user", user_text)
            self.memory.append("assistant", tool_reply.text)
            self.memory.maybe_summarize()
            return tool_reply
        tool_loop_error = str(getattr(self, "_last_tool_loop_error", "") or "")
        if token is not None:
            token.raise_if_cancelled()
        fb = self._fallback_cfg()
        fb_enabled = bool(fb.get("enabled", False))
        sensitive = self._messages_contain_sensitive(messages)
        is_complex, complex_reason = self.is_complex_request(user_text)

        reply: BrainReply | None = None

        if is_complex and fb_enabled and not sensitive:
            can, why = self._api_precheck(fb)
            if can:
                _, _, est_cost = self._estimate_api_cost(messages, fb)
                if self.cost_tracker.can_spend(est_cost):
                    try:
                        reply = self._call_fallback_api(
                            messages, escalated=True, reason=f"escalated:{complex_reason}"
                        )
                    except Exception as api_exc:
                        logger.warning(
                            "[하이브리드] 외부 API 에스컬레이션 실패 → 로컬 Ollama로 폴백합니다: %s",
                            api_exc,
                        )
                        try:
                            reply = self._call_ollama(messages)
                            reply.used_fallback = True
                            reply.routing_reason = f"api_failed_local_fallback:{complex_reason}"
                        except Exception as ollama_exc:
                            raise BrainError(
                                f"외부 API와 로컬 Ollama 모두 응답하지 못했어요. 외부 API: {api_exc} / Ollama: {ollama_exc}"
                            ) from ollama_exc
                else:
                    logger.info("[하이브리드] 일일 비용 상한 초과 → 로컬 Ollama 유지")
                    reply = self._call_local_with_fallback(
                        messages, allow_api_fallback=False, sensitive=sensitive, api_reason=""
                    )
                    reply.routing_reason = f"complex_but_cost_limit:{complex_reason}"
            else:
                logger.info("[하이브리드] 외부 API 사용 불가(%s) → 로컬 Ollama 유지", why)
                reply = self._call_local_with_fallback(
                    messages, allow_api_fallback=False, sensitive=sensitive, api_reason=""
                )
                reply.routing_reason = f"complex_but_{why}:{complex_reason}"
        elif is_complex and sensitive:
            logger.warning("[보안] 민감 정보 패턴 감지 → 외부 API 에스컬레이션 차단, 로컬 Ollama 유지")
            reply = self._call_local_with_fallback(
                messages, allow_api_fallback=False, sensitive=True, api_reason=""
            )
            reply.routing_reason = "sensitive_guard_local"
        else:
            # 평소(단순) 요청: 로컬 우선, 로컬 실패 시에만(키·상한·민감가드 통과 시) API 폴백
            reply = self._call_local_with_fallback(
                messages,
                allow_api_fallback=True,
                sensitive=sensitive,
                api_reason="ollama_failed",
            )

        reply.tool_loop_error = tool_loop_error
        self.memory.append("user", user_text)
        self.memory.append("assistant", reply.text)
        self.memory.maybe_summarize()
        return reply

    def chat_safe(self, user_text: str) -> BrainReply:
        """예외로 프로세스가 죽지 않도록 친절한 한국어 안내 BrainReply로 감싸 반환한다."""
        try:
            return self.chat(user_text)
        except BrainError as exc:
            return BrainReply(
                text=str(exc),
                provider="error_notice",
                model="",
                used_fallback=True,
                routing_reason="brain_error",
            )
        except Exception as exc:
            logger.exception("[두뇌] 예기치 않은 오류")
            return BrainReply(
                text=f"대화 처리 중 예기치 않은 오류가 발생했어요: {exc}",
                provider="error_notice",
                model="",
                used_fallback=True,
                routing_reason="unexpected_error",
            )

    def complete_messages(
        self,
        messages: list[dict[str, str]],
        *,
        prefer_api: bool = True,
        reason_prefix: str = "agent_loop",
    ) -> BrainReply:
        """멀티스텝 계획 등 구조화 호출용: 대화 메모리를 오염시키지 않고 LLM 1회를 실행한다.

        `prefer_api=True`이면 Gemini 등 설정된 외부 API를 우선 호출하고,
        503·할당량 초과(429)·네트워크/타임아웃·비용 상한·API 키 누락 시
        로컬 Ollama로 자동 폴백한다. 민감 정보 패턴이 감지되면 외부 API로 전송하지 않고
        로컬 Ollama를 사용한다.
        """
        fb = self._fallback_cfg()
        fb_enabled = bool(fb.get("enabled", False))
        sensitive = self._messages_contain_sensitive(messages)

        if prefer_api and fb_enabled and not sensitive:
            can, why = self._api_precheck(fb)
            if can:
                _, _, est_cost = self._estimate_api_cost(messages, fb)
                if self.cost_tracker.can_spend(est_cost):
                    try:
                        return self._call_fallback_api(
                            messages,
                            escalated=True,
                            reason=f"{reason_prefix}:gemini",
                        )
                    except Exception as api_exc:
                        logger.warning(
                            "[에이전트 루프] 외부 API 호출 실패 → 로컬 Ollama로 자동 폴백합니다: %s",
                            api_exc,
                        )
                        try:
                            reply = self._call_ollama(messages)
                            reply.used_fallback = True
                            reply.routing_reason = f"{reason_prefix}:api_failed_ollama_fallback"
                            return reply
                        except Exception as ollama_exc:
                            raise BrainError(
                                f"외부 API와 로컬 Ollama 모두 응답하지 못했어요. "
                                f"외부 API: {api_exc} / Ollama: {ollama_exc}"
                            ) from ollama_exc
                logger.info("[에이전트 루프] 일일 API 비용 상한 초과 → 로컬 Ollama 폴백")
                reply = self._call_ollama(messages)
                reply.used_fallback = True
                reply.routing_reason = f"{reason_prefix}:cost_limit_ollama_fallback"
                return reply
            logger.info("[에이전트 루프] 외부 API 사용 불가(%s) → 로컬 Ollama 사용", why)
            reply = self._call_ollama(messages)
            reply.used_fallback = True
            reply.routing_reason = f"{reason_prefix}:api_unavailable_ollama_fallback({why})"
            return reply

        if prefer_api and sensitive:
            logger.warning("[보안] 에이전트 루프 프롬프트에서 민감 정보 감지 → 외부 API 차단, 로컬 Ollama 유지")
            reply = self._call_ollama(messages)
            reply.used_fallback = False
            reply.routing_reason = f"{reason_prefix}:sensitive_guard_local"
            return reply

        reply = self._call_ollama(messages)
        reply.routing_reason = f"{reason_prefix}:local"
        return reply

