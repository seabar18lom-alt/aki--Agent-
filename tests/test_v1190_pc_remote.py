"""aki-agent v1.19.5 테스트 — 📱 「PC 리모컨」 4탭 개편 + Agent Factory 블루프린트 주입.

1. 버전/문서/체인지로그/README/PWA/4탭 HTML 계약(1.19.0 · sw.js network-first · 터치 타깃 44px)
2. 블루프린트 로더·검증(파일 > blueprint_path > agent.json 파생 > 기본값 · 색/경로/탭/버튼판 화이트리스트)
3. Agent Factory 패키지 manifest에 remote_blueprint 주입
4. DeckController — 볼륨/미디어 가상 키 · 잠금/절전 confirm 2차 확인 · URL/앱 허용목록 · 버튼판 저장
5. HTTP 종단 — /api/blueprint · /api/system · /api/deck · /api/deck/action · /api/board
   (401 무인증 · CSRF 403 · 세션 토큰 호환 · /api/health 경량 유지)
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import requests

PKG_ROOT = Path(__file__).resolve().parent.parent
TEST_TOKEN = "v1190-test-token-0123456789abcdef"
TEST_PIN = "482910"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _web(name: str) -> str:
    return (PKG_ROOT / "web" / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. 버전/문서/웹 계약
# ---------------------------------------------------------------------------
class TestV1190Contract(unittest.TestCase):
    def test_version_example_changelog_readme_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.19.5")
        example = _example()
        self.assertEqual(example["version"], "1.19.5")
        self.assertEqual(example["remote_api"]["blueprint_path"], "")
        self.assertIs(example["remote_api"]["deck_allow_power"], True)
        self.assertIn("v1.19.0", example["remote_api"]["note"])

        changelog = PKG_ROOT / "CHANGELOG_v1.19.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "PC 리모컨",
            "pc_deck",
            "remote_blueprint",
            "DeckController",
            "RemoteBlueprint",
            "confirm: true",
            "network-first",
            "44px",
            "/api/blueprint",
            "/api/system",
            "/api/deck/action",
            "/api/board",
            "remote_deck_board.json",
            "Agent Factory",
            "한계",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.19.5", readme)
        self.assertIn("v1.19.5 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.19.0.md", readme)
        for token in ("PC 데크", "pc_deck", "remote_blueprint", "/api/blueprint", "network-first", "44px"):
            self.assertIn(token, readme, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.pc_deck", spec_text)
        self.assertIn("aki_agent.remote_blueprint", spec_text)

    def test_web_ui_is_pc_remote_4_tabs(self) -> None:
        html = _web("index.html")
        js = _web("app.js")
        css = _web("styles.css")
        sw = _web("sw.js")

        # 앱 정체성 전환
        self.assertIn("<title>PC 리모컨", html)
        self.assertIn(">PC 리모컨<", html)
        self.assertNotIn("아키 나전칠기 리모컨", html)
        self.assertNotIn("아키 리모컨", html)

        # 4탭 버튼 + 4개 뷰 페인
        for tab_id in ("tabDeckBtn", "tabAgentBtn", "tabApprovalsBtn", "tabSettingsBtn"):
            self.assertIn(f'id="{tab_id}"', html, tab_id)
        for view_id in ("deckView", "agentView", "approvalsView", "settingsView"):
            self.assertIn(f'id="{view_id}"', html, view_id)
        self.assertIn('data-view="deck"', html)
        self.assertIn('data-view="agent"', html)
        self.assertIn('data-view="approvals"', html)
        self.assertIn('data-view="settings"', html)

        # PC 데크 요소: 시스템 게이지(디스크 포함)·볼륨/미디어·전원·버튼판
        for cid in (
            "cardStatus",
            "valDisk",
            "barDisk",
            "cardMedia",
            "btnVolDown",
            "btnMute",
            "btnVolUp",
            "btnMediaPrev",
            "btnMediaPlayPause",
            "btnMediaNext",
            "btnMediaStop",
            "cardBoard",
            "boardGrid",
            "cardPower",
            "btnLockPc",
            "btnSleepPc",
            "confirmModal",
        ):
            self.assertIn(f'id="{cid}"', html, cid)

        # 에이전트 탭: 캡처(실시간 토글), 채팅 취소 버튼
        for cid in ("cardCapture", "btnCapture", "btnAskScreen", "captureLiveToggle", "cardCommand", "chatLog", "cancelChatBtn", "sendChatBtn"):
            self.assertIn(f'id="{cid}"', html, cid)

        # 승인 탭: 승인 목록·결과 로그·긴급 정지
        for cid in ("cardApprovals", "approvalsList", "approvalResults", "cardEmergencyStop", "btnEmergencyStop"):
            self.assertIn(f'id="{cid}"', html, cid)

        # 설정 탭: 인증·모델 전환·버튼판 편집
        for cid in ("authCard", "tokenInput", "pinInput", "cardQuickToggles", "btnModel7b", "btnModel14b", "cardBoardEditor", "boardEditorList", "boardSaveBtn"):
            self.assertIn(f'id="{cid}"', html, cid)

        # 에이전트 이름·강조색은 블루프린트로 주입(하드코딩 표시 대신 기본값+덮어쓰기)
        self.assertIn("/api/blueprint", js)
        self.assertIn("applyBlueprint", js)
        self.assertIn("AbortController", js)
        self.assertIn("/api/chat/cancel", js)
        self.assertIn("localStorage", js)
        self.assertIn("history.pushState", js)
        self.assertIn("popstate", js)
        self.assertIn("aki_remote_token_v1", js)

        # sw.js network-first 계약
        self.assertIn("pc-remote-v1195", sw)
        self.assertIn("network-first", sw)
        self.assertLess(sw.index("fetch(request)"), sw.index("caches.match(request)"))
        self.assertIn("/api/", sw)
        self.assertNotIn("cached || networkFetch", sw)

        # 터치 타깃 44px+ · 나전 팔레트 유지 · 성인/NSFW 금지
        self.assertIn("min-height: 44px", css)
        for color in ("#5CE1E6", "#B692F6", "#7EE7C8", "#F4A8C7"):
            self.assertIn(color, css)
        for banned in ("nsfw", "adult_mode", "성인 모드", "성인 터치"):
            self.assertNotIn(banned, html.lower())
            self.assertNotIn(banned, css.lower())

    def test_manifest_renamed(self) -> None:
        for name in ("manifest.json", "manifest.webmanifest"):
            m = json.loads(_web(name))
            self.assertEqual(m["name"], "PC 리모컨")
            self.assertEqual(m["short_name"], "PC 리모컨")
            self.assertIn("1.19.5", m["description"])
            self.assertIn("/aki-avatar.png", [ic["src"] for ic in m["icons"]])


# ---------------------------------------------------------------------------
# 2. 블루프린트 로더·검증
# ---------------------------------------------------------------------------
class TestV1190RemoteBlueprint(unittest.TestCase):
    def test_default_blueprint_is_aki_with_4_tabs(self) -> None:
        from aki_agent.remote_blueprint import load_remote_blueprint

        with tempfile.TemporaryDirectory() as tmp:
            bp, source = load_remote_blueprint(tmp)
            self.assertEqual(source, "default")
            self.assertEqual(bp.agent_name, "아키")
            self.assertEqual(bp.agent_accent, "#5CE1E6")
            self.assertEqual(bp.agent_avatar, "/aki-avatar.png")
            self.assertEqual(bp.agent_endpoint, "/api/chat")
            self.assertEqual(bp.tabs, ["deck", "agent", "approvals", "settings"])
            manifest = bp.manifest(source=source)
            self.assertTrue(manifest["ok"])
            ids = [t["id"] for t in manifest["tabs"]]
            self.assertEqual(ids, ["deck", "agent", "approvals", "settings"])
            labels = {t["id"]: t["label"] for t in manifest["tabs"]}
            self.assertEqual(labels["deck"], "PC 데크")
            self.assertEqual(labels["agent"], "아키")
            self.assertEqual(labels["approvals"], "승인")
            self.assertEqual(labels["settings"], "설정")
            self.assertGreaterEqual(len(manifest["deck"]["default_board"]), 1)

    def test_blueprint_file_injection_and_sanitization(self) -> None:
        from aki_agent.remote_blueprint import load_remote_blueprint

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config"
            cfg_dir.mkdir(parents=True)
            payload = {
                "blueprint_id": "factory-luna",
                "app_name": "주방 리모컨",
                "agent": {
                    "name": "루나",
                    "avatar": "/aki-avatar.png",
                    "accent": "#22d3ee",
                    "accent2": "not-a-color",
                    "endpoint": "/api/chat",
                    "greeting": "안녕! 루나야.",
                },
                "tabs": ["deck", "agent", "unknown-tab", "approvals", "settings", "agent"],
                "features": {"deck_power": False, "live_capture": False},
                "deck": {
                    "default_board": [
                        {"label": "유튜브", "icon": "▶️", "kind": "url", "target": "https://www.youtube.com"},
                        {"label": "위험", "kind": "url", "target": "javascript:alert(1)"},
                        {"label": "메모장", "icon": "📝", "kind": "app", "target": "notepad"},
                    ]
                },
            }
            (cfg_dir / "remote_blueprint.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            bp, source = load_remote_blueprint(tmp)
            self.assertEqual(source, "file:remote_blueprint.json")
            self.assertEqual(bp.app_name, "주방 리모컨")
            self.assertEqual(bp.agent_name, "루나")
            self.assertEqual(bp.agent_accent, "#22D3EE")  # 대문자 정규화
            self.assertEqual(bp.agent_accent2, "#B692F6")  # 잘못된 색 → 기본값
            self.assertEqual(bp.tabs, ["deck", "agent", "approvals", "settings"])  # 중복·미지 탭 제거
            self.assertFalse(bp.deck_power_enabled)
            self.assertFalse(bp.live_capture_enabled)
            board = bp.default_board
            self.assertEqual([b["label"] for b in board], ["유튜브", "메모장"])  # javascript: URL 제거
            manifest = bp.manifest(source=source)
            self.assertEqual({t["id"]: t["label"] for t in manifest["tabs"]}["agent"], "루나")
            self.assertFalse(manifest["features"]["deck_power"])

    def test_blueprint_path_override_and_agent_config_derivation(self) -> None:
        from aki_agent.remote_blueprint import load_remote_blueprint

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "config"
            cfg_dir.mkdir(parents=True)
            # 3순위: config/agent.json의 이름·HUD 테마에서 파생(Agent Factory 패키지 구조)
            agent_cfg = {
                "agent_name": "루나",
                "hud": {"theme": "midnight_cyan", "avatar_path": "assets/aki_mini_avatar.png"},
            }
            (cfg_dir / "agent.json").write_text(json.dumps(agent_cfg, ensure_ascii=False), encoding="utf-8")
            bp, source = load_remote_blueprint(tmp)
            self.assertEqual(source, "agent-config")
            self.assertEqual(bp.agent_name, "루나")
            self.assertEqual(bp.agent_accent, "#22D3EE")
            self.assertEqual(bp.agent_avatar, "/aki-avatar.png")
            self.assertIn("루나", bp.agent_greeting)

            # 1순위: remote_api.blueprint_path
            alt = Path(tmp) / "config" / "custom-bp.json"
            alt.write_text(json.dumps({"agent": {"name": "별이", "accent": "#F4C27A"}}, ensure_ascii=False), encoding="utf-8")
            bp2, source2 = load_remote_blueprint(tmp, api_cfg={"blueprint_path": "config/custom-bp.json"})
            self.assertEqual(source2, "file:custom-bp.json")
            self.assertEqual(bp2.agent_name, "별이")
            self.assertEqual(bp2.agent_accent, "#F4C27A")

    def test_unknown_theme_and_hostile_values_fall_back_safely(self) -> None:
        from aki_agent.remote_blueprint import RemoteBlueprint, sanitize_avatar, sanitize_endpoint

        self.assertEqual(sanitize_avatar("https://evil.example/x.png"), "/aki-avatar.png")
        self.assertEqual(sanitize_avatar("/../secret.png"), "/aki-avatar.png")
        self.assertEqual(sanitize_avatar("//evil.example/x.png"), "/aki-avatar.png")
        self.assertEqual(sanitize_avatar("/aki-avatar.png"), "/aki-avatar.png")
        self.assertEqual(sanitize_endpoint("https://evil.example/chat"), "/api/chat")
        self.assertEqual(sanitize_endpoint("//evil.example/chat"), "/api/chat")
        self.assertEqual(sanitize_endpoint("/api/chat"), "/api/chat")

        bp = RemoteBlueprint.from_dict(
            {
                "agent": {"name": "<script>alert(1)</script>아키", "accent": "red;background:url(x)", "endpoint": "http://x"},
                "tabs": ["settings"],  # deck 누락 → 강제 포함
            }
        )
        self.assertEqual(bp.agent_accent, "#5CE1E6")
        self.assertEqual(bp.agent_endpoint, "/api/chat")
        self.assertNotIn("<", bp.agent_name)
        self.assertEqual(bp.tabs[0], "deck")
        self.assertIn("settings", bp.tabs)

    def test_factory_package_manifest_injects_remote_blueprint(self) -> None:
        from aki_agent.factory_builder import AgentBlueprint, build_agent_package

        bp = AgentBlueprint(
            agent_name="루나",
            wake_phrase="루나야",
            persona_tone="friendly",
            persona_prompt="차분하고 다정한 비서",
            hud_theme="midnight_cyan",
            ollama_model="qwen2.5:7b",
        )
        with tempfile.TemporaryDirectory() as tmp:
            res = build_agent_package(bp, tmp, create_zip=False)
            self.assertTrue(res["ok"])
            manifest = json.loads((Path(res["package_dir"]) / "manifest.json").read_text(encoding="utf-8"))
            rb = manifest["remote_blueprint"]
            self.assertEqual(rb["source"], "agent-factory")
            self.assertEqual(rb["agent"]["name"], "루나")
            self.assertEqual(rb["agent"]["accent"], "#22D3EE")
            self.assertEqual(rb["agent"]["accent2"], "#818CF8")
            self.assertEqual(rb["app_name"], "PC 리모컨")
            labels = {t["id"]: t["label"] for t in rb["tabs"]}
            self.assertEqual(labels["agent"], "루나")
            self.assertEqual(labels["deck"], "PC 데크")
            self.assertIn("deck", labels)


# ---------------------------------------------------------------------------
# 3. DeckController (플랫폼 없는 가짜 콜백)
# ---------------------------------------------------------------------------
class TestV1190DeckController(unittest.TestCase):
    def _controller(self, tmp: str | None = None, **kw):
        from aki_agent.pc_deck import DeckController

        events: list = []
        c = DeckController(
            key_sender=lambda vk: events.append(("key", vk)),
            lock_fn=lambda: (events.append(("lock",)) or {"locked": True}),
            sleep_fn=lambda: (events.append(("sleep",)) or {"sleeping": True}),
            url_opener=lambda url: (events.append(("url", url)) or {"opened": True}),
            platform_name="win32",
            base_dir=tmp,
            **kw,
        )
        return c, events

    def test_volume_and_media_virtual_keys(self) -> None:
        from aki_agent.pc_deck import (
            VK_MEDIA_NEXT_TRACK,
            VK_MEDIA_PLAY_PAUSE,
            VK_MEDIA_PREV_TRACK,
            VK_MEDIA_STOP,
            VK_VOLUME_DOWN,
            VK_VOLUME_MUTE,
            VK_VOLUME_UP,
        )

        c, events = self._controller()
        out = c.execute("volume_up", {"steps": 3})
        self.assertTrue(out["ok"])
        self.assertEqual(out["steps"], 3)
        self.assertEqual(events, [("key", VK_VOLUME_UP)] * 3)
        events.clear()
        c.execute("volume_down")
        self.assertEqual(events, [("key", VK_VOLUME_DOWN)] * 2)  # 기본 steps 2
        events.clear()
        for action, vk in (
            ("mute", VK_VOLUME_MUTE),
            ("media_play_pause", VK_MEDIA_PLAY_PAUSE),
            ("media_next", VK_MEDIA_NEXT_TRACK),
            ("media_prev", VK_MEDIA_PREV_TRACK),
            ("media_stop", VK_MEDIA_STOP),
        ):
            events.clear()
            res = c.execute(action, {})
            self.assertTrue(res["ok"])
            self.assertEqual(events, [("key", vk)], action)

    def test_invalid_actions_and_steps_rejected(self) -> None:
        from aki_agent.pc_deck import DeckActionError

        c, events = self._controller()
        with self.assertRaises(DeckActionError) as cm:
            c.execute("format_disk", {})
        self.assertEqual(cm.exception.error_code, "unknown_action")
        for bad in (0, 11, "lots", True):
            with self.assertRaises(DeckActionError) as cm2:
                c.execute("volume_up", {"steps": bad})
            self.assertEqual(cm2.exception.error_code, "invalid_steps")
        self.assertEqual(events, [])

    def test_lock_and_sleep_require_confirm_true(self) -> None:
        from aki_agent.pc_deck import DeckActionError

        c, events = self._controller()
        for action in ("lock", "sleep"):
            for body in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
                with self.assertRaises(DeckActionError) as cm:
                    c.execute(action, body)
                self.assertEqual(cm.exception.error_code, "confirm_required", f"{action} {body}")
                self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(events, [])  # 확인 없이는 아무 동작도 하지 않았다

        self.assertTrue(c.execute("lock", {"confirm": True})["ok"])
        self.assertTrue(c.execute("sleep", {"confirm": True})["ok"])
        self.assertEqual(events, [("lock",), ("sleep",)])

    def test_power_disabled_blocks_even_with_confirm(self) -> None:
        from aki_agent.pc_deck import DeckActionError

        c, events = self._controller(allow_power=False)
        with self.assertRaises(DeckActionError) as cm:
            c.execute("lock", {"confirm": True})
        self.assertEqual(cm.exception.error_code, "power_disabled")
        self.assertEqual(cm.exception.status_code, 403)
        self.assertEqual(events, [])

    def test_open_url_validation(self) -> None:
        from aki_agent.pc_deck import DeckActionError

        c, events = self._controller()
        out = c.execute("open_url", {"url": "https://www.youtube.com/watch?v=abc"})
        self.assertTrue(out["ok"])
        self.assertEqual(events, [("url", "https://www.youtube.com/watch?v=abc")])
        for bad in (
            "javascript:alert(1)",
            "file:///C:/Windows/System32/cmd.exe",
            "data:text/html,<h1>x</h1>",
            "ftp://example.com/x",
            "https://user:pass@example.com/",
            "not a url",
            "https://",
            "http:///nohost",
            "",
        ):
            with self.assertRaises(DeckActionError) as cm:
                c.execute("open_url", {"url": bad})
            self.assertEqual(cm.exception.error_code, "invalid_url", bad)

    def test_open_app_uses_alias_launcher_and_blocks_unlisted(self) -> None:
        from aki_agent.pc_deck import DeckActionError

        c, _events = self._controller()
        launched: list[str] = []

        def launcher(alias: str):
            if alias != "notepad":
                raise ValueError(f"허용되지 않은 앱 별칭입니다: {alias}")
            launched.append(alias)
            return {"launched": True, "pid": 1234}

        out = c.execute("open_app", {"alias": "notepad"}, app_alias_launcher=launcher)
        self.assertTrue(out["ok"])
        self.assertEqual(launched, ["notepad"])
        with self.assertRaises(DeckActionError) as cm:
            c.execute("open_app", {"alias": "cmd"}, app_alias_launcher=launcher)
        self.assertEqual(cm.exception.error_code, "app_not_allowed")
        self.assertEqual(cm.exception.status_code, 403)
        with self.assertRaises(DeckActionError) as cm2:
            c.execute("open_app", {"alias": "../evil"}, app_alias_launcher=launcher)
        self.assertEqual(cm2.exception.error_code, "invalid_alias")
        with self.assertRaises(DeckActionError) as cm3:
            c.execute("open_app", {"alias": "notepad"})
        self.assertEqual(cm3.exception.error_code, "app_launcher_unavailable")

    def test_board_store_roundtrip_and_validation(self) -> None:
        from aki_agent.pc_deck import DeckActionError
        from aki_agent.remote_blueprint import MAX_BOARD_ITEMS

        with tempfile.TemporaryDirectory() as tmp:
            c, _events = self._controller(tmp)
            # 저장 전에는 기본 버튼판
            default = c.load_board([{"label": "A", "icon": "🅰", "kind": "url", "target": "https://a.example"}])
            self.assertEqual([x["label"] for x in default], ["A"])

            items = [
                {"label": "유튜브", "icon": "▶️", "kind": "url", "target": "https://www.youtube.com"},
                {"label": "메모장", "icon": "📝", "kind": "app", "target": "notepad"},
            ]
            saved = c.save_board(items)
            self.assertEqual(len(saved), 2)
            self.assertTrue((Path(tmp) / "data" / "remote_deck_board.json").is_file())
            loaded = c.load_board([])
            self.assertEqual([x["label"] for x in loaded], ["유튜브", "메모장"])
            self.assertEqual(loaded[1]["kind"], "app")

            # 잘못된 항목은 통째로 거부(부분 저장 없음)
            with self.assertRaises(DeckActionError) as cm:
                c.save_board([{"label": "x", "kind": "url", "target": "javascript:alert(1)"}])
            self.assertEqual(cm.exception.error_code, "invalid_board_item")
            with self.assertRaises(DeckActionError) as cm2:
                c.save_board([{"label": "x", "kind": "exe", "target": "calc"}])
            self.assertEqual(cm2.exception.error_code, "invalid_board_item")
            too_many = [{"label": f"b{i}", "kind": "url", "target": "https://e.example"} for i in range(MAX_BOARD_ITEMS + 1)]
            with self.assertRaises(DeckActionError) as cm3:
                c.save_board(too_many)
            self.assertEqual(cm3.exception.error_code, "too_many_items")
            # 실패한 저장은 기존 저장본을 건드리지 않는다
            self.assertEqual(len(c.load_board([])), 2)

            # 파일이 깨져도 예외 없이 기본값/빈 목록 폴백
            (Path(tmp) / "data" / "remote_deck_board.json").write_text("{broken", encoding="utf-8")
            self.assertEqual(c.load_board([]), [])


# ---------------------------------------------------------------------------
# 4. HTTP 종단 — 신규 API · 인증/CSRF · 기존 호환
# ---------------------------------------------------------------------------
class TestV1190RemoteApiEndToEnd(unittest.TestCase):
    def _build(self, root: Path, *, blueprint: dict | None = None, allow_power: bool = True):
        from aki_agent.job_watcher import JobWatcher
        from aki_agent.pc_deck import DeckController
        from aki_agent.remote_api import RemoteAPIServer

        events: list = []
        deck = DeckController(
            key_sender=lambda vk: events.append(("key", vk)),
            lock_fn=lambda: (events.append(("lock",)) or {"locked": True}),
            sleep_fn=lambda: (events.append(("sleep",)) or {"sleeping": True}),
            url_opener=lambda url: (events.append(("url", url)) or {"opened": True}),
            platform_name="win32",
            allow_power=allow_power,
            base_dir=root,
        )
        launched: list = []
        jw = JobWatcher(
            {"allowed_apps": {"notepad": ["notepad.exe"]}},
            base_dir=root,
            app_launcher=lambda argv: (launched.append(list(argv)) or {"launched": True, "pid": 4321}),
        )
        stats_calls = {"count": 0}
        status_calls = {"count": 0}

        def stats_provider() -> dict:
            stats_calls["count"] += 1
            return {
                "cpu_percent": 12.5,
                "ram_percent": 40.0,
                "ram_used_gb": 6.4,
                "ram_total_gb": 16.0,
                "gpu": {"name": "Test GPU", "vram_used_mb": 1024.0, "vram_total_mb": 4096.0, "utilization_percent": 5.0},
            }

        def status_provider() -> dict:
            status_calls["count"] += 1
            return {"ollama_model": "qwen2.5:7b"}

        srv = RemoteAPIServer(
            {"enabled": True, "host": "127.0.0.1", "port": 0, "deck_allow_power": allow_power},
            base_dir=root,
            audio_dir=root / "outputs" / "audio",
            screenshot_dir=root / "outputs" / "skydive",
            job_watcher=jw,
            status_provider=status_provider,
            stats_provider=stats_provider,
            token=TEST_TOKEN,
            pairing_pin=TEST_PIN,
            deck_controller=deck,
            blueprint=blueprint,
        )
        return srv, {"events": events, "launched": launched, "stats_calls": stats_calls, "status_calls": status_calls}

    def test_unauthenticated_new_endpoints_401_and_csrf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv, _box = self._build(Path(tmp))
            with srv:
                base = srv.base_url
                for method, ep in (
                    ("GET", "/api/blueprint"),
                    ("GET", "/api/system"),
                    ("GET", "/api/deck"),
                    ("POST", "/api/deck/action"),
                    ("POST", "/api/board"),
                ):
                    r = requests.request(method, f"{base}{ep}", json={}, timeout=5)
                    self.assertEqual(r.status_code, 401, f"{method} {ep}")

                hdr = {"Authorization": f"Bearer {TEST_TOKEN}"}
                r_csrf = requests.post(
                    f"{base}/api/deck/action",
                    headers={**hdr, "Origin": "https://evil.example.com"},
                    json={"action": "mute"},
                    timeout=5,
                )
                self.assertEqual(r_csrf.status_code, 403)
                self.assertEqual(r_csrf.json()["error_code"], "csrf_origin_mismatch")
                r_sfs = requests.post(
                    f"{base}/api/board",
                    headers={**hdr, "Sec-Fetch-Site": "cross-site"},
                    json={"items": []},
                    timeout=5,
                )
                self.assertEqual(r_sfs.status_code, 403)
                self.assertEqual(r_sfs.json()["error_code"], "csrf_cross_site")

                # /api/health는 여전히 경량(통계·상태 공급자 미호출)
                r_health = requests.get(f"{base}/api/health", headers=hdr, timeout=5)
                self.assertEqual(r_health.status_code, 200)

    def test_blueprint_system_deck_endpoints(self) -> None:
        blueprint = {
            "blueprint_id": "factory-luna",
            "app_name": "주방 리모컨",
            "agent": {"name": "루나", "accent": "#22D3EE", "avatar": "/aki-avatar.png", "endpoint": "/api/chat"},
            "tabs": ["deck", "agent", "approvals", "settings"],
            "deck": {
                "default_board": [
                    {"label": "네이버", "icon": "🟢", "kind": "url", "target": "https://www.naver.com"},
                ]
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            srv, box = self._build(Path(tmp), blueprint=blueprint)
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}"}

                # 페어링 세션 토큰도 신규 엔드포인트에 그대로 통한다(기존 인증 호환)
                r_pair = requests.post(f"{base}/api/pair", json={"pin": TEST_PIN}, timeout=5)
                self.assertEqual(r_pair.status_code, 200)
                sess = r_pair.json()["token"]
                r_bp_sess = requests.get(f"{base}/api/blueprint", headers={"Authorization": f"Bearer {sess}"}, timeout=5)
                self.assertEqual(r_bp_sess.status_code, 200)

                r_bp = requests.get(f"{base}/api/blueprint", headers=hdr, timeout=5)
                self.assertEqual(r_bp.status_code, 200)
                bp = r_bp.json()
                self.assertEqual(bp["agent"]["name"], "루나")
                self.assertEqual(bp["agent"]["accent"], "#22D3EE")
                self.assertEqual(bp["source"], "injected")
                labels = {t["id"]: t["label"] for t in bp["tabs"]}
                self.assertEqual(labels["agent"], "루나")
                self.assertEqual(labels["deck"], "PC 데크")

                # /api/system — 정규화 통계 + 디스크 키
                self.assertEqual(box["stats_calls"]["count"], 0)
                r_sys = requests.get(f"{base}/api/system", headers=hdr, timeout=5)
                self.assertEqual(r_sys.status_code, 200)
                sysj = r_sys.json()
                self.assertEqual(sysj["stats"]["cpu_percent"], 12.5)
                self.assertEqual(sysj["stats"]["ram_used_gb"], 6.4)
                self.assertEqual(sysj["stats"]["vram_total_mb"], 4096.0)
                self.assertEqual(sysj["stats"]["gpu_name"], "Test GPU")
                self.assertIn("disk", sysj)
                self.assertIn("disks", sysj)
                self.assertGreaterEqual(box["stats_calls"]["count"], 1)

                # /api/deck — 허용 앱 별칭 · 기본 버튼판 · 전원 허용
                r_deck = requests.get(f"{base}/api/deck", headers=hdr, timeout=5)
                self.assertEqual(r_deck.status_code, 200)
                deckj = r_deck.json()
                self.assertEqual(deckj["allowed_apps"], ["notepad"])
                self.assertTrue(deckj["power_enabled"])
                self.assertEqual([b["label"] for b in deckj["board"]], ["네이버"])
                for action in ("volume_up", "media_play_pause", "mute", "lock", "sleep", "open_url", "open_app"):
                    self.assertIn(action, deckj["actions"])

                # /api/blueprint·/api/deck는 status_provider를 부르지 않는다
                self.assertEqual(box["status_calls"]["count"], 0)

    def test_deck_action_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv, box = self._build(Path(tmp))
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}", "Content-Type": "application/json"}

                r_vol = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "volume_up", "steps": 2}, timeout=5)
                self.assertEqual(r_vol.status_code, 200)
                self.assertTrue(r_vol.json()["ok"])
                self.assertEqual(box["events"], [("key", 0xAF), ("key", 0xAF)])

                # 잠금: confirm 없으면 400, 있으면 실행
                r_lock_no = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "lock"}, timeout=5)
                self.assertEqual(r_lock_no.status_code, 400)
                self.assertEqual(r_lock_no.json()["error_code"], "confirm_required")
                self.assertNotIn(("lock",), box["events"])
                r_lock = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "lock", "confirm": True}, timeout=5)
                self.assertEqual(r_lock.status_code, 200)
                self.assertIn(("lock",), box["events"])

                # 절전도 confirm 필수
                r_sleep_no = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "sleep"}, timeout=5)
                self.assertEqual(r_sleep_no.status_code, 400)
                r_sleep = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "sleep", "confirm": True}, timeout=5)
                self.assertEqual(r_sleep.status_code, 200)
                self.assertIn(("sleep",), box["events"])

                # URL: 정상 / 위험 스킴 거부
                r_url = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "open_url", "url": "https://github.com"}, timeout=5)
                self.assertEqual(r_url.status_code, 200)
                self.assertIn(("url", "https://github.com"), box["events"])
                r_bad = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "open_url", "url": "file:///C:/Windows/System32/calc.exe"}, timeout=5)
                self.assertEqual(r_bad.status_code, 400)
                self.assertEqual(r_bad.json()["error_code"], "invalid_url")

                # 앱: 허용 별칭만 실행(JobWatcher 화이트리스트 재사용)
                r_app = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "open_app", "alias": "notepad"}, timeout=5)
                self.assertEqual(r_app.status_code, 200)
                self.assertEqual(box["launched"], [["notepad.exe"]])
                r_app_bad = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "open_app", "alias": "cmd"}, timeout=5)
                self.assertEqual(r_app_bad.status_code, 403)
                self.assertEqual(r_app_bad.json()["error_code"], "app_not_allowed")
                self.assertEqual(len(box["launched"]), 1)

                r_unknown = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "nope"}, timeout=5)
                self.assertEqual(r_unknown.status_code, 400)
                self.assertEqual(r_unknown.json()["error_code"], "unknown_action")

    def test_power_disabled_config_rejects_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv, box = self._build(Path(tmp), allow_power=False)
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}"}
                r_deck = requests.get(f"{base}/api/deck", headers=hdr, timeout=5)
                self.assertFalse(r_deck.json()["power_enabled"])
                r_lock = requests.post(f"{base}/api/deck/action", headers=hdr, json={"action": "lock", "confirm": True}, timeout=5)
                self.assertEqual(r_lock.status_code, 403)
                self.assertEqual(r_lock.json()["error_code"], "power_disabled")
                self.assertEqual(box["events"], [])

    def test_board_endpoint_persists_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srv, _box = self._build(root)
            with srv:
                base = srv.base_url
                hdr = {"Authorization": f"Bearer {TEST_TOKEN}"}
                items = [
                    {"label": "유튜브", "icon": "▶️", "kind": "url", "target": "https://www.youtube.com"},
                    {"label": "메모장", "icon": "📝", "kind": "app", "target": "notepad"},
                ]
                r_save = requests.post(f"{base}/api/board", headers=hdr, json={"items": items}, timeout=5)
                self.assertEqual(r_save.status_code, 200)
                saved = r_save.json()
                self.assertTrue(saved["ok"])
                self.assertEqual(saved["count"], 2)
                self.assertEqual([b["label"] for b in saved["board"]], ["유튜브", "메모장"])
                self.assertTrue(saved["board"][0]["id"])

                # 디스크에 원자 저장 → /api/deck에 반영
                self.assertTrue((root / "data" / "remote_deck_board.json").is_file())
                r_deck = requests.get(f"{base}/api/deck", headers=hdr, timeout=5)
                self.assertEqual([b["label"] for b in r_deck.json()["board"]], ["유튜브", "메모장"])

                # 잘못된 항목 400 + 기존 저장 유지
                r_bad = requests.post(
                    f"{base}/api/board",
                    headers=hdr,
                    json={"items": [{"label": "위험", "kind": "url", "target": "javascript:alert(1)"}]},
                    timeout=5,
                )
                self.assertEqual(r_bad.status_code, 400)
                self.assertEqual(r_bad.json()["error_code"], "invalid_board_item")
                r_bad2 = requests.post(f"{base}/api/board", headers=hdr, json={"items": "nope"}, timeout=5)
                self.assertEqual(r_bad2.status_code, 400)
                r_deck2 = requests.get(f"{base}/api/deck", headers=hdr, timeout=5)
                self.assertEqual(len(r_deck2.json()["board"]), 2)

                # 빈 버튼판 저장 허용
                r_empty = requests.post(f"{base}/api/board", headers=hdr, json={"items": []}, timeout=5)
                self.assertEqual(r_empty.status_code, 200)
                self.assertEqual(r_empty.json()["count"], 0)
                r_deck3 = requests.get(f"{base}/api/deck", headers=hdr, timeout=5)
                self.assertEqual(r_deck3.json()["board"], [])

    def test_blueprint_from_agent_config_file_on_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir(parents=True)
            (root / "config" / "agent.json").write_text(
                json.dumps({"agent_name": "루나", "hud": {"theme": "warm_hanji"}}), encoding="utf-8"
            )
            srv, _box = self._build(root)  # blueprint 주입 없이 파일에서 로드
            with srv:
                r = requests.get(f"{srv.base_url}/api/blueprint", headers={"Authorization": f"Bearer {TEST_TOKEN}"}, timeout=5)
                self.assertEqual(r.status_code, 200)
                bp = r.json()
                self.assertEqual(bp["agent"]["name"], "루나")
                self.assertEqual(bp["agent"]["accent"], "#F4C27A")
                self.assertEqual(bp["source"], "agent-config")
                # 응답 어디에도 토큰 평문이 없다
                self.assertNotIn(TEST_TOKEN, r.text)


if __name__ == "__main__":
    unittest.main()
