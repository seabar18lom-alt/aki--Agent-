"""aki-agent v1.0.2 회귀 테스트 — 멀티 모니터("on another monitor") 포커스 동기화 & open_url 직행.

실전 실패 로그(aki-test-006-youtube-ananta-v101) 재현 및 검증:
1) 포커스 창이 monitor 3("Discord.exe", "친구 - Discord")에 있고 monitor 1만 찍었을 때
   `{"error":"Focused window changed or is on another monitor. Check a fresh screenshot before retrying.","focus":{"monitor":3,"process":"Discord.exe","title":"친구 - Discord"}}`
   오류가 발생해도 focus.monitor=3으로 fresh screenshot을 자동 동기화하고 1회 재시도로 복구한다.
2) 루프 시작 시 monitor 1 응답에 focus.monitor=3이 담겨 있으면 자동으로 monitor 3을 2-hop 동기화한다.
3) max_steps_exceeded 및 오류 종료 시에도 현재 포커스된 모니터(monitor 3)를 우선 캡처해 results/에 복사한다.
4) open_url은 Win+R 키보드 단축키 대신 안전한 http/https 검증 후 Python webbrowser.open(url)로 바로 열고,
   1.5초 대기 후 focus.monitor로 fresh screenshot 1회를 촬영한다(비-HTTP 스킴 거부).
"""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

import requests

import aki_agent
from aki_agent.agent_loop import AgentLoop, AgentLoopConfig, is_stale_screenshot_error
from aki_agent.approval import ApprovalQueue
from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
from aki_agent.job_watcher import JobWatcher
from aki_agent.remote_task import RemoteTaskRunner
from aki_agent.skydive import (
    MCP_PROTOCOL_VERSION,
    SUPPORTED_TOOLS,
    SkydiveBridge,
    SkydiveClient,
    SkydiveConfig,
    extract_focus_monitor,
)

PKG_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "SECRET_V102_TEST_TOKEN_abcdef1234"
FAKE_JPEG_M1 = b"\xff\xd8\xff\xe0MON1-JPEG-DATA\xff\xd9"
FAKE_JPEG_M3 = b"\xff\xd8\xff\xe0MON3-FOCUS-JPEG-DATA\xff\xd9"
B64_M1 = base64.b64encode(FAKE_JPEG_M1).decode()
B64_M3 = base64.b64encode(FAKE_JPEG_M3).decode()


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


