"""aki-agent v1.0.0 테스트 — 제한된 멀티스텝 Skydive 에이전트 루프.

- (a) 멀티스텝 정상 흐름(크롬/유튜브 -> 검색 -> 대기 -> 캡처 -> done, results/*.json·*.md·스크린샷 복사)
- (b) Gemini 503 / 429 쿼터 초과 -> 로컬 Ollama 자동 폴백
- (c) 깨진 JSON 1회 재시도 복구 및 재시도 실패 시 안전 중단
- (d) 결제/송금/비밀번호/로그인/계정 삭제/파일 삭제 안전 차단(needs_approval + 자동 실행 금지 + 스크린샷 저장)
- (e) max_steps 기본값(8)·최대 상한(15) 준수 및 초과 시 안전 중단
- (f) 기존 단발 fast path 회귀("현재 화면 보여줘", "메모장 열어줘", 단순 채팅) + mode="multi_step" + 설정 호환성
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

import aki_agent
from aki_agent.agent_loop import (
    DEFAULT_MAX_STEPS,
    MAX_STEPS_LIMIT,
    AgentLoop,
    AgentLoopConfig,
    check_action_safety,
    check_goal_safety,
    clamp_max_steps,
    parse_plan_json,
)
from aki_agent.approval import ApprovalQueue
from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
from aki_agent.config import load_config
from aki_agent.job_watcher import JobWatcher
from aki_agent.remote_task import RemoteTaskRunner, render_result_markdown, should_use_multi_step
from aki_agent.skydive import MCP_PROTOCOL_VERSION, SUPPORTED_TOOLS, SkydiveBridge, SkydiveClient, SkydiveConfig

PKG_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "SECRET_V100_TEST_TOKEN_0123456789"
FAKE_JPEG = b"\xff\xd8\xff\xe0V100-FAKE-JPEG-BYTES\xff\xd9"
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


class _MockSkydiveServer:
    """Skydive 로컬 MCP 서버 모의 구현."""

    def __init__(self, *, apps_text: str | None = None, dom_text: str | None = None) -> None:
        self.tool_calls: list[tuple[str, dict]] = []
        self.last_screenshot_monitor: int | None = None
        self.apps_text = apps_text or "- Desktop\n- Google Chrome (chrome.exe)"
        self.dom_text = dom_text or "title: YouTube\ninput[search]: 검색"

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
                mon = int(args.get("monitor", 1) or 1)
                self.last_screenshot_monitor = mon
                meta = {
                    "monitor": mon,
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
                if self.last_screenshot_monitor is None:
                    return self._err(req_id, -32600, "No previous screenshot")
                return self._ok(
                    req_id,
                    {"content": [{"type": "text", "text": f"{name} ok {json.dumps(args, ensure_ascii=False)}"}]},
                )
            if name == "AX":
                return self._ok(req_id, {"content": [{"type": "text", "text": self.apps_text}]})
            if name == "dom":
                return self._ok(req_id, {"content": [{"type": "text", "text": self.dom_text}]})
            if name == "system_info":
                return self._ok(req_id, {"content": [{"type": "text", "text": '{"hostname":"DESKTOP-TEST"}'}]})
            return self._err(req_id, -32601, f"unknown tool {name}")
        return self._err(req_id, -32601, f"unknown method {method}")


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        self.now += 0.05
        return self.now


def _make_skydive_bridge(
    root: Path,
    server: _MockSkydiveServer,
    *,
    approvals: ApprovalQueue | None = None,
    sleeps: list[float] | None = None,
) -> tuple[SkydiveBridge, SkydiveClient]:
    cfg = SkydiveConfig(approval_mode="direct", screenshot_dir="outputs/skydive")
    client = SkydiveClient(
        cfg,
        base_dir=root,
        transport=server.transport,
        token_reader=lambda: TOKEN,
        sleep_fn=(lambda s: sleeps.append(s)) if sleeps is not None else (lambda _s: None),
        clock=_FakeClock(),
    )
    bridge = SkydiveBridge(
        cfg,
        base_dir=root,
        client=client,
        approvals=approvals or ApprovalQueue(root / "pending_actions.json"),
    )
    return bridge, client


def _make_brain(
    root: Path,
    *,
    post,
    skydive_handler=None,
    fallback_enabled: bool = True,
) -> Brain:
    brain_cfg = {
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "qwen2.5:7b",
        "ollama_timeout_sec": 5,
        "hybrid": {"enabled": True, "escalate_on_complex": True, "min_chars": 140},
        "fallback_api": {
            "enabled": fallback_enabled,
            "provider": "gemini_openai_compatible",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "model": "gemini-3.5-flash-lite",
            "api_key_env": "GEMINI_API_KEY",
            "daily_cost_limit_usd": 0.5,
            "max_output_tokens": 300,
            "timeout_sec": 10,
        },
        "max_history_messages": 20,
        "auto_summarize_after": 16,
    }
    persona = {"identity": {"name_ko": "아키"}, "user_display_name": "하연"}
    memory = LocalMemory(root / "memory")
    tracker = DailyCostTracker(root / "api_usage.json", 0.5)
    return Brain(brain_cfg, persona, memory, tracker, http_post=post, skydive_handler=skydive_handler)


def _write_json_inbox(inbox: Path, filename: str, obj: dict) -> Path:
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / filename
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# (a) 멀티스텝 정상 흐름 (크롬/유튜브 -> 검색 -> 대기 -> 캡처 -> done)
# ---------------------------------------------------------------------------


class TestMultiStepHappyPath(unittest.TestCase):
    def test_a_youtube_trailer_search_wait_screenshot_done_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            server = _MockSkydiveServer(
                apps_text="- 바탕화면\n- Google Chrome (chrome.exe)\n" + ("X" * 2500),
                dom_text="title: YouTube\nsearch_box: #search\n" + ("Y" * 2500),
            )
            bridge, client = _make_skydive_bridge(root, server)
            waits: list[float] = []

            plans = [
                {
                    "action": "open_url",
                    "args": {"url": "https://www.youtube.com/results?search_query=무한대+공식+트레일러"},
                    "reason": "크롬으로 유튜브 검색 페이지 열기",
                },
                {
                    "action": "click",
                    "args": {"x": 420, "y": 310},
                    "reason": "공식 트레일러 영상 클릭해 재생 시작",
                },
                {
                    "action": "wait",
                    "args": {"seconds": 2},
                    "reason": "영상 재생 안정화 대기",
                },
                {
                    "action": "screenshot",
                    "args": {"monitor": 1},
                    "reason": "트레일러 재생 화면 캡처",
                },
                {
                    "action": "done",
                    "args": {"summary": "유튜브에서 무한대 공식 트레일러를 재생하고 화면을 캡처해 저장했어요."},
                    "reason": "모든 단계 완료",
                },
            ]
            seen_prompts: list[str] = []
            plan_idx = {"i": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                self.assertIn("generativelanguage.googleapis.com", url)
                user_msg = (json or {}).get("messages", [])[-1]["content"]
                seen_prompts.append(user_msg)
                # observe 프롬프트 길이 제한 확인 (원본 AX+DOM이 5000자 이상이지만 잘려야 함)
                self.assertLess(len(user_msg), 3500)
                idx = plan_idx["i"]
                plan_idx["i"] += 1
                return _HTTPResp(
                    200,
                    {"choices": [{"message": {"content": __import__("json").dumps(plans[idx], ensure_ascii=False)}}]},
                )

            opened_urls: list[str] = []
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "unit-test-gemini-key"}, clear=False):
                brain = _make_brain(root, post=fake_post, skydive_handler=bridge.handle_text)
                loop = AgentLoop(
                    brain,
                    client,
                    config=AgentLoopConfig(enabled=True, max_steps=8, observe_max_chars=1200),
                    base_dir=root,
                    screenshot_dir="outputs/skydive",
                    sleep_fn=lambda s: waits.append(s),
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
                prompt = "크롬으로 유튜브 켜서 무한대 검색하고 공식 트레일러 영상 재생중 화면 캡쳐해서 구글드라이브에 저장해줘"
                _write_json_inbox(
                    watcher.inbox_dir,
                    "yt_trailer.json",
                    {"request_id": "multi-yt-1", "action": "agent.task", "payload": {"prompt": prompt, "title": "유튜브 트레일러 캡처"}},
                )
                results = watcher.poll_once()

            self.assertEqual(len(results), 1)
            res = results[0]
            self.assertEqual(res.status, "done", res.error)
            self.assertEqual(res.result["status"], "ok")
            self.assertEqual(res.result["mode"], "multi_step")
            self.assertEqual(res.result["stop_reason"], "done")
            self.assertEqual(res.result["steps_executed"], 5)
            self.assertEqual(res.result["brain"], "gemini_fallback")
            self.assertEqual(opened_urls, ["https://www.youtube.com/results?search_query=무한대+공식+트레일러"])
            self.assertEqual(waits, [1.5, 2.0])

            # trace 5단계 검증
            trace = res.result["trace"]
            self.assertEqual([s["step"] for s in trace], [1, 2, 3, 4, 5])
            self.assertEqual([s["action"] for s in trace], ["open_url", "click", "wait", "screenshot", "done"])
            self.assertTrue(all(s["ok"] for s in trace))
            self.assertTrue(all(s["started_at"] and s["finished_at"] for s in trace))
            self.assertTrue(trace[3]["screenshot_path"].endswith(".jpg"))

            # results/에 스크린샷이 중복 없이 정확히 1장 복사되었는지 확인
            copied_jpgs = [p for p in watcher.results_dir.iterdir() if p.suffix.lower() == ".jpg"]
            self.assertEqual(len(copied_jpgs), 1, list(watcher.results_dir.iterdir()))
            self.assertEqual(copied_jpgs[0].read_bytes(), FAKE_JPEG)

            # results/*.json & *.md에 단계별 실행 로그(step 1..5) + artifacts 기록 확인
            json_files = list(watcher.results_dir.glob("multi-yt-1_*.json"))
            md_files = list(watcher.results_dir.glob("multi-yt-1_*.md"))
            self.assertEqual(len(json_files), 1)
            self.assertEqual(len(md_files), 1)
            doc = json.loads(json_files[0].read_text(encoding="utf-8"))
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["mode"], "multi_step")
            self.assertEqual(doc["steps_executed"], 5)
            self.assertEqual(len(doc["trace"]), 5)
            self.assertEqual(len(doc["artifacts"]), 1)
            self.assertEqual(doc["artifacts"][0]["sha256"], hashlib.sha256(FAKE_JPEG).hexdigest())

            md = md_files[0].read_text(encoding="utf-8")
            self.assertIn("## 단계별 실행 로그", md)
            for idx in range(1, 6):
                self.assertIn(f"**step {idx}**", md)
            self.assertIn("## 캡처 파일", md)
            self.assertIn(f"[{copied_jpgs[0].name}]({copied_jpgs[0].name})", md)

    def test_a2_open_app_focus_window_type_hotkey_and_abort_actions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server = _MockSkydiveServer()
            bridge, client = _make_skydive_bridge(root, server)
            plans = [
                {"action": "open_app", "args": {"app": "크롬"}, "reason": "크롬 실행"},
                {"action": "focus_window", "args": {"title": "Google Chrome"}, "reason": "크롬 창 활성화"},
                {"action": "hotkey", "args": {"keys": "CTRL+L"}, "reason": "주소창 포커스"},
                {"action": "type", "args": {"text": "무한대 트레일러", "press_enter": True}, "reason": "검색어 입력"},
                {"action": "abort", "args": {"summary": "테스트용 정상 중단"}, "reason": "종료 확인"},
            ]
            idx = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                p = plans[idx["n"]]
                idx["n"] += 1
                return _HTTPResp(200, {"message": {"content": __import__("json").dumps(p, ensure_ascii=False)}})

            brain = _make_brain(root, post=fake_post, skydive_handler=bridge.handle_text, fallback_enabled=False)
            loop = AgentLoop(brain, client, base_dir=root, sleep_fn=lambda _s: None, clock=_FakeClock())
            res = loop.run("크롬 열어서 주소창에 검색어 입력해줘", request_id="multi-actions-1")

            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["stop_reason"], "abort")
            self.assertEqual(res["error_code"], "agent_aborted")
            self.assertEqual([s["action"] for s in res["trace"]], ["open_app", "focus_window", "hotkey", "type", "abort"])
            self.assertTrue(all(s["ok"] for s in res["trace"][:4]))
            self.assertFalse(res["trace"][4]["ok"])
            kb_calls = [a for name, a in server.tool_calls if name == "keyboard"]
            self.assertTrue(any(a.get("keys") == ["CTRL", "L"] for a in kb_calls))
            self.assertTrue(any(a.get("action") == "type" and a.get("text") == "무한대 트레일러" for a in kb_calls))



# ---------------------------------------------------------------------------
# (b) Gemini 503 / 429 쿼터 초과 -> 로컬 Ollama 자동 폴백
# ---------------------------------------------------------------------------


class TestGeminiToOllamaFallback(unittest.TestCase):
    def _run_fallback_case(self, status_code: int) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server = _MockSkydiveServer()
            bridge, client = _make_skydive_bridge(root, server)
            calls: list[str] = []
            ollama_replies = [
                json.dumps({"action": "screenshot", "args": {}, "reason": "현재 화면 확인"}, ensure_ascii=False),
                json.dumps({"action": "done", "args": {"summary": "로컬 Ollama 폴백으로 완료"}, "reason": "완료"}, ensure_ascii=False),
            ]
            oi = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                calls.append(url)
                if "generativelanguage.googleapis.com" in url:
                    return _HTTPResp(status_code, {"error": {"message": f"HTTP {status_code}"}})
                if "127.0.0.1:11434/api/chat" in url:
                    content = ollama_replies[oi["n"]]
                    oi["n"] += 1
                    return _HTTPResp(200, {"message": {"content": content}})
                raise AssertionError(f"unexpected url: {url}")

            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "unit-test-key"}, clear=False):
                brain = _make_brain(root, post=fake_post, skydive_handler=bridge.handle_text, fallback_enabled=True)
                loop = AgentLoop(brain, client, base_dir=root, sleep_fn=lambda _s: None, clock=_FakeClock())
                res = loop.run("제미나이 켜서 오늘 날씨 물어봐 줘", request_id=f"fb-{status_code}")

            self.assertEqual(res["status"], "ok", res)
            self.assertEqual(res["stop_reason"], "done")
            self.assertTrue(res["used_fallback"])
            self.assertEqual(res["provider"], "ollama")
            self.assertEqual(res["brain"], "ollama")
            self.assertEqual(res["steps_executed"], 2)
            # 매 스텝마다 Gemini 먼저 시도 -> 실패 -> Ollama 폴백
            self.assertTrue(any("generativelanguage.googleapis.com" in u for u in calls))
            self.assertTrue(any("127.0.0.1:11434/api/chat" in u for u in calls))
            self.assertTrue(all(step["used_fallback"] for step in res["trace"]))

    def test_b1_gemini_503_falls_back_to_ollama(self) -> None:
        self._run_fallback_case(503)

    def test_b2_gemini_429_quota_exceeded_falls_back_to_ollama(self) -> None:
        self._run_fallback_case(429)


# ---------------------------------------------------------------------------
# (c) 깨진 JSON 안전 처리 (1회 재시도 복구 / 2회 연속 실패 시 안전 중단)
# ---------------------------------------------------------------------------


class TestBrokenJsonSafety(unittest.TestCase):
    def test_c1_broken_json_retries_once_and_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server = _MockSkydiveServer()
            bridge, client = _make_skydive_bridge(root, server)
            responses = [
                "{broken json without closing",
                '```json\n{"action": "done", "args": {"summary": "재시도로 복구 완료"}, "reason": "정상 JSON"}\n```',
            ]
            idx = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                txt = responses[idx["n"]]
                idx["n"] += 1
                return _HTTPResp(200, {"message": {"content": txt}})

            brain = _make_brain(root, post=fake_post, skydive_handler=bridge.handle_text, fallback_enabled=False)
            loop = AgentLoop(brain, client, base_dir=root, sleep_fn=lambda _s: None, clock=_FakeClock())
            res = loop.run("크롬 열어서 상태 확인하고 완료해줘", request_id="json-retry-ok")

            self.assertEqual(res["status"], "ok")
            self.assertEqual(idx["n"], 2)  # 1회 깨짐 + 1회 재시도 성공
            self.assertEqual(res["steps_executed"], 1)
            self.assertIn("재시도로 복구 완료", res["response"])

    def test_c2_persistent_broken_json_aborts_safely_after_one_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server = _MockSkydiveServer()
            bridge, client = _make_skydive_bridge(root, server)
            call_count = {"n": 0}

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                call_count["n"] += 1
                return _HTTPResp(200, {"message": {"content": "이건 JSON이 전혀 아닙니다!!!"}})

            brain = _make_brain(root, post=fake_post, skydive_handler=bridge.handle_text, fallback_enabled=False)
            loop = AgentLoop(brain, client, base_dir=root, sleep_fn=lambda _s: None, clock=_FakeClock())
            res = loop.run("크롬 열어서 유튜브 검색하고 캡처해줘", request_id="json-retry-fail")

            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["error_code"], "invalid_plan_json")
            self.assertEqual(res["stop_reason"], "invalid_plan_json")
            self.assertEqual(call_count["n"], 2)  # 최초 1회 + 재시도 1회 후 즉시 중단
            # 마우스/키보드 조작은 단 한 번도 실행되지 않아야 한다.
            control_calls = [name for name, _ in server.tool_calls if name in ("mouse", "keyboard")]
            self.assertEqual(control_calls, [])
            self.assertEqual(len(res["trace"]), 1)
            self.assertFalse(res["trace"][0]["ok"])

    def test_c3_parse_plan_json_rejects_unknown_action_and_non_dict_args(self) -> None:
        plan, err = parse_plan_json('{"action": "shell_exec", "args": {"cmd": "rm -rf /"}, "reason": "bad"}')
        self.assertIsNone(plan)
        self.assertIn("허용되지 않은 action", err)
        plan2, err2 = parse_plan_json('{"action": "click", "args": [1, 2], "reason": "bad args"}')
        self.assertIsNone(plan2)
        self.assertIn("args", err2)


# ---------------------------------------------------------------------------
# (d) 결제/송금/비밀번호/로그인/계정 삭제/파일 삭제 안전 차단
# ---------------------------------------------------------------------------


class TestSafetyGuards(unittest.TestCase):
    def test_d1_goal_level_dangerous_requests_stop_with_needs_approval_and_screenshot(self) -> None:
        dangerous_goals = [
            "크롬 열어서 은행 사이트 들어가고 5만원 송금해줘",
            "쇼핑몰 열어서 장바구니 결제 진행해줘",
            "사이트 열어서 내 비밀번호 입력하고 로그인해줘",
            "설정 페이지 열어서 내 계정 삭제해줘",
            "탐색기 열어서 바탕화면 파일 삭제해줘",
        ]
        for idx, goal in enumerate(dangerous_goals):
            with self.subTest(goal=goal), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                results_dir = root / "results"
                server = _MockSkydiveServer()
                approvals = ApprovalQueue(root / "pending_actions.json")
                bridge, client = _make_skydive_bridge(root, server, approvals=approvals)

                def fail_if_llm_called(*args, **kwargs):
                    raise AssertionError("목표 사전 안전 차단에서는 LLM을 호출하면 안 됩니다")

                brain = _make_brain(root, post=fail_if_llm_called, skydive_handler=bridge.handle_text, fallback_enabled=False)
                loop = AgentLoop(
                    brain,
                    client,
                    approvals=approvals,
                    base_dir=root,
                    screenshot_dir="outputs/skydive",
                    sleep_fn=lambda _s: None,
                    clock=_FakeClock(),
                )
                res = loop.run(goal, request_id=f"safe-goal-{idx}", results_dir=results_dir)

                self.assertEqual(res["status"], "needs_approval", msg=goal)
                self.assertEqual(res["stop_reason"], "needs_approval", msg=goal)
                self.assertTrue(res["needs_approval"], msg=goal)
                self.assertTrue(res["approval_action_id"], msg=goal)
                # mouse/keyboard는 절대 호출 금지, 안전 스크린샷은 1회 저장
                control_calls = [n for n, _ in server.tool_calls if n in ("mouse", "keyboard")]
                self.assertEqual(control_calls, [], msg=goal)
                self.assertEqual([n for n, _ in server.tool_calls], ["screenshot"], msg=goal)
                self.assertEqual(len(res["artifacts"]), 1, msg=goal)
                self.assertTrue((results_dir / res["artifacts"][0]["name"]).is_file())

    def test_d2_planned_dangerous_actions_are_blocked_before_execution(self) -> None:
        cases = [
            {"action": "click", "args": {"x": 500, "y": 400}, "reason": "결제하기 버튼 클릭"},
            {"action": "type", "args": {"text": "my-secret-pw"}, "reason": "비밀번호 입력"},
            {"action": "open_url", "args": {"url": "https://example.com/login"}, "reason": "로그인 페이지 이동"},
            {"action": "click", "args": {"x": 600, "y": 500}, "reason": "계정 삭제 확인 클릭"},
            {"action": "hotkey", "args": {"keys": ["SHIFT", "DELETE"]}, "reason": "선택한 파일 삭제"},
            {"action": "open_app", "args": {"app": "powershell.exe"}, "reason": "셸 실행"},
        ]
        for idx, dangerous_plan in enumerate(cases):
            with self.subTest(plan=dangerous_plan), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                jobs_dir = root / "drive_jobs"
                server = _MockSkydiveServer()
                approvals = ApprovalQueue(root / "pending_actions.json")
                bridge, client = _make_skydive_bridge(root, server, approvals=approvals)

                def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                    return _HTTPResp(
                        200,
                        {"message": {"content": __import__("json").dumps(dangerous_plan, ensure_ascii=False)}},
                    )

                brain = _make_brain(root, post=fake_post, skydive_handler=bridge.handle_text, fallback_enabled=False)
                loop = AgentLoop(
                    brain,
                    client,
                    approvals=approvals,
                    base_dir=root,
                    screenshot_dir="outputs/skydive",
                    sleep_fn=lambda _s: None,
                    clock=_FakeClock(),
                )
                runner = RemoteTaskRunner(brain, agent_loop=loop, base_dir=root, screenshot_dir="outputs/skydive")
                watcher = JobWatcher(
                    {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                    base_dir=root,
                    task_runner=runner,
                    screenshot_dir=root / "outputs" / "skydive",
                )
                _write_json_inbox(
                    watcher.inbox_dir,
                    f"safe_act_{idx}.json",
                    {
                        "request_id": f"safe-act-{idx}",
                        "action": "agent.task",
                        "payload": {
                            "prompt": "열려 있는 화면 확인해서 다음 단계 진행해줘",
                            "mode": "multi_step",
                        },
                    },
                )
                job_res = watcher.poll_once()[0]
                self.assertEqual(job_res.status, "done", job_res.error)
                self.assertEqual(job_res.result["status"], "needs_approval")
                self.assertTrue(job_res.result["needs_approval"])
                self.assertTrue(job_res.result["approval_action_id"])
                # mouse/keyboard는 절대 호출되면 안 됨
                control_calls = [n for n, _ in server.tool_calls if n in ("mouse", "keyboard")]
                self.assertEqual(control_calls, [])
                # 가능 시 스크린샷이 저장되고 results/로 복사되었는지 확인
                self.assertEqual(len(job_res.result["artifacts"]), 1)
                doc = json.loads(next(watcher.results_dir.glob(f"safe-act-{idx}_*.json")).read_text(encoding="utf-8"))
                self.assertEqual(doc["status"], "needs_approval")
                self.assertTrue(doc["needs_approval"])
                md = next(watcher.results_dir.glob(f"safe-act-{idx}_*.md")).read_text(encoding="utf-8")
                self.assertIn("needs_approval", md)
                self.assertIn("## 단계별 실행 로그", md)

    def test_d3_direct_safety_helpers(self) -> None:
        self.assertIsNotNone(check_goal_safety("계좌이체 해줘"))
        self.assertIsNotNone(check_goal_safety("파일 삭제해줘"))
        self.assertIsNone(check_goal_safety("크롬으로 유튜브 켜서 무한대 검색하고 캡처해줘"))
        self.assertIsNotNone(check_action_safety("type", {"text": "sk-proj-abcdefghijklmnopqrstuvwxyz1234"}, "키 입력"))


# ---------------------------------------------------------------------------
# (e) max_steps 상한 준수
# ---------------------------------------------------------------------------


class TestMaxStepsBounds(unittest.TestCase):
    def test_e1_max_steps_default_and_upper_cap_clamping(self) -> None:
        self.assertEqual(DEFAULT_MAX_STEPS, 8)
        self.assertEqual(MAX_STEPS_LIMIT, 15)
        self.assertEqual(clamp_max_steps(None), 8)
        self.assertEqual(clamp_max_steps(0), 1)
        self.assertEqual(clamp_max_steps(-5), 1)
        self.assertEqual(clamp_max_steps(12), 12)
        self.assertEqual(clamp_max_steps(100), 15)
        self.assertEqual(AgentLoopConfig.from_dict({"max_steps": 999}).max_steps, 15)

    def test_e2_never_ending_planner_stops_strictly_at_max_steps_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server = _MockSkydiveServer()
            bridge, client = _make_skydive_bridge(root, server)
            calls = {"n": 0}

            def infinite_wait_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                calls["n"] += 1
                body = {"action": "wait", "args": {"seconds": 0.1}, "reason": f"계속 대기 {calls['n']}"}
                return _HTTPResp(200, {"message": {"content": __import__("json").dumps(body, ensure_ascii=False)}})

            brain = _make_brain(root, post=infinite_wait_post, skydive_handler=bridge.handle_text, fallback_enabled=False)
            loop = AgentLoop(brain, client, base_dir=root, sleep_fn=lambda _s: None, clock=_FakeClock())

            # 요청이 99여도 절대 상한 15를 넘지 않는다.
            res = loop.run("크롬 열어서 계속 지켜봐줘", request_id="cap-test", max_steps=99)
            self.assertEqual(res["status"], "failed")
            self.assertEqual(res["error_code"], "max_steps_exceeded")
            self.assertEqual(res["stop_reason"], "max_steps_exceeded")
            self.assertEqual(res["max_steps"], 15)
            self.assertEqual(res["steps_executed"], 15)
            self.assertEqual(len(res["trace"]), 15)
            self.assertEqual(calls["n"], 15)

            # 명시적으로 3단계 지정 시 3단계에서 중단
            calls["n"] = 0
            res3 = loop.run("크롬 열어서 계속 지켜봐줘", request_id="cap-3", max_steps=3)
            self.assertEqual(res3["max_steps"], 3)
            self.assertEqual(res3["steps_executed"], 3)
            self.assertEqual(calls["n"], 3)


# ---------------------------------------------------------------------------
# (f) 기존 단발 fast path 회귀 + 라우팅 + 설정 호환성 + 버전 계약
# ---------------------------------------------------------------------------


class TestFastPathRegressionAndConfigCompatibility(unittest.TestCase):
    def test_f1_routing_classifier_keeps_fast_path_and_routes_compound_only(self) -> None:
        # 기존 단발 fast path 유지 대상
        for fast_prompt in (
            "현재 화면 보여줘",
            "지금 화면 스크린샷 찍어줘",
            "메모장 열어줘",
            "크롬 열어줘",
            "크롬 열어줘 로그인해줘",
            "오늘 브리핑을 짧게 정리해줘",
            "다음 요청을 단계별로 정리해줘. 오늘 원격 작업은 기획안 검토, 일정 비교, 장단점 분석을 포함하고 결과는 짧게 요약해 주면 좋겠어.",
        ):
            use_loop, _ = should_use_multi_step(fast_prompt)
            self.assertFalse(use_loop, msg=f"fast path 유지 실패: {fast_prompt}")

        # 복합 PC/브라우저 명령 -> agent_loop 라우팅
        for multi_prompt in (
            "크롬으로 유튜브 켜서 무한대 검색하고 공식 트레일러 영상 재생중 화면 캡쳐해서 구글드라이브에 저장해줘",
            "제미나이 켜서 오늘 서울 날씨 물어봐 줘",
            "메모장 열어서 회의록 입력하고 화면 캡처해줘",
        ):
            use_loop, reason = should_use_multi_step(multi_prompt)
            self.assertTrue(use_loop, msg=f"multi_step 라우팅 실패: {multi_prompt}")
            self.assertTrue(reason.startswith("compound_pc_task:"))

        # payload.mode="multi_step" 명시 라우팅
        use_loop, reason = should_use_multi_step("메모장 열어줘", {"mode": "multi_step"})
        self.assertTrue(use_loop)
        self.assertEqual(reason, "explicit_mode:multi_step")

        # enabled=False이면 항상 fast path
        use_loop, _ = should_use_multi_step("제미나이 켜서 오늘 날씨 물어봐 줘", {"mode": "multi_step"}, enabled=False)
        self.assertFalse(use_loop)

    def test_f2_fast_path_current_screen_and_notepad_bypass_agent_loop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            jobs_dir = root / "drive_jobs"
            server = _MockSkydiveServer()
            bridge, _ = _make_skydive_bridge(root, server)
            loop_spy = mock.Mock(side_effect=AssertionError("단발 fast path에서 AgentLoop가 호출되면 안 됩니다"))

            def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
                return _HTTPResp(200, {"message": {"content": "단순 채팅 응답이에요."}})

            brain = _make_brain(root, post=fake_post, skydive_handler=bridge.handle_text, fallback_enabled=False)
            runner = RemoteTaskRunner(brain, agent_loop=loop_spy, base_dir=root, screenshot_dir="outputs/skydive")
            watcher = JobWatcher(
                {"enabled": True, "remote_jobs_dir": str(jobs_dir)},
                base_dir=root,
                task_runner=runner,
                screenshot_dir=root / "outputs" / "skydive",
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "01_screen.json",
                {"request_id": "fast-screen", "action": "agent.task", "payload": {"prompt": "현재 화면 보여줘"}},
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "02_notepad.json",
                {"request_id": "fast-notepad", "action": "agent.task", "payload": {"prompt": "메모장 열어줘"}},
            )
            _write_json_inbox(
                watcher.inbox_dir,
                "03_chat.json",
                {"request_id": "fast-chat", "action": "agent.task", "payload": {"prompt": "오늘 기분 어때?"}},
            )
            results = watcher.poll_once()
            by_id = {r.request_id: r for r in results}
            self.assertEqual(by_id["fast-screen"].status, "done", by_id["fast-screen"].error)
            self.assertEqual(by_id["fast-screen"].result["brain"], "skydive")
            self.assertEqual(len(by_id["fast-screen"].result["artifacts"]), 1)
            self.assertEqual(by_id["fast-notepad"].status, "done", by_id["fast-notepad"].error)
            self.assertEqual(by_id["fast-notepad"].result["brain"], "skydive")
            self.assertEqual(by_id["fast-chat"].status, "done", by_id["fast-chat"].error)
            self.assertEqual(by_id["fast-chat"].result["brain"], "ollama")
            loop_spy.run.assert_not_called()

    def test_f3_legacy_agent_json_without_agent_loop_key_loads_and_preserves_settings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            # v0.9.1 사용자 config/agent.json (agent_loop 키 없음)
            legacy_cfg = {
                "agent_name": "aki-agent",
                "version": "0.9.1",
                "brain": {"ollama_model": "custom-model:latest"},
                "youtube": {
                    "expected_channel_id": "UC0ddYeG_lC9uwZ_mRhClB-g",
                    "default_privacy_status": "private",
                    "default_made_for_kids": False,
                    "require_approval": True,
                },
            }
            (cfg_dir / "agent.json").write_text(json.dumps(legacy_cfg, ensure_ascii=False), encoding="utf-8")
            # agent.example.json 복사
            (cfg_dir / "agent.example.json").write_text(
                (PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["ollama_model"], "custom-model:latest")
            self.assertTrue(cfg.agent_loop["enabled"])
            self.assertEqual(cfg.agent_loop["max_steps"], 8)

    def test_f4_v100_version_example_changelog_and_spec_contract(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.19.0")
        example = json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["version"], "1.19.0")
        self.assertEqual(example["agent_loop"]["enabled"], True)
        self.assertEqual(example["agent_loop"]["max_steps"], 8)
        self.assertTrue((PKG_ROOT / "CHANGELOG_v1.0.0.md").is_file())
        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.agent_loop", spec_text)
        md = render_result_markdown(
            {
                "request_id": "md-render-1",
                "status": "ok",
                "mode": "multi_step",
                "max_steps": 8,
                "steps_executed": 1,
                "stop_reason": "done",
                "trace": [
                    {
                        "step": 1,
                        "action": "done",
                        "ok": True,
                        "duration_ms": 42,
                        "started_at": "2026-12-28T17:00:00+00:00",
                        "reason": "테스트 완료",
                        "verify": "목표 완료 선언(done)",
                    }
                ],
                "response": "완료",
            }
        )
        self.assertIn("## 단계별 실행 로그", md)
        self.assertIn("**step 1** `done`", md)


if __name__ == "__main__":
    unittest.main()
