"""aki-agent v1.11.0 테스트 — 트레이 승인 UI + 원격 승인/거부 + 승인 후 실행 연결.

1. 버전/문서/예시 설정/스펙 계약(1.11.0) + v1.2.0 보이스 전용 회귀 없음 + 새 무거운 의존성 없음
2. ApprovalRunner 단위: list_pending(민감값 마스킹·빈 큐) · reject(실행 0건) · approve 실행 디스패치
   (shell.exec · browser.click · browser.type · memory.forget · reminder.cancel · pilot_action · extra_handlers)
   · 잘못된 상태/중복 재실행 차단 · 결과 마스킹·길이 상한
3. 재앙급 명령(format · del /s · Remove-Item -Recurse -Force)과 민감 필드(type=password · autocomplete=cc-number)는
   승인·원격 승인·execute_pending_action 어느 경로로도 차단(실행 0건, 상태 rejected·blocked)
4. job_watcher 원격 우체통: ALLOWED_ACTIONS 14개 · approval.list · approval.decide(approve/reject/보안 가드)
5. 트레이: `⏳ 승인 대기 (N건)` 문구 · TrayController 승인/거부 컨트롤러(알림 훅 + 외형 신호)
   · PySide6 오프스크린 다이얼로그(카드·버튼 2종·텍스트 입력칸 없음·실제 클릭 결정)
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

PKG_ROOT = Path(__file__).resolve().parent.parent
PUBLIC_IP = "93.184.216.34"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _copy_config_tree(root: Path, *, agent_json: dict | None = None) -> None:
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agent.example.json").write_text(
        json.dumps(_example(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (cfg_dir / "persona.aki.example.json").write_text(
        (PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    if agent_json is not None:
        (cfg_dir / "agent.json").write_text(json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8")


def _resolver():
    def _resolve(host: str, port: int) -> list[str]:
        return [PUBLIC_IP]

    return _resolve


def _fake_driver():
    from aki_agent.browser_tools import FakeBrowserDriver

    pages = {
        "https://example.com/": {
            "title": "예제 페이지",
            "status": 200,
            "text": "안녕하세요 예제 본문입니다.",
            "links": [{"text": "다음", "url": "https://example.com/next"}],
        }
    }
    fields = {
        "#search": {"tag": "input", "type": "text", "name": "q", "placeholder": "검색어"},
        "#email": {"tag": "input", "type": "email", "name": "email", "placeholder": "이메일"},
        "#pw": {"tag": "input", "type": "password", "name": "user_password", "id": "pw"},
        "#card": {"tag": "input", "type": "text", "name": "card_number", "placeholder": "카드번호"},
        "#cc": {"tag": "input", "type": "text", "autocomplete": "cc-number"},
    }
    return FakeBrowserDriver(pages=pages, fields=fields)


def _browser_controller(tmp: Path, driver=None):
    from aki_agent.browser_tools import BrowserController, UrlGuard

    return BrowserController(
        driver if driver is not None else _fake_driver(),
        base_dir=tmp,
        guard=UrlGuard(resolver=_resolver()),
    )


def _shell_cmd(text: str) -> str:
    """운영체제에 맞는 '텍스트를 출력하는' 간단한 셸 명령."""
    if os.name == "nt":
        return f"echo {text}"
    return f"printf '%s\\n' {text}"


def _enqueue_tool(queue, tool: str, args: dict, *, reason: str = "고위험 도구는 사용자 승인이 필요합니다.", matched_rule: str = "", summary: str | None = None):
    return queue.enqueue(
        "tool_call",
        summary or f"도구 '{tool}' 실행 승인 요청 — {reason}",
        {
            "tool": tool,
            "args": dict(args),
            "risk_level": "high_risk",
            "reason": reason,
            "matched_rule": matched_rule,
        },
    )


class _FakePilotEngine:
    """PilotEngine.execute_approved를 흉내 내는 테스트용 객체(실제 승인 큐 상태도 executed로 기록)."""

    def __init__(self, queue, *, ok: bool = True, detail: str = "저장 버튼 클릭 완료"):
        self.queue = queue
        self.ok = ok
        self.detail = detail
        self.calls: list[str] = []

    def execute_approved(self, action_id: str):
        self.calls.append(action_id)
        if self.ok:
            self.queue.execute_approved(action_id, lambda _a: {"detail": self.detail})
        else:
            try:
                self.queue.execute_approved(action_id, lambda _a: (_ for _ in ()).throw(RuntimeError("파일럿 실행 실패")))
            except Exception:
                pass
        return SimpleNamespace(
            ok=self.ok,
            detail=self.detail,
            to_dict=lambda: {"ok": self.ok, "detail": self.detail, "action": "click"},
        )


def _make_runner(tmp: Path, queue, **kwargs):
    from aki_agent.approval_runner import ApprovalRunner
    from aki_agent.memory_store import MemoryStore
    from aki_agent.reminder_scheduler import ReminderScheduler
    from aki_agent.shell_tool import ShellExecutor

    store = kwargs.pop("memory_store", None) or MemoryStore(tmp / "mem.db")
    scheduler = kwargs.pop("reminder_scheduler", None) or ReminderScheduler(tmp / "rem.db", poll_interval_sec=30.0)
    shell = kwargs.pop("shell_executor", None) or ShellExecutor(
        {"shell_enabled": True, "shell_timeout_sec": 5, "file_roots": [str(tmp)]}, base_dir=tmp
    )
    browser = kwargs.pop("browser_controller", None) or _browser_controller(tmp)
    return ApprovalRunner(
        queue,
        memory_store=store,
        reminder_scheduler=scheduler,
        shell_executor=shell,
        browser_controller=browser,
        base_dir=tmp,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# 1. 계약 + 보이스 전용 회귀
# ---------------------------------------------------------------------------


class TestV1100Contract(unittest.TestCase):
    def test_version_example_config_changelog_spec_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.15.1")
        example = _example()
        self.assertEqual(example["version"], "1.15.1")

        changelog = PKG_ROOT / "CHANGELOG_v1.10.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "approval.list",
            "approval.decide",
            "ApprovalRunner",
            "detect_catastrophic",
            "재앙급",
            "민감 필드",
            "⏳ 승인 대기",
            "트레이",
            "보이스 전용",
        ):
            self.assertIn(token, text)

        spec = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.approval_runner", spec)

        # approval_runner.py는 표준 라이브러리만 사용한다(무거운 패키지 금지).
        src = (PKG_ROOT / "aki_agent" / "approval_runner.py").read_text(encoding="utf-8")
        for heavy in ("import requests", "import torch", "import numpy", "import PySide6", "from PySide6"):
            self.assertNotIn(heavy, src)

        # requirements.txt에 새 무거운 패키지가 들어가지 않았다.
        req = (PKG_ROOT / "requirements.txt").read_text(encoding="utf-8")
        active_lines = [ln.strip() for ln in req.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        for banned in ("PySide6", "playwright", "torch", "numpy", "uiautomation"):
            self.assertFalse(any(banned.lower() in ln.lower() for ln in active_lines), banned)

    def test_readme_and_config_load(self) -> None:
        from aki_agent.config import load_config

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.15.1", readme)
        self.assertIn("v1.11.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.10.0.md", readme)
        for token in (
            "approval.list",
            "approval.decide",
            "통합 실행기",
            "재앙급",
            "민감 필드",
            "⏳ 승인 대기",
            "보이스 전용",
        ):
            self.assertIn(token, readme)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root)
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.version, "1.15.1")

            # 기존 사용자 agent.json(버전 1.9.0)도 병합 로드로 도구 기본값이 채워진다.
            _copy_config_tree(root, agent_json={"version": "1.9.0", "tools": {"disabled": []}})
            cfg2 = load_config(base_dir=root)
            self.assertEqual(cfg2.tools.get("shell_enabled"), True)
            self.assertEqual(cfg2.tools.get("browser_enabled"), True)

    def test_v120_voice_only_regression(self) -> None:
        import ast

        popup_src = (PKG_ROOT / "aki_agent" / "wake_popup.py").read_text(encoding="utf-8")
        tree = ast.parse(popup_src)
        first = tree.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            popup_lines = popup_src.splitlines(keepends=True)
            popup = "".join(popup_lines[first.end_lineno :])
        else:
            popup = popup_src
        tray = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        self.assertNotIn('QPushButton("대화창 열기")', popup)
        self.assertNotIn("self.chat_btn", popup)
        self.assertNotIn("open_chat_clicked", popup)
        self.assertIn("self.pin_btn = QPushButton", popup)
        for banned in ("chat_dlg = QDialog", "act_chat", "QTextEdit", "self.chat_btn"):
            self.assertNotIn(banned, tray, banned)
        # 승인 다이얼로그 문구에 텍스트 입력칸이 없다(버튼 전용).
        self.assertIn("✅ 승인 및 실행", tray)
        self.assertIn("❌ 거부", tray)
        # 승인 다이얼로그는 버튼 전용 — 텍스트 입력 위젯이 없어야 한다.
        runner_src = (PKG_ROOT / "aki_agent" / "approval_runner.py").read_text(encoding="utf-8")
        for banned in ("QTextEdit", "QPlainTextEdit", "QLineEdit", "chat_dlg", "대화창 열기"):
            self.assertNotIn(banned, runner_src, banned)
        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("보이스 전용", readme)
        self.assertIn("v1.2.0 그대로 없습니다", readme)


# ---------------------------------------------------------------------------
# 2. ApprovalRunner 단위
# ---------------------------------------------------------------------------


class TestApprovalRunnerCore(unittest.TestCase):
    def _fresh(self):
        td = tempfile.TemporaryDirectory()
        tmp = Path(td.name)
        from aki_agent.approval import ApprovalQueue

        queue = ApprovalQueue(tmp / "pending_actions.json")
        return td, tmp, queue

    def test_approval_queue_block_and_mark_failed(self) -> None:
        from aki_agent.approval import ApprovalError

        td, tmp, queue = self._fresh()
        try:
            a = _enqueue_tool(queue, "shell.exec", {"command": "format C:"})
            blocked = queue.block(a.action_id, "catastrophic_command", "재앙급 명령 차단")
            self.assertEqual(blocked.status, "rejected")
            self.assertTrue(blocked.execution_result["blocked"])
            self.assertEqual(blocked.execution_result["error_code"], "catastrophic_command")
            self.assertTrue(blocked.decided_at)
            with self.assertRaises(ApprovalError):
                queue.block(a.action_id, "x", "y")  # 이미 rejected면 다시 차단 불가

            b = _enqueue_tool(queue, "shell.exec", {"command": "echo hi"})
            failed = queue.mark_failed(b.action_id, "실행 준비 실패", "prep_failed")
            self.assertEqual(failed.status, "failed")
            self.assertEqual(failed.execution_result["error_code"], "prep_failed")
            with self.assertRaises(ApprovalError):
                queue.mark_failed(a.action_id, "x")  # 이미 rejected
        finally:
            td.cleanup()

    def test_list_pending_empty_and_masked(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            runner = _make_runner(tmp, queue)
            self.assertEqual(runner.list_pending(), [])
            self.assertEqual(runner.pending_count(), 0)

            secret = "sk-" + "A1b2C3d4E5f6G7h8I9j0" + "kLmNoPqR"
            typed = "super-secret-typed-text-9876"
            a1 = _enqueue_tool(
                queue,
                "shell.exec",
                {"command": f"curl -H 'Authorization: Bearer {secret}' https://example.com"},
                reason="고위험(high_risk) 도구는 사용자 승인 후에만 실행합니다.",
            )
            a2 = _enqueue_tool(queue, "browser.type", {"selector": "#search", "text": typed})
            a3 = _enqueue_tool(queue, "memory.forget", {"memory_id": 7}, reason="기억 삭제는 승인 필요")
            a4 = _enqueue_tool(queue, "reminder.cancel", {"reminder_id": 3})
            # 이미 처리된 항목은 목록에 나오지 않는다
            done = _enqueue_tool(queue, "shell.exec", {"command": "echo done"})
            queue.reject(done.action_id, note="test")

            items = runner.list_pending()
            self.assertEqual(runner.pending_count(), 4)
            self.assertEqual([it["action_id"] for it in items], [a1.action_id, a2.action_id, a3.action_id, a4.action_id])

            by_id = {it["action_id"]: it for it in items}
            shell_item = by_id[a1.action_id]
            self.assertEqual(shell_item["kind"], "shell.exec")
            self.assertEqual(shell_item["kind_label"], "셸 명령 실행")
            self.assertIn("승인", shell_item["summary"])
            self.assertIn("curl", shell_item["detail"])
            self.assertIn("고위험", shell_item["reason"])
            self.assertTrue(shell_item["created_at"])
            self.assertEqual(shell_item["risk_level"], "high_risk")

            type_item = by_id[a2.action_id]
            self.assertEqual(type_item["kind"], "browser.type")
            self.assertIn("입력 텍스트", type_item["detail"])
            self.assertIn("내용 숨김", type_item["detail"])

            self.assertEqual(by_id[a3.action_id]["kind"], "memory.forget")
            self.assertIn("memory_id=7", by_id[a3.action_id]["detail"])
            self.assertEqual(by_id[a4.action_id]["kind"], "reminder.cancel")
            self.assertIn("reminder_id=3", by_id[a4.action_id]["detail"])

            dumped = json.dumps(items, ensure_ascii=False)
            self.assertNotIn(secret, dumped)
            self.assertNotIn(typed, dumped)
            self.assertNotIn("A1b2C3d4E5f6G7h8I9j0", dumped)
            self.assertIn("[REDACTED]", shell_item["detail"])
        finally:
            td.cleanup()

    def test_reject_records_rejected_and_zero_execution(self) -> None:
        from aki_agent.approval import ApprovalError

        td, tmp, queue = self._fresh()
        try:
            store = _make_runner(tmp, queue).memory_store
            entry = store.remember("거부되면 지워지면 안 되는 기억", kind="note")
            runner = _make_runner(tmp, queue, memory_store=store)
            a = _enqueue_tool(queue, "memory.forget", {"memory_id": entry.to_dict()["id"]})

            res = runner.decide(a.action_id, "reject")
            self.assertTrue(res["ok"])
            self.assertEqual(res["decision"], "reject")
            self.assertEqual(res["status"], "rejected")
            self.assertFalse(res["executed"])
            self.assertIn("거부", res["result_text"])
            self.assertEqual(queue.get(a.action_id).status, "rejected")
            # 실행 0건: 기억이 그대로 남아 있다
            self.assertIsNotNone(store.search("거부되면"))
            # 재거부·재승인 모두 차단
            again = runner.decide(a.action_id, "reject")
            self.assertFalse(again["ok"])
            self.assertEqual(again["error_code"], "already_processed")
            approve_after = runner.decide(a.action_id, "approve")
            self.assertFalse(approve_after["ok"])
            self.assertEqual(approve_after["error_code"], "already_processed")
            self.assertFalse(approve_after["executed"])
            self.assertEqual(queue.get(a.action_id).status, "rejected")
            # execute_pending_action으로도 실행 불가
            exe = runner.execute_pending_action(a.action_id)
            self.assertFalse(exe["ok"])
            self.assertEqual(exe["error_code"], "already_processed")
            self.assertIsNotNone(store.search("거부되면"))
        finally:
            td.cleanup()

    def test_invalid_decision_and_missing_id(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            runner = _make_runner(tmp, queue)
            a = _enqueue_tool(queue, "shell.exec", {"command": _shell_cmd("never")})
            bad = runner.decide(a.action_id, "delete")
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["error_code"], "invalid_decision")
            self.assertEqual(queue.get(a.action_id).status, "pending")
            empty = runner.decide("", "approve")
            self.assertEqual(empty["error_code"], "invalid_action_id")
            missing = runner.decide("nope123456", "approve")
            self.assertEqual(missing["error_code"], "not_found")
            # 승인 전 execute_pending_action은 실행하지 않는다
            not_approved = runner.execute_pending_action(a.action_id)
            self.assertFalse(not_approved["ok"])
            self.assertEqual(not_approved["error_code"], "not_approved")
            self.assertEqual(queue.get(a.action_id).status, "pending")
        finally:
            td.cleanup()

    def test_approve_shell_exec_runs_and_duplicate_blocked(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            runner = _make_runner(tmp, queue)
            a = _enqueue_tool(queue, "shell.exec", {"command": _shell_cmd("approval-ok-123")})
            res = runner.decide(a.action_id, "approve", note="테스트 승인")
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["executed"])
            self.assertEqual(res["status"], "executed")
            self.assertEqual(res["kind"], "shell.exec")
            self.assertIn("approval-ok-123", res["result"]["stdout"])
            self.assertIn("명령 실행 완료", res["result_text"])
            self.assertEqual(res["result"]["returncode"], 0)
            self.assertEqual(queue.get(a.action_id).status, "executed")

            dup = runner.decide(a.action_id, "approve")
            self.assertFalse(dup["ok"])
            self.assertEqual(dup["error_code"], "already_processed")
            self.assertFalse(dup["executed"])
            dup2 = runner.execute_pending_action(a.action_id)
            self.assertEqual(dup2["error_code"], "already_processed")
        finally:
            td.cleanup()

    def test_approve_memory_forget_and_reminder_cancel(self) -> None:
        from aki_agent.reminder_scheduler import ReminderScheduler

        td, tmp, queue = self._fresh()
        try:
            store = _make_runner(tmp, queue).memory_store
            entry = store.remember("잊어버릴 기억 내용", kind="note")
            sched = ReminderScheduler(tmp / "rem2.db", poll_interval_sec=30.0)
            rem = sched.add("취소할 리마인더", "10분 뒤")
            runner = _make_runner(tmp, queue, memory_store=store, reminder_scheduler=sched)

            a1 = _enqueue_tool(queue, "memory.forget", {"memory_id": entry.to_dict()["id"]})
            res1 = runner.decide(a1.action_id, "approve")
            self.assertTrue(res1["ok"], res1)
            self.assertTrue(res1["executed"])
            self.assertTrue(res1["result"]["deleted"])
            self.assertIn("기억 1건 삭제 완료", res1["result_text"])
            self.assertEqual(store.search("잊어버릴"), [])

            a2 = _enqueue_tool(queue, "reminder.cancel", {"reminder_id": rem.to_dict()["id"]})
            res2 = runner.decide(a2.action_id, "approve")
            self.assertTrue(res2["ok"], res2)
            self.assertTrue(res2["executed"])
            self.assertTrue(res2["result"]["cancelled"])
            self.assertIn("리마인더 취소 완료", res2["result_text"])
            self.assertEqual(sched.count_pending(), 0)
        finally:
            td.cleanup()

    def test_approve_browser_click_and_type(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            driver = _fake_driver()
            ctrl = _browser_controller(tmp, driver)
            ctrl.handle_open("https://example.com/")
            driver.calls.clear()
            runner = _make_runner(tmp, queue, browser_controller=ctrl)

            a1 = _enqueue_tool(queue, "browser.click", {"selector": "#search"})
            res1 = runner.decide(a1.action_id, "approve")
            self.assertTrue(res1["ok"], res1)
            self.assertTrue(res1["executed"])
            self.assertEqual(res1["result"]["status"], "clicked")
            self.assertIn("브라우저 클릭 완료", res1["result_text"])
            self.assertEqual([c for c in driver.calls if c[0] == "click"], [("click", "#search")])

            a2 = _enqueue_tool(queue, "browser.type", {"selector": "#search", "text": "아키 검색어"})
            res2 = runner.decide(a2.action_id, "approve")
            self.assertTrue(res2["ok"], res2)
            self.assertTrue(res2["executed"])
            self.assertEqual(res2["result"]["status"], "typed")
            self.assertEqual(res2["result"]["length"], 6)
            self.assertNotIn("아키 검색어", json.dumps(res2, ensure_ascii=False))
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [("type", "#search", "***")])
        finally:
            td.cleanup()

    def test_approve_browser_on_stdlib_fallback_returns_guidance(self) -> None:
        from aki_agent.browser_tools import StdlibReadOnlyDriver, UrlGuard

        td, tmp, queue = self._fresh()
        try:
            ctrl = _browser_controller(tmp, StdlibReadOnlyDriver(guard=UrlGuard(resolver=_resolver())))
            runner = _make_runner(tmp, queue, browser_controller=ctrl)
            a = _enqueue_tool(queue, "browser.click", {"selector": "#go"})
            res = runner.decide(a.action_id, "approve")
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["executed"])
            self.assertEqual(res["result"]["status"], "playwright_required")
            self.assertIn("Playwright", res["result"]["message"])
        finally:
            td.cleanup()

    def test_pilot_action_extra_handler_and_unsupported_kind(self) -> None:
        from aki_agent.approval_runner import ApprovalRunner

        td, tmp, queue = self._fresh()
        try:
            src = _make_runner(tmp, queue)
            pilot = _FakePilotEngine(queue, ok=True, detail="저장 버튼 클릭 완료")
            handled: list[str] = []
            runner = ApprovalRunner(
                queue,
                memory_store=src.memory_store,
                reminder_scheduler=src.reminder_scheduler,
                shell_executor=src._shell_executor,
                browser_controller=src._browser_controller,
                pilot_engine=pilot,
                extra_handlers={
                    "youtube_upload": lambda a: (handled.append(a.action_id) or {"uploaded": True, "title": "영상"})
                },
                base_dir=tmp,
            )

            pa = queue.enqueue(
                "pilot_action",
                "파일럿 승인 필요(risky_button): 저장 버튼 클릭",
                {
                    "command": {"action": "click", "ref": "e12"},
                    "target": "저장 버튼",
                    "risk_level": "high_risk",
                    "reason": "위험 버튼은 승인이 필요합니다.",
                    "matched_rule": "risky_button",
                },
            )
            items = {it["action_id"]: it for it in runner.list_pending()}
            self.assertEqual(items[pa.action_id]["kind"], "pilot_action")
            self.assertIn("저장 버튼", items[pa.action_id]["detail"])
            res_p = runner.decide(pa.action_id, "approve")
            self.assertTrue(res_p["ok"], res_p)
            self.assertTrue(res_p["executed"])
            self.assertEqual(pilot.calls, [pa.action_id])
            self.assertIn("저장 버튼 클릭 완료", res_p["result_text"])

            ya = queue.enqueue("youtube_upload", "유튜브 업로드 승인 요청", {"title": "영상", "privacy": "private"})
            res_y = runner.decide(ya.action_id, "approve")
            self.assertTrue(res_y["ok"], res_y)
            self.assertTrue(res_y["executed"])
            self.assertTrue(res_y["result"]["uploaded"])
            self.assertEqual(handled, [ya.action_id])

            sa = queue.enqueue("skydive_control", "PC 조작: 클릭", {"plan": [{"op": "click", "x": 1, "y": 1}]})
            res_s = runner.decide(sa.action_id, "approve")
            self.assertFalse(res_s["ok"])
            self.assertTrue(res_s["blocked"])
            self.assertEqual(res_s["error_code"], "unsupported_kind")
            self.assertEqual(queue.get(sa.action_id).status, "rejected")
        finally:
            td.cleanup()

    def test_execute_pending_action_for_preapproved_and_result_caps(self) -> None:
        from aki_agent.approval_runner import ApprovalRunner

        td, tmp, queue = self._fresh()
        try:
            big = "sk-" + "Z" * 30 + " " + ("가" * 3000)
            runner = ApprovalRunner(
                queue,
                extra_handlers={"file_overwrite": lambda a: {"note": big, "items": list(range(50))}},
                base_dir=tmp,
            )
            a = queue.enqueue("file_overwrite", "파일 덮어쓰기 승인", {"path": "a.txt"})
            queue.approve(a.action_id, note="외부 승인")
            res = runner.execute_pending_action(a.action_id)
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["executed"])
            dumped = json.dumps(res, ensure_ascii=False)
            self.assertNotIn("Z" * 30, dumped)
            self.assertIn("[REDACTED]", dumped)
            self.assertLessEqual(len(res["result"]["note"]), 1200)
            self.assertLessEqual(len(res["result"]["items"]), 21)  # 20개 + 생략 표시
            self.assertLessEqual(len(res["result_text"]), 400)
            self.assertEqual(queue.get(a.action_id).status, "executed")
        finally:
            td.cleanup()

    def test_concurrent_approve_executes_once(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            store = _make_runner(tmp, queue).memory_store
            entry = store.remember("동시 승인 테스트 기억", kind="note")
            runner = _make_runner(tmp, queue, memory_store=store)
            a = _enqueue_tool(queue, "memory.forget", {"memory_id": entry.to_dict()["id"]})
            results: list[dict] = []
            lock = threading.Lock()

            def _worker():
                r = runner.decide(a.action_id, "approve")
                with lock:
                    results.append(r)

            threads = [threading.Thread(target=_worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            self.assertEqual(len(results), 4)
            ok_count = sum(1 for r in results if r.get("ok") and r.get("executed"))
            self.assertEqual(ok_count, 1, results)
            self.assertEqual(queue.get(a.action_id).status, "executed")
            self.assertEqual(store.search("동시 승인"), [])
        finally:
            td.cleanup()


# ---------------------------------------------------------------------------
# 3. 재앙급 명령 · 민감 필드 차단 (승인으로도 불가)
# ---------------------------------------------------------------------------


class TestSafetyRecheck(unittest.TestCase):
    CATASTROPHIC = [
        "format C:",
        "del /s C:\\Temp\\*.*",
        "rmdir /s C:\\Users",
        "Remove-Item -Recurse -Force C:\\Temp",
        "Remove-Item C:\\Temp -Force -Recurse",
        "reg delete HKLM\\Software\\Test",
        "cipher /w C:\\",
        "shutdown /s /t 0",
        "diskpart",
        "bcdedit /delete",
        "mkfs.ext4 /dev/sda1",
        "dd if=/dev/zero of=/dev/sda",
        "rm -rf /",
    ]

    def _fresh(self):
        td = tempfile.TemporaryDirectory()
        tmp = Path(td.name)
        from aki_agent.approval import ApprovalQueue

        return td, tmp, ApprovalQueue(tmp / "pending_actions.json")

    def test_catastrophic_shell_commands_blocked_even_after_approval(self) -> None:
        from aki_agent.shell_tool import ShellExecutor

        td, tmp, queue = self._fresh()
        try:
            runner = _make_runner(tmp, queue)
            for cmd in self.CATASTROPHIC:
                a = _enqueue_tool(queue, "shell.exec", {"command": cmd})
                self.assertEqual(queue.get(a.action_id).status, "pending")
                res = runner.decide(a.action_id, "approve")
                self.assertFalse(res["ok"], f"{cmd}: {res}")
                self.assertTrue(res["blocked"], f"{cmd}: {res}")
                self.assertFalse(res["executed"], f"{cmd}: {res}")
                self.assertEqual(res["error_code"], "catastrophic_command", f"{cmd}: {res}")
                self.assertEqual(res["status"], "rejected", cmd)
                final = queue.get(a.action_id)
                self.assertEqual(final.status, "rejected", cmd)
                self.assertTrue(final.execution_result["blocked"])
                self.assertEqual(final.execution_result["error_code"], "catastrophic_command")
                # 다시 승인 시도해도 차단
                again = runner.decide(a.action_id, "approve")
                self.assertFalse(again["ok"])
                self.assertEqual(again["error_code"], "already_processed")
                # execute_pending_action으로도 실행 불가
                exe = runner.execute_pending_action(a.action_id)
                self.assertEqual(exe["error_code"], "already_processed")

            # 승인 상태로 몰래 바꿔 두고 실행 경로를 불러도 ShellExecutor가 다시 막는다(2차 방어선).
            ex = runner._shell_executor
            a2 = _enqueue_tool(queue, "shell.exec", {"command": "Remove-Item -Recurse -Force C:\\Temp"})
            queue.approve(a2.action_id)
            with self.assertRaises(Exception):
                ex.execute_approved(queue, a2.action_id)
            # ApprovalRunner를 통해선 rejected + blocked로 확정된다
            res2 = runner.execute_pending_action(a2.action_id)
            self.assertFalse(res2["ok"])
            self.assertTrue(res2["blocked"])
            self.assertEqual(res2["error_code"], "catastrophic_command")
            self.assertEqual(queue.get(a2.action_id).status, "rejected")

            # 안전한 명령은 정상 실행된다(대조군)
            ok_cmd = _shell_cmd("safe-ok-77")
            a3 = _enqueue_tool(queue, "shell.exec", {"command": ok_cmd})
            res3 = runner.decide(a3.action_id, "approve")
            self.assertTrue(res3["ok"], res3)
            self.assertIn("safe-ok-77", res3["result"]["stdout"])
        finally:
            td.cleanup()

    def test_sensitive_browser_type_fields_blocked_even_after_approval(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            driver = _fake_driver()
            ctrl = _browser_controller(tmp, driver)
            ctrl.handle_open("https://example.com/")
            driver.calls.clear()
            runner = _make_runner(tmp, queue, browser_controller=ctrl)

            cases = [
                ("#pw", {"text": "hunter2"}),
                ("#card", {"text": "4111111111111111"}),
                ("#cc", {"text": "4111 1111 1111 1111"}),
                ("input[type=password]", {"text": "hunter2"}),
                ("#search", {"text": "x", "autocomplete": "cc-number"}),
                ("#search", {"text": "x", "name": "user_password"}),
                ("#search", {"text": "x", "placeholder": "인증번호 6자리"}),
            ]
            for sel, extra in cases:
                args = {"selector": sel, **extra}
                a = _enqueue_tool(queue, "browser.type", args)
                res = runner.decide(a.action_id, "approve")
                self.assertFalse(res["ok"], f"{sel}: {res}")
                self.assertTrue(res["blocked"], f"{sel}: {res}")
                self.assertFalse(res["executed"], f"{sel}: {res}")
                self.assertEqual(res["error_code"], "sensitive_field", f"{sel}: {res}")
                self.assertEqual(queue.get(a.action_id).status, "rejected")
                self.assertEqual([c for c in driver.calls if c[0] == "type"], [], sel)
                dumped = json.dumps(res, ensure_ascii=False)
                self.assertNotIn("hunter2", dumped)
                self.assertNotIn("4111111111111111", dumped)
                self.assertNotIn("4111 1111 1111 1111", dumped)

            # 승인 상태로 바꿔 둔 항목도 BrowserController.execute_approved가 다시 막는다(2차 방어선)
            a2 = _enqueue_tool(queue, "browser.type", {"selector": "#pw", "text": "hunter2"})
            queue.approve(a2.action_id)
            with self.assertRaises(Exception):
                ctrl.execute_approved(queue, a2.action_id)
            self.assertEqual(queue.get(a2.action_id).status, "failed")
            # 승인 상태로 남아 있는 새 민감 항목은 execute_pending_action에서 rejected+blocked로 확정된다
            a2b = _enqueue_tool(queue, "browser.type", {"selector": "#pw", "text": "hunter2"})
            queue.approve(a2b.action_id)
            res2 = runner.execute_pending_action(a2b.action_id)
            self.assertFalse(res2["ok"])
            self.assertTrue(res2["blocked"])
            self.assertEqual(res2["error_code"], "sensitive_field")
            self.assertEqual(queue.get(a2b.action_id).status, "rejected")
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [])

            # 민감하지 않은 필드(#email)는 승인 후 정상 입력된다(대조군)
            a3 = _enqueue_tool(queue, "browser.type", {"selector": "#email", "text": "aki@example.com"})
            res3 = runner.decide(a3.action_id, "approve")
            self.assertTrue(res3["ok"], res3)
            self.assertTrue(res3["executed"])
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [("type", "#email", "***")])
        finally:
            td.cleanup()


# ---------------------------------------------------------------------------
# 4. job_watcher 원격 우체통 approval.list / approval.decide
# ---------------------------------------------------------------------------


class TestMailboxApprovalActions(unittest.TestCase):
    def _watcher(self, root: Path, **kwargs):
        from aki_agent.job_watcher import JobWatcher

        return JobWatcher({"enabled": True, "remote_jobs_dir": str(root / "jobs")}, base_dir=root, **kwargs)

    def _fresh(self):
        td = tempfile.TemporaryDirectory()
        tmp = Path(td.name)
        from aki_agent.approval import ApprovalQueue

        queue = ApprovalQueue(tmp / "pending_actions.json")
        return td, tmp, queue

    def test_whitelist_contains_approval_actions(self) -> None:
        from aki_agent.job_watcher import ALLOWED_ACTIONS

        self.assertIn("approval.list", ALLOWED_ACTIONS)
        self.assertIn("approval.decide", ALLOWED_ACTIONS)
        self.assertEqual(len(ALLOWED_ACTIONS), 14)

    def test_approval_list_empty_and_without_provider(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            watcher = self._watcher(tmp, approval_list_provider=lambda: [])
            res = watcher.execute_job_dict({"request_id": "alist-1", "action": "approval.list"})
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["readonly"])
            self.assertTrue(out["available"])
            self.assertEqual(out["count"], 0)
            self.assertEqual(out["items"], [])
            self.assertEqual(out["version"], "1.15.1")

            watcher2 = self._watcher(tmp)
            res2 = watcher2.execute_job_dict({"request_id": "alist-2", "action": "approval.list"})
            self.assertEqual(res2.status, "done")
            self.assertFalse(res2.result["available"])
            self.assertEqual(res2.result["count"], 0)
            self.assertIn("detail", res2.result)

            def boom():
                raise RuntimeError("approval boom")

            watcher3 = self._watcher(tmp, approval_list_provider=boom)
            res3 = watcher3.execute_job_dict({"request_id": "alist-3", "action": "approval.list"})
            self.assertEqual(res3.status, "done")
            self.assertFalse(res3.result["available"])
            self.assertIn("approval boom", res3.result["detail"])
        finally:
            td.cleanup()

    def test_approval_list_masks_and_does_not_modify(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            runner = _make_runner(tmp, queue)
            secret = "sk-" + "Q1w2E3r4T5y6U7i8O9p0" + "aBcDeFgH"
            typed = "my-typed-password-like-text-4455"
            a1 = _enqueue_tool(queue, "shell.exec", {"command": f"curl -H 'Authorization: Bearer {secret}' https://example.com"})
            a2 = _enqueue_tool(queue, "browser.type", {"selector": "#search", "text": typed})
            a3 = queue.enqueue(
                "pilot_action",
                "파일럿 승인 필요(risky_button): 저장 버튼 클릭",
                {"command": {"action": "click"}, "target": "저장 버튼", "reason": "위험 버튼", "matched_rule": "risky_button"},
            )
            watcher = self._watcher(tmp, approval_list_provider=runner.list_pending)
            res = watcher.execute_job_dict({"request_id": "alist-4", "action": "approval.list"})
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["available"])
            self.assertEqual(out["count"], 3)
            by_id = {it["action_id"]: it for it in out["items"]}
            self.assertEqual(set(by_id), {a1.action_id, a2.action_id, a3.action_id})
            self.assertEqual(by_id[a1.action_id]["kind"], "shell.exec")
            self.assertTrue(by_id[a1.action_id]["created_at"])
            self.assertIn("고위험", by_id[a1.action_id]["reason"])
            self.assertEqual(by_id[a2.action_id]["kind"], "browser.type")
            self.assertEqual(by_id[a3.action_id]["kind"], "pilot_action")
            dumped = json.dumps(out, ensure_ascii=False)
            self.assertNotIn(secret, dumped)
            self.assertNotIn("Q1w2E3r4T5y6U7i8O9p0", dumped)
            self.assertNotIn(typed, dumped)
            # 읽기 전용 — 상태가 그대로 pending
            for act in queue.list_actions():
                self.assertEqual(act.status, "pending")
        finally:
            td.cleanup()

    def test_approval_decide_reject_through_mailbox(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            store = _make_runner(tmp, queue).memory_store
            entry = store.remember("원격 거부 테스트 기억", kind="note")
            runner = _make_runner(tmp, queue, memory_store=store)
            a = _enqueue_tool(queue, "memory.forget", {"memory_id": entry.to_dict()["id"]})
            watcher = self._watcher(tmp, approval_list_provider=runner.list_pending, approval_decider=runner.decide)
            res = watcher.execute_job_dict(
                {
                    "request_id": "adecide-reject-1",
                    "action": "approval.decide",
                    "payload": {"action_id": a.action_id, "decision": "reject"},
                }
            )
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["ok"])
            self.assertEqual(out["executed"], False)
            self.assertEqual(out["decision"], "reject")
            self.assertEqual(out["status"], "rejected")
            self.assertEqual(out["action_id"], a.action_id)
            self.assertEqual(queue.get(a.action_id).status, "rejected")
            self.assertIsNotNone(store.search("원격 거부"))
            # 이미 거부된 항목 재처리 차단
            res2 = watcher.execute_job_dict(
                {
                    "request_id": "adecide-reject-2",
                    "action": "approval.decide",
                    "payload": {"action_id": a.action_id, "decision": "reject"},
                }
            )
            self.assertEqual(res2.status, "failed")
            self.assertEqual(res2.error_code, "already_processed")
        finally:
            td.cleanup()

    def test_approval_decide_approve_shell_and_duplicate_blocked(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            runner = _make_runner(tmp, queue)
            a = _enqueue_tool(queue, "shell.exec", {"command": _shell_cmd("remote-approve-456")})
            watcher = self._watcher(tmp, approval_list_provider=runner.list_pending, approval_decider=runner.decide)
            res = watcher.execute_job_dict(
                {
                    "request_id": "adecide-shell-1",
                    "action": "approval.decide",
                    "payload": {"action_id": a.action_id, "decision": "approve"},
                }
            )
            self.assertEqual(res.status, "done", res.error)
            out = res.result
            self.assertTrue(out["ok"])
            self.assertTrue(out["executed"])
            self.assertEqual(out["status"], "executed")
            self.assertEqual(out["action"], "approval.decide")
            self.assertIn("remote-approve-456", out["result"]["stdout"])
            self.assertIn("명령 실행 완료", out["result_text"])
            self.assertEqual(queue.get(a.action_id).status, "executed")

            # 같은 action_id를 새 request_id로 다시 승인해도 재실행 차단
            res2 = watcher.execute_job_dict(
                {
                    "request_id": "adecide-shell-2",
                    "action": "approval.decide",
                    "payload": {"action_id": a.action_id, "decision": "approve"},
                }
            )
            self.assertEqual(res2.status, "failed")
            self.assertEqual(res2.error_code, "already_processed")
            self.assertFalse(res2.result.get("executed", False))
        finally:
            td.cleanup()

    def test_approval_decide_approve_memory_reminder_browser(self) -> None:
        from aki_agent.reminder_scheduler import ReminderScheduler

        td, tmp, queue = self._fresh()
        try:
            store = _make_runner(tmp, queue).memory_store
            entry = store.remember("원격 승인으로 지울 기억", kind="note")
            sched = ReminderScheduler(tmp / "rem-remote.db", poll_interval_sec=30.0)
            rem = sched.add("원격 승인으로 취소할 리마인더", "10분 뒤")
            driver = _fake_driver()
            ctrl = _browser_controller(tmp, driver)
            ctrl.handle_open("https://example.com/")
            driver.calls.clear()
            runner = _make_runner(tmp, queue, memory_store=store, reminder_scheduler=sched, browser_controller=ctrl)
            watcher = self._watcher(tmp, approval_list_provider=runner.list_pending, approval_decider=runner.decide)

            a1 = _enqueue_tool(queue, "memory.forget", {"memory_id": entry.to_dict()["id"]})
            r1 = watcher.execute_job_dict(
                {"request_id": "adecide-mem-1", "action": "approval.decide", "payload": {"action_id": a1.action_id, "decision": "approve"}}
            )
            self.assertEqual(r1.status, "done", r1.error)
            self.assertTrue(r1.result["result"]["deleted"])
            self.assertEqual(store.search("원격 승인으로"), [])

            a2 = _enqueue_tool(queue, "reminder.cancel", {"reminder_id": rem.to_dict()["id"]})
            r2 = watcher.execute_job_dict(
                {"request_id": "adecide-rem-1", "action": "approval.decide", "payload": {"action_id": a2.action_id, "decision": "approve"}}
            )
            self.assertEqual(r2.status, "done", r2.error)
            self.assertTrue(r2.result["result"]["cancelled"])
            self.assertEqual(sched.count_pending(), 0)

            a3 = _enqueue_tool(queue, "browser.click", {"selector": "#search"})
            r3 = watcher.execute_job_dict(
                {"request_id": "adecide-click-1", "action": "approval.decide", "payload": {"action_id": a3.action_id, "decision": "approve"}}
            )
            self.assertEqual(r3.status, "done", r3.error)
            self.assertEqual(r3.result["result"]["status"], "clicked")
            self.assertEqual([c for c in driver.calls if c[0] == "click"], [("click", "#search")])

            a4 = _enqueue_tool(queue, "browser.type", {"selector": "#search", "text": "원격 입력값"})
            r4 = watcher.execute_job_dict(
                {"request_id": "adecide-type-1", "action": "approval.decide", "payload": {"action_id": a4.action_id, "decision": "approve"}}
            )
            self.assertEqual(r4.status, "done", r4.error)
            self.assertEqual(r4.result["result"]["status"], "typed")
            self.assertNotIn("원격 입력값", json.dumps(r4.result, ensure_ascii=False))
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [("type", "#search", "***")])
        finally:
            td.cleanup()

    def test_approval_decide_blocks_catastrophic_and_sensitive_through_mailbox(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            driver = _fake_driver()
            ctrl = _browser_controller(tmp, driver)
            ctrl.handle_open("https://example.com/")
            driver.calls.clear()
            runner = _make_runner(tmp, queue, browser_controller=ctrl)
            watcher = self._watcher(tmp, approval_list_provider=runner.list_pending, approval_decider=runner.decide)

            for i, cmd in enumerate(["format C:", "del /s C:\\Temp\\*", "Remove-Item -Recurse -Force C:\\Temp"]):
                a = _enqueue_tool(queue, "shell.exec", {"command": cmd})
                res = watcher.execute_job_dict(
                    {
                        "request_id": f"adecide-cat-{i}",
                        "action": "approval.decide",
                        "payload": {"action_id": a.action_id, "decision": "approve"},
                    }
                )
                self.assertEqual(res.status, "failed", f"{cmd}: {res.to_dict()}")
                self.assertEqual(res.error_code, "catastrophic_command", cmd)
                self.assertTrue(res.result.get("blocked"))
                self.assertFalse(res.result.get("executed", False))
                self.assertEqual(queue.get(a.action_id).status, "rejected")

            a2 = _enqueue_tool(queue, "browser.type", {"selector": "#pw", "text": "hunter2"})
            r2 = watcher.execute_job_dict(
                {"request_id": "adecide-sens-1", "action": "approval.decide", "payload": {"action_id": a2.action_id, "decision": "approve"}}
            )
            self.assertEqual(r2.status, "failed")
            self.assertEqual(r2.error_code, "sensitive_field")
            self.assertTrue(r2.result.get("blocked"))
            self.assertEqual([c for c in driver.calls if c[0] == "type"], [])
            self.assertEqual(queue.get(a2.action_id).status, "rejected")
            self.assertNotIn("hunter2", json.dumps(r2.to_dict(), ensure_ascii=False))
        finally:
            td.cleanup()

    def test_approval_decide_security_guards(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            runner = _make_runner(tmp, queue)
            watcher = self._watcher(tmp, approval_list_provider=runner.list_pending, approval_decider=runner.decide)

            # decision 화이트리스트 밖
            res = watcher.execute_job_dict(
                {"request_id": "aguard-1", "action": "approval.decide", "payload": {"action_id": "abc1234567", "decision": "maybe"}}
            )
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.error_code, "invalid_decision")
            # 금지 단어가 decision에 들어오면 기존 금지 페이로드 가드가 먼저 차단한다
            res_del = watcher.execute_job_dict(
                {"request_id": "aguard-1b", "action": "approval.decide", "payload": {"action_id": "abc1234567", "decision": "delete"}}
            )
            self.assertEqual(res_del.status, "failed")
            self.assertEqual(res_del.error_code, "forbidden_delete")

            # action_id 누락
            res2 = watcher.execute_job_dict(
                {"request_id": "aguard-2", "action": "approval.decide", "payload": {"decision": "approve"}}
            )
            self.assertEqual(res2.status, "failed")
            self.assertEqual(res2.error_code, "invalid_action_id")

            # action_id 형식 오류
            res3 = watcher.execute_job_dict(
                {"request_id": "aguard-3", "action": "approval.decide", "payload": {"action_id": "bad id!!", "decision": "approve"}}
            )
            self.assertEqual(res3.status, "failed")
            self.assertEqual(res3.error_code, "invalid_action_id")

            # 존재하지 않는 action_id
            res4 = watcher.execute_job_dict(
                {"request_id": "aguard-4", "action": "approval.decide", "payload": {"action_id": "deadbeef00", "decision": "approve"}}
            )
            self.assertEqual(res4.status, "failed")
            self.assertEqual(res4.error_code, "not_found")

            # 추가 필드 주입(임의 실행 키) → 기존 금지 페이로드 가드가 차단
            res5 = watcher.execute_job_dict(
                {
                    "request_id": "aguard-5",
                    "action": "approval.decide",
                    "payload": {"action_id": "deadbeef00", "decision": "approve", "cmd": "powershell whoami"},
                }
            )
            self.assertEqual(res5.status, "failed")
            self.assertEqual(res5.error_code, "forbidden_shell_exec")

            # 허용되지 않은 추가 필드 → invalid_approval_payload
            res6 = watcher.execute_job_dict(
                {
                    "request_id": "aguard-6",
                    "action": "approval.decide",
                    "payload": {"action_id": "deadbeef00", "decision": "approve", "extra": "x"},
                }
            )
            self.assertEqual(res6.status, "failed")
            self.assertEqual(res6.error_code, "invalid_approval_payload")

            # approval_decider 미연결 → approval_unavailable
            watcher2 = self._watcher(tmp)
            res7 = watcher2.execute_job_dict(
                {"request_id": "aguard-7", "action": "approval.decide", "payload": {"action_id": "deadbeef00", "decision": "approve"}}
            )
            self.assertEqual(res7.status, "failed")
            self.assertEqual(res7.error_code, "approval_unavailable")

            # 결과는 민감값 마스킹·길이 상한을 거친다
            long_secret = "sk-" + "M" * 30 + " " + ("하" * 4000)

            def _decider(aid, dec):
                return {
                    "ok": True,
                    "action_id": aid,
                    "kind": "shell.exec",
                    "decision": dec,
                    "status": "executed",
                    "executed": True,
                    "blocked": False,
                    "error_code": "",
                    "error": "",
                    "summary": "요약",
                    "result_text": long_secret,
                    "result": {"stdout": long_secret, "rows": list(range(40))},
                    "unexpected": "should-be-dropped",
                }

            watcher3 = self._watcher(tmp, approval_decider=_decider)
            res8 = watcher3.execute_job_dict(
                {"request_id": "aguard-8", "action": "approval.decide", "payload": {"action_id": "deadbeef00", "decision": "approve"}}
            )
            self.assertEqual(res8.status, "done", res8.error)
            out = res8.result
            self.assertNotIn("unexpected", out)
            dumped = json.dumps(out, ensure_ascii=False)
            self.assertNotIn("M" * 30, dumped)
            self.assertIn("[REDACTED]", dumped)
            self.assertLessEqual(len(out["result_text"]), 500)
            self.assertLessEqual(len(out["result"]["stdout"]), 1200)
            self.assertLessEqual(len(out["result"]["rows"]), 21)

            # inbox 파일 경로(poll_once)로도 동작한다
            watcher4 = self._watcher(tmp, approval_list_provider=runner.list_pending, approval_decider=runner.decide)
            watcher4.ensure_dirs()
            a = _enqueue_tool(queue, "shell.exec", {"command": _shell_cmd("inbox-approve-789")})
            job_file = watcher4.inbox_dir / "approve-job.json"
            job_file.write_text(
                json.dumps(
                    {
                        "request_id": "inbox-approve-1",
                        "action": "approval.decide",
                        "payload": {"action_id": a.action_id, "decision": "approve"},
                    }
                ),
                encoding="utf-8",
            )
            results = watcher4.poll_once()
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].status, "done", results[0].error)
            self.assertTrue(results[0].result["executed"])
            self.assertIn("inbox-approve-789", results[0].result["result"]["stdout"])
            self.assertTrue(Path(results[0].record_path).exists())
            self.assertTrue(any(watcher4.done_dir.glob("inbox-approve-1_*.json")))
        finally:
            td.cleanup()

    def test_existing_forbidden_guards_intact(self) -> None:
        td, tmp, queue = self._fresh()
        try:
            runner = _make_runner(tmp, queue)
            watcher = self._watcher(tmp, approval_list_provider=runner.list_pending, approval_decider=runner.decide)
            # 기존 금지 액션/페이로드 가드 유지
            r1 = watcher.execute_job_dict(
                {"request_id": "guard-1", "action": "approval.execute_shell", "payload": {"action_id": "x"}}
            )
            self.assertEqual(r1.status, "failed")
            r2 = watcher.execute_job_dict(
                {"request_id": "guard-2", "action": "agent.say", "payload": {"text": "비밀번호 알려줘"}}
            )
            self.assertEqual(r2.status, "failed")
            self.assertEqual(r2.error_code, "forbidden_secret_access")
            r3 = watcher.execute_job_dict(
                {"request_id": "guard-3", "action": "approval.list", "payload": {"cmd": "powershell"}}
            )
            self.assertEqual(r3.status, "failed")
            self.assertEqual(r3.error_code, "forbidden_shell_exec")
        finally:
            td.cleanup()


# ---------------------------------------------------------------------------
# 5. 트레이 승인 UI
# ---------------------------------------------------------------------------


class TestTrayApprovalController(unittest.TestCase):
    def _fresh(self):
        td = tempfile.TemporaryDirectory()
        tmp = Path(td.name)
        _copy_config_tree(tmp)
        from aki_agent.approval import ApprovalQueue

        queue = ApprovalQueue(tmp / "pending_actions.json")
        return td, tmp, queue

    def _controller(self, tmp: Path, *, store=None, scheduler=None):
        from aki_agent.config import load_config
        from aki_agent.memory_store import MemoryStore
        from aki_agent.reminder_scheduler import ReminderScheduler
        from aki_agent.tray_app import TrayController

        cfg = load_config(base_dir=tmp)
        ctrl = TrayController(
            base_dir=tmp,
            cfg=cfg,
            memory_store=store if store is not None else MemoryStore(tmp / "mem.db"),
            reminder_scheduler=scheduler if scheduler is not None else ReminderScheduler(tmp / "rem.db", poll_interval_sec=30.0),
            pilot_engine=_FakePilotEngine(None),
        )
        return ctrl

    def test_menu_label_format(self) -> None:
        from aki_agent.tray_app import format_approval_menu_label

        self.assertEqual(format_approval_menu_label(0), "⏳ 승인 대기 (0건)")
        self.assertEqual(format_approval_menu_label(3), "⏳ 승인 대기 (3건)")
        self.assertEqual(format_approval_menu_label(None), "⏳ 승인 대기 (0건)")
        self.assertEqual(format_approval_menu_label("bad"), "⏳ 승인 대기 (0건)")
        self.assertEqual(format_approval_menu_label(-5), "⏳ 승인 대기 (0건)")

    def test_format_approval_card(self) -> None:
        from aki_agent.tray_app import format_approval_card

        card = format_approval_card(
            {
                "action_id": "abc1234567",
                "kind": "shell.exec",
                "kind_label": "셸 명령 실행",
                "summary": "도구 'shell.exec' 실행 승인 요청",
                "detail": "echo hi",
                "reason": "고위험",
                "created_at": "2026-12-29T15:00:00+00:00",
            }
        )
        self.assertEqual(card["header"], "셸 명령 실행 · 승인 번호 abc1234567")
        self.assertEqual(card["summary"], "도구 'shell.exec' 실행 승인 요청")
        self.assertEqual(card["detail"], "실행 대상: echo hi")
        self.assertEqual(card["reason"], "위험 사유: 고위험")
        self.assertTrue(card["created_at"].startswith("생성: "))
        self.assertEqual(card["approve_text"], "✅ 승인 및 실행")
        self.assertEqual(card["reject_text"], "❌ 거부")

    def test_controller_count_list_decide_notify_appearance(self) -> None:
        from aki_agent.memory_store import MemoryStore

        td, tmp, queue = self._fresh()
        try:
            store = MemoryStore(tmp / "mem.db")
            ctrl = self._controller(tmp, store=store)
            notes: list[tuple[str, str]] = []
            appearance: list[dict] = []
            ctrl.approval_notify_hook = lambda title, body: notes.append((title, body))
            ctrl.appearance_bridge.subscribe(lambda msg: appearance.append(dict(msg)))

            # 빈 큐
            self.assertEqual(ctrl.pending_approval_count(), 0)
            self.assertEqual(ctrl.approval_menu_label(), "⏳ 승인 대기 (0건)")
            self.assertEqual(ctrl.list_pending_approvals(), [])

            entry = store.remember("트레이에서 지울 기억", kind="note")
            a1 = _enqueue_tool(queue, "memory.forget", {"memory_id": entry.to_dict()["id"]})
            a2 = _enqueue_tool(queue, "shell.exec", {"command": _shell_cmd("tray-approve-321")})
            a3 = _enqueue_tool(queue, "shell.exec", {"command": "format C:"})

            self.assertEqual(ctrl.pending_approval_count(), 3)
            self.assertEqual(ctrl.approval_menu_label(), "⏳ 승인 대기 (3건)")
            listed = ctrl.list_pending_approvals()
            self.assertEqual(len(listed), 3)
            self.assertEqual([it["action_id"] for it in listed], [a1.action_id, a2.action_id, a3.action_id])

            # 1) 거부 — 실행 0건, 알림
            rej = ctrl.decide_approval(a1.action_id, "reject")
            self.assertTrue(rej["ok"], rej)
            self.assertEqual(rej["status"], "rejected")
            self.assertFalse(rej["executed"])
            self.assertEqual(queue.get(a1.action_id).status, "rejected")
            self.assertIsNotNone(store.search("트레이에서 지울 기억"))
            self.assertEqual(len(notes), 1)
            self.assertIn("거부", notes[-1][0])
            self.assertEqual(ctrl.pending_approval_count(), 2)
            self.assertEqual(ctrl.approval_menu_label(), "⏳ 승인 대기 (2건)")
            self.assertEqual(ctrl.last_approval_outcome["action_id"], a1.action_id)

            # 2) 승인 및 실행 — shell.exec 실행 + 알림 + 외형 talking/happy
            appearance.clear()
            appr = ctrl.decide_approval(a2.action_id, "approve")
            self.assertTrue(appr["ok"], appr)
            self.assertTrue(appr["executed"])
            self.assertIn("tray-approve-321", appr["result"]["stdout"])
            self.assertEqual(queue.get(a2.action_id).status, "executed")
            self.assertEqual(len(notes), 2)
            self.assertIn("승인 및 실행 완료", notes[-1][0])
            self.assertIn("명령 실행 완료", notes[-1][1])
            self.assertTrue(any(m.get("base") == "talking" and m.get("emotion") == "happy" for m in appearance), appearance)
            self.assertEqual(ctrl.approval_menu_label(), "⏳ 승인 대기 (1건)")

            # 3) 재앙급 명령 승인 시도 → 차단 + 알림(차단) + 외형 sad
            appearance.clear()
            blocked = ctrl.decide_approval(a3.action_id, "approve", source="remote")
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked["blocked"])
            self.assertEqual(blocked["error_code"], "catastrophic_command")
            self.assertEqual(queue.get(a3.action_id).status, "rejected")
            self.assertEqual(len(notes), 3)
            self.assertIn("차단", notes[-1][0])
            self.assertTrue(any(m.get("base") == "idle" and m.get("emotion") == "sad" for m in appearance), appearance)
            self.assertEqual(ctrl.pending_approval_count(), 0)
            self.assertEqual(ctrl.approval_menu_label(), "⏳ 승인 대기 (0건)")

            # 4) 중복 승인 차단
            dup = ctrl.decide_approval(a2.action_id, "approve")
            self.assertFalse(dup["ok"])
            self.assertEqual(dup["error_code"], "already_processed")
        finally:
            td.cleanup()

    def test_controller_receives_forget_approval(self) -> None:
        from aki_agent.memory_store import MemoryStore

        td, tmp, queue = self._fresh()
        try:
            store = MemoryStore(tmp / "mem.db")
            entry = store.remember("트레이 승인으로 삭제", kind="note")
            ctrl = self._controller(tmp, store=store)
            a = _enqueue_tool(queue, "memory.forget", {"memory_id": entry.to_dict()["id"]})
            res = ctrl.decide_approval(a.action_id, "approve")
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["executed"])
            self.assertEqual(res["status"], "executed")
            self.assertEqual(store.search("트레이 승인으로"), [])
        finally:
            td.cleanup()

    def test_start_remote_services_wires_approval_providers(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        td, tmp, queue = self._fresh()
        try:
            jobs_dir = tmp / "jobs"
            cfg = load_config(base_dir=tmp)
            cfg.raw["remote_jobs"] = {
                "enabled": True,
                "remote_jobs_dir": str(jobs_dir),
                "poll_interval_sec": 3600,
            }
            cfg.raw["remote_api"] = {"enabled": False}
            fake_brain = SimpleNamespace(chat=lambda text: SimpleNamespace(text="ok"), _skydive_handler=None)
            ctrl = TrayController(
                base_dir=tmp,
                cfg=cfg,
                brain_factory=lambda _cfg: fake_brain,
                pilot_engine=_FakePilotEngine(None),
            )
            started = ctrl.start_remote_services()
            try:
                self.assertTrue(started["job_watcher"])
                watcher = ctrl.job_watcher
                self.assertIsNotNone(watcher)
                self.assertIsNotNone(watcher._approval_list_provider)
                self.assertIsNotNone(watcher._approval_decider)

                a = _enqueue_tool(queue, "shell.exec", {"command": _shell_cmd("controller-wire-1")})
                r1 = watcher.execute_job_dict({"request_id": "wire-list-1", "action": "approval.list"})
                self.assertEqual(r1.status, "done", r1.error)
                self.assertEqual(r1.result["count"], 1)
                self.assertEqual(r1.result["items"][0]["action_id"], a.action_id)
                r2 = watcher.execute_job_dict(
                    {"request_id": "wire-decide-1", "action": "approval.decide", "payload": {"action_id": a.action_id, "decision": "approve"}}
                )
                self.assertEqual(r2.status, "done", r2.error)
                self.assertTrue(r2.result["executed"])
                self.assertIn("controller-wire-1", r2.result["result"]["stdout"])
                self.assertEqual(ctrl.pending_approval_count(), 0)
            finally:
                ctrl.stop_remote_services()
        finally:
            td.cleanup()


# ---------------------------------------------------------------------------
# 6. PySide6 오프스크린 승인 다이얼로그
# ---------------------------------------------------------------------------


class _QtTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
        cls.app = QApplication.instance() or QApplication([])


class TestApprovalDialogOffscreen(_QtTestCase):
    def _pump_until(self, predicate, timeout: float = 6.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return bool(predicate())

    def test_dialog_lists_cards_buttons_only_and_clicks_decide(self) -> None:
        from PySide6.QtWidgets import QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTextEdit

        from aki_agent.approval import ApprovalQueue
        from aki_agent.memory_store import MemoryStore
        from aki_agent.reminder_scheduler import ReminderScheduler
        from aki_agent.tray_app import TrayController, create_approval_dialog

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _copy_config_tree(tmp)
            from aki_agent.config import load_config

            cfg = load_config(base_dir=tmp)
            queue = ApprovalQueue(tmp / "pending_actions.json")
            store = MemoryStore(tmp / "mem.db")
            sched = ReminderScheduler(tmp / "rem.db", poll_interval_sec=30.0)
            ctrl = TrayController(
                base_dir=tmp,
                cfg=cfg,
                memory_store=store,
                reminder_scheduler=sched,
                pilot_engine=_FakePilotEngine(None),
            )
            e1 = store.remember("승인삭제고유항목알파 기억", kind="note")
            e2 = store.remember("거부유지고유항목베타 기억", kind="note")
            a1 = _enqueue_tool(queue, "memory.forget", {"memory_id": e1.to_dict()["id"]}, reason="기억 삭제는 승인이 필요합니다.")
            a2 = _enqueue_tool(queue, "memory.forget", {"memory_id": e2.to_dict()["id"]}, reason="기억 삭제는 승인이 필요합니다.")

            dlg = create_approval_dialog(ctrl, on_changed=None)
            try:
                dlg.show()
                self.app.processEvents()
                self.assertEqual(dlg.objectName(), "approvalDialog")
                self.assertEqual(dlg.title_label.text(), "⏳ 승인 대기 (2건)")
                self.assertFalse(dlg.empty_label.isVisible())
                self.assertEqual(len(dlg._cards), 2)

                # 텍스트 입력 위젯이 전혀 없다(보이스 전용 — 버튼 전용 다이얼로그)
                self.assertEqual(dlg.findChildren(QLineEdit), [])
                self.assertEqual(dlg.findChildren(QTextEdit), [])
                self.assertEqual(dlg.findChildren(QPlainTextEdit), [])

                texts = [lbl.text() for lbl in dlg.findChildren(QLabel)]
                joined = "\n".join(texts)
                self.assertIn(a1.action_id, joined)
                self.assertIn(a2.action_id, joined)
                self.assertIn("기억 삭제 · 승인 번호", joined)
                self.assertIn("기억 삭제는 승인이 필요합니다.", joined)
                self.assertIn("memory_id=", joined)

                buttons = dlg.findChildren(QPushButton)
                self.assertEqual(len(buttons), 4)
                labels = [b.text() for b in buttons]
                self.assertEqual(labels.count("✅ 승인 및 실행"), 2)
                self.assertEqual(labels.count("❌ 거부"), 2)

                # 승인 버튼 클릭 → 워커 스레드 실행 → 큐 executed + 기억 삭제 + 배너 + 목록 갱신
                approve_a1 = [b for b in buttons if b.objectName() == "approveButton" and b.property("actionId") == a1.action_id]
                self.assertEqual(len(approve_a1), 1)
                approve_a1[0].click()
                ok = self._pump_until(lambda: queue.get(a1.action_id).status == "executed" and dlg.title_label.text() == "⏳ 승인 대기 (1건)")
                self.assertTrue(ok, f"status={queue.get(a1.action_id).status} title={dlg.title_label.text()}")
                self.assertTrue(self._pump_until(lambda: "승인 및 실행 완료" in dlg.banner_label.text()))
                self.assertIn("승인 및 실행 완료", dlg.banner_label.text())
                self.assertTrue(dlg.banner_label.isVisible())
                self.assertEqual(store.search("승인삭제고유항목알파"), [])
                self.assertEqual(len(dlg._cards), 1)
                self.assertEqual(dlg._cards[0]["action_id"], a2.action_id)

                # 거부 버튼 클릭 → rejected + 기억 유지 + 빈 안내
                reject_a2 = [b for b in dlg.findChildren(QPushButton) if b.objectName() == "rejectButton"]
                self.assertEqual(len(reject_a2), 1)
                reject_a2[0].click()
                ok2 = self._pump_until(lambda: queue.get(a2.action_id).status == "rejected" and dlg.title_label.text() == "⏳ 승인 대기 (0건)")
                self.assertTrue(ok2, f"status={queue.get(a2.action_id).status} title={dlg.title_label.text()}")
                self.assertTrue(self._pump_until(lambda: "거부됨" in dlg.banner_label.text()))
                self.assertIn("거부됨", dlg.banner_label.text())
                self.assertEqual(len(dlg._cards), 0)
                kept = store.search("거부유지고유항목베타")
                self.assertEqual(len(kept), 1)
                self.assertEqual(kept[0].content, "거부유지고유항목베타 기억")
            finally:
                dlg.close()
                dlg.deleteLater()

    def test_dialog_blocked_shows_block_banner(self) -> None:
        from PySide6.QtWidgets import QPushButton

        from aki_agent.approval import ApprovalQueue
        from aki_agent.memory_store import MemoryStore
        from aki_agent.reminder_scheduler import ReminderScheduler
        from aki_agent.tray_app import TrayController, create_approval_dialog

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _copy_config_tree(tmp)
            from aki_agent.config import load_config

            cfg = load_config(base_dir=tmp)
            queue = ApprovalQueue(tmp / "pending_actions.json")
            ctrl = TrayController(
                base_dir=tmp,
                cfg=cfg,
                memory_store=MemoryStore(tmp / "mem.db"),
                reminder_scheduler=ReminderScheduler(tmp / "rem.db", poll_interval_sec=30.0),
                pilot_engine=_FakePilotEngine(None),
            )
            a = _enqueue_tool(queue, "shell.exec", {"command": "format C:"})
            dlg = create_approval_dialog(ctrl)
            try:
                dlg.show()
                self.app.processEvents()
                self.assertEqual(dlg.title_label.text(), "⏳ 승인 대기 (1건)")
                buttons = [b for b in dlg.findChildren(QPushButton) if b.objectName() == "approveButton"]
                self.assertEqual(len(buttons), 1)
                buttons[0].click()
                ok = self._pump_until(lambda: queue.get(a.action_id).status == "rejected" and "차단됨" in dlg.banner_label.text())
                self.assertTrue(ok, f"status={queue.get(a.action_id).status} banner={dlg.banner_label.text()}")
                self.assertIn("⛔ 차단됨", dlg.banner_label.text())
                self.assertEqual(dlg.title_label.text(), "⏳ 승인 대기 (0건)")
                self.assertEqual(len(dlg._cards), 0)
            finally:
                dlg.close()
                dlg.deleteLater()

    def test_dialog_empty_state(self) -> None:
        from aki_agent.memory_store import MemoryStore
        from aki_agent.reminder_scheduler import ReminderScheduler
        from aki_agent.tray_app import TrayController, create_approval_dialog

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _copy_config_tree(tmp)
            from aki_agent.config import load_config

            cfg = load_config(base_dir=tmp)
            ctrl = TrayController(
                base_dir=tmp,
                cfg=cfg,
                memory_store=MemoryStore(tmp / "mem.db"),
                reminder_scheduler=ReminderScheduler(tmp / "rem.db", poll_interval_sec=30.0),
                pilot_engine=_FakePilotEngine(None),
            )
            dlg = create_approval_dialog(ctrl)
            try:
                dlg.show()
                self.app.processEvents()
                self.assertEqual(dlg.title_label.text(), "⏳ 승인 대기 (0건)")
                self.assertEqual(len(dlg._cards), 0)
                self.assertTrue(dlg.empty_label.isVisible())
                self.assertIn("승인 대기 중인 항목이 없어요", dlg.empty_label.text())
            finally:
                dlg.close()
                dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
