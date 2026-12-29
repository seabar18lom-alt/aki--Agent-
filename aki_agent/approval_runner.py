"""aki-agent v1.10.0 — 승인 대기 통합 실행기(`ApprovalRunner`).

역할
- `ApprovalQueue`(`pending_actions.json`)에 쌓인 대기 항목을 **트레이 승인 UI**와 **원격 우체통
  (`approval.list` / `approval.decide`)** 어느 쪽에서 승인·거부하든 한 곳에서 일관되게 처리한다.
- `tool_call`(`shell.exec` / `browser.click` / `browser.type` / `memory.forget` / `reminder.cancel` 등),
  `pilot_action`(Pilot 승인 대기), 그리고 주입된 `extra_handlers`(레거시 작업 종류)까지 디스패치한다.

안전 설계(실패 폐쇄 · 이중 재검증)
1. **승인 전 1차 검사 + 실행 직전 재검사(2차)**: 승인으로 우회할 수 없는 규칙은 아래와 같다.
   - `shell.exec`: `detect_catastrophic()`(format·del /s·rmdir /s·Remove-Item -Recurse -Force·reg delete·
     cipher /w·shutdown·diskpart·bcdedit·mkfs·dd of=/dev 등) 및 `ShellExecutor.validate_exec_command()`
     형식 검사를 승인 전과 실행 시(`ShellExecutor.execute_approved` 내부) 다시 거친다.
   - `browser.type`: `sensitive_match()` 정적 검사(selector·label·placeholder·name·autocomplete 등)를
     승인 전에 하고, 실행 시 `BrowserController.execute_approved`가 민감 필드·실제 DOM 속성
     (`inspect_field`)까지 다시 검사한다. 비밀번호·PIN·CVC·카드·OTP·주민번호·계좌번호·시크릿 필드는
     원격 승인으로라도 항상 차단된다.
2. **거부(`reject`)**: 상태를 `rejected`로 기록하고 실행 호출 0건을 보장한다.
3. **중복 실행 방지**: `pending`이 아닌 항목(이미 `executed`/`rejected`/`failed`/`approved`)에 대한
   승인·거부는 안전하게 거부한다. `ApprovalRunner`는 잠금으로 동시 승인 요청을 직렬화한다.
4. **마스킹·출력 상한**: 목록·결과의 모든 문자열은 `redact_sensitive_text()`로 민감 패턴을 가리고
   길이를 제한한다. `browser.type` 입력값 원문은 목록·결과 어디에도 남기지 않는다.

이 모듈은 표준 라이브러리만 사용한다(무거운 패키지 추가 없음).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from aki_agent.approval import ApprovalError, ApprovalQueue, PendingAction

logger = logging.getLogger("aki_agent.approval_runner")

DECISION_APPROVE = "approve"
DECISION_REJECT = "reject"
VALID_DECISIONS: frozenset[str] = frozenset({DECISION_APPROVE, DECISION_REJECT})

# 목록/결과 문자열 상한
MAX_SUMMARY_CHARS = 300
MAX_DETAIL_CHARS = 300
MAX_REASON_CHARS = 260
MAX_ERROR_CHARS = 300
MAX_RESULT_STR_CHARS = 1200
MAX_RESULT_ITEMS = 20
MAX_RESULT_DEPTH = 4
MAX_RESULT_TEXT_CHARS = 400
MAX_LIST_ITEMS = 50
# v1.16.0: 승인 결과 인박스(stdout/stderr 발췌·요약) 상한
EXCERPT_MAX_CHARS = 4096
APPROVAL_RESULTS_MAX_ITEMS = 20
APPROVAL_RESULTS_FILENAME = "approval_results.json"

# 실행기가 직접 처리하는 kind(도구 이름 또는 action_type)
SHELL_EXEC_KIND = "shell.exec"
BROWSER_CLICK_KIND = "browser.click"
BROWSER_TYPE_KIND = "browser.type"
MEMORY_FORGET_KIND = "memory.forget"
REMINDER_CANCEL_KIND = "reminder.cancel"
PILOT_ACTION_KIND = "pilot_action"
BROWSER_APPROVAL_KINDS: tuple[str, ...] = (BROWSER_CLICK_KIND, BROWSER_TYPE_KIND)
BUILTIN_KINDS: tuple[str, ...] = (
    SHELL_EXEC_KIND,
    BROWSER_CLICK_KIND,
    BROWSER_TYPE_KIND,
    MEMORY_FORGET_KIND,
    REMINDER_CANCEL_KIND,
    PILOT_ACTION_KIND,
)

KIND_LABELS_KO: dict[str, str] = {
    SHELL_EXEC_KIND: "셸 명령 실행",
    BROWSER_CLICK_KIND: "브라우저 클릭",
    BROWSER_TYPE_KIND: "브라우저 입력",
    MEMORY_FORGET_KIND: "기억 삭제",
    REMINDER_CANCEL_KIND: "리마인더 취소",
    PILOT_ACTION_KIND: "화면 제어(파일럿)",
    "skydive_control": "PC 조작",
    "cmd_execute": "명령 실행",
    "file_overwrite": "파일 덮어쓰기",
    "file_delete": "파일 삭제",
    "youtube_upload": "유튜브 업로드",
    "youtube_reply_comment": "유튜브 댓글 답글",
}


class ApprovalRunnerError(RuntimeError):
    """승인 실행기 오류(설정·연결 누락 등)."""

    def __init__(self, message: str, code: str = "runner_error") -> None:
        super().__init__(message)
        self.error_code = str(code or "runner_error")


class _Blocked(Exception):
    """안전 재검사 차단(실행 전)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = str(code or "blocked")
        self.message = str(message or "안전 정책상 차단했습니다.")


# --------------------------------------------------------------------------- 유틸(마스킹·상한)


def mask_sensitive_text(value: Any, limit: int = 400) -> str:
    """민감 패턴을 가리고 한 줄로 다듬은 뒤 길이를 제한한다."""
    text = str(value if value is not None else "")
    if not text:
        return ""
    try:
        from aki_agent.remote_task import redact_sensitive_text

        text = redact_sensitive_text(text)
    except Exception:  # noqa: BLE001 - 마스킹 모듈 로드 실패 시에도 원문을 그대로 내보내지 않는다
        text = "[민감정보 마스킹 불가]"
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = " ".join(part.strip() for part in text.split("\n") if part.strip())
    if limit and len(text) > limit:
        text = text[: max(0, limit - 1)] + "…"
    return text


