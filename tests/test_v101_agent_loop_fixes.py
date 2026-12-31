"""aki-agent v1.0.1 회귀 테스트 — 실전 Windows(aki-test-005-youtube-ananta) 버그 2건 수정 검증.

1) Skydive 상태 동기화:
   - 루프 시작 시 및 open_app / open_url / focus_window 성공 직후 fresh screenshot 1회 자동 촬영
   - "No previous screenshot" / "Foreground window changed" 오류 시 즉시 fresh screenshot 1회 후 같은 행동 1회 자동 재시도
   - 중간 동기화 스크린샷은 results/에 과다 복사하지 않고 명시적 screenshot 단계 또는 최종/오류 시점만 복사
2) 반복 루프 방지 & 브라우저 검색 직행:
   - 동일한 action+args 연속 2회 반복 시 플래너 프롬프트에 [반복 경고] 강제 주입
   - 시스템 프롬프트에 YouTube 검색 결과 URL 직행 및 type 후 ENTER 수행 힌트 포함
   - max_steps 도달 또는 오류(invalid_plan_json / abort / brain_error) 종료 시 현재 화면 스크린샷 1장 저장·results/ 복사
"""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

import requests

import aki_agent
from aki_agent.agent_loop import (
    PLANNER_SYSTEM_PROMPT,
    AgentLoop,
    AgentLoopConfig,
    detect_repeat_action_warning,
    is_stale_screenshot_error,
)
from aki_agent.approval import ApprovalQueue
from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
from aki_agent.job_watcher import JobWatcher
from aki_agent.remote_task import RemoteTaskRunner
from aki_agent.skydive import MCP_PROTOCOL_VERSION, SUPPORTED_TOOLS, SkydiveBridge, SkydiveClient, SkydiveConfig

PKG_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "SECRET_V101_TEST_TOKEN_9876543210"
FAKE_JPEG = b"\xff\xd8\xff\xe0V101-FAKE-JPEG-BYTES\xff\xd9"
FAKE_JPEG_B64 = base64.b64encode(FAKE_JPEG).decode()


class _HTTPResp:
    def __init__(self, status_code: int = 200, data: dict | None = None) -> None:
        self.status_code = status_code
        self._data = data or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            err = requests.HTTPError(f"HTTP {self.status_code}")
            err.response = self
            raise err

    def json(self) -> dict:
        return self._data