class _MultiMonitorSkydiveServer:
    """실전 3-모니터 Windows Skydive 서버 모의 구현.

    - `focused_monitor`에 현재 활성 창이 떠 있다(예: monitor 3, Discord.exe 또는 Chrome).
    - 마지막으로 screenshot한 모니터가 `focused_monitor`와 다르면 mouse/keyboard 호출을
      실제 Skydive와 동일한 JSON 에러("Focused window changed or is on another monitor...")로 차단한다.
    """

    def __init__(
        self,
        *,
        focused_monitor: int = 3,
        focus_process: str = "Discord.exe",
        focus_title: str = "친구 - Discord",
        report_focus_in_screenshot: bool = True,
        inject_one_mismatch: bool = False,
    ) -> None:
        self.focused_monitor = focused_monitor
        self.focus_process = focus_process
        self.focus_title = focus_title
        self.report_focus_in_screenshot = report_focus_in_screenshot
        self.inject_one_mismatch = inject_one_mismatch
        self.last_screenshot_monitor: int | None = None
        self.screenshot_monitors: list[int] = []
        self.tool_calls: list[tuple[str, dict]] = []

    def _ok(self, req_id, result: dict) -> tuple[int, bytes]:
        return 200, json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode("utf-8")

    def _err(self, req_id, code: int, msg: str) -> tuple[int, bytes]:
        return 200, json.dumps({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": msg}}).encode("utf-8")

    def _focus_obj(self) -> dict:
        return {
            "monitor": self.focused_monitor,
            "process": self.focus_process,
            "title": self.focus_title,
        }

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
                mon = int(args.get("monitor", 1) or 1)
                self.last_screenshot_monitor = mon
                self.screenshot_monitors.append(mon)
                meta: dict = {
                    "monitor": mon,
                    "native_width": 1920,
                    "native_height": 1080,
                    "image_width": 1536,
                    "image_height": 864,
                    "scale_x": 1.25,
                    "scale_y": 1.25,
                }
                if self.report_focus_in_screenshot:
                    meta["focus"] = self._focus_obj()
                b64 = B64_M3 if mon == 3 else B64_M1
                return self._ok(
                    req_id,
                    {
                        "content": [
                            {"type": "text", "text": json.dumps(meta, ensure_ascii=False)},
                            {"type": "image", "mimeType": "image/jpeg", "data": b64},
                        ],
                        "structuredContent": meta,
                    },
                )
            if name in ("mouse", "keyboard"):
                mismatch = (
                    self.inject_one_mismatch
                    or self.last_screenshot_monitor != self.focused_monitor
                    or int(args.get("monitor", 0) or 0) != self.focused_monitor
                )
                if mismatch:
                    self.inject_one_mismatch = False
                    payload = {
                        "error": "Focused window changed or is on another monitor. Check a fresh screenshot before retrying.",
                        "focus": self._focus_obj(),
                    }
                    return self._ok(
                        req_id,
                        {
                            "isError": True,
                            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                        },
                    )
                return self._ok(
                    req_id,
                    {"content": [{"type": "text", "text": f"{name} ok on monitor {args.get('monitor')}"}]},
                )
            if name == "AX":
                return self._ok(
                    req_id,
                    {"content": [{"type": "text", "text": f"- {self.focus_title} ({self.focus_process})"}]},
                )
            if name == "dom":
                return self._ok(req_id, {"content": [{"type": "text", "text": "title: YouTube - ANANTA"}]})
            return self._err(req_id, -32601, f"unknown tool {name}")
        return self._err(req_id, -32601, f"unknown method {method}")


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        self.now += 0.05
        return self.now


def _make_brain_and_client(root: Path, server: _MultiMonitorSkydiveServer, *, post):
    cfg = SkydiveConfig(approval_mode="direct", screenshot_dir="outputs/skydive")
    client = SkydiveClient(
        cfg,
        base_dir=root,
        transport=server.transport,
        token_reader=lambda: TOKEN,
        sleep_fn=lambda _s: None,
        clock=_FakeClock(),
    )
    bridge = SkydiveBridge(
        cfg,
        base_dir=root,
        client=client,
        approvals=ApprovalQueue(root / "pending_actions.json"),
    )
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
    return brain, client


class TestMultiMonitorFocusSyncAndOpenUrl(unittest.TestCase):
    def test_1_on_another_monitor_error_syncs_focus_monitor_3_and_retries_once(self) -> None:
        """실전 로그 재현: monitor 1만 찍힌 상태에서 'on another monitor'(focus.monitor=3) 오류 발생 시 monitor 3으로 자동 동기화 후 1회 재시도로 복구한다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            results_dir = root / "results"
            # 초기 screenshot에는 focus가 없다고 가정 -> 첫 click 시 서버가 focus.monitor=3 에러를 돌려주는 최악의 상황 재현
            server = _MultiMonitorSkydiveServer(
                focused_monitor=3,
                focus_process="Discord.exe",
                focus_title="친구 - Discord",
                report_focus_in_screenshot=False,
            )
            plans = [
                {"action": "click", "args": {"x": 400, "y": 300}, "reason": "영상 클릭"},
                {"action": "screenshot", "args": {}, "reason": "포커스 모니터 캡처"},
                {"action": "done", "args": {"summary": "모니터 3에서 완료"}, "reason": "완료"},
            ]
            idx = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                p = plans[idx["n"]]
                idx["n"] += 1
                return _HTTPResp(200, {"message": {"content": __import__("json").dumps(p, ensure_ascii=False)}})

            brain, client = _make_brain_and_client(root, server, post=fake_post)
            loop = AgentLoop(
                brain,
                client,
                base_dir=root,
                screenshot_dir="outputs/skydive",
                sleep_fn=lambda _s: None,
                clock=_FakeClock(),
                url_opener=lambda _u: True,
            )
            res = loop.run("크롬에서 영상 클릭하고 캡처해줘", request_id="v102-mon3-retry", results_dir=results_dir)

            self.assertEqual(res["status"], "ok", res)
            self.assertTrue(res["trace"][0]["ok"])
            self.assertTrue(res["trace"][0].get("retried_after_screenshot"))
            # 초기 monitor 1 -> 에러 JSON의 focus.monitor=3으로 재동기화 -> monitor 3에서 재시도 성공 -> 명시적 screenshot도 monitor 3!
            self.assertEqual(server.screenshot_monitors, [1, 3, 3])
            mouse_calls = [a for n, a in server.tool_calls if n == "mouse"]
            self.assertEqual(len(mouse_calls), 2)
            self.assertEqual(mouse_calls[0]["monitor"], 1)
            self.assertEqual(mouse_calls[1]["monitor"], 3)
            # results/ 복사된 캡처가 monitor 3 이미지(FAKE_JPEG_M3)인지 검증
            self.assertEqual(len(res["artifacts"]), 1)
            copied = results_dir / res["artifacts"][0]["name"]
            self.assertEqual(copied.read_bytes(), FAKE_JPEG_M3)

    def test_2_loop_start_two_hop_syncs_directly_to_focus_monitor_3(self) -> None:
        """루프 시작 시 monitor 1 응답에 focus.monitor=3이 포함되면 step 1 전에 monitor 3으로 자동 2-hop 동기화한다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server = _MultiMonitorSkydiveServer(
                focused_monitor=3,
                focus_process="Discord.exe",
                focus_title="친구 - Discord",
                report_focus_in_screenshot=True,
            )
            plans = [
                {"action": "click", "args": {"x": 200, "y": 150}, "reason": "포커스 창 클릭"},
                {"action": "done", "args": {"summary": "재시도 없이 1회 성공"}, "reason": "완료"},
            ]
            idx = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                p = plans[idx["n"]]
                idx["n"] += 1
                return _HTTPResp(200, {"message": {"content": __import__("json").dumps(p, ensure_ascii=False)}})

            brain, client = _make_brain_and_client(root, server, post=fake_post)
            loop = AgentLoop(brain, client, base_dir=root, sleep_fn=lambda _s: None, clock=_FakeClock(), url_opener=lambda _u: True)
            res = loop.run("화면 클릭하고 완료해줘", request_id="v102-twohop")

            self.assertEqual(res["status"], "ok", res)
            self.assertEqual(server.screenshot_monitors, [1, 3])
            # 이미 monitor 3으로 동기화되어 있으므로 재시도 없이 1회만에 성공해야 함
            mouse_calls = [a for n, a in server.tool_calls if n == "mouse"]
            self.assertEqual(len(mouse_calls), 1)
            self.assertEqual(mouse_calls[0]["monitor"], 3)
            self.assertFalse(res["trace"][0].get("retried_after_screenshot", False))

    def test_3_open_url_uses_webbrowser_directly_waits_1_5s_and_syncs_focus_monitor(self) -> None:
        """open_url은 Win+R 대신 webbrowser.open(url)으로 바로 열고 1.5초 대기 후 focus.monitor로 fresh screenshot을 찍는다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            server = _MultiMonitorSkydiveServer(
                focused_monitor=3,
                focus_process="chrome.exe",
                focus_title="ANANTA - YouTube - Google Chrome",
                report_focus_in_screenshot=True,
            )
            opened_urls: list[str] = []
            sleeps: list[float] = []
            plans = [
                {
                    "action": "open_url",
                    "args": {"url": "https://www.youtube.com/results?search_query=ANANTA"},
                    "reason": "유튜브 ANANTA 검색 페이지 바로 열기",
                },
                {"action": "screenshot", "args": {}, "reason": "검색 결과 캡처"},
                {"action": "done", "args": {"summary": "유튜브 검색 결과 캡처 완료"}, "reason": "완료"},
            ]
            idx = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                p = plans[idx["n"]]
                idx["n"] += 1
                return _HTTPResp(200, {"message": {"content": __import__("json").dumps(p, ensure_ascii=False)}})

            brain, client = _make_brain_and_client(root, server, post=fake_post)
            loop = AgentLoop(
                brain,
                client,
                base_dir=root,
                screenshot_dir="outputs/skydive",
                sleep_fn=lambda s: sleeps.append(s),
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
            (watcher.inbox_dir / "yt.json").write_text(
                json.dumps(
                    {
                        "request_id": "v102-openurl-1",
                        "action": "agent.task",
                        "payload": {"prompt": "크롬으로 유튜브 켜서 ANANTA 검색하고 화면 캡쳐해줘"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            job_res = watcher.poll_once()[0]
            self.assertEqual(job_res.status, "done", job_res.error)
            self.assertEqual(job_res.result["status"], "ok")
            # Win+R 키보드 호출이 전혀 없고 webbrowser.open(url)만 호출되었는지 검증
            kb_calls = [a for n, a in server.tool_calls if n == "keyboard"]
            self.assertEqual(kb_calls, [])
            self.assertEqual(opened_urls, ["https://www.youtube.com/results?search_query=ANANTA"])
            # 1.5초 대기 후 focus.monitor(3)으로 fresh screenshot 촬영 검증
            self.assertEqual(sleeps, [1.5])
            self.assertEqual(server.screenshot_monitors, [1, 3, 3, 3])
            # results/에는 명시적 screenshot 1장(monitor 3)만 복사됨
            copied_jpgs = [p for p in watcher.results_dir.iterdir() if p.suffix.lower() == ".jpg"]
            self.assertEqual(len(copied_jpgs), 1)
            self.assertEqual(copied_jpgs[0].read_bytes(), FAKE_JPEG_M3)

    def test_4_open_url_rejects_non_http_schemes(self) -> None:
        """file://, javascript: 등 비-HTTP 스킴은 webbrowser.open을 절대 호출하지 않는다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server = _MultiMonitorSkydiveServer(focused_monitor=1)
            opened: list[str] = []
            brain, client = _make_brain_and_client(root, server, post=lambda *a, **kw: _HTTPResp(200, {}))
            loop = AgentLoop(
                brain,
                client,
                base_dir=root,
                sleep_fn=lambda _s: None,
                clock=_FakeClock(),
                url_opener=lambda u: (opened.append(u), True)[1],
            )
            for bad_url in ("file:///C:/Windows/System32/cmd.exe", "javascript:alert(1)", "ftp://example.com/a"):
                out = loop.act_and_verify("open_url", {"url": bad_url}, "비허용 스킴 테스트")
                self.assertFalse(out["ok"], msg=bad_url)
            self.assertEqual(opened, [])

    def test_5_max_steps_exceeded_captures_focused_monitor_3_to_results(self) -> None:
        """max_steps 도달 종료 시 포커스된 모니터(monitor 3)를 우선 촬영해 results/에 복사한다."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            results_dir = root / "results"
            server = _MultiMonitorSkydiveServer(focused_monitor=3, report_focus_in_screenshot=True)

            def always_wait(*a, **kw):
                return _HTTPResp(200, {"message": {"content": '{"action": "wait", "args": {"seconds": 0.1}, "reason": "대기"}'}})

            brain, client = _make_brain_and_client(root, server, post=always_wait)
            loop = AgentLoop(
                brain,
                client,
                config=AgentLoopConfig(max_steps=2),
                base_dir=root,
                screenshot_dir="outputs/skydive",
                sleep_fn=lambda _s: None,
                clock=_FakeClock(),
                url_opener=lambda _u: True,
            )
            res = loop.run("계속 기다려줘", request_id="v102-maxsteps-m3", results_dir=results_dir)

            self.assertEqual(res["error_code"], "max_steps_exceeded")
            self.assertEqual(server.screenshot_monitors[-1], 3)
            self.assertEqual(len(res["artifacts"]), 1)
            self.assertEqual((results_dir / res["artifacts"][0]["name"]).read_bytes(), FAKE_JPEG_M3)

    def test_6_extract_focus_monitor_error_detection_and_v102_version_contract(self) -> None:
        raw_err = (
            '{"error":"Focused window changed or is on another monitor. Check a fresh screenshot before retrying.",'
            '"focus":{"monitor":3,"process":"Discord.exe","title":"친구 - Discord"}}'
        )
        self.assertTrue(is_stale_screenshot_error(raw_err))
        self.assertEqual(extract_focus_monitor(raw_err), 3)
        self.assertEqual(extract_focus_monitor({"monitor": 1, "focus": {"monitor": 2}}), 2)
        self.assertEqual(extract_focus_monitor({"monitor": 1}), 1)
        self.assertIsNone(extract_focus_monitor("no monitor here"))
        self.assertEqual(aki_agent.__version__, "1.16.0")
        example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["version"], "1.16.0")
        self.assertTrue((PKG_ROOT / "CHANGELOG_v1.0.2.md").is_file())


if __name__ == "__main__":
    unittest.main()