def _mask_obj(obj: Any, *, depth: int = 0, max_str: int = MAX_RESULT_STR_CHARS, max_items: int = MAX_RESULT_ITEMS) -> Any:
    """딕셔너리/리스트를 재귀 순회하며 민감 패턴 마스킹 + 문자열·개수 상한을 적용한다."""
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        masked = mask_sensitive_text(obj, limit=max_str + 1)
        if len(masked) > max_str:
            masked = masked[: max(0, max_str - 1)] + "…"
        return masked
    if depth >= MAX_RESULT_DEPTH:
        return mask_sensitive_text(obj, limit=200)
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for idx, (k, v) in enumerate(obj.items()):
            if idx >= max_items:
                out["_truncated"] = True
                break
            key = mask_sensitive_text(k, limit=80) or "key"
            out[key] = _mask_obj(v, depth=depth + 1, max_str=max_str, max_items=max_items)
        return out
    if isinstance(obj, (list, tuple, set)):
        items = list(obj)
        out_list = [_mask_obj(v, depth=depth + 1, max_str=max_str, max_items=max_items) for v in items[:max_items]]
        if len(items) > max_items:
            out_list.append("…(이하 생략)")
        return out_list
    return mask_sensitive_text(obj, limit=max_str)


def _payload_of(action: PendingAction) -> dict[str, Any]:
    payload = getattr(action, "payload", None)
    return dict(payload) if isinstance(payload, Mapping) else {}


def _origin_from_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """승인 대기 payload의 `origin`(요청 출처)을 정리해 돌려준다(없으면 빈 dict)."""
    raw = payload.get("origin") if isinstance(payload, Mapping) else None
    if not isinstance(raw, Mapping):
        return {}
    try:
        from aki_agent.tool_registry import sanitize_origin

        return sanitize_origin(raw)
    except Exception:  # noqa: BLE001
        return {}


def _args_of(payload: Mapping[str, Any]) -> dict[str, Any]:
    """`tool_call` payload의 `args`를 꺼낸다. args가 없으면 payload 자체를 인자로 본다(관대한 호환)."""
    args = payload.get("args")
    if isinstance(args, Mapping):
        return dict(args)
    return {k: v for k, v in payload.items() if k not in ("tool", "risk_level", "reason", "matched_rule")}


def resolve_action_kind(action: PendingAction) -> str:
    """승인 항목의 kind를 돌려준다(`tool_call`이면 실제 도구 이름)."""
    action_type = str(getattr(action, "action_type", "") or "").strip()
    payload = _payload_of(action)
    if action_type == "tool_call":
        tool = str(payload.get("tool") or "").strip()
        return tool or "tool_call"
    return action_type or "unknown"


def kind_label_ko(kind: str) -> str:
    k = str(kind or "").strip()
    return KIND_LABELS_KO.get(k, k or "알 수 없음")


