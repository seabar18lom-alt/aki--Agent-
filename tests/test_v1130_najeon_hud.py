"""aki-agent v1.13.0 테스트 — 나전칠기(자개) 홀로그램 통합 HUD · 전신 로비 모드.

1. 버전/문서/예시 설정/스펙 계약 + v1.2.0 보이스 전용 회귀 없음
2. `persona_tone` 설정 검증과 저장 헬퍼 라운드트립 (v1.22.0: 옛 `discord_proxy` 키는 무시)
3. 순수 함수: 나전 팔레트·게이지·상태 칩·로비 히트존·분위기 프리셋 대사·모델 선택
4. PySide6 오프스크린: 5개 탭 전환 · 보이스 전용(텍스트 입력 위젯 0개) · 로비 진입/복귀(Esc·↩ 복귀 버튼) ·
   건전한 4개 히트존 & 3개 분위기 프리셋 반응 · 설정/업데이트/로그·승인/음성 탭 액션 ·
   나전칠기·전통 문양 페인팅 무오류 렌더링(`QWidget.grab().save(...)`)
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent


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
        (cfg_dir / "agent.json").write_text(
            json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# 1. 버전/문서/예시 설정/스펙 계약
# ---------------------------------------------------------------------------


class TestV1130Contract(unittest.TestCase):
    def test_version_example_changelog_readme_contract(self) -> None:
        import aki_agent

        self.assertEqual(aki_agent.__version__, "1.22.0")
        example = _example()
        self.assertEqual(example["version"], "1.22.0")
        self.assertEqual(example["persona_tone"], "default")
        self.assertNotIn("discord_proxy", example)
        self.assertIn("나전칠기", example["hud"]["note"])

        changelog = PKG_ROOT / "CHANGELOG_v1.13.0.md"
        self.assertTrue(changelog.is_file())
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "나전칠기",
            "자개",
            "아자살",
            "뇌문",
            "창살",
            "#5CE1E6",
            "#B692F6",
            "#7EE7C8",
            "#F4A8C7",
            "로비",
            "head_pat",
            "cheek_poke",
            "shoulder_tap",
            "wave",
            "디코 대리 모드",
            "discord_proxy",
            "아키야",
            "VB-Cable",
            "샌드박스",
            "persona_tone",
            "보이스 전용",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.22.0", readme)
        self.assertIn("v1.13.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.13.0.md", readme)
        # 이전 버전 기록은 README에 그대로 남아 있어야 한다(기존 계약 테스트).
        self.assertIn("v1.12.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.12.1.md", readme)
        for token in ("나전칠기", "로비", "디코 대리 모드", "VB-Cable", "보이스 전용"):
            self.assertIn(token, readme, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertNotIn("aki_agent.discord_proxy", spec_text)
        self.assertIn("aki_agent.hud_window", spec_text)

    def test_voice_only_regression_guard(self) -> None:
        from aki_agent import hud_window

        src = (PKG_ROOT / "aki_agent" / "hud_window.py").read_text(encoding="utf-8")
        # 모듈 docstring을 뺀 코드에 텍스트 입력 위젯·대화창이 없어야 한다.
        code = src.split('"""', 2)[2] if src.startswith('"""') else src
        for banned in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QTextBrowser", "대화창 열기", "chat_dlg"):
            self.assertNotIn(banned, code, banned)
        for token in ("NAJEON_COLORS", "HALO_COLORS", "HUD_TABS", "LOBBY_HITZONES", "PERSONA_TONES", "create_hud_window"):
            self.assertTrue(hasattr(hud_window, token) or token in src, token)

        tray_src = (PKG_ROOT / "aki_agent" / "tray_app.py").read_text(encoding="utf-8")
        for banned in ("chat_dlg = QDialog", "QTextEdit", "act_chat", 'QAction("대화 창 열기"', "self.chat_btn"):
            self.assertNotIn(banned, tray_src, banned)
        for token in (
            "_hud_actions",
            "_open_voice_enroll_dialog",
            "set_persona_tone",
            "set_concise_mode",
            "set_voice_output_volume",
        ):
            self.assertIn(token, tray_src, token)


# ---------------------------------------------------------------------------
# 2. 설정 검증 · 저장 헬퍼
# ---------------------------------------------------------------------------


class TestConfigV1130(unittest.TestCase):
    def test_persona_tone_validation(self) -> None:
        from aki_agent.config import ConfigError, load_config

        for ok_tone in ("default", "friendly", "night"):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"version": "1.12.1", "persona_tone": ok_tone})
                cfg = load_config(base_dir=root)
                self.assertEqual(cfg.persona_tone, ok_tone)
                self.assertEqual(cfg.raw["version"], "1.12.1")  # 사용자 설정 버전은 그대로 보존

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.12.1", "persona_tone": "angry"})
            with self.assertRaises(ConfigError) as ctx:
                load_config(base_dir=root)
            self.assertIn("persona_tone", str(ctx.exception))

    def test_legacy_discord_proxy_config_is_ignored(self) -> None:
        """v1.22.0: 예전 config/agent.json에 남은 discord_proxy 키(어떤 값이든)는 무시되고 정상 로드된다."""
        from aki_agent.config import load_config, validate_config

        for legacy in (
            {"enabled": True, "wake_word": "아키야", "sample_rate": 16000},
            {"enabled": "yes", "sample_rate": 100, "stt_backend": "whisper_magic"},
        ):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"version": "1.12.1", "discord_proxy": legacy})
                cfg = load_config(base_dir=root)
                self.assertFalse(hasattr(cfg, "discord_proxy"))
                self.assertNotIn("discord_proxy", validate_config(cfg))

    def test_update_helpers_roundtrip_preserve_other_keys(self) -> None:
        from aki_agent.config import (
            load_config,
            update_agent_preferences,
            update_persona_tone,
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.12.1", "user_custom": "keep-me"})
            self.assertEqual(update_persona_tone(root, tone="night"), "night")
            pref = update_agent_preferences(root, concise_mode=True, browser_backend="playwright")
            self.assertEqual(pref["browser_backend"], "playwright")

            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(data["user_custom"], "keep-me")
            self.assertEqual(data["persona_tone"], "night")
            self.assertNotIn("discord_proxy", data)
            self.assertTrue(data["brain"]["concise_mode"])
            self.assertEqual(data["tools"]["browser_backend"], "playwright")

            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.persona_tone, "night")

            with self.assertRaises(Exception):
                update_persona_tone(root, tone="weird")
            with self.assertRaises(Exception):
                update_agent_preferences(root, browser_backend="explorer")

    def test_controller_preferences(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.12.1", "user_custom": "keep-me"})
            cfg = load_config(base_dir=root)
            controller = TrayController(base_dir=root, cfg=cfg)
            try:
                # v1.22.0: 디코 대리 모드 제거 — 컨트롤러에 관련 메서드·상태가 없다.
                self.assertFalse(hasattr(controller, "discord_proxy_status"))
                self.assertFalse(hasattr(controller, "set_discord_proxy_enabled"))

                tone = controller.set_persona_tone("friendly")
                self.assertEqual(tone["tone"], "friendly")
                self.assertEqual(controller.cfg.persona_tone, "friendly")

                concise = controller.set_concise_mode(True)
                self.assertTrue(concise["ok"])
                self.assertTrue(bool(controller.cfg.brain.get("concise_mode")))

                backend = controller.set_browser_backend("obscura")
                self.assertEqual(backend["backend"], "obscura")
                self.assertEqual(controller.cfg.tools.get("browser_backend"), "obscura")

                mic = controller.set_wake_input_device("USB Condenser Mic")
                self.assertEqual(mic["device"], "USB Condenser Mic")
                self.assertEqual(controller.wake_config.input_device, "USB Condenser Mic")

                snap = controller.hud_snapshot()
                for key in (
                    "stats",
                    "ollama_model",
                    "wake",
                    "voice_id",
                    "pilot",
                    "browser",
                    "browser_backend",
                    "persona_tone",
                    "concise_mode",
                    "approvals",
                    "recent_logs",
                    "version",
                ):
                    self.assertIn(key, snap, key)
                self.assertNotIn("discord_proxy", snap)
                self.assertNotIn("discord_devices", snap)
                self.assertEqual(snap["persona_tone"], "friendly")
                self.assertEqual(snap["version"], "1.22.0")
                self.assertIn("is_virtual_mic", snap["wake"])
                self.assertIn("mic_warning", snap["wake"])
            finally:
                try:
                    controller.shutdown()
                except Exception:
                    pass

    def test_persona_tone_system_prompt(self) -> None:
        from aki_agent.brain import PERSONA_TONE_RULES, build_system_prompt

        persona = {"identity": {"name_ko": "아키"}}
        default_prompt = build_system_prompt(persona, persona_tone="default")
        friendly_prompt = build_system_prompt(persona, persona_tone="friendly")
        night_prompt = build_system_prompt(persona, persona_tone="night")
        self.assertIn(PERSONA_TONE_RULES["default"], default_prompt)
        self.assertIn(PERSONA_TONE_RULES["friendly"], friendly_prompt)
        self.assertIn("반말", friendly_prompt)
        self.assertIn(PERSONA_TONE_RULES["night"], night_prompt)
        # 알 수 없는 값은 안전하게 default
        self.assertIn(PERSONA_TONE_RULES["default"], build_system_prompt(persona, persona_tone="__proto__"))


# ---------------------------------------------------------------------------
# 3. HUD 순수 함수 (Qt 없이)
# ---------------------------------------------------------------------------


class TestHudPureV1130(unittest.TestCase):
    def _snap(self) -> dict:
        return {
            "stats": {
                "cpu_percent": 12.3,
                "ram_used_gb": 8.2,
                "ram_total_gb": 16.0,
                "ram_percent": 51.2,
                "gpu": {"name": "NVIDIA GeForce RTX 3060", "vram_total_mb": 12288.0, "vram_used_mb": 3200.0},
            },
            "ollama_model": "qwen2.5:14b-instruct-q4_K_M",
            "wake": {"running": True, "state": "running", "device": "USB Mic", "restart_count": 0},
            "voice_id": {"enabled": True, "profile_registered": True, "threshold": 0.7},
            "pilot": {"state": "idle"},
            "browser": {"ok": True, "configured_backend": "auto", "active_backend": "playwright"},
        }

    def test_najeon_palette_and_halo_colors(self) -> None:
        from aki_agent import hud_window as hw

        self.assertEqual(hw.NAJEON_COLORS, ("#5CE1E6", "#B692F6", "#7EE7C8", "#F4A8C7"))
        # 상태별 홀로 링: 대기 아이스블루 · 작업 앰버 · 대화 민트
        self.assertEqual(hw.HALO_COLORS["idle"], "#7DD3FC")
        self.assertEqual(hw.HALO_COLORS["working"], "#F5C86B")
        self.assertEqual(hw.HALO_COLORS["talking"], "#5EEAD4")
        # 유리판 알파 72~78%
        for rgba in hw.HUD_GLASS_RGBA:
            alpha_pct = rgba[3] / 255.0 * 100.0
            self.assertGreaterEqual(alpha_pct, 72.0)
            self.assertLessEqual(alpha_pct, 78.5)
        # 전통 문양 투명도 12~20%
        self.assertGreaterEqual(hw.NAJEON_LATTICE_ALPHA, 0.12)
        self.assertLessEqual(hw.NAJEON_MOTIF_ALPHA, 0.20)
        # 5개 탭 id
        self.assertEqual(hw.TAB_IDS, ("home", "voice", "settings", "update", "logs"))
        for icon_label in ("🏠", "🎙️", "⚙️", "🔄", "📜"):
            self.assertIn(icon_label, [t[1] for t in hw.HUD_TABS])

    def test_home_gauges_and_chips(self) -> None:
        from aki_agent import hud_window as hw

        gauges = {g["key"]: g for g in hw.build_home_gauges(self._snap())}
        self.assertEqual(list(gauges), ["CPU", "RAM", "VRAM", "GPU"])
        self.assertEqual(gauges["CPU"]["value_text"], "12%")
        self.assertAlmostEqual(gauges["CPU"]["ratio"], 0.123, places=3)
        self.assertIn("8.2 / 16.0 GB", gauges["RAM"]["value_text"])
        self.assertAlmostEqual(gauges["RAM"]["ratio"], 0.512, places=3)
        self.assertIn("3.1 / 12.0 GB", gauges["VRAM"]["value_text"])
        self.assertAlmostEqual(gauges["VRAM"]["ratio"], 0.2604, places=3)
        self.assertIn("RTX 3060", gauges["GPU"]["value_text"])
        # None/깨진 값에도 크래시 없음 · ratio 0..1
        for bad in (None, {}, {"stats": "x"}, {"stats": {"cpu_percent": float("nan"), "ram_percent": 999}}):
            for g in hw.build_home_gauges(bad):
                self.assertGreaterEqual(g["ratio"], 0.0)
                self.assertLessEqual(g["ratio"], 1.0)

        chips = dict((k, (label, value)) for k, label, value in hw.build_status_chips(self._snap()))
        self.assertEqual(set(chips), {"ollama", "wake", "voice_id", "pilot", "browser"})
        self.assertIn("14b", chips["ollama"][1])
        self.assertIn("대기 중", chips["wake"][1])
        self.assertIn("프로필 등록됨", chips["voice_id"][1])
        self.assertIn("대기", chips["pilot"][1])
        self.assertIn("auto → playwright", chips["browser"][1])

        # 브라우저 스냅샷이 없으면 root browser_backend로 폴백
        chips2 = dict((k, v) for k, _, v in hw.build_status_chips({"browser_backend": "obscura"}))
        self.assertEqual(chips2["browser"], "obscura")

    def test_lobby_hitheons_and_reactions(self) -> None:
        from aki_agent import hud_window as hw

        self.assertEqual(hw.LOBBY_HITZONES, ("head_pat", "cheek_poke", "shoulder_tap", "wave"))
        w, h = 470.0, 470.0
        self.assertEqual(hw.resolve_lobby_hit(w * 0.50, h * 0.20, w, h), "head_pat")
        self.assertEqual(hw.resolve_lobby_hit(w * 0.50, h * 0.55, w, h), "cheek_poke")
        self.assertEqual(hw.resolve_lobby_hit(w * 0.08, h * 0.55, w, h), "shoulder_tap")
        self.assertEqual(hw.resolve_lobby_hit(w * 0.86, h * 0.86, w, h), "wave")
        self.assertIsNone(hw.resolve_lobby_hit(-1, 10, w, h))
        self.assertIsNone(hw.resolve_lobby_hit(w + 1, 10, w, h))
        self.assertIsNone(hw.resolve_lobby_hit(10, 10, 0, h))
        self.assertIsNone(hw.resolve_lobby_hit("x", 10, w, h))

        # 상태 매핑
        self.assertEqual(hw.LOBBY_HITZONE_STATES, {"head_pat": "happy", "cheek_poke": "shy", "shoulder_tap": "surprised", "wave": "talking"})
        # 3개 분위기 × 4개 히트존 모두 정해진 상태·대사(건전한 문장) 반환
        self.assertEqual(hw.PERSONA_TONES, ("default", "friendly", "night"))
        for tone in hw.PERSONA_TONES:
            for zone in hw.LOBBY_HITZONES:
                r = hw.lobby_reaction(zone, tone)
                self.assertEqual(r["hitzone"], zone)
                self.assertEqual(r["tone"], tone)
                self.assertEqual(r["state"], hw.LOBBY_HITZONE_STATES[zone])
                self.assertTrue(r["line"].strip())
                for banned in ("야한", "NSFW", "벗", "성인", "19금"):
                    self.assertNotIn(banned, r["line"])
        # 분위기 프리셋별 대사가 서로 다르다
        self.assertNotEqual(hw.lobby_reaction("head_pat", "default")["line"], hw.lobby_reaction("head_pat", "friendly")["line"])
        self.assertNotEqual(hw.lobby_reaction("head_pat", "friendly")["line"], hw.lobby_reaction("head_pat", "night")["line"])
        # 알 수 없는 입력은 안전 기본값
        self.assertEqual(hw.lobby_reaction("__proto__", "unknown")["hitzone"], "head_pat")
        self.assertEqual(hw.lobby_reaction("cheek_poke", "unknown")["tone"], "default")
        self.assertEqual(hw.safe_tone("night"), "night")
        self.assertEqual(hw.safe_tone("hack"), "default")

    def test_misc_pure_helpers(self) -> None:
        from aki_agent import hud_window as hw

        # 7b/14b 모델 선택
        models = ["qwen2.5:7b-instruct", "qwen2.5:14b-instruct-q4_K_M", "llama3:8b"]
        self.assertEqual(hw.choose_model_for_param(models, "14b", "x"), "qwen2.5:14b-instruct-q4_K_M")
        self.assertEqual(hw.choose_model_for_param(models, "7b", "x"), "qwen2.5:7b-instruct")
        self.assertEqual(hw.choose_model_for_param([], "7b", ""), "qwen2.5:7b")
        self.assertEqual(hw.choose_model_for_param([{"name": "qwen2.5:14b"}], "14b"), "qwen2.5:14b")
        # normalize_result
        self.assertEqual(hw.normalize_result((True, "ok"))["ok"], True)
        self.assertEqual(hw.normalize_result("msg")["message"], "msg")
        self.assertTrue(hw.normalize_result(None)["ok"])
        self.assertEqual(hw.normalize_result({"ok": False, "message": "no"})["ok"], False)
        # 가상 마이크 판별
        self.assertTrue(hw.is_virtual_mic_device_name("마이크(Voicemod)"))
        self.assertTrue(hw.is_virtual_mic_device_name("CABLE Output (VB-Audio Virtual Cable)"))
        self.assertTrue(hw.wake_warns_virtual("스테레오 믹스 (Realtek)"))
        self.assertFalse(hw.wake_warns_virtual("마이크(Realtek Audio)"))
        self.assertFalse(hw.wake_warns_virtual("USB Condenser Mic"))
        # 마이크 장치 정규화
        devs = hw.normalize_mic_devices(
            [{"name": "마이크(Voicemod)"}, {"name": "USB Condenser Mic", "is_virtual": False}, {"name": ""}, "bad"]
        )
        self.assertEqual(len(devs), 2)
        self.assertTrue(devs[0]["is_virtual"])
        self.assertFalse(devs[1]["is_virtual"])
        # 승인 요약
        aid, summary = hw.format_approval_summary(
            {"action_id": "act-1", "summary": "파일 덮어쓰기", "kind_label": "파일 쓰기", "risk_level": "high_risk"}
        )
        self.assertEqual(aid, "act-1")
        self.assertIn("파일 덮어쓰기", summary)
        self.assertIn("high_risk", summary)
        # 초상 경로는 번들 공식 초상을 찾는다
        avatar = hw.resolve_hud_avatar_path(PKG_ROOT, "")
        self.assertIsNotNone(avatar)
        self.assertTrue(str(avatar).endswith("aki_mini_avatar.png"))


# ---------------------------------------------------------------------------
# 5. PySide6 오프스크린 — 나전칠기 HUD · 로비
# ---------------------------------------------------------------------------


def _qt_wait(pred, app, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(pred())


def _full_snapshot() -> dict:
    return {
        "stats": {
            "cpu_percent": 12.3,
            "ram_used_gb": 8.2,
            "ram_total_gb": 16.0,
            "ram_percent": 51.2,
            "gpu": {"name": "NVIDIA GeForce RTX 3060", "vram_total_mb": 12288.0, "vram_used_mb": 3200.0},
        },
        "ollama_model": "qwen2.5:14b-instruct-q4_K_M",
        "ollama_models": ["qwen2.5:7b", "qwen2.5:14b-instruct-q4_K_M"],
        "wake": {
            "running": True,
            "state": "running",
            "device": "USB Mic",
            "requested_device": "USB Mic",
            "restart_count": 0,
            "is_virtual_mic": False,
            "mic_warning": "",
        },
        "voice_id": {"enabled": True, "profile_registered": True, "threshold": 0.7},
        "pilot": {"state": "idle"},
        "browser": {"ok": True, "configured_backend": "auto", "active_backend": "playwright"},
        "browser_backend": "auto",
        "persona_tone": "default",
        "concise_mode": False,
        "approvals": [
            {"action_id": "act-1", "summary": "파일 덮어쓰기 승인 요청", "kind_label": "파일 쓰기", "risk_level": "high_risk"}
        ],
        "recent_logs": ["[12:00:01] wake start", "[12:00:05] wake hit 아키야"],
        "version": "1.15.4",
    }


class TestNajeonHudQt(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - Qt 없는 환경
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}")
        try:
            cls.app = QApplication.instance() or QApplication([])
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"Qt platform init failed: {exc}")

    def _make(self, *, snap: dict | None = None, actions: dict | None = None, **kw):
        from aki_agent.hud_window import create_hud_window

        data = snap if snap is not None else _full_snapshot()
        win = create_hud_window(lambda: data, refresh_ms=1500, base_dir=PKG_ROOT, actions=actions, **kw)
        win.apply_snapshot(data)
        return win

    def test_window_is_frameless_translucent_with_najeon_panels(self) -> None:
        from PySide6.QtCore import Qt

        from aki_agent import hud_window as hw

        win = self._make()
        try:
            flags = win.windowFlags()
            self.assertTrue(flags & Qt.WindowType.FramelessWindowHint)
            self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
            self.assertTrue(win.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            # 공식 은발 한복 아키 초상이 실제로 로드됨
            self.assertTrue(win.has_avatar_pixmap)
            self.assertTrue(win.appearance_slot.has_avatar_pixmap())
            self.assertTrue(win.lobby_portrait.has_avatar_pixmap())
            self.assertEqual(win.appearance_slot.slot_background, "#00000000")
            # 5개 사이드 탭 버튼
            self.assertEqual(list(win.tab_buttons), ["home", "voice", "settings", "update", "logs"])
            for btn in win.tab_buttons.values():
                self.assertEqual(btn.objectName(), "railButton")
            # 창 제목줄 대신 자체 − / × 버튼
            self.assertEqual(win.min_button.text(), "−")
            self.assertEqual(win.close_button.text(), "×")
            # 홈: 게이지 4개 + 상태 칩 5개 + 긴급 정지 (v1.22.0: 디코 대리 패널 제거)
            self.assertEqual(list(win.gauges), ["CPU", "RAM", "VRAM", "GPU"])
            self.assertEqual(list(win.chip_labels), ["ollama", "wake", "voice_id", "pilot", "browser"])
            self.assertIn("긴급 정지", win.stop_button.text())
            self.assertFalse(hasattr(win, "discord_toggle"))
            self.assertFalse(hasattr(win, "discord_listen_combo"))
            # 배경/초상 페인트 무오류 + 오프스크린 grab 저장
            win.show()
            self.app.processEvents()
            pix = win.grab()
            self.assertFalse(pix.isNull())
            self.assertGreaterEqual(pix.width(), hw.DEFAULT_WINDOW_WIDTH)
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "hud-home.png"
                self.assertTrue(pix.save(str(out)))
                self.assertGreater(out.stat().st_size, 20_000)
            # 나전 문양 함수가 실제로 호출 가능(팔레트·상수)
            self.assertEqual(len(hw.NAJEON_COLORS), 4)
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_voice_only_no_text_inputs_anywhere(self) -> None:
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QTextBrowser, QTextEdit

        win = self._make()
        try:
            win.show()
            for tid in win.tab_ids():
                win.show_tab(tid)
                self.app.processEvents()
                for cls in (QLineEdit, QTextEdit, QPlainTextEdit, QTextBrowser):
                    self.assertEqual(win.findChildren(cls), [], f"{tid} {cls.__name__}")
            win.enter_lobby()
            self.app.processEvents()
            for cls in (QLineEdit, QTextEdit, QPlainTextEdit, QTextBrowser):
                self.assertEqual(win.findChildren(cls), [])
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_tabs_switch_and_all_pages_render(self) -> None:
        win = self._make()
        try:
            win.resize(860, 600)
            win.show()
            self.app.processEvents()
            self.assertEqual(win.current_tab, "home")
            self.assertEqual(win.stack.currentIndex(), win._page_index["home"])
            for tid in ("voice", "settings", "update", "logs", "home"):
                self.assertTrue(win.show_tab(tid))
                self.assertEqual(win.current_tab, tid)
                self.assertEqual(win.stack.currentIndex(), win._page_index[tid])
                self.assertTrue(win.tab_buttons[tid].isChecked())
                self.app.processEvents()
                pix = win.grab()
                self.assertFalse(pix.isNull())
            self.assertFalse(win.show_tab("chat"))  # 없는 탭(대화)은 거부
            self.assertEqual(win.current_tab, "home")
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_lobby_enter_exit_escape_and_back_button(self) -> None:
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        win = self._make()
        try:
            win.show()
            self.app.processEvents()
            self.assertFalse(win.lobby_active)
            # 홈 초상 클릭 → 로비 진입
            win._on_home_portrait_clicked(10, 10)
            self.assertTrue(win.lobby_active)
            self.assertTrue(win.side_rail.isHidden())
            self.assertTrue(win.footer_bar.isHidden())
            self.assertTrue(win.header_bar.isHidden())
            self.assertEqual(win.stack.currentIndex(), win.lobby_page_index)
            self.assertFalse(win.btn_lobby_back.isHidden())
            self.assertIn("복귀", win.btn_lobby_back.text())
            self.app.processEvents()
            pix = win.grab()
            self.assertFalse(pix.isNull())
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "hud-lobby.png"
                self.assertTrue(pix.save(str(out)))
                self.assertGreater(out.stat().st_size, 20_000)
            # 우상단 ↩ 복귀 버튼 클릭 → 통합 HUD 복귀
            win.btn_lobby_back.click()
            self.app.processEvents()
            self.assertFalse(win.lobby_active)
            self.assertFalse(win.side_rail.isHidden())
            self.assertFalse(win.footer_bar.isHidden())
            self.assertEqual(win.stack.currentIndex(), win._page_index["home"])

            # 다시 로비 → Esc 키 이벤트 → 복귀
            self.assertTrue(win.enter_lobby())
            self.assertFalse(win.enter_lobby())  # 이미 로비면 False
            ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            win.keyPressEvent(ev)
            self.assertFalse(win.lobby_active)
            # 로비 아닐 때 Esc는 아무 일도 하지 않음
            self.assertFalse(win.handle_escape())
            # 로비 아닐 때 exit_lobby는 False
            self.assertFalse(win.exit_lobby())
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_lobby_hitzones_and_tone_presets(self) -> None:
        from aki_agent import hud_window as hw

        win = self._make()
        try:
            win.show()
            win.enter_lobby()
            self.app.processEvents()
            w = win.lobby_portrait.width()
            h = win.lobby_portrait.height()
            # 4개 히트존 클릭 좌표 → 상태 전환 + 말풍선 반응
            cases = (
                (int(w * 0.50), int(h * 0.20), "head_pat", "happy"),
                (int(w * 0.50), int(h * 0.55), "cheek_poke", "shy"),
                (int(w * 0.08), int(h * 0.55), "shoulder_tap", "surprised"),
                (int(w * 0.86), int(h * 0.86), "wave", "talking"),
            )
            for x, y, zone, state in cases:
                win._on_lobby_portrait_clicked(x, y)
                self.assertEqual(win.lobby_state, state)
                self.assertEqual(win.lobby_portrait.lobby_state(), state)
                self.assertEqual(win.last_lobby_action["hitzone"], zone)
                self.assertEqual(win.lobby_bubble.text(), hw.LOBBY_REACTIONS["default"][zone])
                # 초상의 실제 외형 base/emotion도 로비 상태를 따른다
                base, emotion = win.lobby_portrait._current_base_emotion()
                self.assertEqual((base, emotion), hw.LOBBY_STATE_EMOTION[state])
            self.assertEqual(win.lobby_action_count, 4)

            # 분위기 프리셋을 친근으로 바꾸면 로비 대사가 바뀐다
            win.persona_tone = "friendly"
            r = win.apply_lobby_reaction("head_pat")
            self.assertEqual(r["tone"], "friendly")
            self.assertEqual(win.lobby_bubble.text(), hw.LOBBY_REACTIONS["friendly"]["head_pat"])
            self.assertIn("ㅋㅋ", win.lobby_bubble.text())
            # 야간 프리셋
            win.persona_tone = "night"
            r2 = win.apply_lobby_reaction("cheek_poke")
            self.assertEqual(win.lobby_bubble.text(), hw.LOBBY_REACTIONS["night"]["cheek_poke"])
            self.assertEqual(r2["state"], "shy")
            # 알 수 없는 히트존은 안전 기본값
            r3 = win.apply_lobby_reaction("__proto__")
            self.assertEqual(r3["hitzone"], "head_pat")
            # 설정 탭의 분위기 버튼으로도 변경 + 콜백 호출
            calls: list[str] = []
            win._actions["set_persona_tone"] = lambda t: calls.append(t) or {"ok": True, "message": f"tone={t}"}
            win.exit_lobby()
            win.show_tab("settings")
            win.tone_buttons["default"].click()
            self.app.processEvents()
            self.assertEqual(win.persona_tone, "default")
            self.assertEqual(calls, ["default"])
            self.assertTrue(win.tone_buttons["default"].isChecked())
            self.assertFalse(win.tone_buttons["night"].isChecked())
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_settings_tab_actions(self) -> None:
        calls: dict[str, list] = {"switch_model": [], "set_browser_backend": [], "reset_widget_position": [], "set_concise_mode": []}
        actions = {
            "switch_model": lambda name: calls["switch_model"].append(name) or {"ok": True, "message": f"model {name}"},
            "set_browser_backend": lambda b: calls["set_browser_backend"].append(b) or {"ok": True, "message": f"browser {b}"},
            "reset_widget_position": lambda: calls["reset_widget_position"].append(1) or {"ok": True, "message": "reset"},
            "set_concise_mode": lambda on: calls["set_concise_mode"].append(on) or {"ok": True, "message": "concise"},
        }
        win = self._make(actions=actions)
        try:
            win.show_tab("settings")
            self.app.processEvents()
            # 현재 모델(14b) 버튼이 체크돼 있다
            self.assertTrue(win.model_buttons["14b"].isChecked())
            self.assertFalse(win.model_buttons["7b"].isChecked())
            # 7b 전환 클릭 → 설치 목록에서 7b 모델명 선택
            win.model_buttons["7b"].click()
            self.app.processEvents()
            self.assertEqual(calls["switch_model"], ["qwen2.5:7b"])
            self.assertIn("model qwen2.5:7b", win.status_line_label.text())
            # 14b 전환 → 14b 모델명
            win.model_buttons["14b"].click()
            self.app.processEvents()
            self.assertEqual(calls["switch_model"][-1], "qwen2.5:14b-instruct-q4_K_M")
            # 브라우저 백엔드 콤보
            idx = win.browser_backend_combo.findData("obscura")
            self.assertGreaterEqual(idx, 0)
            win.browser_backend_combo.setCurrentIndex(idx)
            self.app.processEvents()
            self.assertEqual(calls["set_browser_backend"], ["obscura"])
            # 위젯 위치 초기화
            win.btn_reset_widget_pos.click()
            self.app.processEvents()
            self.assertEqual(calls["reset_widget_position"], [1])
            # 간결 모드 토글
            win.btn_concise.click()
            self.app.processEvents()
            self.assertEqual(calls["set_concise_mode"], [True])
            self.assertIn("ON", win.btn_concise.text())
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_update_tab_check_and_perform(self) -> None:
        calls: dict[str, int] = {"check": 0, "perform": 0}

        def _check():
            calls["check"] += 1
            return {
                "ok": True,
                "has_update": True,
                "latest_version": "1.15.4",
                "current_version": "1.15.4",
                "message": "새 버전 1.15.4 사용 가능",
                "notes": "## v1.15.4\n- 버그 수정",
            }

        def _perform():
            calls["perform"] += 1
            return {"ok": True, "message": "1.15.4 업데이트를 시작합니다."}

        win = self._make(actions={"check_update": _check, "perform_update": _perform})
        try:
            win.show_tab("update")
            self.app.processEvents()
            self.assertIn("1.15.4", win.update_current_label.text())
            self.assertFalse(win.btn_perform_update.isEnabled())
            win.btn_check_update.click()
            self.assertTrue(_qt_wait(lambda: win.last_update_result.get("latest_version") == "1.15.4", self.app))
            self.assertTrue(win.btn_perform_update.isEnabled())
            self.assertIn("1.15.4", win.update_release_label.text())
            self.assertIn("버그 수정", win.update_changelog_label.text())
            win.btn_perform_update.click()
            self.assertTrue(_qt_wait(lambda: calls["perform"] == 1, self.app))
            self.assertTrue(_qt_wait(lambda: "업데이트를 시작" in win.update_release_label.text(), self.app))
            self.assertEqual(calls["check"], 1)

            # 최신 버전이면 원클릭 버튼 비활성
            win._actions["check_update"] = lambda: {
                "ok": True,
                "has_update": False,
                "message": "현재 최신 버전(v1.15.4)입니다.",
                "notes": "",
            }
            win.btn_check_update.click()
            self.assertTrue(_qt_wait(lambda: "최신 버전" in win.update_release_label.text(), self.app))
            self.assertFalse(win.btn_perform_update.isEnabled())
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_logs_approvals_tab(self) -> None:
        decisions: list[tuple] = []
        actions = {
            "decide_approval": lambda aid, dec: decisions.append((aid, dec))
            or {"ok": True, "message": f"{dec} 완료"},
        }
        win = self._make(actions=actions)
        try:
            win.show_tab("logs")
            self.app.processEvents()
            self.assertEqual(len(win.approval_buttons), 1)
            self.assertIn("1건", win.approvals_count_label.text())
            from PySide6.QtWidgets import QLabel

            row_texts = [lbl.text() for lbl in win.approvals_panel.findChildren(QLabel)]
            self.assertTrue(any("파일 덮어쓰기" in t for t in row_texts), row_texts)
            aid, btn_ok, btn_no = win.approval_buttons[0]
            self.assertEqual(aid, "act-1")
            btn_ok.click()
            self.app.processEvents()
            self.assertEqual(decisions[-1], ("act-1", "approve"))
            btn_no.click()
            self.app.processEvents()
            self.assertEqual(decisions[-1], ("act-1", "reject"))
            self.assertIn("최근 작업", win.logs_title.text())
            self.assertIn("wake hit 아키야", win.logs_label.text())
            # 승인이 처리돼 목록이 비면 빈 안내 표시
            snap2 = _full_snapshot()
            snap2["approvals"] = []
            win.apply_snapshot(snap2)
            self.app.processEvents()
            self.assertEqual(len(win.approval_buttons), 0)
            self.assertIn("0건", win.approvals_count_label.text())
            self.assertFalse(win.approvals_empty_label.isHidden())
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_voice_tab_mic_devices_warning_and_actions(self) -> None:
        calls: dict[str, list] = {"select_mic_device": [], "restart_wake": 0, "open_voice_enroll": 0}
        actions = {
            "mic_devices": lambda: [
                {"name": "마이크(Voicemod)", "is_virtual": True},
                {"name": "USB Condenser Mic", "is_virtual": False},
            ],
            "select_mic_device": lambda name: calls["select_mic_device"].append(name) or {"ok": True, "message": f"mic {name or '기본'}"},
            "restart_wake": lambda: calls.__setitem__("restart_wake", calls["restart_wake"] + 1) or {"ok": True, "message": "호출어 재시작"},
            "open_voice_enroll": lambda: calls.__setitem__("open_voice_enroll", calls["open_voice_enroll"] + 1) or {"ok": True, "message": "등록 창"},
        }
        snap = _full_snapshot()
        snap["wake"].update({"device": "마이크(Voicemod)", "requested_device": "마이크(Voicemod)", "is_virtual_mic": True,
                             "mic_warning": "가상 마이크가 입력으로 잡혀 있어요."})
        win = self._make(snap=snap, actions=actions)
        try:
            win.apply_snapshot(snap)
            win.show_tab("voice")
            self.app.processEvents()
            # 스냅샷의 가상 마이크 경고 표시
            self.assertIn("가상 마이크", win.mic_warning_label.text())
            self.assertIn("호출어 상태", win.wake_status_label.text())
            # 장치 목록(시스템 기본 + 2개)과 가상 마이크 태그
            self.assertEqual(win.mic_combo.count(), 3)
            self.assertTrue(any("가상 마이크" in win.mic_combo.itemText(i) for i in range(win.mic_combo.count())))
            self.assertEqual(win.mic_combo.currentData(), "마이크(Voicemod)")
            # 실제 마이크 선택 → 경고 해제 + select_mic_device 호출
            idx = win.mic_combo.findData("USB Condenser Mic")
            win.mic_combo.setCurrentIndex(idx)
            self.app.processEvents()
            self.assertEqual(calls["select_mic_device"][-1], "USB Condenser Mic")
            self.assertNotIn("가상 마이크", win.mic_warning_label.text())
            # 호출어 재시작 · Voice ID 등록 열기
            win.btn_restart_wake.click()
            win.btn_voice_enroll.click()
            self.app.processEvents()
            self.assertEqual(calls["restart_wake"], 1)
            self.assertEqual(calls["open_voice_enroll"], 1)
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_appearance_state_and_old_contract_kept(self) -> None:
        win = self._make()
        try:
            win.show_and_raise()
            self.app.processEvents()
            self.assertTrue(win.is_refresh_active())
            self.assertTrue(win.appearance_slot.is_animating())
            win.apply_appearance_state({"base": "constructor", "emotion": "__proto__", "rms": 2.5})
            self.assertEqual(win.current_appearance(), {"base": "idle", "emotion": "neutral", "rms": 1.0})
            self.assertEqual(win.state_badge.text(), "대기 · 중립")
            win.apply_appearance_state({"base": "talking", "emotion": "happy", "rms": 0.3, "durationMs": 4000})
            self.assertEqual(win.current_appearance(), {"base": "talking", "emotion": "happy", "rms": 0.3})
            self.assertEqual(win.state_badge.text(), "말하는 중 · 기쁨")
            win.apply_appearance_state({"base": "working", "emotion": "sad", "rms": 0.5})
            # 로비 초상도 같은 외형 신호를 받는다
            self.assertEqual(win.lobby_portrait.appearance()["base"], "working")
            # 긴급 정지 버튼은 on_emergency_stop 콜백
            clicks: list[int] = []
            win._on_emergency_stop = lambda: clicks.append(1)
            win.stop_button.click()
            self.app.processEvents()
            self.assertEqual(clicks, [1])
            # 닫으면 타이머 정지
            win.close()
            self.app.processEvents()
            self.assertFalse(win._refresh_timer.isActive())
            self.assertFalse(win.appearance_slot.is_animating())
        finally:
            win.dispose()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
