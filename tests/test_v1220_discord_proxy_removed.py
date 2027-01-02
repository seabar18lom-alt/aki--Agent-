"""aki-agent v1.22.0 테스트 — 🗑️ 디코 대리 모드(discord proxy) 완전 제거.

1. 버전/문서/예시 설정/PWA 계약(1.22.0)
2. 삭제한 모듈(`discord_proxy.py`·`audio_routing.py`)과 디코 전용 테스트 파일 부재
3. 소스·웹·스펙에 살아 있는 디코 대리 참조 없음 (과거 체인지로그·README 이전 기록은 제외)
4. 옛 `config/agent.json`의 `discord_proxy` 키는 값과 무관하게 무시되고 정상 기동
5. 설정·원격 API·HUD·트레이·Factory·CLI에서 제거된 인터페이스
6. 디코와 무관한 기능(공개 조회 도구·조용 모드·마이크 수음 중지 등) 유지
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import re
import tempfile
import unittest
from pathlib import Path

import aki_agent
from aki_agent import config as cfg_mod

PKG_ROOT = Path(__file__).resolve().parent.parent
LIVE_DISCORD_RE = re.compile(r"discord|디코(?!딩|드|더)", re.IGNORECASE)


def _read(rel: str) -> str:
    return (PKG_ROOT / rel).read_text(encoding="utf-8")


def _example() -> dict:
    return json.loads(_read("config/agent.example.json"))


def _copy_config_tree(root: Path, *, agent_json: dict | None = None) -> None:
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "agent.example.json").write_text(
        json.dumps(_example(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (cfg_dir / "persona.aki.example.json").write_text(
        _read("config/persona.aki.example.json"), encoding="utf-8"
    )
    if agent_json is not None:
        (cfg_dir / "agent.json").write_text(
            json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# 1. 버전 · 문서 계약
# ---------------------------------------------------------------------------
class TestV1220Contract(unittest.TestCase):
    def test_version_example_and_pwa(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.22.0")
        example = _example()
        self.assertEqual(example["version"], "1.22.0")
        self.assertNotIn("discord_proxy", example)
        self.assertTrue(example["tools"]["web_lookup_enabled"])
        self.assertEqual(example["tools"]["web_default_place"], "광주광역시")
        self.assertIn("1.22.0", _read("web/index.html"))
        self.assertIn("1.22.0", _read("web/manifest.json"))
        self.assertIn("1.22.0", _read("web/manifest.webmanifest"))
        self.assertIn("pc-remote-v1220", _read("web/sw.js"))
        self.assertNotIn("pc-remote-v1210", _read("web/sw.js"))

    def test_changelog_and_readme(self) -> None:
        changelog = PKG_ROOT / "CHANGELOG_v1.22.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "디코 대리 모드",
            "완전 제거",
            "discord_proxy.py",
            "audio_routing.py",
            "update_discord_proxy_config",
            "/api/discord/toggle",
            "pc-remote-v1220",
            "한계",
        ):
            self.assertIn(token, text, token)
        readme = _read("README.md")
        self.assertIn("# aki-agent v1.22.0", readme)
        self.assertIn("v1.22.0 핵심 변경", readme)
        self.assertIn("디코 대리 모드 완전 제거", readme)
        self.assertIn("CHANGELOG_v1.22.0.md", readme)


# ---------------------------------------------------------------------------
# 2. 삭제한 모듈
# ---------------------------------------------------------------------------
class TestModulesDeleted(unittest.TestCase):
    def test_discord_proxy_and_audio_routing_files_removed(self) -> None:
        self.assertFalse((PKG_ROOT / "aki_agent" / "discord_proxy.py").exists())
        self.assertFalse((PKG_ROOT / "aki_agent" / "audio_routing.py").exists())
        self.assertFalse((PKG_ROOT / "tests" / "test_v1193_discord_wake_variants.py").exists())
        self.assertFalse((PKG_ROOT / "tests" / "test_v1200_super_proxy.py").exists())

    def test_modules_are_not_importable(self) -> None:
        self.assertIsNone(importlib.util.find_spec("aki_agent.discord_proxy"))
        self.assertIsNone(importlib.util.find_spec("aki_agent.audio_routing"))
        with self.assertRaises(ModuleNotFoundError):
            __import__("aki_agent.discord_proxy")

    def test_spec_has_no_hiddenimport(self) -> None:
        spec = _read("AkiAgent.spec")
        self.assertNotIn("aki_agent.discord_proxy", spec)
        self.assertIn("aki_agent.hud_window", spec)


# ---------------------------------------------------------------------------
# 3. 살아 있는 참조 없음
# ---------------------------------------------------------------------------
class TestNoLiveReferences(unittest.TestCase):
    def test_source_web_config_spec_have_no_discord_proxy_references(self) -> None:
        targets: list[Path] = [p for p in (PKG_ROOT / "aki_agent").glob("*.py") if p.name != "__init__.py"]
        targets += [p for p in (PKG_ROOT / "web").glob("*") if p.is_file()]
        targets += [
            PKG_ROOT / "config" / "agent.example.json",
            PKG_ROOT / "AkiAgent.spec",
            PKG_ROOT / "AkiAgentLauncher.spec",
            PKG_ROOT / "aki_agent" / "cli.py",
        ]
        offenders: list[str] = []
        for path in targets:
            text = path.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), 1):
                if LIVE_DISCORD_RE.search(line) or "discord_proxy" in line.lower():
                    offenders.append(f"{path.relative_to(PKG_ROOT)}:{lineno}: {line.strip()[:80]}")
        self.assertEqual(offenders, [])

    def test_dedicated_modules_names_absent_from_source(self) -> None:
        for rel in (
            "aki_agent/tray_app.py",
            "aki_agent/hud_window.py",
            "aki_agent/remote_api.py",
            "aki_agent/config.py",
            "aki_agent/factory_builder.py",
            "aki_agent/factory_window.py",
            "aki_agent/cli.py",
        ):
            text = _read(rel)
            for banned in (
                "discord_proxy",
                "audio_routing",
                "discord_toggle",
                "discord_devices",
                "open_discord_settings",
                "discord_routing",
                "resume_discord_proxy_on_startup",
                "build_discord_proxy_view",
                "/api/discord/toggle",
            ):
                self.assertNotIn(banned, text, f"{rel}: {banned}")

    def test_web_ui_has_no_discord_controls(self) -> None:
        html = _read("web/index.html")
        js = _read("web/app.js")
        for banned in ("btnDiscordToggle", "discordMetaPill", "discordToggleText", "discordHint", "디코 대리 모드"):
            self.assertNotIn(banned, html, banned)
        for banned in ("renderDiscordState", "toggleDiscord", "/api/discord/toggle", "discord_proxy"):
            self.assertNotIn(banned, js, banned)


# ---------------------------------------------------------------------------
# 4. 옛 설정 호환
# ---------------------------------------------------------------------------
class TestLegacyConfigIgnored(unittest.TestCase):
    def test_old_discord_proxy_section_is_ignored_any_value(self) -> None:
        legacy_cases = (
            {"enabled": True, "wake_word": "아키야", "sample_rate": 16000},
            {"enabled": "yes", "wake_word": "", "stt_backend": "magic", "sample_rate": True},
            {"owner_nicknames": ["하연", "희연"], "away_mode": True, "follow_up_sec": 20},
            "not-a-dict",
        )
        for legacy in legacy_cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"version": "1.12.1", "discord_proxy": legacy})
                cfg = cfg_mod.load_config(base_dir=root)
                self.assertFalse(hasattr(cfg, "discord_proxy"))
                errors = cfg_mod.validate_config(cfg)
                self.assertFalse(any("discord_proxy" in str(e).lower() for e in errors))

    def test_config_update_helpers_untouched(self) -> None:
        self.assertFalse(hasattr(cfg_mod, "update_discord_proxy_config"))
        self.assertTrue(callable(cfg_mod.update_persona_tone))
        self.assertTrue(callable(cfg_mod.update_agent_preferences))


# ---------------------------------------------------------------------------
# 5. 제거된 인터페이스
# ---------------------------------------------------------------------------
class TestRemovedInterfaces(unittest.TestCase):
    def test_remote_api_signature_has_no_discord_parameters(self) -> None:
        from aki_agent.remote_api import RemoteAPIServer, _resolve_aki_state

        params = inspect.signature(RemoteAPIServer.__init__).parameters
        self.assertNotIn("discord_status_provider", params)
        self.assertNotIn("discord_toggler", params)
        self.assertEqual(len(inspect.signature(_resolve_aki_state).parameters), 2)
        state = _resolve_aki_state({}, {"running": False})
        self.assertEqual(state["base"], "idle")

    def test_hud_and_factory_and_cli_removed(self) -> None:
        from aki_agent import cli, factory_builder, hud_window

        self.assertFalse(hasattr(hud_window, "build_discord_proxy_view"))
        qss = hud_window.build_hud_stylesheet()
        self.assertNotIn("discordToggle", qss)
        self.assertNotIn("discordPanel", qss)
        self.assertNotIn("discord_proxy_enabled", factory_builder.AgentBlueprint.__dataclass_fields__)
        bp = factory_builder.AgentBlueprint(agent_name="루나", wake_phrase="루나야")
        self.assertNotIn("discord_proxy", bp.to_dict())
        labels = [label for label, _ in factory_builder.blueprint_summary_rows(bp)]
        self.assertNotIn("디코 대리 모드", labels)
        self.assertNotIn("--discord", _read("aki_agent/cli.py"))
        self.assertTrue(hasattr(cli, "build_parser") or hasattr(cli, "main"))

    def test_tray_controller_has_no_discord_methods(self) -> None:
        from aki_agent.tray_app import TrayController

        for name in (
            "discord_proxy_engine",
            "discord_proxy_status",
            "set_discord_proxy_enabled",
            "update_discord_proxy_settings",
            "refresh_discord_devices",
            "resume_discord_proxy_on_startup",
        ):
            target = TrayController if name != "resume_discord_proxy_on_startup" else __import__("aki_agent.tray_app", fromlist=[name])
            self.assertFalse(hasattr(target, name), name)


# ---------------------------------------------------------------------------
# 6. 무관한 기능 유지
# ---------------------------------------------------------------------------
class TestUnrelatedFeaturesKept(unittest.TestCase):
    def test_lookup_tools_still_registered_for_normal_chat(self) -> None:
        from aki_agent.lookup_tools import WEB_LOOKUP_TOOL_NAMES
        from aki_agent.tool_loop import build_assistant_tool_registry

        raw = {"tools": {"shell_enabled": False, "browser_enabled": False, "wireless": False}}
        registry = build_assistant_tool_registry(raw, base_dir=PKG_ROOT)
        for name in WEB_LOOKUP_TOOL_NAMES:
            self.assertIn(name, registry.names(), name)

    def test_quiet_mode_and_mic_mute_contracts_kept(self) -> None:
        from aki_agent import quiet_mode
        from aki_agent.remote_api import RemoteAPIServer

        self.assertTrue(hasattr(quiet_mode, "QuietController"))
        params = inspect.signature(RemoteAPIServer.__init__).parameters
        self.assertIn("quiet_controller", params)
        self.assertIn("mic_state_provider", params)
        self.assertIn("mic_muted_setter", params)

    def test_hud_mic_toggle_and_settings_scroll_kept(self) -> None:
        from aki_agent import hud_window

        qss = hud_window.build_hud_stylesheet()
        self.assertIn("QPushButton#micToggle", qss)
        self.assertIn("QScrollArea#hudScroll", qss)
        self.assertIn("QPushButton#hudButton", qss)


if __name__ == "__main__":
    unittest.main()