def describe_action_detail(action: PendingAction) -> str:
    """승인 항목의 실행 대상/명령 요약(민감값 마스킹, `browser.type` 입력 원문은 숨김)."""
    kind = resolve_action_kind(action)
    payload = _payload_of(action)
    args = _args_of(payload)

    if kind == SHELL_EXEC_KIND:
        return mask_sensitive_text(args.get("command", ""), MAX_DETAIL_CHARS)
    if kind == BROWSER_CLICK_KIND:
        return mask_sensitive_text(f"선택자: {args.get('selector', '')}", MAX_DETAIL_CHARS)
    if kind == BROWSER_TYPE_KIND:
        sel = mask_sensitive_text(args.get("selector", ""), 160)
        text_val = args.get("text", "")
        length = len(str(text_val)) if text_val is not None else 0
        return mask_sensitive_text(f"선택자: {sel} · 입력 텍스트 {length}자(내용 숨김)", MAX_DETAIL_CHARS)
    if kind == MEMORY_FORGET_KIND:
        mid = args.get("memory_id")
        query = args.get("query", "")
        parts: list[str] = []
        if mid not in (None, ""):
            parts.append(f"memory_id={mid}")
        if query not in (None, ""):
            parts.append(f"검색어: {mask_sensitive_text(query, 120)}")
        return mask_sensitive_text(" · ".join(parts) or "(대상 미지정)", MAX_DETAIL_CHARS)
    if kind == REMINDER_CANCEL_KIND:
        return f"reminder_id={args.get('reminder_id')}"
    if kind == PILOT_ACTION_KIND:
        cmd = payload.get("command") if isinstance(payload.get("command"), Mapping) else {}
        target = str(payload.get("target") or "").strip()
        act = str(cmd.get("action") or "").strip()
        parts = [p for p in (act, target) if p]
        return mask_sensitive_text(" · ".join(parts) or "(파일럿 명령)", MAX_DETAIL_CHARS)
    if kind == "browser.open":
        return mask_sensitive_text(args.get("url", ""), MAX_DETAIL_CHARS)
    # 레거시 action_type: payload에서 대표 문자열을 추린다
    for key in ("command", "cmd", "path", "target", "request", "title"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return mask_sensitive_text(val, MAX_DETAIL_CHARS)
    return ""


def describe_action_reason(action: PendingAction) -> str:
    """승인 항목의 위험 사유(있으면 payload의 reason/matched_rule, 없으면 종류별 기본 문구)."""
    kind = resolve_action_kind(action)
    payload = _payload_of(action)
    reason = str(payload.get("reason") or "").strip()
    rule = str(payload.get("matched_rule") or "").strip()
    if reason and rule and rule not in reason:
        return mask_sensitive_text(f"{reason} (규칙: {rule})", MAX_REASON_CHARS)
    if reason:
        return mask_sensitive_text(reason, MAX_REASON_CHARS)
    if rule:
        return mask_sensitive_text(f"위험 규칙({rule})에 해당해 승인이 필요합니다.", MAX_REASON_CHARS)
    defaults = {
        SHELL_EXEC_KIND: "셸 명령 실행은 고위험 작업이라 사용자 승인이 필요합니다.",
        BROWSER_CLICK_KIND: "브라우저 화면 클릭은 페이지 상태를 바꿀 수 있어 승인이 필요합니다.",
        BROWSER_TYPE_KIND: "브라우저 입력은 페이지 상태를 바꿀 수 있어 승인이 필요합니다.",
        MEMORY_FORGET_KIND: "저장된 기억 삭제는 되돌리기 어려워 승인이 필요합니다.",
        REMINDER_CANCEL_KIND: "예약된 리마인더 취소는 되돌리기 어려워 승인이 필요합니다.",
        PILOT_ACTION_KIND: "위험 버튼·단축키 등 화면 제어는 사용자 승인이 필요합니다.",
    }
    return defaults.get(kind, "사용자 승인이 필요한 작업입니다.")


def approval_item_summary(action: PendingAction) -> dict[str, Any]:
    """승인 대기 항목 1건을 UI·원격 목록용으로 정리한다(민감값 마스킹)."""
    kind = resolve_action_kind(action)
    payload = _payload_of(action)
    return {
        "action_id": str(getattr(action, "action_id", "") or ""),
        "kind": kind,
        "kind_label": kind_label_ko(kind),
        "action_type": str(getattr(action, "action_type", "") or ""),
        "summary": mask_sensitive_text(getattr(action, "summary", ""), MAX_SUMMARY_CHARS),
        "detail": describe_action_detail(action),
        "reason": describe_action_reason(action),
        "risk_level": str(payload.get("risk_level") or "high_risk")[:32],
        "created_at": str(getattr(action, "created_at", "") or ""),
        "status": str(getattr(action, "status", "") or ""),
    }


def _first_lines_excerpt(value: Any, *, max_lines: int = 2, max_chars: int = 200) -> str:
    """텍스트에서 앞의 비어 있지 않은 1~2줄만 뽑아 짧은 한 줄 발췌로 만든다."""
    text = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    out = " / ".join(lines[: max(1, int(max_lines))])
    if max_chars and len(out) > max_chars:
        out = out[: max(0, max_chars - 1)] + "…"
    return out


def _excerpt_of(value: Any, limit: int = EXCERPT_MAX_CHARS) -> str:
    """결과 인박스용 발췌 — 민감 패턴을 마스킹하고 줄바꿈을 유지한 채 최대 4KB로 자른다."""
    text = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        return ""
    try:
        from aki_agent.remote_task import redact_sensitive_text

        text = redact_sensitive_text(text)
    except Exception:  # noqa: BLE001 - 마스킹 모듈 로드 실패 시에도 원문을 그대로 남기지 않는다
        text = "[민감정보 마스킹 불가]"
    text = "".join(ch for ch in text if ch in ("\n", "\t") or ord(ch) >= 32)
    if limit and len(text) > limit:
        text = text[: max(0, limit - 1)] + "…"
    return text


def format_chat_message_ko(outcome: Mapping[str, Any]) -> str:
    """승인 결과를 홈 채팅·음성 회신용 한 줄 한국어 요약으로 만든다."""
    out = outcome if isinstance(outcome, Mapping) else {}
    kind_label = str(out.get("kind_label") or out.get("kind") or "작업").strip() or "작업"
    decision = str(out.get("decision") or "").strip().lower()
    status = str(out.get("status") or "").strip().lower()
    text = str(out.get("result_text") or out.get("error") or "").strip()
    if bool(out.get("blocked")):
        return mask_sensitive_text(f"⛔ 안전 정책상 차단돼서 실행하지 않았어요: {text}", 240)
    if decision == DECISION_REJECT and status == "rejected":
        return "❌ 승인 요청을 거부했어요. 실행하지 않았습니다."
    if bool(out.get("success")) or (bool(out.get("ok")) and bool(out.get("executed"))):
        return mask_sensitive_text(f"✅ {kind_label} 완료 — {text}", 240)
    if str(out.get("error_code") or "") == "nonzero_exit":
        return mask_sensitive_text(f"⚠️ {kind_label} 실패 — {text}", 240)
    return mask_sensitive_text(f"⚠️ {kind_label} 처리 실패 — {text or '실행하지 못했어요.'}", 240)


def approval_result_store_path(base_dir: str | Path | None = None) -> Path:
    """승인 결과 인박스 파일 경로(`data/approval_results.json`)."""
    root = Path(base_dir) if base_dir is not None else Path(__file__).resolve().parent.parent
    return (root / "data" / APPROVAL_RESULTS_FILENAME).resolve()


def load_approval_results(path: str | Path) -> list[dict[str, Any]]:
    """결과 인박스(최신순 목록)를 읽는다. 없거나 손상되면 빈 목록."""
    p = Path(path)
    try:
        if not p.is_file():
            return []
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    items = data.get("results") if isinstance(data, Mapping) else data
    if not isinstance(items, list):
        return []
    return [dict(it) for it in items if isinstance(it, Mapping)]


def save_approval_results(path: str | Path, results: list[dict[str, Any]]) -> bool:
    """결과 인박스를 원자적으로 저장한다(Windows PermissionError 재시도 포함). 실패해도 예외 없이 False."""
    p = Path(path)
    payload = {"version": 1, "updated_at": int(time.time()), "results": list(results)}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[승인] 결과 인박스 폴더 생성 실패: %s", exc)
        return False
    tmp = p.with_name(p.name + f".tmp.{os.getpid()}.{threading.get_ident()}")
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(p))
            return True
        except PermissionError as exc:  # Windows에서 다른 프로세스가 읽는 중이면 잠시 뒤 재시도
            last_err = exc
            time.sleep(0.05 * (attempt + 1))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            break
    try:
        if tmp.exists():
            tmp.unlink()
    except Exception:  # noqa: BLE001
        pass
    logger.warning("[승인] 결과 인박스 저장 실패: %s", last_err)
    return False


def record_approval_result(
    path: str | Path,
    record: Mapping[str, Any],
    *,
    max_items: int = APPROVAL_RESULTS_MAX_ITEMS,
) -> bool:
    """결과 1건을 인박스 맨 앞에 추가한다(같은 action_id는 교체, 최근 N건 유지)."""
    rid = str(record.get("action_id") or "")
    if not rid:
        return False
    items = load_approval_results(path)
    merged = dict(record)
    merged["action_id"] = rid
    merged["ts"] = int(merged.get("ts") or time.time())
    items = [it for it in items if str(it.get("action_id") or "") != rid]
    items.insert(0, merged)
    return save_approval_results(path, items[: max(1, int(max_items))])


def update_approval_result(path: str | Path, action_id: str, **fields: Any) -> bool:
    """기존 결과 레코드를 갱신한다. 없으면 새 레코드로 추가(업서트)."""
    rid = str(action_id or "")
    if not rid:
        return False
    items = load_approval_results(path)
    found = False
    for it in items:
        if str(it.get("action_id") or "") == rid:
            it.update(fields)
            found = True
            break
    if not found:
        rec = {"action_id": rid, "ts": int(time.time()), **fields}
        items.insert(0, rec)
    return save_approval_results(path, items[:APPROVAL_RESULTS_MAX_ITEMS])