class _StatefulSkydiveServer:
    """실전 Windows Skydive 동작을 재현하는 모의 MCP 서버.

    - `fail_control_errors`: 제어(mouse/keyboard) 호출 시 앞쪽에서 순서대로 주입할 오류 메시지 목록
      (예: "Foreground window changed. Check a fresh screenshot before retrying.",
       "No previous screenshot. Check a fresh screenshot before retrying.")
    - `as_tool_error=True`이면 `isError: true` 도구 응답으로, `False`이면 JSON-RPC `-32600` 오류로 반환한다.
    """

    def __init__(
        self,
        *,
        fail_control_errors: list[str] | None = None,
        as_tool_error: bool = True,
    ) -> None:
        self.tool_calls: list[tuple[str, dict]] = []
        self.fail_control_errors = list(fail_control_errors or [])
        self.as_tool_error = as_tool_error
        self.has_screenshot = False
        self.screenshot_count = 0

    def _ok(self, req_id, result: dict) -> tuple[int, bytes]:
        return 200, json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode("utf-8")

    def _err(self, req_id, code: int, msg: str) -> tuple[int, bytes]:
        return 200, json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": msg}}).encode("utf-8")

    def transport(self, url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, b'{"error":"unauthorized"}'
        req = json.loads(body.decode("utf-8"))
        method = req.get("method", "")
        req_id = req.get("id")
        params = req.get("params") or {}
        if method == "initialize":
            return self._ok(req_id, {"protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {}})
        if method == "tools/list":
            return self._ok(req_id, {"tools": [{"name": n} for n in sorted(SUPPORTED_TOOLS)]})
        if method == "tools/call":
            name = params.get("name", "")
            args = params.get("arguments") or {}
            self.tool_calls.append((name, args))
            if name == "screenshot":
                self.has_screenshot = True
                self.screenshot_count += 1
                meta = {
                    "monitor": int(args.get("monitor", 1) or 1),
                    "native_width": 1920,
                    "native_height": 1080,
                    "image_width": 1536,
                    "image_height": 864,
                    "scale_x": 1.25,
                    "scale_y": 1.25,
                    "focus": {"title": "YouTube - Google Chrome", "process": "chrome.exe"},
                }
                return self._ok(
                    req_id,
                    {
                        "content": [
                            {"type": "text", "text": json.dumps(meta, ensure_ascii=False)},
                            {"type": "image", "mimeType": "image/jpeg", "data": FAKE_JPEG_B64},
                        ],
                        "structuredContent": meta,
                    },
                )
            if name in ("mouse", "keyboard"):
                if not self.has_screenshot:
                    return self._err(req_id, -32600, "No previous screenshot. Check a fresh screenshot before retrying.")
                if self.fail_control_errors:
                    msg = self.fail_control_errors.pop(0)
                    if self.as_tool_error:
                        return self._ok(req_id, {"isError": True, "content": [{"type": "text", "text": msg}]})
                    return self._err(req_id, -32600, msg)
                return self._ok(
                    req_id,
                    {"content": [{"type": "text", "text": f"{name} ok {json.dumps(args, ensure_ascii=False)}"}]},
                )
            if name == "AX":
                return self._ok(req_id, {"content": [{"type": "text", "text": "- YouTube - Google Chrome (chrome.exe)"}]})
            if name == "dom":
                return self._ok(req_id, {"content": [{"type": "text", "text": "title: YouTube\nurl: https://www.youtube.com/"}]})
            return self._err(req_id, -32601, f"unknown tool {name}")
        return self._err(req_id, -32601, f"unknown method {method}")


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        self.now += 0.05
        return self.now


def _make_setup(root: Path, server: _StatefulSkydiveServer, *, post):
    cfg = SkydiveConfig(approval_mode="direct", screenshot_dir="outputs/skydive")
    client = SkydiveClient(
        cfg,
        base_dir=root,
        transport=server.transport,
        token_reader=lambda: TOKEN,
        sleep_fn=lambda _s: None,
        clock=_FakeClock(),
    )
    approvals = ApprovalQueue(root / "pending_actions.json")
    bridge = SkydiveBridge(cfg, base_dir=root, client=client, approvals=approvals)
    brain_cfg = {
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b",
        "ollama_timeout_sec": 5,
        "hybrid": {"enabled": False},
        "fallback_api": {"enabled": False},
    }
    brain = Brain(
        brain_cfg,
        {"identity": {"name_ko": "아키"}},
        LocalMemory(root / "memory"),
        DailyCostTracker(root / "api_usage.json", 0.5),
        http_post=post,
        skydive_handler=bridge.handle_text,
    )
    return brain, bridge, client


class TestSkydiveFrameSyncAndAutoRetry(unittest.TestCase):
    def test_1_loop_start_and_window_change_sync_screenshots_without_spamming_results(self) -> None:
        """루프 시작 및 open_url/focus_window 직후 fresh screenshot을 자동 동기화하되 results/에는 명시적 캡처만 복사한다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            server = _StatefulSkydiveServer()
            plans = [
                {"action": "open_url", "args": {"url": "https://www.youtube.com/results?search_query=ANANTA"}, "reason": "유튜브 검색 직행"},
                {"action": "focus_window", "args": {"title": "Google Chrome"}, "reason": "크롬 창 활성화"},
                {"action": "screenshot", "args": {"monitor": 1}, "reason": "최종 화면 캡처"},
                {"action": "done", "args": {"summary": "완료"}, "reason": "작업 완료"},
            ]
            idx = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                p = plans[idx["n"]]
                idx["n"] += 1
                return _HTTPResp(200, {"message": {"content": __import__("json").dumps(p, ensure_ascii=False)}})

            opened_urls: list[str] = []
            brain, _, client = _make_setup(root, server, post=fake_post)
            loop = AgentLoop(
                brain,
                client,
                base_dir=root,
                screenshot_dir="outputs/skydive",
                sleep_fn=lambda _s: None,
                clock=_FakeClock(),
                url_opener=lambda u: (opened_urls.append(u), True)[1],
            )
            runner = RemoteTaskRunner(brain, agent_loop=loop, base_dir=root, screenshot_dir="outputs/skydive")
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
                screenshot_dir=root / "outputs" / "skydive",
            )
            watcher.inbox_dir.mkdir(parents=True, exist_ok=True)
            (watcher.inbox_dir / "job.json").write_text(
                json.dumps(
                    {
                        "request_id": "v101-sync-1",
                        "action": "agent.task",
                        "payload": {"prompt": "크롬으로 유튜브 켜서 ANANTA 검색하고 화면 캡쳐해줘"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            res = watcher.poll_once()[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["status"], "ok")

            # 루프 시작 1회 + open_url(내부 ensure_frame + 완료 후 sync) + focus_window(내부 + 완료 후 sync) + 명시적 screenshot 1회
            # 최소 4회 이상 Skydive screenshot 도구가 호출되었어야 함
            self.assertGreaterEqual(server.screenshot_count, 4)
            # 하지만 results/에 복사된 이미지는 명시적 screenshot 단계 1장뿐이어야 한다!
            copied_jpgs = [p for p in watcher.results_dir.iterdir() if p.suffix.lower() == ".jpg"]
            self.assertEqual(len(copied_jpgs), 1, copied_jpgs)
            self.assertEqual(len(res.result["artifacts"]), 1)

    def test_2_foreground_window_changed_and_no_previous_screenshot_auto_retry_once(self) -> None:
        """실전 실패 패턴: Foreground window changed / No previous screenshot 발생 시 fresh screenshot 후 1회 자동 재시도로 복구한다."""
        for as_tool_error, err_msg in (
            (True, "Foreground window changed. Check a fresh screenshot before retrying."),
            (False, "No previous screenshot. Check a fresh screenshot before retrying."),
        ):
            with self.subTest(as_tool_error=as_tool_error, err_msg=err_msg), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                results_dir = root / "results"
                server = _StatefulSkydiveServer(
                    fail_control_errors=[err_msg],
                    as_tool_error=as_tool_error,
                )
                plans = [
                    {"action": "type", "args": {"text": "ANANTA", "press_enter": True}, "reason": "검색어 입력"},
                    {"action": "screenshot", "args": {}, "reason": "결과 화면 캡처"},
                    {"action": "done", "args": {"summary": "복구 후 완료"}, "reason": "완료"},
                ]
                idx = {"n": 0}

                def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                    p = plans[idx["n"]]
                    idx["n"] += 1
                    return _HTTPResp(200, {"message": {"content": __import__("json").dumps(p, ensure_ascii=False)}})

                brain, _, client = _make_setup(root, server, post=fake_post)
                loop = AgentLoop(brain, client, base_dir=root, screenshot_dir="outputs/skydive", sleep_fn=lambda _s: None, clock=_FakeClock())
                res = loop.run("유튜브 검색하고 캡처해줘", request_id="v101-retry", results_dir=results_dir)

                self.assertEqual(res["status"], "ok", res)
                self.assertEqual(res["steps_executed"], 3)
                # step 1 type이 fresh screenshot 후 1회 자동 재시도로 성공해야 함
                self.assertTrue(res["trace"][0]["ok"])
                self.assertTrue(res["trace"][0].get("retried_after_screenshot"))
                self.assertIn("자동 재시도", res["trace"][0]["verify"])
                # 재시도 전후 screenshot 호출 확인 (초기 1 + 재시도 sync 1 + 명시적 step 2 1 = 3회)
                self.assertEqual(server.screenshot_count, 3)
                # results/에는 명시적 screenshot 1장만 복사됨
                self.assertEqual(len(res["artifacts"]), 1)

    def test_3_stale_screenshot_retry_is_capped_at_once(self) -> None:
        """같은 오류가 연속 2번 나면 무한 재시도하지 않고 정확히 1회만 재시도한 뒤 실패로 기록한다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            err_msg = "Foreground window changed. Check a fresh screenshot before retrying."
            server = _StatefulSkydiveServer(fail_control_errors=[err_msg, err_msg, err_msg], as_tool_error=True)
            plans = [
                {"action": "click", "args": {"x": 100, "y": 200}, "reason": "버튼 클릭"},
                {"action": "done", "args": {"summary": "종료"}, "reason": "종료"},
            ]
            idx = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                p = plans[idx["n"]]
                idx["n"] += 1
                return _HTTPResp(200, {"message": {"content": __import__("json").dumps(p, ensure_ascii=False)}})

            brain, _, client = _make_setup(root, server, post=fake_post)
            loop = AgentLoop(brain, client, base_dir=root, sleep_fn=lambda _s: None, clock=_FakeClock())
            res = loop.run("화면 클릭해줘", request_id="v101-retry-cap")

            mouse_calls = [a for n, a in server.tool_calls if n == "mouse"]
            self.assertEqual(len(mouse_calls), 2)  # 최초 1회 + 자동 재시도 1회
            self.assertFalse(res["trace"][0]["ok"])
            self.assertTrue(res["trace"][0].get("retried_after_screenshot"))


class TestRepeatLoopPreventionAndFinalScreenshot(unittest.TestCase):
    def test_4_consecutive_identical_type_injects_repeat_warning_into_planner_prompt(self) -> None:
        """동일한 type(ANANTA)이 연속 2회 발생하면 3번째 플래너 프롬프트에 [반복 경고]가 강제 주입된다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            results_dir = root / "results"
            server = _StatefulSkydiveServer()
            seen_user_prompts: list[str] = []
            plans = [
                {"action": "type", "args": {"text": "ANANTA"}, "reason": "검색어 입력 1"},
                {"action": "type", "args": {"text": "ANANTA"}, "reason": "검색어 입력 2 (반복)"},
                {"action": "hotkey", "args": {"keys": ["ENTER"]}, "reason": "경고 수신 후 엔터 실행"},
                {"action": "screenshot", "args": {}, "reason": "결과 화면 캡처"},
                {"action": "done", "args": {"summary": "검색 완료"}, "reason": "완료"},
            ]
            idx = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                msgs = (json or {}).get("messages", [])
                seen_user_prompts.append(msgs[-1]["content"])
                p = plans[idx["n"]]
                idx["n"] += 1
                return _HTTPResp(200, {"message": {"content": __import__("json").dumps(p, ensure_ascii=False)}})

            brain, _, client = _make_setup(root, server, post=fake_post)
            loop = AgentLoop(brain, client, base_dir=root, screenshot_dir="outputs/skydive", sleep_fn=lambda _s: None, clock=_FakeClock())
            res = loop.run("유튜브에서 ANANTA 검색하고 캡처해줘", request_id="v101-repeat", results_dir=results_dir)

            self.assertEqual(res["status"], "ok", res)
            # step 1, step 2에서는 반복 경고가 없어야 함
            self.assertNotIn("[반복 경고]", seen_user_prompts[0])
            self.assertNotIn("[반복 경고]", seen_user_prompts[1])
            # step 3 프롬프트(동일 type 2회 직후)에는 반드시 [반복 경고]와 이미 입력함/ENTER 안내가 주입되어야 함
            self.assertIn("[반복 경고]", seen_user_prompts[2])
            self.assertIn("이미 입력함", seen_user_prompts[2])
            self.assertIn("ENTER", seen_user_prompts[2])
            # step 4에서는 hotkey로 패턴이 깨졌으므로 반복 경고가 사라져야 함
            self.assertNotIn("[반복 경고]", seen_user_prompts[3])
            self.assertEqual(len(res["artifacts"]), 1)

    def test_5_max_steps_exceeded_and_error_exits_capture_final_screenshot_to_results(self) -> None:
        """max_steps 도달 또는 오류(invalid_plan_json, abort) 종료 시 현재 화면 스크린샷 1장을 results/에 복사한다."""
        # Case A: max_steps_exceeded
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            server = _StatefulSkydiveServer()

            def always_wait(url, json=None, headers=None, timeout=None):  # noqa: A002
                return _HTTPResp(
                    200,
                    {"message": {"content": '{"action": "wait", "args": {"seconds": 0.1}, "reason": "대기"}'}},
                )

            brain, _, client = _make_setup(root, server, post=always_wait)
            loop = AgentLoop(brain, client, config=AgentLoopConfig(max_steps=3), base_dir=root, screenshot_dir="outputs/skydive", sleep_fn=lambda _s: None, clock=_FakeClock())
            runner = RemoteTaskRunner(brain, agent_loop=loop, base_dir=root, screenshot_dir="outputs/skydive")
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
                screenshot_dir=root / "outputs" / "skydive",
            )
            watcher.inbox_dir.mkdir(parents=True, exist_ok=True)
            (watcher.inbox_dir / "max.json").write_text(
                json.dumps(
                    {
                        "request_id": "v101-maxsteps",
                        "action": "agent.task",
                        "payload": {"prompt": "크롬으로 유튜브 켜서 계속 기다려줘", "mode": "multi_step", "max_steps": 3},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            job_res = watcher.poll_once()[0]
            self.assertEqual(job_res.status, "failed")
            self.assertEqual(job_res.result["error_code"], "max_steps_exceeded")
            self.assertEqual(job_res.result["steps_executed"], 3)
            # 종료 시점 스크린샷 정확히 1장이 results/에 복사되어 있어야 함
            copied = [p for p in watcher.results_dir.iterdir() if p.suffix.lower() == ".jpg"]
            self.assertEqual(len(copied), 1, copied)
            self.assertEqual(len(job_res.result["artifacts"]), 1)

        # Case B: invalid_plan_json 오류 종료 시 스크린샷 1장 저장·복사
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            results_dir = root / "results"
            server = _StatefulSkydiveServer()
            brain, _, client = _make_setup(
                root,
                server,
                post=lambda *a, **kw: _HTTPResp(200, {"message": {"content": "not-json"}}),
            )
            loop = AgentLoop(brain, client, base_dir=root, screenshot_dir="outputs/skydive", sleep_fn=lambda _s: None, clock=_FakeClock())
            res = loop.run("유튜브 검색하고 캡처해줘", request_id="v101-badjson", results_dir=results_dir)
            self.assertEqual(res["error_code"], "invalid_plan_json")
            self.assertEqual(len(res["artifacts"]), 1)
            self.assertTrue((results_dir / res["artifacts"][0]["name"]).is_file())

    def test_6_system_prompt_hints_helpers_and_v101_version_contract(self) -> None:
        self.assertIn("https://www.youtube.com/results?search_query=", PLANNER_SYSTEM_PROMPT)
        self.assertIn('["ENTER"]', PLANNER_SYSTEM_PROMPT)
        self.assertTrue(is_stale_screenshot_error("No previous screenshot. Check a fresh screenshot before retrying."))
        self.assertTrue(is_stale_screenshot_error("Foreground window changed. Check a fresh screenshot before retrying."))
        self.assertFalse(is_stale_screenshot_error("keyboard ok"))
        self.assertEqual(
            detect_repeat_action_warning(
                [{"action": "type", "args": {"text": "ANANTA"}}]
            ),
            "",
        )
        warn = detect_repeat_action_warning(
            [
                {"action": "type", "args": {"text": "ANANTA"}},
                {"action": "type", "args": {"text": "ANANTA"}},
            ]
        )
        self.assertIn("이미 입력함", warn)
        self.assertEqual(aki_agent.__version__, "1.19.0")
        example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["version"], "1.19.0")
        self.assertTrue((PKG_ROOT / "CHANGELOG_v1.0.1.md").is_file())


if __name__ == "__main__":
    unittest.main()
