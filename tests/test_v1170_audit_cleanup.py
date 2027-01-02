"""aki-agent v1.21.0 테스트 — 점검 잔여 정리(취소 전파 · 경량 health · 루프 감지 확장 · 기억 회전/잠금 · 통계 TTL).

1. `/api/health` 경량 엔드포인트(인증만 확인, status_provider 호출 안 함)
2. 협조적 취소 토큰(cancel.py): active_cancel_token → cancel_all_active → OperationCancelled
   · run_tool_loop 취소(status="cancelled") · ShellExecutor 실행 중 즉시 중단
3. tool_loop A,B,A,B 교대 루프 감지(`alternating_loop`) · 승인 큐 미연결 문구 거짓 수정
4. LocalMemory 회전(무한 증가 방지)·경로별 공유 잠금(동시 append)·요약 빈도 제한
5. SystemStatsProvider TTL 6초 · cpu_percent 웜업
6. 승인 목록 조회 예외를 `list_error`/`approvals_error`로 표면화
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace

PKG_ROOT = Path(__file__).resolve().parent.parent


class _Scripted:
    provider = "scripted"
    estimated_cost_usd = 0.0
    model_name = "mock-tool-model"

    def __init__(self, turns: list) -> None:
        self.turns = deque(turns)

    def complete(self, messages, tools):
        if not self.turns:
            raise AssertionError("예상보다 많은 LLM 호출이 일어났습니다")
        item = self.turns.popleft()
        if isinstance(item, BaseException):
            raise item
        return item

    def assistant_message(self, turn):
        if turn.tool_calls:
            return {
                "role": "assistant",
                "content": turn.text,
                "tool_calls": [
                    {"id": c.call_id or c.name, "function": {"name": c.name, "arguments": c.arguments}}
                    for c in turn.tool_calls
                ],
            }
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call, content):
        return {"role": "tool", "tool_call_id": call.call_id or call.name, "name": call.name, "content": content}


class _Registry:
    def __init__(self, on_invoke=None) -> None:
        self.invoked: list[tuple[str, dict]] = []
        self.on_invoke = on_invoke

    def tool_schemas(self):
        return [
            {"type": "function", "function": {"name": "demo.a", "parameters": {"type": "object", "properties": {}}}},
            {"type": "function", "function": {"name": "demo.b", "parameters": {"type": "object", "properties": {}}}},
        ]

    def invoke(self, name, args, **kwargs):
        self.invoked.append((name, dict(args)))
        if callable(self.on_invoke):
            self.on_invoke(name, args)
        return SimpleNamespace(
            ok=True,
            output={"done": name},
            status="ok",
            error="",
            approval_required=False,
            approval_id="",
            meta={"enqueued": True},
        )


def _call(name: str, args: dict | None = None, call_id: str = ""):
    from aki_agent.tool_loop import ToolCallRequest

    return ToolCallRequest(name=name, arguments=dict(args or {}), call_id=call_id or name)


def _tool_turn(*calls, text: str = ""):
    from aki_agent.tool_loop import ToolTurn

    return ToolTurn(text=text, tool_calls=list(calls))


def _final_turn(text: str):
    from aki_agent.tool_loop import ToolTurn

    return ToolTurn(text=text)


class TestV1170HealthEndpoint(unittest.TestCase):
    def test_health_requires_auth_and_skips_status_provider(self) -> None:
        import requests
        from aki_agent.remote_api import RemoteAPIServer

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            status_calls: list[int] = []
            srv = RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0},
                base_dir=root,
                screenshot_dir=root / "shots",
                token="tok-health",
                status_provider=lambda: (status_calls.append(1), {"cpu": 1})[1],
            )
            with srv:
                base = srv.base_url
                r = requests.get(f"{base}/api/health", headers={"Authorization": "Bearer tok-health", "Origin": base}, timeout=5)
                self.assertEqual(r.status_code, 200)
                body = r.json()
                self.assertTrue(body["ok"])
                self.assertEqual(body["service"], "aki-remote")
                self.assertEqual(body["version"], "1.21.0")
                self.assertEqual(status_calls, [])  # 무거운 status_provider는 부르지 않는다

                r_noauth = requests.get(f"{base}/api/health", headers={"Origin": base}, timeout=5)
                self.assertEqual(r_noauth.status_code, 401)


class TestV1170CancelPropagation(unittest.TestCase):
    def test_active_token_registration_and_cancel_all(self) -> None:
        from aki_agent.cancel import (
            OperationCancelled,
            active_cancel_token,
            active_token_count,
            cancel_all_active,
            current_token,
        )

        before = active_token_count()
        with active_cancel_token() as tok:
            self.assertIs(current_token(), tok)
            self.assertEqual(active_token_count(), before + 1)
            self.assertGreaterEqual(cancel_all_active("emergency_stop"), 1)
            self.assertTrue(tok.is_set())
            with self.assertRaises(OperationCancelled):
                tok.raise_if_cancelled()
        self.assertEqual(active_token_count(), before)

    def test_tool_loop_returns_cancelled_when_token_set(self) -> None:
        from aki_agent.cancel import EMERGENCY_CANCEL_MESSAGE_KO, CancelToken
        from aki_agent.tool_loop import run_tool_loop

        reg = _Registry()
        client = _Scripted([_tool_turn(_call("demo.a", {"x": 1})), _final_turn("안녕하세요")])
        tok = CancelToken()
        tok.set("emergency_stop")
        outcome = run_tool_loop([{"role": "user", "content": "테스트"}], reg, client, cancel_token=tok)
        self.assertEqual(outcome.status, "cancelled")
        self.assertTrue(outcome.cancelled)
        self.assertEqual(outcome.text, EMERGENCY_CANCEL_MESSAGE_KO)
        self.assertEqual(reg.invoked, [])

    def test_tool_loop_stops_mid_loop_after_cancel(self) -> None:
        from aki_agent.cancel import CANCEL_MESSAGE_KO, CancelToken
        from aki_agent.tool_loop import run_tool_loop

        tok = CancelToken()

        def _cancel_on_first_invoke(name, args):
            tok.set("user_cancel")

        reg = _Registry(on_invoke=_cancel_on_first_invoke)
        client = _Scripted([_tool_turn(_call("demo.a", {"x": 1})), _final_turn("안녕하세요")])
        outcome = run_tool_loop(
            [{"role": "user", "content": "테스트"}], reg, client, cancel_token=tok, max_rounds=4
        )
        self.assertEqual(outcome.status, "cancelled")
        self.assertTrue(outcome.cancelled)
        self.assertEqual(outcome.text, CANCEL_MESSAGE_KO)
        self.assertEqual(len(reg.invoked), 1)

    def test_shell_executor_stops_running_process_on_cancel(self) -> None:
        from aki_agent.cancel import OperationCancelled, active_cancel_token
        from aki_agent.shell_tool import ShellExecutor

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ex = ShellExecutor({"shell_enabled": True}, base_dir=root)
            cmd = f'"{sys.executable}" -c "import time; time.sleep(20)"'
            with active_cancel_token() as tok:
                timer = threading.Timer(0.3, tok.set, args=("emergency_stop",))
                timer.start()
                started = time.monotonic()
                try:
                    with self.assertRaises(OperationCancelled):
                        ex.run_exec(cmd, timeout_s=30)
                finally:
                    timer.cancel()
                self.assertLess(time.monotonic() - started, 8.0)


class TestV1170ToolLoopCleanup(unittest.TestCase):
    def test_alternating_loop_is_detected(self) -> None:
        from aki_agent.tool_loop import run_tool_loop

        reg = _Registry()
        client = _Scripted(
            [
                _tool_turn(_call("demo.a", {"x": 1})),
                _tool_turn(_call("demo.b", {"y": 2})),
                _tool_turn(_call("demo.a", {"x": 1})),
                _tool_turn(_call("demo.b", {"y": 2})),
                _final_turn("안녕하세요"),
            ]
        )
        outcome = run_tool_loop([{"role": "user", "content": "테스트"}], reg, client, max_rounds=12)
        self.assertEqual(outcome.status, "loop_detected")
        self.assertEqual(outcome.stopped_reason, "alternating_loop")
        self.assertIn("번갈아", outcome.text)
        self.assertEqual(len(reg.invoked), 3)  # 4번째 호출은 실행하지 않는다

    def test_approval_message_when_queue_missing(self) -> None:
        from aki_agent.tool_loop import format_tool_approval_ko

        missing = SimpleNamespace(tool="shell.exec", approval_id="", meta={"enqueued": False})
        text = format_tool_approval_ko(missing)
        self.assertIn("올리지 못했어요", text)
        self.assertNotIn("올려 두었어요", text)

        queued = SimpleNamespace(tool="shell.exec", approval_id="", meta={"enqueued": True})
        self.assertIn("올려 두었어요", format_tool_approval_ko(queued))

        with_id = SimpleNamespace(tool="shell.exec", approval_id="abc123", meta={"enqueued": True})
        self.assertIn("승인 번호: abc123", format_tool_approval_ko(with_id))


class TestV1170MemoryAndStats(unittest.TestCase):
    def test_local_memory_rotates_and_keeps_recent(self) -> None:
        from aki_agent.brain import LocalMemory

        with tempfile.TemporaryDirectory() as td:
            mem = LocalMemory(Path(td), max_history=4, auto_summarize_after=8, max_history_lines=10)
            for i in range(30):
                mem.append("user", f"메시지 {i} " + ("가" * 400))
            lines = mem.history_file.read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(lines), 10)
            recent = mem.load_recent(limit=20)
            self.assertGreaterEqual(len(recent), 4)
            self.assertLessEqual(len(recent), 10)
            self.assertIn("메시지 29", recent[-1]["content"])
            # 파일 크기도 상한 아래로 유지(8KB 초과 시 회전)
            self.assertLess(mem.history_file.stat().st_size, 12 * 1024)

    def test_local_memory_shared_lock_across_instances(self) -> None:
        from aki_agent.brain import LocalMemory

        with tempfile.TemporaryDirectory() as td:
            path = Path(td)
            instances = [LocalMemory(path, max_history=5, auto_summarize_after=50, max_history_lines=500) for _ in range(4)]

            def _writer(idx: int) -> None:
                m = instances[idx]
                for i in range(25):
                    m.append("user", f"w{idx}-{i} " + ("x" * 60))

            threads = [threading.Thread(target=_writer, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            raw_lines = instances[0].history_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(raw_lines), 100)
            for line in raw_lines:  # 인터리브로 깨진 줄이 없어야 한다
                parsed = json.loads(line)
                self.assertIn("content", parsed)

    def test_local_memory_summary_is_throttled(self) -> None:
        from aki_agent.brain import LocalMemory

        with tempfile.TemporaryDirectory() as td:
            mem = LocalMemory(Path(td), max_history=10, auto_summarize_after=8, max_history_lines=200)
            for i in range(8):
                mem.append("user", f"메시지 {i}")
            self.assertTrue(mem.maybe_summarize())
            self.assertFalse(mem.maybe_summarize())  # 새 줄 없이 다시 요약하지 않는다
            for i in range(8, 11):
                mem.append("user", f"메시지 {i}")
            self.assertFalse(mem.maybe_summarize())  # 절반(4줄) 미만 추가 → 아직 안 함
            mem.append("user", "메시지 11")
            self.assertTrue(mem.maybe_summarize())

    def test_stats_ttl_and_cpu_warmup(self) -> None:
        import aki_agent.system_stats as ss

        self.assertGreaterEqual(ss.DEFAULT_STATS_TTL_S, 5.0)

        calls: list[int] = []

        class _FakePsutil:
            def cpu_percent(self, interval=None):
                calls.append(1)
                return 0.0 if len(calls) == 1 else 42.5

        val = ss._read_psutil_cpu(_FakePsutil())
        self.assertEqual(val, 42.5)  # 첫 호출 0%가 아니라 웜업 뒤 측정값
        self.assertEqual(len(calls), 2)


class TestV1170ApprovalListError(unittest.TestCase):
    def test_approval_list_error_is_surfaced(self) -> None:
        import requests
        from aki_agent.remote_api import RemoteAPIServer

        def _broken():
            raise RuntimeError("pending_actions.json 손상")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = RemoteAPIServer(
                {"enabled": True, "host": "127.0.0.1", "port": 0},
                base_dir=root,
                screenshot_dir=root / "shots",
                token="tok-err",
                approval_list_provider=_broken,
            )
            with srv:
                base = srv.base_url
                headers = {"Authorization": "Bearer tok-err", "Origin": base}
                r = requests.get(f"{base}/api/approvals", headers=headers, timeout=5)
                self.assertEqual(r.status_code, 200)
                body = r.json()
                self.assertEqual(body["count"], 0)
                self.assertIn("list_error", body)
                self.assertIn("pending_actions.json 손상", body["list_error"])

                r_status = requests.get(f"{base}/api/status", headers=headers, timeout=5)
                self.assertEqual(r_status.status_code, 200)
                self.assertIn("approvals_error", r_status.json())


if __name__ == "__main__":
    unittest.main()