def get_approval_result(path: str | Path, action_id: str) -> dict[str, Any] | None:
    rid = str(action_id or "")
    if not rid:
        return None
    for it in load_approval_results(path):
        if str(it.get("action_id") or "") == rid:
            return it
    return None


def _result_text_for(kind: str, result: Mapping[str, Any] | None) -> str:
    res = dict(result or {})
    if kind == SHELL_EXEC_KIND:
        rc = res.get("returncode")
        dur = res.get("duration_ms")
        stdout_ex = _first_lines_excerpt(res.get("stdout"))
        stderr_ex = _first_lines_excerpt(res.get("stderr"))
        if rc is not None:
            try:
                rc_int = int(rc)
            except (TypeError, ValueError):
                rc_int = None
            if rc_int == 0:
                text = "명령 실행 완료 (종료 코드 0"
                if isinstance(dur, (int, float)):
                    text += f", {round(float(dur))}ms"
                text += ")"
                # v1.16.0: 성공이면 stdout 첫 1~2줄(200자 이내)을 함께 보여 준다.
                return f"{text} · {stdout_ex}" if stdout_ex else text
            detail = stderr_ex or stdout_ex
            # v1.16.0: 실패(rc!=0)는 '실패'로 명확히 표시하고 stderr 첫 1~2줄을 붙인다.
            return f"명령 실패 (종료 코드 {rc})" + (f" · {detail}" if detail else "")
        return "명령 실행 완료" + (f" · {stdout_ex}" if stdout_ex else "")
    if kind == BROWSER_CLICK_KIND:
        status = str(res.get("status") or "").strip()
        if status == "clicked":
            return "브라우저 클릭 완료"
        if status == "playwright_required":
            return "Playwright가 설치되어 있지 않아 클릭하지 못했어요 (안내 반환)"
        return "브라우저 클릭 처리 완료" + (f" ({status})" if status else "")
    if kind == BROWSER_TYPE_KIND:
        status = str(res.get("status") or "").strip()
        if status == "typed":
            return f"브라우저 입력 완료 ({res.get('length', 0)}자)"
        if status == "playwright_required":
            return "Playwright가 설치되어 있지 않아 입력하지 못했어요 (안내 반환)"
        return "브라우저 입력 처리 완료" + (f" ({status})" if status else "")
    if kind == MEMORY_FORGET_KIND:
        if res.get("deleted"):
            entry = res.get("entry") if isinstance(res.get("entry"), Mapping) else {}
            mid = entry.get("id")
            return f"기억 1건 삭제 완료" + (f" (id={mid})" if mid is not None else "")
        return "해당하는 기억을 찾지 못해 삭제하지 않았어요"
    if kind == REMINDER_CANCEL_KIND:
        if res.get("cancelled"):
            return f"리마인더 취소 완료 (id={res.get('reminder_id')})"
        return "취소할 리마인더를 찾지 못했어요"
    if kind == PILOT_ACTION_KIND:
        return mask_sensitive_text(res.get("detail") or "파일럿 승인 작업 실행 완료", MAX_RESULT_TEXT_CHARS)
    if res.get("message"):
        return mask_sensitive_text(res.get("message"), MAX_RESULT_TEXT_CHARS)
    return "실행 완료"


# --------------------------------------------------------------------------- 실행기


