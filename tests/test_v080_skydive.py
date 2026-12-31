"""v0.8.0 Windows Skydive 로컬 MCP 클라이언트 · 아키 연결 테스트 (mock MCP 서버)."""

from __future__ import annotations

import base64
import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

from aki_agent.approval import ApprovalQueue
from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
from aki_agent.progress import STATE_BUSY, STATE_DONE, ProgressTracker
from aki_agent.skydive import (
    MCP_PROTOCOL_VERSION,
    SUPPORTED_TOOLS,
    UNAVAILABLE_MESSAGE,
    SkydiveBridge,
    SkydiveBusyError,
    SkydiveClient,
    SkydiveConfig,
    SkydiveConfigError,
    SkydiveResponse,
    SkydiveRpcError,
    SkydiveTokenMissing,
    SkydiveUnavailable,
    detect_pc_intent,
    validate_endpoint,
)

TOKEN = "SECRET_TEST_TOKEN_abcdef0123456789"

FAKE_JPEG = b"\xff\xd8\xff\xe0FAKE-JPEG-BYTES\xff\xd9"
FAKE_JPEG_B64 = base64.b64encode(FAKE_JPEG).decode()


class _MockSkydive:
    """Skydive MCP JSON-RPC 서버 모의 구현(6개 도구, -32000 바쁨, No previous screenshot, 인증)."""

    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.calls: list[tuple[str, dict]] = []
        self.tool_calls: list[tuple[str, dict]] = []
        self.busy_left = 0
        self.last_screenshot_monitor: int | None = None

    def _err(self, req_id, code: int, message: str) -> tuple[int, bytes]:
        return 200, json.dumps(
            {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
        ).encode("utf-8")

    def _ok(self, req_id, result: dict) -> tuple[int, bytes]:
        return 200, json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode("utf-8")

    def handle(self, headers: dict[str, str], body: bytes) -> tuple[int, bytes]:
        auth = headers.get("Authorization", "")
        if auth != f"Bearer {self.token}":
            return 401, json.dumps({"error": "unauthorized"}).encode("utf-8")
        req = json.loads(body.decode("utf-8"))
        method = req.get("method", "")
        req_id = req.get("id")
        params = req.get("params") or {}
        self.calls.append((method, params))
        if method == "initialize":
            return self._ok(req_id, {"protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {}})
        if method == "tools/list":
            return self._ok(req_id, {"tools": [{"name": n} for n in sorted(SUPPORTED_TOOLS)]})
        if method == "tools/call":
            name = params.get("name", "")
            args = params.get("arguments") or {}
            self.tool_calls.append((name, args))
            if name == "screenshot":
                if self.busy_left > 0:
                    self.busy_left -= 1
                    return self._err(req_id, -32000, "Desktop busy or stopped")
                monitor = int(args.get("monitor", 1) or 1)
                self.last_screenshot_monitor = monitor
                meta = {
                    "monitor": monitor,
                    "native_width": 1920,
                    "native_height": 1080,
                    "image_width": 1536,
                    "image_height": 864,
                    "scale_x": 1.25,
                    "scale_y": 1.25,
                    "focus": {"title": "Test Window", "process": "notepad.exe"},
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
            if name == "system_info":
                return self._ok(
                    req_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {"hostname": "DESKTOP-TEST", "monitors": [{"id": 1, "width": 1920, "height": 1080}]},
                                    ensure_ascii=False,
                                ),
                            }
                        ]
                    },
                )
            if name == "AX":
                return self._ok(req_id, {"content": [{"type": "text", "text": "- 메모장 (notepad)\n- Chrome (chrome)"}]})
            if name == "dom":
                return self._ok(req_id, {"content": [{"type": "text", "text": "title: Example\nlinks: 3"}]})
            return self._err(req_id, -32601, f"unknown tool {name}")
        return self._err(req_id, -32601, f"unknown method {method}")

    def transport(self, url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
        return self.handle(headers, body)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _client(mock: _MockSkydive, base_dir: Path, *, clock=None, sleeps=None, retry_attempts=3, token_reader=TOKEN, **cfg_kw):
    cfg = SkydiveConfig(
        retry_attempts=retry_attempts,
        retry_delay_sec=1.0,
        screenshot_dir="outputs/skydive",
        **cfg_kw,
    )
    return SkydiveClient(
        cfg,
        base_dir=base_dir,
        transport=mock.transport,
        token_reader=(lambda: token_reader) if token_reader is not None else None,
        sleep_fn=(lambda s: sleeps.append(s)) if sleeps is not None else (lambda s: None),
        clock=clock or _FakeClock(),
    )


class TestSkydiveClient(unittest.TestCase):
    def test_initialize_list_tools_and_read_tools_no_approval(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            tools = client.list_tools()
            self.assertEqual({t["name"] for t in tools}, set(SUPPORTED_TOOLS))
            self.assertEqual(mock.calls[0][0], "initialize")
            self.assertEqual(mock.calls[0][1]["protocolVersion"], MCP_PROTOCOL_VERSION)
            self.assertEqual(mock.calls[1][0], "tools/list")

            info = client.system_info()
            self.assertFalse(info.is_error)
            self.assertIn("DESKTOP-TEST", info.text())
            apps = client.ax("apps")
            self.assertIn("메모장", apps.text())
            dom = client.dom()
            self.assertIn("title: Example", dom.text())

    def test_screenshot_saves_image_and_retries_32000_busy(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            mock.busy_left = 1  # 첫 요청은 -32000 "Desktop busy or stopped"
            sleeps: list[float] = []
            client = _client(mock, root, sleeps=sleeps)
            frame = client.screenshot()
            self.assertEqual(len(sleeps), 1)
            self.assertEqual(sleeps[0], 1.0)
            shots = [c for c in mock.tool_calls if c[0] == "screenshot"]
            self.assertEqual(len(shots), 2)
            self.assertEqual(frame.monitor, 1)
            self.assertEqual(frame.native_width, 1920)
            self.assertEqual(frame.image_width, 1536)
            self.assertEqual(frame.scale_x, 1.25)
            saved = Path(frame.image_path)
            self.assertTrue(saved.is_file())
            expected_dir = (root / "outputs" / "skydive").resolve()
            self.assertTrue(saved.resolve().is_relative_to(expected_dir))
            self.assertEqual(saved.read_bytes(), FAKE_JPEG)
            # LLM·대화에는 메타텍스트만 (base64/이미지 바이너리 금지)
            summary = frame.summary()
            self.assertIn("1920×1080", summary)
            self.assertIn("1.25×1.25", summary)
            self.assertIn(str(saved), summary)
            self.assertNotIn(FAKE_JPEG_B64, summary)
            self.assertNotIn("/9j/", summary)
            self.assertNotIn("FAKE-JPEG-BYTES", summary)

    def test_busy_retry_exhausted_gives_friendly_busy_error(self):
        with tempfile.TemporaryDirectory() as td:
            mock = _MockSkydive()
            mock.busy_left = 10
            sleeps: list[float] = []
            client = _client(mock, Path(td), sleeps=sleeps, retry_attempts=3)
            with self.assertRaises(SkydiveBusyError) as cm:
                client.screenshot()
            self.assertIn("바빠서", str(cm.exception))
            self.assertEqual(len(sleeps), 2)  # 3번 시도 → 사이 대기 2번
            self.assertEqual(len([c for c in mock.tool_calls if c[0] == "screenshot"]), 3)

    def test_mouse_takes_screenshot_first_and_scales_image_coordinates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clock = _FakeClock()
            mock = _MockSkydive()
            client = _client(mock, root, clock=clock)
            res = client.mouse("click", x=320, y=200, button="left")
            self.assertFalse(res.is_error)
            names = [n for n, _ in mock.tool_calls]
            self.assertEqual(names[0], "screenshot")  # 조작 전 같은 모니터 스크린샷 확보
            self.assertEqual(names[1], "mouse")
            mouse_args = mock.tool_calls[1][1]
            self.assertEqual(mouse_args["action"], "click")
            self.assertEqual(mouse_args["monitor"], 1)
            self.assertEqual((mouse_args["x"], mouse_args["y"]), (400, 250))  # 320*1.25, 200*1.25
            self.assertEqual(mouse_args["button"], "left")

            # 같은 모니터의 최신 프레임이 남아 있으면 추가 스크린샷 없이 바로 조작
            client.keyboard("type", text="안녕")
            names2 = [n for n, _ in mock.tool_calls]
            self.assertEqual(names2.count("screenshot"), 1)
            kb_args = mock.tool_calls[-1][1]
            self.assertEqual(kb_args["action"], "type")
            self.assertEqual(kb_args["text"], "안녕")
            self.assertEqual(kb_args["monitor"], 1)

            # 프레임이 오래됐으면 다시 찍는다
            clock.now += 31.0
            client.mouse("move", x=10, y=20)
            self.assertEqual([n for n, _ in mock.tool_calls].count("screenshot"), 2)

    def test_native_coords_passthrough_and_path_scaling(self):
        with tempfile.TemporaryDirectory() as td:
            mock = _MockSkydive()
            client = _client(mock, Path(td))
            client.mouse("move", x=400, y=250, native_coords=True)
            args = [a for n, a in mock.tool_calls if n == "mouse"][-1]
            self.assertEqual((args["x"], args["y"]), (400, 250))
            client.mouse("drag", path=[{"x": 100, "y": 40}, {"x": 200, "y": 80}])
            args2 = [a for n, a in mock.tool_calls if n == "mouse"][-1]
            self.assertEqual(args2["path"], [{"x": 125, "y": 50}, {"x": 250, "y": 100}])

    def test_scroll_and_double_click_arguments(self):
        with tempfile.TemporaryDirectory() as td:
            mock = _MockSkydive()
            client = _client(mock, Path(td))
            client.mouse("scroll", x=100, y=100, scroll_y=-3)
            args = [a for n, a in mock.tool_calls if n == "mouse"][-1]
            self.assertEqual(args["scroll_y"], -3)
            self.assertEqual(args["action"], "scroll")
            client.mouse("double_click", x=50, y=60)
            args2 = [a for n, a in mock.tool_calls if n == "mouse"][-1]
            self.assertEqual(args2["action"], "double_click")
            self.assertEqual((args2["x"], args2["y"]), (63, 75))

    def test_server_down_friendly_message_not_crash(self):
        def refused(url, headers, body, timeout):
            raise ConnectionRefusedError("connection refused")

        with tempfile.TemporaryDirectory() as td:
            client = SkydiveClient(
                SkydiveConfig(), base_dir=Path(td), transport=refused, token_reader=lambda: TOKEN
            )
            with self.assertRaises(SkydiveUnavailable) as cm:
                client.system_info()
            self.assertIn("스카이다이브가 켜져 있지 않아요", str(cm.exception))
            self.assertEqual(str(cm.exception), UNAVAILABLE_MESSAGE)

    def test_token_missing_message_and_token_never_leaked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = SkydiveClient(
                SkydiveConfig(token_path=str(root / "nope" / "hermes-token.txt")),
                base_dir=root,
                transport=mock.transport,
            )
            with self.assertRaises(SkydiveTokenMissing) as cm:
                client.system_info()
            self.assertIn("토큰을 찾지 못했어요", str(cm.exception))
            self.assertNotIn(TOKEN, str(cm.exception))

            # 서버가 에러 메시지에 토큰을 되돌려 보내도 밖으로 새지 않는다
            def leaky_transport(url, headers, body, timeout):
                req = json.loads(body.decode("utf-8"))
                return 200, json.dumps(
                    {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32010, "message": f"bad token {TOKEN}"}}
                ).encode("utf-8")

            client2 = SkydiveClient(SkydiveConfig(), base_dir=root, transport=leaky_transport, token_reader=lambda: TOKEN)
            with self.assertRaises(SkydiveRpcError) as cm2:
                client2.system_info()
            self.assertNotIn(TOKEN, str(cm2.exception))
            self.assertIn("***", str(cm2.exception))

    def test_token_read_from_file_at_runtime(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            token_file = root / "token" / "hermes-token.txt"
            token_file.parent.mkdir()
            token_file.write_text(f"  {TOKEN}\n", encoding="utf-8")
            mock = _MockSkydive()
            client = SkydiveClient(
                SkydiveConfig(token_path=str(token_file)), base_dir=root, transport=mock.transport
            )
            self.assertTrue(client.token_path().is_file())
            info = client.system_info()
            self.assertIn("DESKTOP-TEST", info.text())

    def test_401_auth_failure_message_without_token(self):
        def unauth(url, headers, body, timeout):
            return 401, b'{"error":"unauthorized"}'

        with tempfile.TemporaryDirectory() as td:
            client = SkydiveClient(SkydiveConfig(), base_dir=Path(td), transport=unauth, token_reader=lambda: TOKEN)
            with self.assertRaises(SkydiveTokenMissing) as cm:
                client.system_info()
            self.assertIn("인증에 실패했어요", str(cm.exception))
            self.assertNotIn(TOKEN, str(cm.exception))

    def test_endpoint_must_be_local_mcp_only(self):
        self.assertEqual(validate_endpoint("http://127.0.0.1:8766/mcp"), "http://127.0.0.1:8766/mcp")
        self.assertEqual(validate_endpoint("http://localhost:8766/mcp"), "http://localhost:8766/mcp")
        for bad in (
            "http://192.168.0.10:8766/mcp",
            "http://example.com:8766/mcp",
            "https://127.0.0.1:8766/mcp",
            "http://127.0.0.1:8765/mcp",
            "http://127.0.0.1:8766/other",
            "not-a-url",
        ):
            with self.assertRaises(SkydiveConfigError, msg=bad):
                SkydiveConfig.from_dict({"endpoint": bad})
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(SkydiveConfigError):
                SkydiveClient({"endpoint": "http://10.0.0.5:8766/mcp"}, base_dir=Path(td))

    def test_unknown_tool_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            mock = _MockSkydive()
            client = _client(mock, Path(td))
            with self.assertRaises(SkydiveConfigError):
                client.call_tool("shell", {})


class _RealHttpHandler(http.server.BaseHTTPRequestHandler):
    mock: _MockSkydive | None = None

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length)
        headers = {k: v for k, v in self.headers.items()}
        status, data = self.mock.handle(headers, body)  # type: ignore[union-attr]
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):  # noqa: A002
        pass


class TestSkydiveRealLocalHttp(unittest.TestCase):
    """실제 127.0.0.1:8766 HTTP 서버(모의 핸들러)로 한 바퀴. 포트가 사용 중이면 건너뛴다."""

    httpd = None
    thread = None
    mock: _MockSkydive | None = None

    @classmethod
    def setUpClass(cls):
        cls.mock = _MockSkydive()

        class Handler(_RealHttpHandler):
            mock = cls.mock

        try:
            cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 8766), Handler)
        except OSError as exc:  # pragma: no cover - 포트 사용 중
            cls.httpd = None
            cls.skip_reason = f"127.0.0.1:8766 bind failed: {exc}"
            return
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        if cls.httpd is not None:
            cls.httpd.shutdown()
            cls.httpd.server_close()

    def setUp(self):
        if self.httpd is None:
            self.skipTest(getattr(self, "skip_reason", "no http server"))

    def test_real_http_initialize_tools_screenshot_mouse(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = type(self).mock
            mock.token = TOKEN
            mock.calls.clear()
            mock.tool_calls.clear()
            mock.busy_left = 0
            mock.last_screenshot_monitor = None
            token_file = root / "hermes-token.txt"
            token_file.write_text(TOKEN, encoding="utf-8")

            client = SkydiveClient(
                SkydiveConfig(token_path=str(token_file), screenshot_dir="outputs/skydive"),
                base_dir=root,
                sleep_fn=lambda s: None,
            )
            self.assertEqual(client.cfg.endpoint, "http://127.0.0.1:8766/mcp")
            tools = client.list_tools()
            self.assertIn("screenshot", {t["name"] for t in tools})
            frame = client.screenshot()
            self.assertTrue(Path(frame.image_path).is_file())
            res = client.mouse("click", x=100, y=80)
            self.assertFalse(res.is_error)
            mouse_args = [a for n, a in mock.tool_calls if n == "mouse"][-1]
            self.assertEqual((mouse_args["x"], mouse_args["y"]), (125, 100))
            # 잘못된 토큰 → 401 → 친절한 인증 오류(토큰 값 미노출)
            bad = SkydiveClient(
                SkydiveConfig(token_path=str(token_file)), base_dir=root, token_reader=lambda: "WRONG_TOKEN_123456789"
            )
            with self.assertRaises(SkydiveTokenMissing) as cm:
                bad.system_info()
            self.assertNotIn("WRONG_TOKEN_123456789", str(cm.exception))


class TestIntentDetection(unittest.TestCase):
    def test_read_intents(self):
        self.assertEqual(detect_pc_intent("화면 보여줘").kind, "screenshot")
        self.assertEqual(detect_pc_intent("지금 화면 스크린샷 찍어줘").kind, "screenshot")
        self.assertEqual(detect_pc_intent("열려 있는 창 목록 알려줘").kind, "apps")
        self.assertEqual(detect_pc_intent("PC 사양 알려줘").kind, "system_info")
        self.assertEqual(detect_pc_intent("브라우저 탭 구조 읽어줘").kind, "dom")

    def test_control_intents(self):
        i = detect_pc_intent("메모장 열어줘")
        self.assertEqual((i.kind, i.arg), ("open", "notepad"))
        i2 = detect_pc_intent("유튜브 열어줘")
        self.assertEqual((i2.kind, i2.arg), ("open", "https://www.youtube.com"))
        i3 = detect_pc_intent("https://www.naver.com 열어줘")
        self.assertEqual((i3.kind, i3.arg), ("open", "https://www.naver.com"))
        i4 = detect_pc_intent("PC에서 강아지 검색해줘")
        self.assertEqual((i4.kind, i4.arg), ("search", "강아지"))
        i5 = detect_pc_intent("크롬에서 오늘 날씨 검색해줘")
        self.assertEqual((i5.kind, i5.arg), ("search", "오늘 날씨"))
        i6 = detect_pc_intent('메모장에 "안녕하세요" 라고 입력해줘')
        self.assertEqual((i6.kind, i6.arg), ("type", "안녕하세요"))
        i7 = detect_pc_intent("메모장에 회의는 3시 라고 입력해줘")
        self.assertEqual((i7.kind, i7.arg), ("type", "회의는 3시"))
        i8 = detect_pc_intent("320, 200 클릭해줘")
        self.assertEqual((i8.kind, i8.x, i8.y), ("click", 320, 200))
        # 웹사이트 열어줘(주소 없음) → 의도는 open, arg 빈 문자열 → 브리지가 주소를 되묻는다
        i9 = detect_pc_intent("웹사이트 열어줘")
        self.assertEqual((i9.kind, i9.arg), ("open", ""))

    def test_normal_chat_is_not_pc_intent(self):
        for text in ("안녕", "오늘 날씨 어때?", "지금 몇 시지", "오늘 일정 알려줘", "나 노래 추천해줘"):
            self.assertIsNone(detect_pc_intent(text), msg=text)


class TestSkydiveBridge(unittest.TestCase):
    def test_direct_mode_open_runs_steps_and_reports_progress(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            tracker = ProgressTracker(clock=_FakeClock())
            bridge = SkydiveBridge(SkydiveConfig(approval_mode="direct"), base_dir=root, client=client, tracker=tracker)
            resp = bridge.handle_text("메모장 열어줘")
            self.assertIsNotNone(resp)
            self.assertTrue(resp.ok)
            self.assertEqual(resp.kind, "open")
            # v1.20.0: raw JSON·기술 로그 없이 깔끔한 한국어 한 문장
            self.assertEqual(resp.text, "메모장을 열었어요.")
            self.assertNotIn("{", resp.text)
            self.assertNotIn("input sent", resp.text)
            names = [n for n, _ in mock.tool_calls]
            # (첫 조작 전 스크린샷) → WIN+R → (새 실행 창) 스크린샷 → 입력(notepad) → ENTER
            self.assertEqual(names, ["screenshot", "keyboard", "screenshot", "keyboard", "keyboard"])
            self.assertEqual(mock.tool_calls[1][1]["keys"], ["WIN", "R"])
            self.assertEqual(mock.tool_calls[3][1]["text"], "notepad")
            self.assertEqual(mock.tool_calls[4][1]["keys"], ["ENTER"])
            snap = tracker.snapshot()
            self.assertEqual(snap.state, STATE_DONE)
            self.assertIn("PC 조작", snap.title)

    def test_direct_mode_search_click_and_type(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            bridge = SkydiveBridge(SkydiveConfig(approval_mode="direct"), base_dir=root, client=client)
            r1 = bridge.handle_text("PC에서 강아지 검색해줘")
            self.assertTrue(r1.ok)
            typed = [a for n, a in mock.tool_calls if n == "keyboard" and a.get("action") == "type"][-1]
            self.assertIn("https://www.google.com/search?q=", typed["text"])
            self.assertIn("%EA%B0%95%EC%95%84%EC%A7%80", typed["text"])  # '강아지' URL 인코딩

            r2 = bridge.handle_text("300,200 클릭해줘")
            self.assertTrue(r2.ok)
            click_args = [a for n, a in mock.tool_calls if n == "mouse"][-1]
            self.assertEqual((click_args["x"], click_args["y"]), (375, 250))

            r3 = bridge.handle_text('"테스트 문장" 입력해줘')
            self.assertTrue(r3.ok)
            typed2 = [a for n, a in mock.tool_calls if n == "keyboard" and a.get("action") == "type"][-1]
            self.assertEqual(typed2["text"], "테스트 문장")

    def test_read_intents_screenshot_apps_no_approval(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            queue = ApprovalQueue(root / "pending_actions.json")
            bridge = SkydiveBridge(SkydiveConfig(approval_mode="direct"), base_dir=root, client=client, approvals=queue)
            r = bridge.handle_text("화면 보여줘")
            self.assertTrue(r.ok)
            self.assertIn("화면을 찍었어요", r.text)
            self.assertIn("1920×1080", r.text)
            self.assertNotIn(FAKE_JPEG_B64, r.text)
            self.assertEqual(queue.list_actions(), [])  # 읽기는 승인 없음

            r2 = bridge.handle_text("열려 있는 창 목록 보여줘")
            self.assertTrue(r2.ok)
            self.assertIn("메모장", r2.text)
            self.assertEqual(queue.list_actions(), [])

    def test_approval_mode_enqueues_then_executes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            queue = ApprovalQueue(root / "pending_actions.json")
            bridge = SkydiveBridge(SkydiveConfig(approval_mode="approval"), base_dir=root, client=client, approvals=queue)
            resp = bridge.handle_text("300,200 클릭해줘")
            self.assertTrue(resp.needs_approval)
            self.assertTrue(resp.action_id)
            self.assertIn("승인이 필요해요", resp.text)
            self.assertEqual(mock.tool_calls, [])  # 승인 전에는 조작하지 않는다
            pending = queue.list_actions(status="pending")
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].action_type, "skydive_control")
            item = queue.approve(pending[0].action_id)
            out = bridge.execute_pending_payload(item.payload)
            self.assertTrue(out["ok"])
            click_args = [a for n, a in mock.tool_calls if n == "mouse"][-1]
            self.assertEqual((click_args["x"], click_args["y"]), (375, 250))

    def test_direct_mode_still_requires_approval_for_sensitive_actions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            queue = ApprovalQueue(root / "pending_actions.json")
            bridge = SkydiveBridge(SkydiveConfig(approval_mode="direct"), base_dir=root, client=client, approvals=queue)
            resp = bridge.handle_text("300,200 클릭해서 결제해줘")
            self.assertTrue(resp.needs_approval)
            self.assertIn("승인이 필요해요", resp.text)
            self.assertEqual(mock.tool_calls, [])

    def test_open_without_url_asks_back(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            bridge = SkydiveBridge(SkydiveConfig(approval_mode="direct"), base_dir=root, client=client)
            resp = bridge.handle_text("웹사이트 열어줘")
            self.assertFalse(resp.ok)
            self.assertIn("어떤 주소를 열까요", resp.text)
            self.assertEqual(mock.tool_calls, [])

    def test_server_off_returns_friendly_message_without_crash(self):
        def refused(url, headers, body, timeout):
            raise ConnectionRefusedError("refused")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            client = SkydiveClient(SkydiveConfig(), base_dir=root, transport=refused, token_reader=lambda: TOKEN)
            tracker = ProgressTracker(clock=_FakeClock())
            bridge = SkydiveBridge(SkydiveConfig(approval_mode="direct"), base_dir=root, client=client, tracker=tracker)
            for msg in ("화면 보여줘", "메모장 열어줘"):
                resp = bridge.handle_text(msg)
                self.assertIsNotNone(resp)
                self.assertFalse(resp.ok)
                self.assertIn("스카이다이브가 켜져 있지 않아요", resp.text)
            self.assertEqual(tracker.snapshot().state, "failed")
            self.assertIsNone(bridge.handle_text("오늘 기분 어때?"))

    def test_disabled_config_returns_notice(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            bridge = SkydiveBridge(SkydiveConfig(enabled=False), base_dir=root, client=client)
            resp = bridge.handle_text("화면 보여줘")
            self.assertFalse(resp.ok)
            self.assertIn("꺼져 있어요", resp.text)
            self.assertEqual(mock.tool_calls, [])

    def test_status_reports_connected_and_tools(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mock = _MockSkydive()
            client = _client(mock, root)
            bridge = SkydiveBridge(SkydiveConfig(), base_dir=root, client=client)
            st = bridge.status()
            self.assertTrue(st["connected"])
            self.assertEqual(set(st["tools"]), set(SUPPORTED_TOOLS))

    def test_status_when_server_off(self):
        def refused(url, headers, body, timeout):
            raise ConnectionRefusedError("refused")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            client = SkydiveClient(SkydiveConfig(), base_dir=root, transport=refused, token_reader=lambda: TOKEN)
            bridge = SkydiveBridge(SkydiveConfig(), base_dir=root, client=client)
            st = bridge.status()
            self.assertFalse(st["connected"])
            self.assertIn("스카이다이브가 켜져 있지 않아요", st["error"])


class TestBrainSkydiveHook(unittest.TestCase):
    def _brain(self, handler, http_post):
        with tempfile.TemporaryDirectory() as td:
            mem = LocalMemory(Path(td))
            tracker = DailyCostTracker(Path(td) / "usage.json", 0.0)
            return Brain({"ollama_host": "http://127.0.0.1:11434"}, {}, mem, tracker, http_post=http_post, skydive_handler=handler)

    def test_pc_intent_routed_to_skydive_without_llm(self):
        calls = []

        def handler(text):
            calls.append(text)
            return SkydiveResponse(ok=True, kind="open", text="했어요: 메모장 열기")

        def http_post(*a, **kw):  # 호출되면 실패
            raise AssertionError("Skydive 의도인데 LLM이 호출되면 안 됩니다")

        brain = self._brain(handler, http_post)
        reply = brain.chat("메모장 열어줘")
        self.assertEqual(reply.provider, "skydive")
        self.assertEqual(reply.model, "open")
        self.assertEqual(reply.text, "했어요: 메모장 열기")
        self.assertEqual(calls, ["메모장 열어줘"])

    def test_non_pc_message_continues_to_llm(self):
        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"message": {"content": "안녕하세요!"}}

        def handler(text):
            return None

        brain = self._brain(handler, lambda *a, **kw: _Resp())
        reply = brain.chat("안녕")
        self.assertEqual(reply.provider, "ollama")
        self.assertEqual(reply.text, "안녕하세요!")

    def test_handler_exception_is_handled_as_notice(self):
        def handler(text):
            raise RuntimeError("boom")

        brain = self._brain(handler, lambda *a, **kw: None)
        reply = brain.chat("화면 보여줘")
        self.assertEqual(reply.provider, "skydive")
        self.assertEqual(reply.model, "error")
        self.assertIn("PC 제어 처리 중 문제가 생겼어요", reply.text)


if __name__ == "__main__":
    unittest.main()
