"""aki-agent v0.9.0 원격 자유 작업(agent.task / inbox/*.md) 처리 모듈.

무엇
- Google Drive 동기화 우체통(`04_원격-작업-요청/inbox`)에 올라온 자유 형식 요청을
  아키의 하이브리드 두뇌(`brain.py`: 로컬 Ollama qwen2.5:7b 우선 + Gemini API 선택 에스컬레이션,
  API 503/쿼터 초과 시 로컬 Ollama 자동 폴백)로 처리한다.
- PC/UI 조작 의도가 있는 요청은 `brain.py`가 기존 `skydive.py`(SkydiveBridge)로 넘기며,
  민감 키워드(결제·송금·비밀번호·로그인·삭제·구매 등)는 기존 승인 큐(`approval.py`)를 그대로 거친다.
- 결과는 구조화 JSON과 사람이 읽는 Markdown으로 만들어 `results/`에 기록한다.

지원 입력
1) JSON(`inbox/*.json`):
   - `{"request_id": "...", "action": "agent.task", "payload": {"prompt": "...", "title": "..."}}`
   - 또는 action 없이 최상위/`payload`에 `prompt`만 있어도 `agent.task`로 인식한다.
   - `payload` 대신 README 규격의 `params`도 그대로 받는다(기존 6종 액션 포함).
2) Markdown(`inbox/*.md`):
   - 상단/헤더 줄에 `담당: 아키` 또는 `target: aki` (frontmatter `---` 포함)가 있으면 가져간다.
   - `담당: 제미나이` 처럼 다른 담당이 적힌 파일과 담당 표기가 없는 파일은 건드리지 않고 그대로 둔다.
   - `request_id`가 없으면 파일 내용 해시로 결정적 ID를 만들어 재시작·재동기화에도 중복 실행을 막는다.

보안 원칙
- 임의 셸/결제/영구 삭제/비밀번호·토큰·민감 파일 열람 요청은 JobWatcher의 검증 단계에서 failed/로 거부된다.
- 결과 파일·로그에 API 키·토큰·비밀번호 같은 민감 패턴이 섞이지 않도록 `redact_sensitive_text()`로 가린다.
- 파일 내용을 외부 API로 자동 전송하지 않는다(민감 패턴이 대화에 있으면 brain.py가 외부 API를 차단).
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from aki_agent.brain import SENSITIVE_PATTERNS
from aki_agent.skydive import build_skydive_handler

logger = logging.getLogger("aki_agent.remote_task")

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
DEFAULT_MAX_PROMPT_CHARS = 8000
REDACTED = "[REDACTED]"

# 자유 작업 payload에서 요청 본문으로 인정하는 키(우선순위 순).
PROMPT_KEYS: tuple[str, ...] = ("prompt", "text", "task", "message", "request", "question", "내용", "요청")
TITLE_KEYS: tuple[str, ...] = ("title", "subject", "제목")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def redact_sensitive_text(text: Any) -> str:
    """API 키·토큰·비밀번호·주민번호/카드번호 모양을 결과·로그에 남기기 전에 가린다."""
    out = str(text or "")
    if not out:
        return out
    for _name, pattern in SENSITIVE_PATTERNS:
        try:
            out = pattern.sub(REDACTED, out)
        except Exception:
            continue
    return out


def redact_sensitive_obj(obj: Any) -> Any:
    """딕셔너리/리스트 안의 모든 문자열에 redact_sensitive_text를 재귀 적용한다."""
    if isinstance(obj, str):
        return redact_sensitive_text(obj)
    if isinstance(obj, dict):
        return {str(k): redact_sensitive_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_sensitive_obj(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# Markdown 우체통 파서
# ---------------------------------------------------------------------------

_META_KEYS: dict[str, str] = {
    "담당": "assignee",
    "담당자": "assignee",
    "대상": "assignee",
    "할당": "assignee",
    "target": "assignee",
    "assignee": "assignee",
    "to": "assignee",
    "agent": "assignee",
    "request_id": "request_id",
    "requestid": "request_id",
    "id": "request_id",
    "요청id": "request_id",
    "요청아이디": "request_id",
    "요청번호": "request_id",
    "title": "title",
    "제목": "title",
    "subject": "title",
    "from": "from",
    "보낸이": "from",
    "작성자": "from",
    "created_at": "created_at",
    "created": "created_at",
    "생성시각": "created_at",
    "priority": "priority",
    "우선순위": "priority",
    "action": "action",
    "작업": "action",
}


def _norm_meta_key(key: str) -> str:
    return re.sub(r"[\s_]+", "", str(key or "").strip().lower())


_META_KEYS_NORM: dict[str, str] = {_norm_meta_key(k): v for k, v in _META_KEYS.items()}
_META_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\*\*|__)?\s*(?P<key>[^:：]{1,30}?)\s*(?:\*\*|__)?\s*[:：]\s*(?P<val>.*?)\s*$"
)
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*#*\s*$")
_AKI_WORD_RE = re.compile(r"(?<![a-z0-9])aki(?![a-z0-9])")


def _parse_meta_line(line: str) -> tuple[str, str] | None:
    m = _META_LINE_RE.match(line)
    if not m:
        return None
    key = _META_KEYS_NORM.get(_norm_meta_key(m.group("key")))
    if not key:
        return None
    val = m.group("val").strip().strip("*").strip().strip("\"'`").strip()
    return key, val


def assignee_is_aki(value: str) -> bool:
    """담당 표기 값이 아키를 가리키는지 판별한다(`담당: 아키`, `target: aki`, `@aki`, `아키(메타 뮤즈)` 등)."""
    raw = str(value or "").strip().lower()
    if not raw:
        return False
    tokens = [t.strip() for t in re.split(r"[,/|&+;]", raw) if t.strip()]
    for token in tokens:
        # 괄호/대괄호 안 부연은 제외하고 본체만 본다. 예: "아키(메타 뮤즈)" -> "아키"
        primary = re.split(r"[(\[]", token, maxsplit=1)[0].strip().strip(" .@'\"`")
        if "아키" in primary:
            return True
        if _AKI_WORD_RE.search(primary):
            return True
    return False


def derive_markdown_request_id(text: str, filename: str = "") -> str:
    """헤더에 request_id가 없을 때 내용 해시 기반의 결정적 ID를 만든다(재시작·재동기화에도 중복 실행 방지).

    해시는 파일 이름이 아니라 내용만으로 계산하므로, 드라이브가 파일을 복제·개명해도 같은 내용이면
    같은 request_id가 되어 재실행되지 않는다.
    """
    digest = hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:16]
    rid = f"md-{digest}"
    return rid[:128]


def parse_markdown_mailbox(text: str, filename: str = "") -> dict[str, Any] | None:
    """Markdown 우체통 파일을 해석한다.

    반환: `{"target": "aki", "request_id": ..., "title": ..., "prompt": ..., "meta": {...}}`
    담당이 아키가 아니거나 담당 표기가 없으면 None을 돌려준다(파일을 건드리지 않기 위함).
    """
    normalized = str(text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    meta: dict[str, str] = {}
    header_idx: set[int] = set()
    title = ""
    idx = 0
    total = len(lines)

    # 1) 선택적 YAML frontmatter (--- ... ---)
    first_nonblank = 0
    while first_nonblank < total and not lines[first_nonblank].strip():
        first_nonblank += 1
    if first_nonblank < total and lines[first_nonblank].strip() == "---":
        close = -1
        for j in range(first_nonblank + 1, min(total, first_nonblank + 60)):
            if lines[j].strip() == "---":
                close = j
                break
        if close != -1:
            for j in range(first_nonblank, close + 1):
                header_idx.add(j)
                if j == first_nonblank or j == close:
                    continue
                parsed = _parse_meta_line(lines[j])
                if parsed is not None:
                    meta.setdefault(parsed[0], parsed[1])
            idx = close + 1

    # 2) frontmatter 뒤(또는 파일 시작)의 헤더 영역: 제목/메타 줄이 이어지는 동안만 읽는다.
    while idx < total:
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped:
            # 본문 전 빈 줄만 헤더 영역으로 제거한다. 본문이 이미 시작된 뒤의 빈 줄은 유지.
            if title or meta:
                header_idx.add(idx)
                idx += 1
                continue
            idx += 1
            continue
        h1 = _H1_RE.match(raw_line)
        if h1 and not title and not meta:
            title = h1.group(1).strip()
            header_idx.add(idx)
            idx += 1
            continue
        parsed = _parse_meta_line(raw_line)
        if parsed is not None:
            meta.setdefault(parsed[0], parsed[1])
            header_idx.add(idx)
            idx += 1
            continue
        # 메타 줄이 연속으로 나온 뒤의 H1 제목도 허용
        if h1 and not title:
            title = h1.group(1).strip()
            header_idx.add(idx)
            idx += 1
            continue
        break

    assignee_raw = meta.get("assignee", "")
    if not assignee_is_aki(assignee_raw):
        return None

    body_lines = [ln for i, ln in enumerate(lines) if i not in header_idx]
    prompt = "\n".join(body_lines).strip()
    if not title:
        title = meta.get("title", "").strip()
    if not title:
        for ln in prompt.splitlines():
            s = ln.strip().lstrip("#-*• ").strip()
            if s:
                title = s[:80]
                break
    if not title:
        title = Path(filename).stem if filename else "원격 작업"

    rid = meta.get("request_id", "").strip()
    if not rid or not REQUEST_ID_RE.match(rid):
        rid = derive_markdown_request_id(normalized, filename)

    return {
        "target": "aki",
        "request_id": rid,
        "title": title[:120],
        "prompt": prompt,
        "meta": meta,
    }


def build_markdown_job_dict(parsed: dict[str, Any], filename: str = "") -> dict[str, Any]:
    """parse_markdown_mailbox 결과를 JobWatcher가 처리할 작업 딕셔너리로 변환한다."""
    return {
        "request_id": str(parsed.get("request_id") or ""),
        "action": "agent.task",
        "payload": {
            "prompt": str(parsed.get("prompt") or ""),
            "title": str(parsed.get("title") or ""),
            "mailbox": "markdown",
            "source_file": filename,
        },
    }


# ---------------------------------------------------------------------------
# JSON 자유 작업 정규화
# ---------------------------------------------------------------------------

def looks_like_free_form_job(raw_job: dict[str, Any], payload: dict[str, Any]) -> bool:
    """action이 비어 있는 JSON이 자유 형식 프롬프트 작업인지 판별한다."""
    for key in ("prompt", "message", "question"):
        if isinstance(raw_job.get(key), str) and raw_job.get(key, "").strip():
            return True
        if isinstance(payload.get(key), str) and payload.get(key, "").strip():
            return True
    return False


def normalize_agent_task_payload(raw_job: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """`agent.task` payload를 정규화한다(prompt/title을 payload 안으로 모은다)."""
    out = dict(payload or {})
    prompt = ""
    for key in PROMPT_KEYS:
        val = out.get(key)
        if isinstance(val, str) and val.strip():
            prompt = val
            break
    if not prompt:
        for key in PROMPT_KEYS:
            val = raw_job.get(key)
            if isinstance(val, str) and val.strip():
                prompt = val
                break
    out["prompt"] = prompt

    title = ""
    for key in TITLE_KEYS:
        val = out.get(key)
        if isinstance(val, str) and val.strip():
            title = val.strip()
            break
    if not title:
        for key in TITLE_KEYS:
            val = raw_job.get(key)
            if isinstance(val, str) and val.strip():
                title = val.strip()
                break
    if title:
        out["title"] = title
    return out


# ---------------------------------------------------------------------------
# Skydive 호출 기록 래퍼
# ---------------------------------------------------------------------------

class SkydiveCallRecorder:
    """SkydiveBridge.handle_text를 감싸 실제로 수행/승인대기 된 PC 동작을 기록한다."""

    def __init__(self, handler: Callable[[str], Any]) -> None:
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def clear(self) -> None:
        self.calls.clear()

    def __call__(self, text: str) -> Any:
        resp = self._handler(text)
        if resp is not None:
            kind = str(getattr(resp, "kind", "") or "")
            ok = bool(getattr(resp, "ok", True))
            needs = bool(getattr(resp, "needs_approval", False))
            aid = str(getattr(resp, "action_id", "") or "")
            summary = redact_sensitive_text(getattr(resp, "text", "") or "")[:500]
            self.calls.append(
                {
                    "tool": "skydive",
                    "action": kind,
                    "ok": ok,
                    "needs_approval": needs,
                    "approval_action_id": aid,
                    "summary": summary,
                }
            )
        return resp


# ---------------------------------------------------------------------------
# 자유 작업 실행기
# ---------------------------------------------------------------------------

class RemoteTaskRunner:
    """자유 형식 작업 하나를 Brain(하이브리드)로 처리하고 구조화 결과를 돌려준다."""

    def __init__(
        self,
        brain: Any,
        *,
        progress: Any = None,
        max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
    ) -> None:
        self.brain = brain
        self.progress = progress
        try:
            self.max_prompt_chars = max(100, int(max_prompt_chars or DEFAULT_MAX_PROMPT_CHARS))
        except (TypeError, ValueError):
            self.max_prompt_chars = DEFAULT_MAX_PROMPT_CHARS
        self.skydive_recorder: SkydiveCallRecorder | None = None
        handler = getattr(brain, "_skydive_handler", None)
        if callable(handler) and not isinstance(handler, SkydiveCallRecorder):
            self.skydive_recorder = SkydiveCallRecorder(handler)
            try:
                brain._skydive_handler = self.skydive_recorder
            except Exception:
                self.skydive_recorder = None
        elif isinstance(handler, SkydiveCallRecorder):
            self.skydive_recorder = handler

    @classmethod
    def from_config(
        cls,
        cfg: Any,
        *,
        progress: Any = None,
        http_post: Callable[..., Any] | None = None,
        now_provider: Callable[[], datetime] | None = None,
    ) -> "RemoteTaskRunner":
        """AgentConfig에서 Brain(+Skydive 브리지)과 실행기를 만든다."""
        from aki_agent.approval import ApprovalQueue
        from aki_agent.brain import Brain, DailyCostTracker, LocalMemory

        brain_cfg = dict(getattr(cfg, "brain", {}) or {})
        memory = LocalMemory(
            memory_dir=cfg.memory_dir,
            max_history=int(brain_cfg.get("max_history_messages", 20)),
            auto_summarize_after=int(brain_cfg.get("auto_summarize_after", 16)),
        )
        fb_limit = float((brain_cfg.get("fallback_api") or {}).get("daily_cost_limit_usd", 0.5))
        cost_tracker = DailyCostTracker(cfg.api_usage_file, fb_limit)
        approvals = ApprovalQueue(cfg.pending_actions_file)
        skydive_handler = build_skydive_handler(
            cfg.raw,
            base_dir=cfg.base_dir,
            approvals=approvals,
            tracker=progress,
        )
        brain = Brain(
            brain_cfg,
            cfg.persona,
            memory,
            cost_tracker,
            http_post=http_post,
            now_provider=now_provider,
            skydive_handler=skydive_handler,
        )
        jobs_cfg = getattr(cfg, "remote_jobs", {}) or {}
        return cls(
            brain,
            progress=progress,
            max_prompt_chars=int(jobs_cfg.get("max_prompt_chars", DEFAULT_MAX_PROMPT_CHARS) or DEFAULT_MAX_PROMPT_CHARS),
        )

    def _base_result(self, request_id: str, title: str, prompt: str, started: str) -> dict[str, Any]:
        return {
            "request_id": request_id,
            "status": "failed",
            "title": title,
            "prompt": redact_sensitive_text(prompt),
            "started_at": started,
            "finished_at": _utc_now(),
            "brain": "",
            "provider": "",
            "model": "",
            "used_fallback": False,
            "escalated": False,
            "routing_reason": "",
            "tool_calls": [],
            "needs_approval": False,
            "approval_action_id": "",
            "response": "",
            "stdout": "",
            "error_code": "",
            "error": "",
        }

    def _fail(
        self,
        base: dict[str, Any],
        error_code: str,
        error: str,
    ) -> dict[str, Any]:
        base["status"] = "failed"
        base["error_code"] = str(error_code or "task_failed")
        base["error"] = redact_sensitive_text(error)
        base["finished_at"] = _utc_now()
        return base

    def run(self, task: dict[str, Any]) -> dict[str, Any]:
        """작업 dict(`request_id`, `prompt`, `title`, `source`)를 실행하고 결과 dict를 반환한다."""
        request_id = str(task.get("request_id") or "").strip()
        title = str(task.get("title") or "").strip()[:120]
        prompt = str(task.get("prompt") or "").strip()
        started = _utc_now()
        base = self._base_result(request_id, title, prompt, started)

        if not prompt:
            return self._fail(base, "empty_prompt", "작업 본문(prompt)이 비어 있습니다. 요청 내용을 적어 주세요.")
        if len(prompt) > self.max_prompt_chars:
            return self._fail(
                base,
                "prompt_too_long",
                f"작업 본문이 너무 깁니다({len(prompt)}자). 최대 {self.max_prompt_chars}자까지 처리할 수 있어요.",
            )

        if self.skydive_recorder is not None:
            self.skydive_recorder.clear()

        try:
            reply = self.brain.chat(prompt)
        except Exception as exc:
            code = "brain_error"
            msg = str(exc) or "두뇌 호출에 실패했습니다."
            brain_cfg = getattr(self.brain, "cfg", {}) or {}
            model = str(brain_cfg.get("ollama_model", "")) if isinstance(brain_cfg, dict) else ""
            base["brain"] = "ollama"
            base["provider"] = "ollama"
            base["model"] = model
            base["routing_reason"] = "brain_error"
            return self._fail(base, code, msg)

        provider = str(getattr(reply, "provider", "") or "")
        model = str(getattr(reply, "model", "") or "")
        text = redact_sensitive_text(getattr(reply, "text", "") or "")
        used_fallback = bool(getattr(reply, "used_fallback", False))
        escalated = bool(getattr(reply, "escalated", False))
        routing_reason = str(getattr(reply, "routing_reason", "") or "")

        # 처리 주체 라벨: brief가 요구하는 ollama / gemini_fallback 표기로 매핑
        if provider == "fallback_api":
            brain_label = "gemini_fallback"
        elif provider:
            brain_label = provider
        else:
            brain_label = "unknown"

        tool_calls: list[dict[str, Any]] = []
        if self.skydive_recorder is not None:
            tool_calls = list(self.skydive_recorder.calls)
        if provider == "skydive" and not tool_calls:
            tool_calls = [{"tool": "skydive", "action": model or "pc", "ok": True, "needs_approval": False}]

        needs_approval = any(bool(call.get("needs_approval")) for call in tool_calls)
        approval_action_id = ""
        for call in tool_calls:
            if call.get("approval_action_id"):
                approval_action_id = str(call.get("approval_action_id"))
                break
        failed_call = next((call for call in tool_calls if call.get("ok") is False), None)

        base.update(
            {
                "brain": brain_label,
                "provider": provider,
                "model": model,
                "used_fallback": used_fallback,
                "escalated": escalated,
                "routing_reason": routing_reason,
                "tool_calls": tool_calls,
                "needs_approval": needs_approval,
                "approval_action_id": approval_action_id,
                "response": text,
                "stdout": text,
                "finished_at": _utc_now(),
            }
        )

        if provider == "error_notice":
            return self._fail(base, "brain_error", text or "두뇌 호출에 실패했습니다.")
        if failed_call is not None:
            err = str(failed_call.get("summary") or text or "PC 작업에 실패했습니다.")
            base["status"] = "failed"
            base["error_code"] = "skydive_failed"
            base["error"] = redact_sensitive_text(err)
            return base

        base["status"] = "ok"
        base["error_code"] = ""
        base["error"] = ""
        return base


def render_result_markdown(doc: dict[str, Any]) -> str:
    """결과 JSON 문서를 사람이 읽는 Markdown으로 렌더링한다."""
    status = str(doc.get("status") or "failed")
    status_label = "ok (성공)" if status == "ok" else "failed (실패)"
    lines: list[str] = [
        f"# 아키 원격 작업 결과 — {doc.get('request_id', '')}",
        "",
        f"- **상태**: {status_label}",
        f"- **작업 제목**: {doc.get('title') or '(제목 없음)'}",
        f"- **시작**: {doc.get('started_at', '')}",
        f"- **종료**: {doc.get('finished_at', '')}",
        f"- **처리 뇌**: {doc.get('brain') or '(없음)'}"
        + (f" (provider={doc.get('provider')}, model={doc.get('model')})" if doc.get("provider") else ""),
        f"- **API 폴백 여부**: used_fallback={bool(doc.get('used_fallback'))}, escalated={bool(doc.get('escalated'))}",
    ]
    if doc.get("routing_reason"):
        lines.append(f"- **라우팅 사유**: {doc.get('routing_reason')}")
    if doc.get("needs_approval"):
        lines.append(f"- **승인 필요**: 예 (승인 ID: {doc.get('approval_action_id') or '(없음)'})")
    if status != "ok":
        lines.append(f"- **오류 코드**: {doc.get('error_code') or '(없음)'}")
        lines.append(f"- **오류**: {doc.get('error') or '(없음)'}")

    lines.extend(["", "## 도구 호출 / 동작", ""])
    tool_calls = doc.get("tool_calls") or []
    if tool_calls:
        for call in tool_calls:
            if isinstance(call, dict):
                name = call.get("tool") or "tool"
                action = call.get("action") or ""
                extra = []
                if "ok" in call:
                    extra.append(f"ok={call.get('ok')}")
                if call.get("needs_approval"):
                    extra.append("승인 필요")
                if call.get("approval_action_id"):
                    extra.append(f"승인 ID={call.get('approval_action_id')}")
                extra_text = f" ({', '.join(extra)})" if extra else ""
                lines.append(f"- {name}: {action}{extra_text}")
                if call.get("summary"):
                    summary = str(call.get("summary")).replace("\n", " ")
                    lines.append(f"  - {summary[:300]}")
            else:
                lines.append(f"- {call}")
    else:
        lines.append("- (도구 호출 없음 — 두뇌 응답만 수행)")

    lines.extend(["", "## 응답", "", str(doc.get("response") or doc.get("stdout") or "(응답 없음)"), ""])
    if doc.get("prompt"):
        lines.extend(["## 요청 원문", "", "```text", str(doc.get("prompt")), "```", ""])
    return "\n".join(lines).rstrip() + "\n"