class ApprovalRunner:
    """승인 대기 항목의 조회·승인·거부·실행을 한 곳에서 처리하는 통합 실행기."""

    def __init__(
        self,
        approval_queue: ApprovalQueue,
        *,
        memory_store: Any | None = None,
        reminder_scheduler: Any | None = None,
        shell_executor: Any | None = None,
        browser_controller: Any | None = None,
        pilot_engine: Any | None = None,
        extra_handlers: Mapping[str, Callable[[PendingAction], Any]] | None = None,
        config: Any | None = None,
        base_dir: Any | None = None,
    ) -> None:
        self.queue = approval_queue
        self.memory_store = memory_store
        self.reminder_scheduler = reminder_scheduler
        self._shell_executor = shell_executor
        self._browser_controller = browser_controller
        self.pilot_engine = pilot_engine
        self.extra_handlers: dict[str, Callable[[PendingAction], Any]] = {
            str(k): v for k, v in dict(extra_handlers or {}).items() if callable(v)
        }
        self._config = config
        self._base_dir = base_dir
        self._lock = threading.Lock()
        self.results_path: Path | None = None
        store_base = base_dir
        if store_base is None:
            store_base = getattr(config, "base_dir", None) if config is not None else None
        if store_base is not None:
            self.results_path = approval_result_store_path(store_base)

    # ---- 지연 연결(필요할 때만 생성) ------------------------------------

    def _tools_cfg(self) -> dict[str, Any]:
        raw = getattr(self._config, "raw", None)
        if isinstance(raw, Mapping):
            tools_cfg = raw.get("tools")
            if isinstance(tools_cfg, Mapping):
                return dict(tools_cfg)
        if isinstance(self._config, Mapping):
            tools_cfg = self._config.get("tools")
            if isinstance(tools_cfg, Mapping):
                return dict(tools_cfg)
        return {}

    def _ensure_shell(self) -> Any | None:
        if self._shell_executor is not None:
            return self._shell_executor
        tools_cfg = self._tools_cfg()
        if not bool(tools_cfg.get("shell_enabled", True)):
            return None
        try:
            from aki_agent.shell_tool import ShellExecutor

            self._shell_executor = ShellExecutor(tools_cfg, base_dir=self._base_dir)
        except Exception:  # noqa: BLE001 - 생성 실패는 연결 없음으로 처리
            self._shell_executor = None
        return self._shell_executor

    def _ensure_browser(self) -> Any | None:
        if self._browser_controller is not None:
            return self._browser_controller
        if self._config is None:
            return None
        try:
            from aki_agent.browser_tools import build_browser_controller_from_config

            raw = getattr(self._config, "raw", self._config)
            self._browser_controller = build_browser_controller_from_config(raw, base_dir=self._base_dir)
        except Exception:  # noqa: BLE001
            self._browser_controller = None
        return self._browser_controller

    def _ensure_memory(self) -> Any | None:
        if self.memory_store is not None:
            return self.memory_store
        if self._config is None:
            return None
        try:
            from aki_agent.memory_store import build_memory_store_from_config

            raw = getattr(self._config, "raw", self._config)
            self.memory_store = build_memory_store_from_config(raw, base_dir=self._base_dir)
        except Exception:  # noqa: BLE001
            self.memory_store = None
        return self.memory_store

    def _ensure_reminder(self) -> Any | None:
        if self.reminder_scheduler is not None:
            return self.reminder_scheduler
        if self._config is None:
            return None
        try:
            from aki_agent.reminder_scheduler import build_reminder_scheduler_from_config

            raw = getattr(self._config, "raw", self._config)
            self.reminder_scheduler = build_reminder_scheduler_from_config(raw, base_dir=self._base_dir)
        except Exception:  # noqa: BLE001
            self.reminder_scheduler = None
        return self.reminder_scheduler

    # ---- 조회 ----------------------------------------------------------

    def list_pending(self) -> list[dict[str, Any]]:
        """현재 pending 상태인 승인 항목 요약 목록(민감값 마스킹)."""
        items = self.queue.list_actions(status="pending")
        return [approval_item_summary(act) for act in items[:MAX_LIST_ITEMS]]

    def pending_count(self) -> int:
        try:
            return len(self.queue.list_actions(status="pending"))
        except ApprovalError:
            return 0

    # ---- 사전 안전 재검사 --------------------------------------------------

    def _precheck(self, action: PendingAction) -> None:
        """승인 전 1차 안전 재검사. 차단 사유가 있으면 `_Blocked`를 던진다(실패 폐쇄)."""
        kind = resolve_action_kind(action)
        payload = _payload_of(action)
        args = _args_of(payload)

        if kind == SHELL_EXEC_KIND:
            command = args.get("command", "")
            if command in (None, "") or not str(command).strip():
                raise _Blocked("invalid_payload", "실행할 명령(command)이 비어 있어요.")
            try:
                from aki_agent.shell_tool import ShellBlockedError, detect_catastrophic
            except Exception as exc:  # noqa: BLE001 - 확인 불가능하면 실패 폐쇄
                raise _Blocked("shell_unavailable", f"셸 안전 검사를 불러오지 못했어요: {exc}") from exc
            bad = detect_catastrophic(str(command))
            if bad:
                raise _Blocked(
                    "catastrophic_command",
                    f"재앙급 명령({bad})은 승인으로도 실행할 수 없어요. 원격 승인으로도 무조건 차단됩니다.",
                )
            shell = self._ensure_shell()
            if shell is None:
                raise _Blocked("shell_disabled", "셸 도구가 설정에서 꺼져 있어(또는 초기화 실패) 실행할 수 없어요.")
            try:
                shell.validate_exec_command(command)
            except ShellBlockedError as exc:
                raise _Blocked("shell_blocked", str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                raise _Blocked("shell_blocked", f"명령 검사에 실패해 차단했어요: {exc}") from exc
            return

        if kind in BROWSER_APPROVAL_KINDS:
            try:
                from aki_agent.browser_tools import (
                    BrowserError,
                    sensitive_match,
                    validate_selector,
                )
            except Exception as exc:  # noqa: BLE001 - 실패 폐쇄
                raise _Blocked("browser_unavailable", f"브라우저 안전 검사를 불러오지 못했어요: {exc}") from exc
            selector = args.get("selector", "")
            hints: list[str] = [str(selector or "")]
            if kind == BROWSER_TYPE_KIND:
                for key in ("label", "field_label", "placeholder", "name", "aria_label", "autocomplete", "hint", "title"):
                    val = args.get(key)
                    if val not in (None, ""):
                        hints.append(str(val))
            hit = sensitive_match(" ".join(hints))
            if hit:
                raise _Blocked(
                    "sensitive_field",
                    f"비밀번호·민감 필드({hit})에는 승인으로도 입력·클릭할 수 없어요. 원격 승인으로도 무조건 차단됩니다.",
                )
            try:
                validate_selector(selector)
            except BrowserError as exc:
                raise _Blocked("invalid_selector", str(exc)) from exc
            if self._ensure_browser() is None:
                raise _Blocked("browser_disabled", "브라우저 도구가 비활성화되어 있어 실행할 수 없어요.")
            return

        if kind == MEMORY_FORGET_KIND:
            if self._ensure_memory() is None:
                raise _Blocked("memory_unavailable", "기억 저장소가 연결되어 있지 않아 실행할 수 없어요.")
            mid = args.get("memory_id")
            query = str(args.get("query") or "").strip()
            if mid in (None, "") and not query:
                raise _Blocked("invalid_payload", "삭제할 기억의 memory_id 또는 query가 필요해요.")
            return

        if kind == REMINDER_CANCEL_KIND:
            if self._ensure_reminder() is None:
                raise _Blocked("reminder_unavailable", "리마인더 스케줄러가 연결되어 있지 않아 실행할 수 없어요.")
            rid = args.get("reminder_id")
            if rid in (None, "") or isinstance(rid, bool):
                raise _Blocked("invalid_payload", "취소할 리마인더의 reminder_id가 필요해요.")
            return

        if kind == PILOT_ACTION_KIND:
            if self.pilot_engine is None:
                raise _Blocked("pilot_unavailable", "파일럿 엔진이 연결되어 있지 않아 실행할 수 없어요.")
            if not isinstance(payload.get("command"), Mapping):
                raise _Blocked("invalid_payload", "승인 항목에 파일럿 명령(command)이 없어요.")
            return

        if kind in self.extra_handlers:
            return

        raise _Blocked(
            "unsupported_kind",
            f"이 실행기에서는 '{kind}' 종류의 승인 항목을 실행할 수 없어요.",
        )

    # ---- 결과 조립 ------------------------------------------------------

    def _base_outcome(self, action: PendingAction, *, decision: str) -> dict[str, Any]:
        kind = resolve_action_kind(action)
        origin = _origin_from_payload(_payload_of(action))
        return {
            "ok": False,
            "success": False,
            "action_id": str(action.action_id),
            "kind": kind,
            "kind_label": kind_label_ko(kind),
            "decision": decision,
            "status": str(action.status),
            "executed": False,
            "blocked": False,
            "error_code": "",
            "error": "",
            "summary": mask_sensitive_text(action.summary, MAX_SUMMARY_CHARS),
            "detail": describe_action_detail(action),
            "reason": describe_action_reason(action),
            "decided_at": str(action.decided_at or ""),
            "executed_at": str(action.executed_at or ""),
            "result_text": "",
            "chat_message": "",
            "output_excerpt": "",
            "stdout_excerpt": "",
            "stderr_excerpt": "",
            "origin": origin,
            "result": {},
        }

    # ---- v1.16.0: 결과 인박스 ------------------------------------------

    def _record_result(self, out: Mapping[str, Any]) -> None:
        if self.results_path is None:
            return
        try:
            rec = {
                "action_id": str(out.get("action_id") or ""),
                "kind": str(out.get("kind") or ""),
                "kind_label": str(out.get("kind_label") or ""),
                "decision": str(out.get("decision") or ""),
                "status": str(out.get("status") or ""),
                "ok": bool(out.get("ok")),
                "success": bool(out.get("success")),
                "executed": bool(out.get("executed")),
                "blocked": bool(out.get("blocked")),
                "error_code": str(out.get("error_code") or ""),
                "error": str(out.get("error") or ""),
                "result_text": str(out.get("result_text") or ""),
                "chat_message": str(out.get("chat_message") or ""),
                "output_excerpt": str(out.get("output_excerpt") or ""),
                "stdout_excerpt": str(out.get("stdout_excerpt") or ""),
                "stderr_excerpt": str(out.get("stderr_excerpt") or ""),
                "origin": dict(out.get("origin") or {}) if isinstance(out.get("origin"), Mapping) else {},
                "decided_at": str(out.get("decided_at") or ""),
                "executed_at": str(out.get("executed_at") or ""),
                "ts": int(time.time()),
            }
            record_approval_result(self.results_path, rec)
        except Exception as exc:  # noqa: BLE001 - 인박스 저장 실패가 승인 결과를 막지 않는다
            logger.warning("[승인] 결과 인박스 기록 실패: %s", exc)

    def get_result(self, action_id: Any) -> dict[str, Any] | None:
        """최근 승인 결과 인박스에서 action_id 결과 1건을 읽는다."""
        if self.results_path is None:
            return None
        return get_approval_result(self.results_path, str(action_id or "").strip())

    # ---- 공개 API -------------------------------------------------------

    def decide(self, action_id: Any, decision: Any, *, note: str = "") -> dict[str, Any]:
        """`approve`면 실제 실행, `reject`면 즉시 거부한다. 항상 마스킹된 결과 dict를 돌려준다."""
        aid = str(action_id or "").strip()
        dec = str(decision or "").strip().lower()
        if not aid:
            return self._error_outcome("", dec, "invalid_action_id", "승인 번호(action_id)가 비어 있어요.")
        if dec not in VALID_DECISIONS:
            return self._error_outcome(
                aid, dec, "invalid_decision", "decision은 'approve' 또는 'reject'만 허용됩니다."
            )
        with self._lock:
            try:
                action = self.queue.get(aid)
            except ApprovalError as exc:
                return self._error_outcome(aid, dec, "not_found", str(exc))
            except Exception as exc:  # noqa: BLE001 - 큐 파일 손상 등은 실패 폐쇄
                return self._error_outcome(aid, dec, "queue_error", f"승인 큐를 읽지 못했어요: {exc}")

            if dec == DECISION_REJECT:
                return self._handle_reject(action, note=note)
            return self._handle_approve(action, note=note)

    def execute_pending_action(self, action_id: Any, *, note: str = "") -> dict[str, Any]:
        """이미 `approved` 상태인 항목을 안전 재검사 후 실제 핸들러로 실행한다(통합 디스패처)."""
        aid = str(action_id or "").strip()
        if not aid:
            return self._error_outcome("", DECISION_APPROVE, "invalid_action_id", "승인 번호(action_id)가 비어 있어요.")
        with self._lock:
            try:
                action = self.queue.get(aid)
            except ApprovalError as exc:
                return self._error_outcome(aid, DECISION_APPROVE, "not_found", str(exc))
            except Exception as exc:  # noqa: BLE001
                return self._error_outcome(aid, DECISION_APPROVE, "queue_error", f"승인 큐를 읽지 못했어요: {exc}")
            if action.status in ("executed", "rejected", "failed"):
                out = self._base_outcome(action, decision=DECISION_APPROVE)
                out["error_code"] = "already_processed"
                out["error"] = f"이미 처리된 승인 항목이에요(현재 상태: {action.status}). 다시 실행하지 않습니다."
                return out
            if action.status not in ("approved", "retryable"):
                out = self._base_outcome(action, decision=DECISION_APPROVE)
                out["error_code"] = "not_approved"
                out["error"] = f"승인(approved) 상태가 아니어서 실행하지 않았어요(현재 상태: {action.status})."
                return out
            return self._run_checked(action, note=note)

    # ---- 내부 흐름 ------------------------------------------------------

    def _error_outcome(self, aid: str, decision: str, code: str, message: str) -> dict[str, Any]:
        return {
            "ok": False,
            "success": False,
            "action_id": str(aid or ""),
            "kind": "",
            "kind_label": "",
            "decision": str(decision or ""),
            "status": "",
            "executed": False,
            "blocked": False,
            "error_code": str(code),
            "error": mask_sensitive_text(message, MAX_ERROR_CHARS),
            "summary": "",
            "detail": "",
            "reason": "",
            "decided_at": "",
            "executed_at": "",
            "result_text": "",
            "chat_message": "",
            "output_excerpt": "",
            "stdout_excerpt": "",
            "stderr_excerpt": "",
            "origin": {},
            "result": {},
        }

    def _handle_reject(self, action: PendingAction, *, note: str = "") -> dict[str, Any]:
        out = self._base_outcome(action, decision=DECISION_REJECT)
        if action.status in ("executed", "rejected", "failed", "approved"):
            out["error_code"] = "already_processed"
            out["error"] = f"이미 처리되었거나 대기 상태가 아니어서 거부할 수 없어요(현재 상태: {action.status})."
            return out
        if action.status not in ("pending", "retryable"):
            out["error_code"] = "not_pending"
            out["error"] = f"대기(pending) 상태가 아니어서 거부할 수 없어요(현재 상태: {action.status})."
            return out
        try:
            updated = self.queue.reject(action.action_id, note=note or "사용자 거부")
        except ApprovalError as exc:
            out["error_code"] = "already_processed"
            out["error"] = mask_sensitive_text(str(exc), MAX_ERROR_CHARS)
            return out
        final = self._base_outcome(updated, decision=DECISION_REJECT)
        final["ok"] = True
        final["success"] = False
        final["status"] = "rejected"
        final["executed"] = False
        final["result_text"] = "요청을 거부했어요. 실행하지 않았습니다."
        final["chat_message"] = format_chat_message_ko(final)
        self._record_result(final)
        return final

    def _handle_approve(self, action: PendingAction, *, note: str = "") -> dict[str, Any]:
        out = self._base_outcome(action, decision=DECISION_APPROVE)
        if action.status != "pending":
            out["error_code"] = "already_processed" if action.status in ("executed", "rejected", "failed", "approved") else "not_pending"
            out["error"] = f"대기(pending) 상태가 아니어서 승인할 수 없어요(현재 상태: {action.status})."
            return out
        try:
            self._precheck(action)
        except _Blocked as blocked:
            return self._record_blocked(action, blocked.code, blocked.message)

        try:
            approved = self.queue.approve(action.action_id, note=note or "사용자 승인")
        except ApprovalError as exc:
            out = self._base_outcome(action, decision=DECISION_APPROVE)
            out["error_code"] = "already_processed"
            out["error"] = mask_sensitive_text(str(exc), MAX_ERROR_CHARS)
            return out
        return self._run_checked(approved, note=note)

    def _record_blocked(self, action: PendingAction, code: str, message: str) -> dict[str, Any]:
        """실행 전 차단: 항목을 rejected로 확정 기록하고 실행 0건을 보장한다."""
        try:
            updated = self.queue.block(action.action_id, code, message, note=f"안전 차단: {code}")
        except Exception:  # noqa: BLE001 - 기록 실패 시에도 최신 상태를 다시 읽는다
            try:
                updated = self.queue.get(action.action_id)
            except Exception:  # noqa: BLE001
                updated = action
        out = self._base_outcome(updated, decision=DECISION_APPROVE)
        out["ok"] = False
        out["success"] = False
        out["blocked"] = True
        out["executed"] = False
        out["status"] = str(updated.status)
        out["error_code"] = str(code)
        out["error"] = mask_sensitive_text(message, MAX_ERROR_CHARS)
        out["result_text"] = f"안전 정책상 차단했어요: {mask_sensitive_text(message, 160)}"
        out["chat_message"] = format_chat_message_ko(out)
        out["output_excerpt"] = ""
        self._record_result(out)
        return out

    def _run_checked(self, action: PendingAction, *, note: str = "") -> dict[str, Any]:
        """승인된 항목을 실행 직전 한 번 더 검사한 뒤 디스패치한다."""
        action_id = action.action_id
        # 실행 직전 2차 재검사(승인 후 payload가 바뀐 경우까지 방어).
        try:
            fresh = self.queue.get(action_id)
        except Exception:  # noqa: BLE001
            fresh = action
        try:
            self._precheck(fresh)
        except _Blocked as blocked:
            return self._record_blocked(fresh, blocked.code, blocked.message)

        kind = resolve_action_kind(fresh)
        raw_result: Any = None
        try:
            if kind == SHELL_EXEC_KIND:
                shell = self._ensure_shell()
                if shell is None:
                    raise ApprovalRunnerError("셸 도구가 비활성화되어 있어요.", "shell_disabled")
                updated = shell.execute_approved(self.queue, action_id)
                raw_result = updated.execution_result
            elif kind in BROWSER_APPROVAL_KINDS:
                ctrl = self._ensure_browser()
                if ctrl is None:
                    raise ApprovalRunnerError("브라우저 도구가 비활성화되어 있어요.", "browser_disabled")
                updated = ctrl.execute_approved(self.queue, action_id)
                raw_result = updated.execution_result
            elif kind == PILOT_ACTION_KIND:
                if self.pilot_engine is None:
                    raise ApprovalRunnerError("파일럿 엔진이 연결되어 있지 않아요.", "pilot_unavailable")
                step = self.pilot_engine.execute_approved(action_id)
                if hasattr(step, "to_dict"):
                    raw_result = step.to_dict()
                elif isinstance(step, Mapping):
                    raw_result = dict(step)
                else:
                    raw_result = {"detail": str(step)}
                updated = self.queue.get(action_id)
            elif kind == MEMORY_FORGET_KIND:
                store = self._ensure_memory()
                if store is None:
                    raise ApprovalRunnerError("기억 저장소가 연결되어 있지 않아요.", "memory_unavailable")
                args = _args_of(_payload_of(fresh))
                memory_id = args.get("memory_id")
                query = str(args.get("query") or "")
                updated = self.queue.execute_approved(
                    action_id,
                    lambda _act: store.forget(memory_id, query=query),
                )
                raw_result = updated.execution_result
            elif kind == REMINDER_CANCEL_KIND:
                sched = self._ensure_reminder()
                if sched is None:
                    raise ApprovalRunnerError("리마인더 스케줄러가 연결되어 있지 않아요.", "reminder_unavailable")
                args = _args_of(_payload_of(fresh))
                reminder_id = args.get("reminder_id")
                updated = self.queue.execute_approved(
                    action_id,
                    lambda _act: {"cancelled": bool(sched.cancel(reminder_id)), "reminder_id": reminder_id},
                )
                raw_result = updated.execution_result
            elif kind in self.extra_handlers:
                handler = self.extra_handlers[kind]

                def _call(act: PendingAction) -> dict[str, Any]:
                    res = handler(act)
                    if isinstance(res, Mapping):
                        return dict(res)
                    return {"value": res}

                updated = self.queue.execute_approved(action_id, _call)
                raw_result = updated.execution_result
            else:
                raise ApprovalRunnerError(
                    f"이 실행기에서는 '{kind}' 종류의 승인 항목을 실행할 수 없어요.", "unsupported_kind"
                )
        except _Blocked as blocked:  # pragma: no cover - 위 _precheck에서 이미 처리
            return self._record_blocked(fresh, blocked.code, blocked.message)
        except Exception as exc:  # noqa: BLE001 - 실행 실패는 결과로 돌려준다
            return self._handle_execution_error(action_id, fresh, exc)

        try:
            final_action = self.queue.get(action_id)
        except Exception:  # noqa: BLE001
            final_action = updated
        out = self._base_outcome(final_action, decision=DECISION_APPROVE)
        executed = str(final_action.status) == "executed"
        out["executed"] = executed
        out["status"] = str(final_action.status)
        raw_map: dict[str, Any] = dict(raw_result) if isinstance(raw_result, Mapping) else {"value": raw_result}
        masked_result = _mask_obj(raw_map)
        out["result"] = dict(masked_result) if isinstance(masked_result, Mapping) else {"value": masked_result}
        # v1.16.0: stdout/stderr 발췌(마스킹·최대 4KB)를 인박스·UI용으로 보관한다.
        if kind == SHELL_EXEC_KIND:
            out["stdout_excerpt"] = _excerpt_of(raw_map.get("stdout"))
            out["stderr_excerpt"] = _excerpt_of(raw_map.get("stderr"))
        out["result_text"] = mask_sensitive_text(
            _result_text_for(kind, out["result"]), MAX_RESULT_TEXT_CHARS
        )
        # v1.16.0: 실행됐더라도 종료 코드가 0이 아니면 실패다(ok/success=False, error_code=nonzero_exit).
        success = executed
        error_code = ""
        error_msg = ""
        if executed:
            if kind == SHELL_EXEC_KIND:
                rc_raw = raw_map.get("returncode")
                try:
                    rc_val: int | None = int(rc_raw)
                except (TypeError, ValueError):
                    rc_val = None
                if rc_val is not None and rc_val != 0:
                    success = False
                    error_code = "nonzero_exit"
                    err_line = _first_lines_excerpt(raw_map.get("stderr"), max_lines=2, max_chars=160)
                    out_line = _first_lines_excerpt(raw_map.get("stdout"), max_lines=1, max_chars=120)
                    detail = err_line or out_line
                    error_msg = f"명령이 종료 코드 {rc_val}로 실패했어요" + (f": {detail}" if detail else "")
        else:
            error_code = "execution_failed"
            error_msg = str((final_action.execution_result or {}).get("error") or "실행하지 못했어요.")
        out["ok"] = bool(success)
        out["success"] = bool(success)
        if not success:
            out["error_code"] = error_code
            out["error"] = mask_sensitive_text(error_msg, MAX_ERROR_CHARS)
        excerpt = out["stdout_excerpt"]
        if out["stderr_excerpt"] and out["stderr_excerpt"] not in excerpt:
            excerpt = (excerpt + ("\n" if excerpt else "") + out["stderr_excerpt"]).strip()
        out["output_excerpt"] = excerpt or out["result_text"]
        out["chat_message"] = format_chat_message_ko(out)
        self._record_result(out)
        return out

    def _handle_execution_error(self, action_id: str, action: PendingAction, exc: Exception) -> dict[str, Any]:
        """실행 예외 처리: 보안 차단은 rejected(blocked)로 확정, 일반 실패는 failed로 확정한다."""
        code = str(getattr(exc, "error_code", "") or "")
        sec_code = self._security_error_code(exc)
        try:
            current = self.queue.get(action_id)
        except Exception:  # noqa: BLE001
            current = action

        # 1) 보안 차단(재앙급·민감 필드·SSRF 등) → rejected(blocked)로 확정 기록
        if sec_code:
            try:
                current = self.queue.block(action_id, sec_code, str(exc))
            except Exception:  # noqa: BLE001 - 이미 rejected 등이면 최신 상태를 읽는다
                try:
                    current = self.queue.get(action_id)
                except Exception:  # noqa: BLE001
                    pass
            out = self._base_outcome(current, decision=DECISION_APPROVE)
            out["ok"] = False
            out["success"] = False
            out["executed"] = False
            out["blocked"] = True
            out["status"] = str(current.status)
            out["error_code"] = sec_code
            out["error"] = mask_sensitive_text(f"{type(exc).__name__}: {exc}", MAX_ERROR_CHARS)
            out["result_text"] = f"안전 정책상 차단했어요: {mask_sensitive_text(str(exc), 200)}"
            out["chat_message"] = format_chat_message_ko(out)
            self._record_result(out)
            return out

        # 2) 일반 실행 실패: 아직 approved면 failed로 확정한다(중복 재실행 방지)
        if current.status == "approved":
            try:
                current = self.queue.mark_failed(action_id, str(exc), code or "execution_failed")
            except Exception:  # noqa: BLE001
                try:
                    current = self.queue.get(action_id)
                except Exception:  # noqa: BLE001
                    pass
        out = self._base_outcome(current, decision=DECISION_APPROVE)
        out["success"] = False
        out["error_code"] = code or "execution_failed"
        out["error"] = mask_sensitive_text(f"{type(exc).__name__}: {exc}", MAX_ERROR_CHARS)
        out["result_text"] = f"실행하지 못했어요: {mask_sensitive_text(str(exc), 200)}"
        out["status"] = str(current.status)
        out["chat_message"] = format_chat_message_ko(out)
        self._record_result(out)
        return out

    @staticmethod
    def _security_error_code(exc: Exception) -> str:
        """보안 예외면 원격/UI가 구분할 수 있는 오류 코드를, 아니면 빈 문자열을 돌려준다."""
        try:
            from aki_agent.browser_tools import BrowserSecurityError, SensitiveFieldError
            from aki_agent.shell_tool import ShellBlockedError

            if isinstance(exc, SensitiveFieldError):
                return "sensitive_field"
            if isinstance(exc, ShellBlockedError):
                return "catastrophic_command" if "재앙급" in str(exc) else "shell_blocked"
            if isinstance(exc, BrowserSecurityError):
                return "browser_security"
        except Exception:  # noqa: BLE001
            pass
        return ""


# --------------------------------------------------------------------------- 편의 함수


def execute_pending_action(approval_queue: ApprovalQueue, action_id: str, **kwargs: Any) -> dict[str, Any]:
    """모듈 수준 편의 함수 — `ApprovalRunner(approval_queue, **kwargs).execute_pending_action(action_id)`."""
    runner_kwargs = {
        k: v
        for k, v in kwargs.items()
        if k
        in (
            "memory_store",
            "reminder_scheduler",
            "shell_executor",
            "browser_controller",
            "pilot_engine",
            "extra_handlers",
            "config",
            "base_dir",
        )
    }
    return ApprovalRunner(approval_queue, **runner_kwargs).execute_pending_action(action_id)


def to_json_safe(outcome: Mapping[str, Any]) -> str:
    """결과 dict를 JSON 문자열로 직렬화한다(민감값 마스킹은 이미 적용됨)."""
    return json.dumps(dict(outcome), ensure_ascii=False, default=str)


__all__ = [
    "ApprovalRunner",
    "ApprovalRunnerError",
    "BUILTIN_KINDS",
    "DECISION_APPROVE",
    "DECISION_REJECT",
    "KIND_LABELS_KO",
    "MAX_LIST_ITEMS",
    "VALID_DECISIONS",
    "approval_item_summary",
    "describe_action_detail",
    "describe_action_reason",
    "APPROVAL_RESULTS_FILENAME",
    "APPROVAL_RESULTS_MAX_ITEMS",
    "EXCERPT_MAX_CHARS",
    "approval_result_store_path",
    "execute_pending_action",
    "format_chat_message_ko",
    "get_approval_result",
    "kind_label_ko",
    "load_approval_results",
    "mask_sensitive_text",
    "record_approval_result",
    "resolve_action_kind",
    "save_approval_results",
    "to_json_safe",
    "update_approval_result",
]
