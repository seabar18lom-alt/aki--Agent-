"""aki-agent v1.19.4 테스트 — 유튜브 검색·바로 재생(youtube.search_and_play) · 복합 명령 가로채기/JSON 비노출 ·
시작 시 디코 대리 모드 자동 재개 · 한국어 가드·screen.look 오탐 완화.

1. 버전/문서/체인지로그/README/PWA 계약(1.19.4)
2. youtube_tools: 검색 URL·최신 정렬 sp·ytInitialData 파싱·정규식 폴백·비정상 videoId 차단·검색 페이지 폴백·보안 경계·디코 차단
3. skydive: 복합 명령 None 통과·단발 열기 유지·깨끗한 한국어 한 문장(JSON/기술 로그 비노출)
4. tray_app: 시작 시 디코 대리 모드 자동 재개(enabled·비활성·장치 없음·예외·Qt 오프스크린 시그널 배선)
5. 한국어 가드(재요청 role=user·도구 재호출 금지·원문 유지·기술 토큰 오탐 방지) & screen.look 잡담 금지 설명 보강
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

PKG_ROOT = Path(__file__).resolve().parent.parent


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _web(name: str) -> str:
    return (PKG_ROOT / "web" / name).read_text(encoding="utf-8")


def _raw_config(**overrides) -> dict:
    ex = _example()
    ex["skydive"] = {"enabled": False}
    for key, val in overrides.items():
        if isinstance(val, dict) and isinstance(ex.get(key), dict):
            ex[key] = {**ex[key], **val}
        else:
            ex[key] = val
    return ex


# ---------------------------------------------------------------------------
# 1. 버전 계약
# ---------------------------------------------------------------------------
class TestV1194Contract(unittest.TestCase):
    def test_version_example_changelog_readme_web_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.19.4")
        example = _example()
        self.assertEqual(example["version"], "1.19.4")
        self.assertIs(example["tools"]["youtube_enabled"], True)
        self.assertIn("youtube.search_and_play", example["tools"]["note"])

        changelog = (PKG_ROOT / "CHANGELOG_v1.19.4.md").read_text(encoding="utf-8")
        for token in ("youtube.search_and_play", "device_missing", "한국어 가드", "screen.look", "복합 명령"):
            self.assertIn(token, changelog, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.19.4", readme)
        self.assertIn("v1.19.4 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.19.4.md", readme)
        self.assertIn("youtube.search_and_play", readme)

        index = _web("index.html")
        self.assertIn("aki-agent v1.19.4", index)
        self.assertIn(">v1.19.4<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads(_web(name))
            self.assertIn("v1.19.4", manifest["description"])
        sw = _web("sw.js")
        self.assertIn("pc-remote-v1194", sw)
        self.assertNotIn("pc-remote-v1193", sw)


# ---------------------------------------------------------------------------
# 2. youtube_tools
# ---------------------------------------------------------------------------
class TestYoutubeTools(unittest.TestCase):
    def test_build_search_url_and_latest_sort_sp(self) -> None:
        from aki_agent.youtube_tools import build_search_url, normalize_sort_sp

        base = build_search_url("페이커 최신 영상")
        self.assertTrue(base.startswith("https://www.youtube.com/results?search_query="))
        self.assertIn("%ED%8E%98%EC%9D%B4%EC%BB%A4", base)
        self.assertNotIn("sp=", base)

        latest = build_search_url("페이커", latest=True)
        self.assertIn("&sp=CAI%3D", latest)
        # 계획서 표기의 이중 인코딩 값도 같은 날짜순 정렬로 정규화
        self.assertEqual(normalize_sort_sp("CAI%253D"), "CAI%3D")
        self.assertEqual(normalize_sort_sp("CAI%3D"), "CAI%3D")
        self.assertEqual(normalize_sort_sp(""), "")

        with self.assertRaises(ValueError):
            build_search_url("   ")

    def test_extract_yt_initial_data_and_order(self) -> None:
        from aki_agent.youtube_tools import extract_search_results

        data = {
            "contents": {
                "twoColumnSearchResultsRenderer": {
                    "primaryContents": {
                        "sectionListRenderer": {
                            "contents": [
                                {
                                    "itemSectionRenderer": {
                                        "contents": [
                                            {"videoRenderer": {
                                                "videoId": "dQw4w9WgXcQ",
                                                "title": {"runs": [{"text": "첫 번째 영상"}]},
                                                "ownerText": {"runs": [{"text": "T1 Faker"}]},
                                                "publishedTimeText": {"simpleText": "20시간 전"},
                                                "lengthText": {"simpleText": "12:34"},
                                            }},
                                            {"videoRenderer": {
                                                "videoId": "BAD_ID",
                                                "title": {"runs": [{"text": "잘못된 ID"}]},
                                            }},
                                            {"videoRenderer": {
                                                "videoId": "aaaaaaaaaaa",
                                                "title": {"simpleText": "두 번째 영상"},
                                                "publishedTimeText": {"simpleText": "3일 전"},
                                            }},
                                            {"videoRenderer": {
                                                "videoId": "dQw4w9WgXcQ",
                                                "title": {"runs": [{"text": "중복 영상"}]},
                                            }},
                                            {"adSlotRenderer": {"videoId": "ZZZZZZZZZZZ"}},
                                            {"videoRenderer": {
                                                "videoId": "bbb-bbb_bbb",
                                                "title": {"runs": [{"text": "세 번째 영상"}]},
                                            }},
                                        ]
                                    }
                                }
                            ]
                        }
                    }
                }
            }
        }
        html = "var ytInitialData = " + json.dumps(data, ensure_ascii=False) + ";\n</script>"
        results = extract_search_results(html)
        self.assertEqual([r["video_id"] for r in results], ["dQw4w9WgXcQ", "aaaaaaaaaaa", "bbb-bbb_bbb"])
        self.assertEqual(results[0]["title"], "첫 번째 영상")
        self.assertEqual(results[0]["channel"], "T1 Faker")
        self.assertEqual(results[0]["published"], "20시간 전")
        self.assertEqual(results[0]["length"], "12:34")
        self.assertEqual(results[1]["title"], "두 번째 영상")  # simpleText 제목 지원
        self.assertEqual(results[1]["published"], "3일 전")

    def test_extract_regex_fallback_when_no_initial_data(self) -> None:
        from aki_agent.youtube_tools import extract_search_results

        html = (
            '<html><body>rendered page "videoId":"9bZkp7q19f0" and '
            '"videoId":"not-valid" and "videoId":"9bZkp7q19f0" and "videoId":"kJQP7kiw5Fk"</body></html>'
        )
        results = extract_search_results(html)
        self.assertEqual([r["video_id"] for r in results], ["9bZkp7q19f0", "kJQP7kiw5Fk"])
        self.assertEqual(results[0]["title"], "")
        self.assertEqual(extract_search_results(""), [])

    def test_extract_skips_broken_initial_data_and_uses_regex(self) -> None:
        from aki_agent.youtube_tools import extract_search_results

        html = 'var ytInitialData = {broken json;; "videoId":"dQw4w9WgXcQ"'
        self.assertEqual([r["video_id"] for r in extract_search_results(html)], ["dQw4w9WgXcQ"])

    def test_video_id_validation_blocks_arbitrary_urls(self) -> None:
        from aki_agent.youtube_tools import YouTubeToolError, build_watch_url, validate_video_id

        self.assertEqual(build_watch_url("dQw4w9WgXcQ"), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        for bad in (
            "",
            "short",
            "too_long_video",
            "https://evil.com/x",
            "dQw4w9WgXcQ&autoplay=1",
            "dQw4w9WgXcQ\njavascript:alert(1)",
            "../dQw4w9WgXcQ",
            None,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(YouTubeToolError):
                    validate_video_id(bad)
                with self.assertRaises(YouTubeToolError):
                    build_watch_url(bad)

    def test_search_and_play_opens_only_watch_url(self) -> None:
        from aki_agent.youtube_tools import search_and_play

        data = {
            "videoRenderer": {
                "videoId": "dQw4w9WgXcQ",
                "title": {"runs": [{"text": "페이커 최신 영상 제목"}]},
                "ownerText": {"runs": [{"text": "T1"}]},
                "publishedTimeText": {"simpleText": "20시간 전"},
            }
        }
        html = "var ytInitialData = " + json.dumps(data, ensure_ascii=False) + ";"
        fetched: list[str] = []
        opened: list[str] = []

        def fetcher(url, timeout=12.0):
            fetched.append(url)
            return html

        out = search_and_play("페이커", latest=True, opener=lambda url: opened.append(url) or True, fetcher=fetcher)
        self.assertTrue(out["ok"])
        self.assertTrue(out["opened"])
        self.assertFalse(out["fallback"])
        self.assertEqual(out["video_id"], "dQw4w9WgXcQ")
        self.assertEqual(out["title"], "페이커 최신 영상 제목")
        self.assertEqual(out["url"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(opened, ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"])
        self.assertEqual(len(fetched), 1)
        self.assertIn("&sp=CAI%3D", fetched[0])
        self.assertIn("페이커 최신 영상 제목", out["message"])
        self.assertEqual([c["video_id"] for c in out["candidates"]], ["dQw4w9WgXcQ"])

    def test_search_and_play_falls_back_to_search_page(self) -> None:
        from aki_agent.youtube_tools import search_and_play

        opened: list[str] = []
        out = search_and_play("페이커", opener=lambda url: opened.append(url) or True, fetcher=lambda url, timeout=12.0: "<html>no videos</html>")
        self.assertTrue(out["ok"])
        self.assertTrue(out["fallback"])
        self.assertEqual(out["video_id"], "")
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith("https://www.youtube.com/results?search_query="))
        self.assertIn("검색 페이지", out["message"])

        # 네트워크 예외 → 검색 페이지 폴백(크래시 없음)
        opened.clear()

        def boom(url, timeout=12.0):
            raise TimeoutError("network down")

        out2 = search_and_play("페이커", opener=lambda url: opened.append(url) or True, fetcher=boom)
        self.assertTrue(out2["fallback"])
        self.assertEqual(out2["url"], opened[0])
        self.assertIn("TimeoutError", out2["fetch_error"])
        self.assertNotIn("watch?v=", opened[0])

    def test_search_and_play_opener_failure_is_reported_without_crash(self) -> None:
        from aki_agent.youtube_tools import search_and_play

        data = {"videoRenderer": {"videoId": "dQw4w9WgXcQ", "title": {"runs": [{"text": "제목"}]}}}
        html = "var ytInitialData = " + json.dumps(data) + ";"

        def bad_opener(url):
            raise RuntimeError("no browser")

        out = search_and_play("페이커", opener=bad_opener, fetcher=lambda url, timeout=12.0: html)
        self.assertFalse(out["ok"])
        self.assertTrue(out["opened"] is False)
        self.assertEqual(out["video_id"], "dQw4w9WgXcQ")
        self.assertIn("브라우저를 열지 못했어요", out["message"])

        out2 = search_and_play("페이커", opener=lambda url: False, fetcher=lambda url, timeout=12.0: html)
        self.assertFalse(out2["ok"])
        self.assertIn("watch?v=dQw4w9WgXcQ", out2["message"])

    def test_tool_registration_and_schema(self) -> None:
        from aki_agent.tool_loop import build_assistant_tool_registry
        from aki_agent.tool_registry import RISK_READ_ONLY

        with tempfile.TemporaryDirectory() as td:
            reg = build_assistant_tool_registry(_raw_config(), base_dir=td)
        self.assertIn("youtube.search_and_play", reg.names())
        spec = reg.get("youtube.search_and_play")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.risk_level, RISK_READ_ONLY)
        self.assertFalse(spec.requires_approval)
        self.assertIn("query", spec.parameters["properties"])
        self.assertIn("latest", spec.parameters["properties"])
        self.assertEqual(spec.parameters["required"], ["query"])
        self.assertIn("유튜브", spec.description)
        self.assertIn("browser.open", spec.description)
        self.assertIn("Do NOT use browser.open", spec.description)
        self.assertIn("최신", spec.description)
        self.assertTrue(reg.policy.evaluate(spec).allowed)

        with tempfile.TemporaryDirectory() as td:
            reg_off = build_assistant_tool_registry(_raw_config(tools={"youtube_enabled": False}), base_dir=td)
        self.assertNotIn("youtube.search_and_play", reg_off.names())
        self.assertIn("time.now", reg_off.names())

    def test_registered_handler_uses_injected_opener_and_fetcher(self) -> None:
        from aki_agent.tool_registry import ToolRegistry
        from aki_agent.youtube_tools import YOUTUBE_SEARCH_TOOL_NAME, register_youtube_tools

        data = {"videoRenderer": {"videoId": "dQw4w9WgXcQ", "title": {"runs": [{"text": "영상"}]}}}
        html = "var ytInitialData = " + json.dumps(data) + ";"
        opened: list[str] = []
        reg = ToolRegistry()
        register_youtube_tools(reg, opener=lambda url: opened.append(url) or True, fetcher=lambda url, timeout=12.0: html)
        res = reg.invoke(YOUTUBE_SEARCH_TOOL_NAME, {"query": "페이커", "latest": "true"})
        self.assertTrue(res.ok)
        self.assertEqual(opened, ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"])
        self.assertTrue(res.output["latest"])

        bad = reg.invoke(YOUTUBE_SEARCH_TOOL_NAME, {"query": "  "})
        self.assertFalse(bad.ok)

    def test_discord_proxy_sandbox_hard_blocks_youtube_tools(self) -> None:
        from aki_agent import discord_proxy as dp
        from aki_agent.tool_registry import ToolRegistry

        self.assertIn("youtube.", dp.HARD_BLOCKED_TOOL_PREFIXES)
        self.assertIn("youtube.search_and_play", dp.HARD_BLOCKED_TOOL_NAMES)
        self.assertNotIn("youtube.search_and_play", dp.SANDBOX_SAFE_TOOLS)
        self.assertTrue(dp.is_tool_blocked_in_discord_proxy("youtube.search_and_play"))
        self.assertFalse(dp.is_tool_allowed_in_discord_proxy("youtube.search_and_play"))
        self.assertTrue(dp.discord_proxy_block_reason("youtube.search_and_play").strip())

        called: list[str] = []
        reg = ToolRegistry()
        reg.register(name="time.now", handler=lambda **_: {"now": "12:00"}, description="시각")
        reg.register(
            name="youtube.search_and_play",
            handler=lambda **_: called.append("youtube") or {"ok": True},
            description="유튜브",
        )
        schemas = dp.filter_tool_schemas_for_discord_proxy(reg.tool_schemas())
        self.assertEqual([s["function"]["name"] for s in schemas], ["time.now"])
        blocked: list[str] = []
        sandbox = dp.SandboxedToolRegistry(reg, on_block=lambda name, _reason: blocked.append(name))
        res = sandbox.invoke("youtube.search_and_play", {"query": "페이커"})
        self.assertFalse(res.ok)
        self.assertEqual(res.status, "blocked")
        self.assertEqual(called, [])
        self.assertEqual(blocked, ["youtube.search_and_play"])

        # 엔진 경유(handle_tool_call)도 차단
        engine = dp.DiscordProxyEngine(dp.DiscordProxyConfig(enabled=True))
        out = engine.handle_tool_call("youtube.search_and_play")
        self.assertFalse(out["ok"])
        self.assertTrue(out["blocked"])


# ---------------------------------------------------------------------------
# 3. skydive 복합 명령·기술 로그 비노출
# ---------------------------------------------------------------------------
class TestSkydiveCompoundAndCleanReply(unittest.TestCase):
    def test_compound_commands_are_not_intercepted(self) -> None:
        from aki_agent.skydive import detect_pc_intent

        for text in (
            "유튜브 켜 가지고 페이커 최신 영상 틀어 줘",
            "유튜브 켜서 페이커 검색",
            "유튜브 켜서 페이커 검색해줘",
            "크롬 열고 날씨 찾아줘",
            "크롬 열고 날씨 검색해줘",
            "유튜브 열어서 보여줘",
            "유튜브 켜놓고 최신 영상 틀어줘",
        ):
            self.assertIsNone(detect_pc_intent(text), msg=text)

    def test_simple_open_and_search_still_work(self) -> None:
        from aki_agent.skydive import detect_pc_intent

        i = detect_pc_intent("유튜브 열어줘")
        self.assertEqual((i.kind, i.arg), ("open", "https://www.youtube.com"))
        i2 = detect_pc_intent("메모장 켜줘")
        self.assertEqual((i2.kind, i2.arg), ("open", "notepad"))
        i3 = detect_pc_intent("크롬 열어줘")
        self.assertEqual((i3.kind, i3.arg), ("open", "chrome"))
        i4 = detect_pc_intent("https://www.naver.com 열어줘")
        self.assertEqual((i4.kind, i4.arg), ("open", "https://www.naver.com"))
        i5 = detect_pc_intent("PC에서 강아지 검색해줘")
        self.assertEqual((i5.kind, i5.arg), ("search", "강아지"))
        i6 = detect_pc_intent("크롬에서 오늘 날씨 검색해줘")
        self.assertEqual((i6.kind, i6.arg), ("search", "오늘 날씨"))

    def test_format_control_success_ko(self) -> None:
        from aki_agent.skydive import format_control_success_ko

        self.assertEqual(
            format_control_success_ko({"op": "open_via_run", "target": "https://www.youtube.com"}, "유튜브 열기"),
            "유튜브를 열었어요.",
        )
        self.assertEqual(
            format_control_success_ko({"op": "open_via_run", "target": "notepad"}, "메모장 열기"),
            "메모장을 열었어요.",
        )
        self.assertEqual(
            format_control_success_ko({"op": "open_via_run", "target": "https://www.naver.com"}, "https://www.naver.com 열기"),
            "https://www.naver.com 페이지를 열었어요.",
        )
        self.assertEqual(
            format_control_success_ko({"op": "search", "query": "강아지"}, "'강아지' 검색"),
            "'강아지'를 검색했어요.",
        )
        self.assertEqual(
            format_control_success_ko({"op": "type", "text": "안녕"}, "텍스트 입력"),
            "'안녕'을 입력했어요.",
        )
        self.assertEqual(
            format_control_success_ko({"op": "click", "x": 375, "y": 250}, "(375, 250) 클릭"),
            "(375, 250) 위치를 클릭했어요.",
        )

    def test_bridge_success_reply_has_no_raw_json_or_tech_logs(self) -> None:
        from aki_agent.skydive import SkydiveBridge, SkydiveConfig

        raw_meta = json.dumps(
            {"focus": {"monitor": 1, "process": "explorer.exe", "title": "실행"}, "input_sent": True},
            ensure_ascii=False,
        )

        class _Res:
            def __init__(self, text="", images=None):
                self._text = text
                self.is_error = False
                self.saved_images = list(images or [])

            def text(self):
                return self._text

        class _Client:
            def __init__(self):
                self.calls = 0

            def open_via_run(self, target, on_stage=None):
                self.calls += 1
                self.target = target
                return [
                    _Res(raw_meta),
                    _Res("Monitor 1: input sent."),
                    _Res("Monitor 1: input sent.", images=["outputs/skydive/run_001.jpg"]),
                ]

        client = _Client()
        with tempfile.TemporaryDirectory() as td:
            bridge = SkydiveBridge(SkydiveConfig(approval_mode="direct"), base_dir=td, client=client)
            resp = bridge.handle_text("유튜브 열어줘")
        self.assertTrue(resp.ok)
        self.assertEqual(client.target, "https://www.youtube.com")
        self.assertIn("유튜브를 열었어요.", resp.text)
        self.assertIn("결과 화면 저장: outputs/skydive/run_001.jpg", resp.text)
        self.assertNotIn("{", resp.text)
        self.assertNotIn("focus", resp.text)
        self.assertNotIn("input_sent", resp.text)
        self.assertNotIn("Monitor 1", resp.text)

    def test_compound_command_reaches_llm_tool_loop_not_skydive(self) -> None:
        from aki_agent.skydive import build_skydive_handler
        from aki_agent.brain import Brain, DailyCostTracker, LocalMemory

        calls: list[str] = []

        def handler(text):
            calls.append(text)
            return None

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            brain = Brain(
                {"ollama_host": "http://127.0.0.1:11434"},
                {},
                LocalMemory(root / "memory"),
                DailyCostTracker(root / "usage.json", 0.0),
                http_post=lambda *a, **k: (_ for _ in ()).throw(AssertionError("LLM called")),
                skydive_handler=handler,
                instant_router=False,
            )
            # 스카이다이브 핸들러(실제 bridge)도 이 문장은 None이어야 한다
            real = build_skydive_handler({"skydive": {"enabled": True, "approval_mode": "direct"}})
            self.assertIsNotNone(real)
            self.assertIsNone(real("유튜브 켜 가지고 페이커 최신 영상 틀어 줘"))
            # brain._try_skydive: handler가 None이면 일반 경로로 넘어간다
            self.assertIsNone(brain._try_skydive("유튜브 켜 가지고 페이커 최신 영상 틀어 줘"))
            self.assertEqual(calls, ["유튜브 켜 가지고 페이커 최신 영상 틀어 줘"])


# ---------------------------------------------------------------------------
# 4. tray_app 시작 시 디코 대리 모드 자동 재개
# ---------------------------------------------------------------------------
_VB_DEVICES = {
    "inputs": [
        {"name": "Playback Mix (2- Razer Seiren V3 Chroma)"},
        {"name": "CABLE Output (VB-Audio Virtual Cable)"},
    ],
    "outputs": [{"name": "스피커 (VB-Audio Virtual Cable)"}],
    "error": "",
}
_NO_VB_DEVICES = {
    "inputs": [{"name": "마이크 (Realtek(R) Audio)"}],
    "outputs": [{"name": "스피커 (Realtek(R) Audio)"}],
    "error": "",
}


class _FakeProxyController:
    """TrayController의 디코 대리 모드 부분만 흉내 내는 최소 컨트롤러."""

    def __init__(self, *, enabled: bool, devices: dict | None = None, refresh_exc: Exception | None = None):
        self.cfg = SimpleNamespace(raw={"discord_proxy": {"enabled": enabled, "listen_device": "", "speak_device": ""}})
        self._devices = devices if devices is not None else _VB_DEVICES
        self._refresh_exc = refresh_exc
        self.cache: dict = {"inputs": [], "outputs": [], "error": ""}
        self.refresh_calls = 0
        self._engine = None

    def refresh_discord_devices(self):
        self.refresh_calls += 1
        if self._refresh_exc is not None:
            raise self._refresh_exc
        self.cache = dict(self._devices)
        return dict(self.cache)

    def discord_proxy_engine(self):
        from aki_agent.discord_proxy import DiscordProxyConfig, DiscordProxyEngine, probe_vb_cable_devices

        if self._engine is None:
            pcfg = DiscordProxyConfig.from_agent(self.cfg)

            def _probe():
                return probe_vb_cable_devices(devices=self.cache)

            self._engine = DiscordProxyEngine(pcfg, device_probe=_probe)
        return self._engine


class TestDiscordAutoResumeOnStartup(unittest.TestCase):
    def test_enabled_with_vb_cable_refreshes_probes_and_starts_listener(self) -> None:
        from aki_agent.tray_app import resume_discord_proxy_on_startup

        controller = _FakeProxyController(enabled=True)
        started: list[str] = []
        result = resume_discord_proxy_on_startup(controller, lambda: started.append("start"))
        self.assertTrue(result["enabled"])
        self.assertTrue(result["refreshed"])
        self.assertTrue(result["started"])
        self.assertEqual(result["state"], "listening")
        self.assertTrue(result["vb_cable_present"])
        self.assertEqual(controller.refresh_calls, 1)
        self.assertEqual(started, ["start"])
        status = controller.discord_proxy_engine().status()
        self.assertEqual(status["state"], "listening")
        self.assertFalse(status["device_missing"])

    def test_disabled_does_nothing(self) -> None:
        from aki_agent.tray_app import resume_discord_proxy_on_startup

        controller = _FakeProxyController(enabled=False)
        started: list[str] = []
        result = resume_discord_proxy_on_startup(controller, lambda: started.append("start"))
        self.assertFalse(result["enabled"])
        self.assertFalse(result["started"])
        self.assertEqual(result["reason"], "disabled")
        self.assertEqual(controller.refresh_calls, 0)
        self.assertEqual(started, [])
        self.assertEqual(controller.discord_proxy_engine().state, "off")

    def test_missing_vb_cable_falls_back_to_device_missing(self) -> None:
        from aki_agent.tray_app import resume_discord_proxy_on_startup

        controller = _FakeProxyController(enabled=True, devices=_NO_VB_DEVICES)
        started: list[str] = []
        result = resume_discord_proxy_on_startup(controller, lambda: started.append("start"))
        self.assertTrue(result["enabled"])
        self.assertTrue(result["refreshed"])
        self.assertFalse(result["started"])
        self.assertEqual(result["state"], "device_missing")
        self.assertEqual(result["reason"], "device_missing")
        self.assertFalse(result["vb_cable_present"])
        self.assertEqual(started, [])
        self.assertEqual(controller.discord_proxy_engine().state, "device_missing")

    def test_device_enumeration_exception_is_safe(self) -> None:
        from aki_agent.tray_app import resume_discord_proxy_on_startup

        controller = _FakeProxyController(enabled=True, refresh_exc=RuntimeError("QtMultimedia unavailable"))
        started: list[str] = []
        result = resume_discord_proxy_on_startup(controller, lambda: started.append("start"))
        self.assertFalse(result["started"])
        self.assertFalse(result["refreshed"])
        self.assertEqual(result["state"], "device_missing")
        self.assertEqual(result["reason"], "device_missing")
        self.assertEqual(started, [])

    def test_probe_exception_is_safe(self) -> None:
        from aki_agent.tray_app import resume_discord_proxy_on_startup

        class _BoomController(_FakeProxyController):
            def discord_proxy_engine(self):
                raise RuntimeError("probe failed")

        controller = _BoomController(enabled=True)
        started: list[str] = []
        result = resume_discord_proxy_on_startup(controller, lambda: started.append("start"))
        self.assertFalse(result["started"])
        self.assertEqual(result["state"], "device_missing")
        self.assertIn("probe_error", result["reason"])
        self.assertEqual(started, [])

    def test_start_exception_is_safe(self) -> None:
        from aki_agent.tray_app import resume_discord_proxy_on_startup

        controller = _FakeProxyController(enabled=True)

        def boom():
            raise RuntimeError("listener failed")

        result = resume_discord_proxy_on_startup(controller, boom)
        self.assertFalse(result["started"])
        self.assertIn("start_error", result["reason"])
        self.assertEqual(result["state"], "listening")

    def test_startup_wiring_in_tray_source(self) -> None:
        src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        self.assertIn("discord_startup = Signal()", src)
        self.assertIn("bridge.discord_startup.connect", src)
        self.assertIn("resume_discord_proxy_on_startup(controller, _start_discord_proxy_runtime)", src)
        self.assertIn("bridge.discord_startup.emit()", src)
        self.assertIn("def resume_discord_proxy_on_startup(", src)

    def test_qt_offscreen_signal_runs_resume_on_main_thread(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtCore import QCoreApplication, QObject, Signal
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"PySide6 없음: {exc}")

        from aki_agent.tray_app import resume_discord_proxy_on_startup

        app = QCoreApplication.instance() or QCoreApplication([])

        class _Bridge(QObject):
            discord_startup = Signal()

        controller = _FakeProxyController(enabled=True)
        started: list[str] = []
        bridge = _Bridge()
        results: list[dict] = []
        bridge.discord_startup.connect(
            lambda: results.append(resume_discord_proxy_on_startup(controller, lambda: started.append("start")))
        )
        bridge.discord_startup.emit()
        for _ in range(10):
            app.processEvents()
        self.assertEqual(started, ["start"])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["state"], "listening")

    def test_real_tray_controller_would_see_listening_state(self) -> None:
        """TrayController.discord_proxy_engine의 프로브 콜백이 갱신된 캐시를 읽는지 최소 재현."""
        from aki_agent.discord_proxy import DiscordProxyConfig, DiscordProxyEngine, probe_vb_cable_devices

        cache = {"inputs": [], "outputs": [], "error": ""}
        pcfg = DiscordProxyConfig(enabled=True)
        engine = DiscordProxyEngine(pcfg, device_probe=lambda: probe_vb_cable_devices(devices=cache))
        self.assertEqual(engine.state, "device_missing")  # HUD 열기 전(캐시 비어 있음)
        cache.update(_VB_DEVICES)  # refresh_discord_devices()가 캐시를 채운 뒤
        engine.probe_devices()  # resume_discord_proxy_on_startup의 probe 재실행
        self.assertEqual(engine.state, "listening")
        self.assertTrue(engine.status()["vb_cable_present"])


# ---------------------------------------------------------------------------
# 5. 한국어 가드 · screen.look 오탐 완화
# ---------------------------------------------------------------------------
class _ScriptedClient:
    provider = "scripted"
    model_name = "scripted-model"
    estimated_cost_usd = 0.0

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls: list[list[dict]] = []

    def complete(self, messages, tools):
        from aki_agent.tool_loop import ToolLoopClientError

        self.calls.append([dict(m) for m in messages])
        if not self.turns:
            raise AssertionError("예상보다 많은 LLM 호출")
        item = self.turns.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            from aki_agent.tool_loop import ToolTurn

            return ToolTurn(text=item)
        return item

    def assistant_message(self, turn):
        return {"role": "assistant", "content": turn.text}

    def tool_message(self, call, content):
        return {"role": "tool", "tool_call_id": call.call_id or call.name, "name": call.name, "content": content}


class TestKoreanGuardAndVisionPrompt(unittest.TestCase):
    def test_retry_uses_user_role_and_forbids_tool_recall(self) -> None:
        from aki_agent.tool_loop import (
            KOREAN_RETRY_INSTRUCTION,
            ToolTurn,
            run_tool_loop,
        )
        from aki_agent.tool_registry import RISK_READ_ONLY, ToolRegistry

        reg = ToolRegistry()
        reg.register(name="time.now", description="시각", risk_level=RISK_READ_ONLY, handler=lambda **_: {"k": "v"})
        client = _ScriptedClient(
            [
                "It seems there was an error while trying to execute the command.",
                "명령을 실행하지 못했어요. 다시 확인해 주세요.",
            ]
        )
        outcome = run_tool_loop([{"role": "user", "content": "확인해줘"}], reg, client)
        self.assertEqual(outcome.status, "final")
        self.assertEqual(len(client.calls), 2)
        retry_msg = client.calls[1][-1]
        self.assertEqual(retry_msg["role"], "user")
        self.assertIn(KOREAN_RETRY_INSTRUCTION, retry_msg["content"])
        self.assertIn("도구를 다시 부르지 말고", retry_msg["content"])
        self.assertIn("다시 확인해 주세요", outcome.text)

    def test_retry_tool_call_only_keeps_korean_mixed_original(self) -> None:
        from aki_agent.tool_loop import ToolCallRequest, ToolTurn, is_non_korean_response, run_tool_loop
        from aki_agent.tool_registry import RISK_READ_ONLY, ToolRegistry

        original = "확인할게요. Searching YouTube for the latest Faker video and playing it now."
        self.assertTrue(is_non_korean_response(original))  # 한국어가 거의 없는 혼합 응답이라 가드 대상
        reg = ToolRegistry()
        reg.register(name="time.now", description="시각", risk_level=RISK_READ_ONLY, handler=lambda **_: {"k": "v"})
        client = _ScriptedClient(
            [
                original,
                # 재요청에서 모델이 또 도구 호출만 돌려준 경우(빈 텍스트)
                ToolTurn(text="", tool_calls=[ToolCallRequest(name="time.now", arguments={}, call_id="c1")]),
            ]
        )
        outcome = run_tool_loop([{"role": "user", "content": "유튜브 틀어줘"}], reg, client)
        self.assertEqual(outcome.status, "final")
        self.assertEqual(outcome.text, original)  # 사과 문구 대신 원문 유지

        # 원문에 한국어가 전혀 없으면(진짜 비한국어) 기존처럼 안내 문구
        client2 = _ScriptedClient(
            [
                "It seems there was an error while trying to execute the command.",
                ToolTurn(text="", tool_calls=[ToolCallRequest(name="time.now", arguments={}, call_id="c2")]),
            ]
        )
        outcome2 = run_tool_loop([{"role": "user", "content": "확인해줘"}], reg, client2)
        from aki_agent.tool_loop import KOREAN_FALLBACK_NOTICE

        self.assertEqual(outcome2.text, KOREAN_FALLBACK_NOTICE)

    def test_technical_tokens_are_not_counted_as_non_korean(self) -> None:
        from aki_agent.tool_loop import count_korean_chars, is_non_korean_response

        text = (
            "유튜브를 열었어요. browser.extract 대신 youtube.search_and_play를 썼고 "
            "GEMINI_API_KEY는 필요 없어요. 화면 보기 screen.look도 쓰지 않았어요."
        )
        self.assertFalse(is_non_korean_response(text))
        self.assertGreaterEqual(count_korean_chars(text), 10)
        # 기존 비한국어 판정은 그대로
        self.assertTrue(is_non_korean_response("It seems there was an error while trying to execute the command."))
        self.assertTrue(is_non_korean_response("从提供的文件列表中，我找到了以下文件："))

    def test_brain_retry_messages_use_user_role(self) -> None:
        from aki_agent.brain import Brain, DailyCostTracker, LocalMemory
        from aki_agent.tool_loop import KOREAN_RETRY_INSTRUCTION

        calls = []

        class _Resp:
            def __init__(self, content):
                self._content = content

            def raise_for_status(self):
                return None

            def json(self):
                return {"message": {"content": self._content}}

        def fake_post(url, json=None, headers=None, timeout=None):  # noqa: A002
            calls.append(json)
            if len(calls) == 1:
                return _Resp("It seems there was an error while trying to execute the command.")
            return _Resp("다시 확인해 볼게요.")

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            brain = Brain(
                {"ollama_host": "http://127.0.0.1:11434", "ollama_model": "qwen2.5:7b"},
                {"identity": {"name_ko": "아키"}},
                LocalMemory(tmp / "memory"),
                DailyCostTracker(tmp / "usage.json", 0.5),
                http_post=fake_post,
                instant_router=False,
                tool_registry=None,
            )
            reply = brain.chat("바탕화면 확인해줘")
        self.assertEqual(len(calls), 2)
        last = calls[1]["messages"][-1]
        self.assertEqual(last["role"], "user")
        self.assertEqual(last["content"], KOREAN_RETRY_INSTRUCTION)
        self.assertIn("다시 확인해 볼게요", reply.text)

    def test_system_prompt_forbids_screen_look_for_chit_chat(self) -> None:
        from aki_agent.brain import build_system_prompt

        prompt = build_system_prompt({"identity": {"name_ko": "아키"}})
        self.assertIn("도구 사용 원칙", prompt)
        self.assertIn("잡담", prompt)
        self.assertIn("screen.look", prompt)
        self.assertIn("youtube.search_and_play", prompt)
        self.assertIn("비전 모델", prompt)

    def test_vision_tool_description_and_guidance_strengthened(self) -> None:
        from aki_agent.tool_loop import VISION_SCREEN_RULE_KO, build_tool_loop_guidance_ko
        from aki_agent.vision_tools import VISION_TOOL_DESCRIPTION_KO

        for text in (VISION_SCREEN_RULE_KO, VISION_TOOL_DESCRIPTION_KO):
            self.assertIn("screen.look", text)
            self.assertIn("잡담", text)
            self.assertIn("screen.look", text)
        self.assertIn("일반 잡담에서는 절대 호출하지 말고", VISION_TOOL_DESCRIPTION_KO)
        self.assertIn("비전 모델", VISION_SCREEN_RULE_KO)
        guidance = build_tool_loop_guidance_ko()
        self.assertIn("잡담", guidance)
        self.assertIn("screen.look", guidance)

    def test_vision_unavailable_result_carries_do_not_read_aloud_instruction(self) -> None:
        from aki_agent.vision_tools import VisionLookController

        controller = VisionLookController(
            {"brain": {"fallback_api": {"enabled": False}}, "vision": {"enabled": True}},
            capture_fn=lambda mon: (_ for _ in ()).throw(AssertionError("캡처하면 안 됨")),
        )
        out = controller.look("뭐가 보여?", None)
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], "vision_unavailable")
        self.assertIn("instruction", out)
        self.assertIn("그대로 읽지 말고", out["instruction"])


if __name__ == "__main__":
    unittest.main()
