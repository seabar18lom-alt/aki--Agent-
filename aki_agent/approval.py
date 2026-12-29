"""사용자 승인 게이트(Approval Gate) 및 대기 큐(pending_actions.json) 관리 모듈."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

EXTERNAL_ACTION_TYPES = frozenset({
    "youtube_upload",
    "youtube_reply_comment",
    "file_overwrite",
    "file_delete",
    "cmd_execute",
    # v0.8.0: Skydive PC 조작(mouse/keyboard) 승인 필요 시(approval 모드 또는 민감 키워드 포함)
    "skydive_control",
})


class ApprovalError(RuntimeError):
    """승인 큐 처리 오류."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(slots=True)
class PendingAction:
    action_id: str
    action_type: str
    summary: str
    payload: dict[str, Any]
    status: str = "pending"  # pending | approved | retryable | executed | rejected | failed
    created_at: str = field(default_factory=_utc_now_iso)
    decided_at: str | None = None
    executed_at: str | None = None
    decision_note: str = ""
    execution_result: dict[str, Any] | None = None


class ApprovalQueue:
    """외부 변경 작업은 반드시 이 큐를 거쳐 사용자가 명시적으로 승인해야 실행된다."""

    def __init__(self, file_path: Path) -> None:
        self.file_path = Path(file_path)

    def _load_all(self) -> list[dict[str, Any]]:
        # v1.11.1: Windows에서 다른 스레드가 큐 파일을 교체하는 아주 짧은 순간
        # read_text가 PermissionError(공유 위반)나 일시적 FileNotFoundError를 낼 수 있어
        # 짧게 재시도한다(파일이 실제로 없으면 []).
        last_exc: BaseException | None = None
        text: str | None = None
        for attempt in range(25):
            try:
                text = self.file_path.read_text(encoding="utf-8")
                break
            except FileNotFoundError as exc:
                last_exc = exc
                if not self.file_path.exists() and attempt >= 1:
                    return []
                time.sleep(0.005)
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.01 * (1 + attempt % 5))
        if text is None:
            raise ApprovalError(f"승인 큐를 읽지 못했어요 ({self.file_path}): {last_exc}") from last_exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ApprovalError(f"승인 큐 JSON 손상 ({self.file_path}): {exc}") from exc
        if not isinstance(data, list):
            raise ApprovalError("승인 큐 파일 형식이 올바르지 않습니다(배열 필요).")
        return data

    def _save_all(self, items: list[dict[str, Any]]) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        # v1.11.1: Windows에서 다른 스레드가 큐를 읽는 순간 replace가 PermissionError(공유 위반)로
        # 실패하는 경합을 막는다 — tmp 이름을 고유하게 하고 교체를 짧게 재시도한다.
        tmp = self.file_path.with_name(f"{self.file_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        last_exc: BaseException | None = None
        for attempt in range(25):
            try:
                os.replace(str(tmp), str(self.file_path))
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.01 * (1 + attempt % 5))
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        if last_exc is not None:
            raise last_exc
        raise ApprovalError(f"승인 큐 저장 실패 ({self.file_path})")

    def enqueue(
        self,
        action_type: str,
        summary: str,
        payload: dict[str, Any],
    ) -> PendingAction:
        action = PendingAction(
            action_id=uuid.uuid4().hex[:10],
            action_type=action_type,
            summary=summary,
            payload=dict(payload),
        )
        items = self._load_all()
        items.append(asdict(action))
        self._save_all(items)
        return action

    def list_actions(self, status: str | None = None) -> list[PendingAction]:
        items = self._load_all()
        result: list[PendingAction] = []
        for raw in items:
            if status is not None and raw.get("status") != status:
                continue
            result.append(PendingAction(**raw))
        return result

    def get(self, action_id: str) -> PendingAction:
        for raw in self._load_all():
            if raw.get("action_id") == action_id:
                return PendingAction(**raw)
        raise ApprovalError(f"승인 대기 항목을 찾을 수 없습니다: {action_id}")

    def _update(self, action_id: str, **updates: Any) -> PendingAction:
        items = self._load_all()
        for raw in items:
            if raw.get("action_id") == action_id:
                raw.update(updates)
                self._save_all(items)
                return PendingAction(**raw)
        raise ApprovalError(f"승인 대기 항목을 찾을 수 없습니다: {action_id}")

    def approve(self, action_id: str, note: str = "") -> PendingAction:
        action = self.get(action_id)
        if action.status != "pending":
            raise ApprovalError(f"대기(pending) 상태가 아닌 항목입니다: {action_id} (현재: {action.status})")
        return self._update(
            action_id,
            status="approved",
            decided_at=_utc_now_iso(),
            decision_note=note,
        )

    def reject(self, action_id: str, note: str = "") -> PendingAction:
        action = self.get(action_id)
        if action.status not in ("pending", "retryable"):
            raise ApprovalError(
                f"거부 가능한 상태(pending/retryable)가 아닙니다: {action_id} (현재: {action.status})"
            )
        return self._update(
            action_id,
            status="rejected",
            decided_at=_utc_now_iso(),
            decision_note=note,
        )

    def block(self, action_id: str, code: str, message: str, note: str = "") -> PendingAction:
        """v1.10.0: 안전 재검사(재앙급 명령·민감 필드 등)에서 차단된 항목을 rejected로 기록한다(실행 0건)."""
        action = self.get(action_id)
        if action.status not in ("pending", "approved", "retryable", "failed"):
            raise ApprovalError(
                f"차단 기록할 수 없는 상태입니다: {action_id} (현재: {action.status})"
            )
        return self._update(
            action_id,
            status="rejected",
            decided_at=_utc_now_iso(),
            decision_note=note or f"안전 차단: {code}",
            execution_result={
                "blocked": True,
                "error_code": str(code or "blocked"),
                "error": str(message or "안전 정책상 차단했습니다."),
            },
        )

    def mark_failed(self, action_id: str, message: str, code: str = "execution_failed") -> PendingAction:
        """v1.10.0: 실행 준비 단계에서 실패한 항목을 failed로 기록한다(중복 재실행 방지)."""
        action = self.get(action_id)
        if action.status in ("executed", "rejected"):
            raise ApprovalError(f"이미 처리된 항목은 실패로 바꿀 수 없습니다: {action_id} (현재: {action.status})")
        prev_attempts = int((action.execution_result or {}).get("attempts", 0))
        return self._update(
            action_id,
            status="failed",
            executed_at=_utc_now_iso(),
            execution_result={
                "error": str(message or "실행에 실패했습니다."),
                "error_code": str(code or "execution_failed"),
                "attempts": prev_attempts + 1,
                "resumable": False,
            },
        )

    def execute_approved(
        self,
        action_id: str,
        executor: Callable[[PendingAction], dict[str, Any]],
        retryable_on_error: bool = False,
    ) -> PendingAction:
        """승인(approved) 또는 재시도 가능(retryable) 상태인 항목만 실행하고 결과를 기록한다."""
        action = self.get(action_id)
        if action.status not in ("approved", "retryable"):
            raise ApprovalError(
                f"실행 거부: 승인되지 않은 작업입니다 ({action_id}, 현재 상태: {action.status})."
            )
        try:
            result = executor(action)
        except Exception as exc:
            prev_attempts = int((action.execution_result or {}).get("attempts", 0))
            next_status = "retryable" if retryable_on_error else "failed"
            self._update(
                action_id,
                status=next_status,
                executed_at=_utc_now_iso(),
                execution_result={
                    "error": str(exc),
                    "attempts": prev_attempts + 1,
                    "resumable": retryable_on_error,
                },
            )
            raise
        return self._update(
            action_id,
            status="executed",
            executed_at=_utc_now_iso(),
            execution_result=result,
        )
