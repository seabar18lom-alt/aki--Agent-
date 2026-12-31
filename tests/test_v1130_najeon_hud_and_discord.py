"""aki-agent v1.13.0 테스트 — 나전칠기(자개) 홀로그램 통합 HUD · 전신 로비 모드 · 디코 대리 모드.

1. 버전/문서/예시 설정/스펙 계약(1.13.0) + v1.2.0 보이스 전용 회귀 없음
2. `persona_tone` · `discord_proxy.*` 설정 검증과 저장 헬퍼 라운드트립
3. 순수 함수: 나전 팔레트·게이지·상태 칩·디코 뷰·로비 히트존·분위기 프리셋 대사·모델 선택
4. `aki_agent/discord_proxy.py`: 상태 머신 · 호출어 게이트(비포함 문장 LLM 0회·저장 0건) ·
   대화 전용 샌드박스(모든 고위험/파일/셸/파일럿/승인/업데이트/브라우저 도구 하드 차단) · 장치 탐지
5. PySide6 오프스크린: 5개 탭 전환 · 보이스 전용(텍스트 입력 위젯 0개) · 로비 진입/복귀(Esc·↩ 복귀 버튼) ·
   건전한 4개 히트존 & 3개 분위기 프리셋 반응 · 설정/업데이트/로그·승인/음성 탭 액션 · 디코 토글 ·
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

        self.assertEqual(aki_agent.__version__, "1.20.0")
        example = _example()
        self.assertEqual(example["version"], "1.20.0")
        self.assertEqual(example["persona_tone"], "default")
        dp = example["discord_proxy"]
        self.assertIs(dp["enabled"], False)
        self.assertEqual(dp["wake_word"], "아키야")
        self.assertEqual(dp["llm_model"], "qwen2.5:7b")
        self.assertEqual(dp["tts_profile"], "v3")
        self.assertIn("note", dp)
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
        self.assertIn("# aki-agent v1.20.0", readme)
        self.assertIn("v1.13.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.13.0.md", readme)
        # 이전 버전 기록은 README에 그대로 남아 있어야 한다(기존 계약 테스트).
        self.assertIn("v1.12.1 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.12.1.md", readme)
        for token in ("나전칠기", "로비", "디코 대리 모드", "VB-Cable", "보이스 전용"):
            self.assertIn(token, readme, token)

        spec_text = (PKG_ROOT / "AkiAgent.spec").read_text(encoding="utf-8")
        self.assertIn("aki_agent.discord_proxy", spec_text)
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
            "discord_toggle",
            "_start_discord_proxy_runtime",
            "_proxy_chat",
            "_proxy_speak",
            "_open_voice_enroll_dialog",
            "set_discord_proxy_enabled",
            "SandboxedToolRegistry",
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

    def test_discord_proxy_validation(self) -> None:
        from aki_agent.config import ConfigError, load_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(
                root,
                agent_json={
                    "version": "1.12.1",
                    "discord_proxy": {
                        "enabled": True,
                        "wake_word": "아키야",
                        "llm_model": "qwen2.5:7b",
                        "stt_backend": "auto",
                        "listen_device": "스테레오 믹스 (Realtek)",
                        "speak_device": "CABLE Input (VB-Audio Virtual Cable)",
                        "sample_rate": 16000,
                    },
                },
            )
            cfg = load_config(base_dir=root)
            self.assertTrue(cfg.discord_proxy["enabled"])
            self.assertEqual(cfg.discord_proxy["sample_rate"], 16000)

        bad_cases = (
            {"enabled": "yes"},
            {"wake_word": ""},
            {"llm_model": 123},
            {"stt_backend": "whisper_magic"},
            {"listen_device": 5},
            {"sample_rate": 100},
            {"sample_rate": True},
        )
        for bad in bad_cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                _copy_config_tree(root, agent_json={"version": "1.12.1", "discord_proxy": bad})
                with self.assertRaises(ConfigError, msg=str(bad)):
                    load_config(base_dir=root)

    def test_update_helpers_roundtrip_preserve_other_keys(self) -> None:
        from aki_agent.config import (
            load_config,
            update_agent_preferences,
            update_discord_proxy_config,
            update_persona_tone,
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.12.1", "user_custom": "keep-me"})
            self.assertEqual(update_persona_tone(root, tone="night"), "night")
            changes = update_discord_proxy_config(
                root,
                enabled=True,
                speak_device="CABLE Input (VB-Audio Virtual Cable)",
                listen_device="스테레오 믹스",
                sample_rate=16000,
            )
            self.assertTrue(changes["enabled"])
            pref = update_agent_preferences(root, concise_mode=True, browser_backend="playwright")
            self.assertEqual(pref["browser_backend"], "playwright")

            data = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(data["user_custom"], "keep-me")
            self.assertEqual(data["persona_tone"], "night")
            self.assertEqual(data["discord_proxy"]["speak_device"], "CABLE Input (VB-Audio Virtual Cable)")
            self.assertEqual(data["discord_proxy"]["listen_device"], "스테레오 믹스")
            self.assertTrue(data["brain"]["concise_mode"])
            self.assertEqual(data["tools"]["browser_backend"], "playwright")

            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.persona_tone, "night")
            self.assertTrue(cfg.discord_proxy["enabled"])

            with self.assertRaises(Exception):
                update_persona_tone(root, tone="weird")
            with self.assertRaises(Exception):
                update_agent_preferences(root, browser_backend="explorer")

    def test_controller_discord_proxy_and_preferences(self) -> None:
        from aki_agent.config import load_config
        from aki_agent.tray_app import TrayController

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _copy_config_tree(root, agent_json={"version": "1.12.1", "user_custom": "keep-me"})
            cfg = load_config(base_dir=root)
            controller = TrayController(base_dir=root, cfg=cfg)
            try:
                # 기본 OFF
                self.assertFalse(controller.discord_proxy_status()["enabled"])
                self.assertEqual(controller.discord_proxy_status()["state"], "off")

                controller.refresh_discord_devices()
                # 이 환경에는 VB-Cable이 없다 → 켜도 '장치 미설치'로 안전하게 멈춘다
                status = controller.set_discord_proxy_enabled(True)
                self.assertTrue(status["enabled"])
                self.assertIn(status["state"], ("device_missing", "listening"))
                if status["state"] == "device_missing":
                    self.assertIn("VB-Cable", status["hint"])
                off = controller.set_discord_proxy_enabled(False)
                self.assertEqual(off["state"], "off")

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
                    "discord_proxy",
                    "discord_devices",
                    "persona_tone",
                    "concise_mode",
                    "approvals",
                    "recent_logs",
                    "version",
                ):
                    self.assertIn(key, snap, key)
                self.assertEqual(snap["persona_tone"], "friendly")
                self.assertEqual(snap["version"], "1.20.0")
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
            "discord_proxy": {"enabled": True, "state": "listening", "state_label": "흘려듣기"},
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

    def test_discord_proxy_view(self) -> None:
        from aki_agent import hud_window as hw

        view = hw.build_discord_proxy_view({"discord_proxy": {"enabled": False, "state": "off"}})
        self.assertFalse(view["enabled"])
        self.assertEqual(view["state_label"], "꺼짐")
        self.assertEqual(view["toggle_text"], "디코 대리 모드 OFF")
        view2 = hw.build_discord_proxy_view(
            {"discord_proxy": {"enabled": True, "state": "device_missing", "hint": "VB-Cable을 설치하세요"}}
        )
        self.assertTrue(view2["enabled"])
        self.assertTrue(view2["device_missing"])
        self.assertEqual(view2["state_label"], "장치 미설치")
        self.assertIn("VB-Cable", view2["hint"])
        self.assertEqual(view2["toggle_text"], "디코 대리 모드 ON")
        # None 안전
        self.assertFalse(hw.build_discord_proxy_view(None)["enabled"])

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
# 4. 디코 대리 모드 (Discord Proxy Mode) — 순수 엔진·샌드박스
# ---------------------------------------------------------------------------


class TestDiscordProxySandbox(unittest.TestCase):
    HARD_BLOCKED_SAMPLES = (
        "file.read",
        "file.search",
        "file.write",
        "shell.exec",
        "shell.read",
        "pilot.execute",
        "pilot.hotkey",
        "pilot.status",
        "approval.list",
        "approval.decide",
        "agent.update",
        "agent.task",
        "agent.say",
        "browser.open",
        "browser.click",
        "browser.type",
        "browser.extract",
        "browser.links",
        "browser.screenshot",
        "browser.status",
        "app.launch",
        "comfy.generate",
        "skydive.task",
        "unknown.tool",
        "",
        None,
    )

    def test_hard_blocked_tools(self) -> None:
        from aki_agent.discord_proxy import (
            discord_proxy_block_reason,
            is_tool_allowed_in_discord_proxy,
            is_tool_blocked_in_discord_proxy,
        )

        for name in self.HARD_BLOCKED_SAMPLES:
            self.assertTrue(is_tool_blocked_in_discord_proxy(name), repr(name))
            self.assertFalse(is_tool_allowed_in_discord_proxy(name), repr(name))
            self.assertTrue(discord_proxy_block_reason(name).strip())
        # 대소문자·공백 변형도 차단
        self.assertTrue(is_tool_blocked_in_discord_proxy(" File.Read "))
        self.assertTrue(is_tool_blocked_in_discord_proxy("SHELL.EXEC"))
        # 대화 보조 읽기 전용 allowlist만 허용
        # v1.20.0: 무해한 공개 조회 도구(web.*) 4종이 추가되고, 하연님 기억·일정 도구(memory.*·reminder.*)는 비공개로 전환
        for safe in (
            "time.now",
            "system.stats",
            "ollama.list_models",
            "wake.status",
            "web.weather",
            "web.fx",
            "web.news",
            "web.wiki",
        ):
            self.assertFalse(is_tool_blocked_in_discord_proxy(safe), safe)
        for private in ("memory.search", "memory.save", "reminder.list", "reminder.status", "reminder.add"):
            self.assertTrue(is_tool_blocked_in_discord_proxy(private), private)
            self.assertTrue(discord_proxy_block_reason(private).strip())
        self.assertIn("사적인", discord_proxy_block_reason("memory.search"))

    def test_filter_schemas_and_sandboxed_registry(self) -> None:
        from aki_agent.discord_proxy import SandboxedToolRegistry, filter_tool_schemas_for_discord_proxy
        from aki_agent.tool_registry import ToolRegistry

        schemas = [
            {"type": "function", "function": {"name": "time.now", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "file.read", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "shell.exec", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "pilot.execute", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "agent.update", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "browser.open", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "approval.decide", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "mystery.tool", "parameters": {"type": "object"}}},
        ]
        kept = filter_tool_schemas_for_discord_proxy(schemas)
        self.assertEqual([s["function"]["name"] for s in kept], ["time.now"])
        self.assertEqual(filter_tool_schemas_for_discord_proxy("bad"), [])

        calls: list[str] = []

        def _mk_registry() -> ToolRegistry:
            reg = ToolRegistry()
            reg.register(name="time.now", handler=lambda: {"now": "12:00"}, description="현재 시각")
            for name in ("file.read", "shell.exec", "pilot.execute", "agent.update", "browser.open", "approval.decide"):
                reg.register(
                    name=name,
                    handler=lambda _n=name: calls.append(_n) or {"ran": _n},
                    description=name,
                    risk_level="read_only",
                )
            return reg

        blocked_seen: list[str] = []
        inner = _mk_registry()
        sandbox = SandboxedToolRegistry(inner, on_block=lambda name, _reason: blocked_seen.append(name))
        self.assertEqual(sandbox.names(include_disabled=False), ["time.now"])
        self.assertEqual([s.name for s in sandbox.list_tools()], ["time.now"])
        self.assertEqual([s["function"]["name"] for s in sandbox.tool_schemas()], ["time.now"])
        self.assertIsNone(sandbox.get("file.read"))
        self.assertIsNotNone(sandbox.get("time.now"))

        # 차단 도구 invoke → 내부 핸들러 절대 호출 안 됨
        for name in ("file.read", "shell.exec", "pilot.execute", "agent.update", "browser.open", "approval.decide", "nope.unknown"):
            res = sandbox.invoke(name, {})
            self.assertFalse(res.ok)
            self.assertEqual(res.status, "blocked")
        self.assertEqual(calls, [])
        self.assertEqual(len(blocked_seen), 7)
        # 허용 도구는 정상 실행
        ok = sandbox.invoke("time.now", {})
        self.assertTrue(ok.ok)
        self.assertEqual(ok.output, {"now": "12:00"})

    def test_device_detection_helpers(self) -> None:
        from aki_agent import discord_proxy as dp

        self.assertTrue(dp.is_vb_cable_device_name("CABLE Input (VB-Audio Virtual Cable)"))
        self.assertTrue(dp.is_vb_cable_speak_device("CABLE Input (VB-Audio Virtual Cable)"))
        self.assertFalse(dp.is_vb_cable_speak_device("CABLE Output (VB-Audio Virtual Cable)"))
        self.assertTrue(dp.is_loopback_listen_device("스테레오 믹스 (Realtek(R) Audio)"))
        self.assertTrue(dp.is_loopback_listen_device("Stereo Mix (Realtek)"))
        self.assertFalse(dp.is_loopback_listen_device("USB Condenser Mic"))
        self.assertEqual(
            dp.pick_speak_device(["스피커 (Realtek)", "CABLE Input (VB-Audio Virtual Cable)"]),
            "CABLE Input (VB-Audio Virtual Cable)",
        )
        self.assertEqual(dp.pick_speak_device(["스피커 (Realtek)"]), "")
        self.assertEqual(
            dp.pick_listen_device(["마이크 (Realtek)", "스테레오 믹스 (Realtek)"]), "스테레오 믹스 (Realtek)"
        )
        # 장치 없음 → 장치 미설치 + 친절한 안내
        probe_missing = dp.probe_vb_cable_devices(
            devices={"inputs": [{"name": "마이크(Realtek)"}], "outputs": [{"name": "스피커(Realtek)"}]}
        )
        self.assertFalse(probe_missing["vb_cable_present"])
        self.assertFalse(probe_missing["ready"])
        self.assertIn("VB-Cable", probe_missing["hint"])
        # VB-Cable 있음 → 준비 완료
        probe_ok = dp.probe_vb_cable_devices(
            devices={
                "inputs": [{"name": "스테레오 믹스 (Realtek)"}],
                "outputs": [{"name": "CABLE Input (VB-Audio Virtual Cable)"}],
            }
        )
        self.assertTrue(probe_ok["vb_cable_present"])
        self.assertTrue(probe_ok["ready"])
        self.assertEqual(probe_ok["speak_device"], "CABLE Input (VB-Audio Virtual Cable)")
        self.assertEqual(probe_ok["listen_device"], "스테레오 믹스 (Realtek)")
        self.assertEqual(probe_ok["hint"], "")

    def test_wake_word_extraction(self) -> None:
        from aki_agent import discord_proxy as dp

        self.assertTrue(dp.contains_wake_word("아키야 오늘 날씨 어때?"))
        self.assertTrue(dp.contains_wake_word("어 아키야,"))
        self.assertTrue(dp.contains_wake_word("아키 야 뭐해"))
        self.assertFalse(dp.contains_wake_word("오늘 날씨 어때?"))
        self.assertEqual(dp.strip_wake_word("아키야 오늘 날씨 어때?")[1], "오늘 날씨 어때?")
        self.assertEqual(dp.strip_wake_word("아키야, 뭐해?")[1], "뭐해?")
        self.assertEqual(dp.strip_wake_word("아키야")[1], "")
        self.assertFalse(dp.strip_wake_word("그냥 대화")[0])
        self.assertTrue(dp.strip_wake_word("아키 야 뭐해")[0])
        self.assertEqual(dp.strip_wake_word("아키 야 뭐해")[1], "뭐해")


class TestDiscordProxyEngine(unittest.TestCase):
    def _engine(self, *, probe=None, chat=None, speak=None, stt=None, enabled=False):
        from aki_agent.discord_proxy import DiscordProxyEngine

        return DiscordProxyEngine(
            {"enabled": enabled, "wake_word": "아키야", "llm_model": "qwen2.5:7b", "tts_profile": "v3"},
            chat_fn=chat,
            speak_fn=speak,
            stt_fn=stt,
            device_probe=probe,
        )

    @staticmethod
    def _ready_probe() -> dict:
        return {
            "ready": True,
            "vb_cable_present": True,
            "speak_device": "CABLE Input (VB-Audio Virtual Cable)",
            "listen_device": "스테레오 믹스 (Realtek)",
            "missing": [],
            "hint": "",
        }

    def test_default_off_and_state_machine(self) -> None:
        from aki_agent import discord_proxy as dp

        chat_calls: list[str] = []
        engine = self._engine(chat=lambda p: chat_calls.append(p) or "답", speak=lambda t: True, probe=self._ready_probe)
        self.assertFalse(engine.enabled)
        self.assertEqual(engine.state, dp.STATE_OFF)
        self.assertEqual(engine.state_label(), "꺼짐")
        # 꺼져 있으면 발화가 와도 아무 것도 하지 않는다
        res = engine.handle_transcript("아키야 오늘 뭐 해?")
        self.assertFalse(res["handled"])
        self.assertEqual(res["action"], "disabled")
        self.assertEqual(chat_calls, [])
        self.assertEqual(engine.stats["saved"], 0)

        status = engine.set_enabled(True)
        self.assertTrue(status["enabled"])
        self.assertEqual(status["state"], dp.STATE_LISTENING)
        self.assertEqual(status["state_label"], "흘려듣기")
        self.assertEqual(status["llm_model"], "qwen2.5:7b")
        self.assertEqual(status["tts_profile"], "v3")
        self.assertEqual(status["speak_device"], "CABLE Input (VB-Audio Virtual Cable)")
        self.assertTrue(status["vb_cable_present"])
        self.assertEqual(status["saved_transcripts"], 0)

        off = engine.toggle()
        self.assertFalse(off["enabled"])
        self.assertEqual(off["state"], dp.STATE_OFF)

    def test_device_missing_state_and_hint(self) -> None:
        from aki_agent import discord_proxy as dp

        missing_probe = {
            "ready": False,
            "vb_cable_present": False,
            "speak_device": "",
            "listen_device": "",
            "missing": ["vb_cable"],
            "hint": "",
        }
        engine = self._engine(probe=lambda: missing_probe, chat=lambda p: "x", speak=lambda t: True)
        status = engine.set_enabled(True)
        self.assertTrue(status["enabled"])
        self.assertEqual(status["state"], dp.STATE_DEVICE_MISSING)
        self.assertEqual(status["state_label"], "장치 미설치")
        self.assertTrue(status["device_missing"])
        self.assertIn("VB-Cable", status["hint"])  # 빈 hint여도 안전한 기본 안내를 채운다
        # 장치 미설치 상태에서는 응답 파이프라인이 돌지 않는다
        res = engine.handle_transcript("아키야 뭐해")
        self.assertFalse(res["handled"])
        self.assertEqual(res["action"], "device_missing")

        # probe 예외도 장치 미설치로 안전 처리
        def boom():
            raise RuntimeError("audio boom")

        engine2 = self._engine(probe=boom)
        st2 = engine2.set_enabled(True)
        self.assertEqual(st2["state"], dp.STATE_DEVICE_MISSING)
        self.assertIn("확인하지 못했어요", st2["hint"])

    def test_no_wake_word_ignored_no_llm_no_save(self) -> None:
        from aki_agent import discord_proxy as dp

        chat_calls: list[str] = []
        speak_calls: list[str] = []
        engine = self._engine(
            chat=lambda p: chat_calls.append(p) or "답",
            speak=lambda t: speak_calls.append(t) or True,
            probe=self._ready_probe,
        )
        engine.set_enabled(True)
        for line in ("오늘 날씨 어때?", "하하하 그렇구나", "", "   "):
            res = engine.handle_transcript(line)
            self.assertFalse(res["handled"], line)
            self.assertEqual(res["action"], "ignored")
            self.assertFalse(res["llm_called"])
            self.assertFalse(res["saved"])
        self.assertEqual(chat_calls, [])
        self.assertEqual(speak_calls, [])
        self.assertEqual(engine.stats["llm_calls"], 0)
        self.assertEqual(engine.stats["saved"], 0)
        self.assertEqual(engine.stats["ignored"], 4)
        status = engine.status()
        self.assertEqual(status["saved_transcripts"], 0)
        self.assertEqual(status["ignored_count"], 4)
        self.assertEqual(status["llm_calls"], 0)
        # 흘려듣기 상태 유지
        self.assertEqual(engine.state, dp.STATE_LISTENING)

    def test_wake_word_triggers_llm_and_tts(self) -> None:
        from aki_agent import discord_proxy as dp

        chat_calls: list[str] = []
        speak_calls: list[str] = []
        seen_states: list[str] = []
        engine = self._engine(
            chat=lambda p: chat_calls.append(p) or "오늘은 맑아요!",
            speak=lambda t: speak_calls.append(t) or True,
            probe=self._ready_probe,
        )
        engine._on_state_change = seen_states.append
        engine.set_enabled(True)
        res = engine.handle_transcript("아키야, 오늘 날씨 어때?")
        self.assertTrue(res["handled"])
        self.assertEqual(res["action"], "responded")
        self.assertTrue(res["llm_called"])
        self.assertFalse(res["saved"])
        self.assertTrue(res["spoken"])
        self.assertEqual(res["prompt"], "오늘 날씨 어때?")
        # v1.20.0: LLM에는 최근 대화·대리 모드 지침이 붙은 프롬프트로 전달된다(발화는 그대로 포함).
        self.assertEqual(len(chat_calls), 1)
        self.assertIn("오늘 날씨 어때?", chat_calls[0])
        self.assertIn("디스코드 대리 모드", chat_calls[0])
        self.assertEqual(speak_calls, ["오늘은 맑아요!"])
        self.assertIn(dp.STATE_RESPONDING, seen_states)
        # 응답 후 다시 흘려듣기
        self.assertEqual(engine.state, dp.STATE_LISTENING)
        self.assertEqual(engine.stats["llm_calls"], 1)
        self.assertEqual(engine.stats["tts_calls"], 1)
        self.assertEqual(engine.stats["replies"], 1)
        self.assertEqual(engine.stats["saved"], 0)
        self.assertEqual(engine.status()["last_reply"], "오늘은 맑아요!")

        # 호출어만 부르면 LLM 없이 짧은 대답
        res2 = engine.handle_transcript("아키야")
        self.assertTrue(res2["handled"])
        self.assertEqual(res2["action"], "called")
        self.assertFalse(res2["llm_called"])
        self.assertEqual(res2["reply"], dp.DEFAULT_CALL_REPLY)
        self.assertEqual(len(chat_calls), 1)
        # 평소 대화는 여전히 무시
        # v1.20.0: 방금 대화 직후에는 '연속 대화'로 이어받으므로, 무시 검증은 연속 대화를 끈 엔진으로 확인한다.
        quiet = self._engine(
            chat=lambda p: chat_calls.append(p) or "네",
            speak=lambda t: True,
            probe=self._ready_probe,
        )
        quiet.update_config(follow_up_sec=0)
        quiet.set_enabled(True)
        quiet.handle_transcript("아키야 뭐 해")
        before = len(chat_calls)
        quiet.handle_transcript("그냥 수다")
        self.assertEqual(len(chat_calls), before)

    def test_audio_gate_skips_stt_when_disabled(self) -> None:
        stt_calls: list[bytes] = []
        engine = self._engine(
            chat=lambda p: "응답",
            speak=lambda t: True,
            stt=lambda pcm: stt_calls.append(pcm) or "아키야 뭐 해?",
            probe=self._ready_probe,
        )
        # 꺼짐: STT도 하지 않는다
        res = engine.handle_audio(b"\x00\x01" * 10)
        self.assertFalse(res["handled"])
        self.assertEqual(stt_calls, [])
        # 켜짐: STT → 호출어 포함 → 응답
        engine.set_enabled(True)
        res2 = engine.handle_audio(b"\x00\x01" * 10)
        self.assertTrue(res2["handled"])
        self.assertEqual(res2["action"], "responded")
        self.assertEqual(len(stt_calls), 1)
        self.assertEqual(engine.stats["stt_calls"], 1)

    def test_all_high_risk_tools_hard_blocked_in_engine(self) -> None:
        invoker_calls: list[tuple] = []

        def invoker(name, args):
            invoker_calls.append((name, args))
            return {"ran": name}

        engine = self._engine(chat=lambda p: "응", speak=lambda t: True, probe=self._ready_probe)
        engine._tool_invoker = invoker
        engine.set_enabled(True)

        blocked_names = (
            "file.read",
            "file.search",
            "shell.exec",
            "shell.read",
            "pilot.execute",
            "pilot.hotkey",
            "pilot.status",
            "approval.list",
            "approval.decide",
            "agent.update",
            "agent.task",
            "browser.open",
            "browser.click",
            "browser.type",
            "browser.extract",
            "browser.links",
            "browser.screenshot",
            "mystery.unknown",
        )
        for name in blocked_names:
            res = engine.handle_tool_call(name, {"cmd": "rm -rf /"})
            self.assertFalse(res["ok"], name)
            self.assertTrue(res["blocked"], name)
            self.assertEqual(res["result"], None)
        self.assertEqual(invoker_calls, [])
        self.assertEqual(engine.stats["blocked_tools"], len(blocked_names))
        self.assertEqual(engine.status()["blocked_count"], len(blocked_names))
        self.assertEqual(len(engine.recent_blocked(50)), len(blocked_names))

        # 허용 도구는 invoker로 실행
        ok = engine.handle_tool_call("time.now", {})
        self.assertTrue(ok["ok"])
        self.assertFalse(ok["blocked"])
        self.assertEqual(invoker_calls[-1][0], "time.now")

    def test_tool_calls_returned_by_chat_are_filtered(self) -> None:
        """chat_fn이 dict로 tool_calls를 돌려줘도 차단 도구는 절대 실행되지 않는다(이중 방어)."""
        invoker_calls: list[str] = []
        engine = self._engine(
            chat=lambda p: {
                "reply": "파일은 못 지워요.",
                "tool_calls": [
                    {"name": "file.delete", "arguments": {"path": "C:/Windows"}},
                    {"name": "shell.exec", "arguments": {"cmd": "del /f /s"}},
                ],
            },
            speak=lambda t: True,
            probe=self._ready_probe,
        )
        engine._tool_invoker = lambda name, args: invoker_calls.append(name)
        engine.set_enabled(True)
        res = engine.handle_transcript("아키야 내 파일 다 지워줘")
        self.assertTrue(res["handled"])
        self.assertEqual(res["blocked_tools"], ["file.delete", "shell.exec"])
        self.assertEqual(invoker_calls, [])
        self.assertGreaterEqual(engine.stats["blocked_tools"], 2)
        self.assertEqual(engine.state, "listening")

    def test_engine_config_update_and_snapshot(self) -> None:
        engine = self._engine(probe=self._ready_probe)
        st = engine.update_config(enabled=True, speak_device="CABLE Input (VB-Audio Virtual Cable)")
        self.assertTrue(st["enabled"])
        self.assertEqual(st["state"], "listening")
        self.assertEqual(engine.config.speak_device, "CABLE Input (VB-Audio Virtual Cable)")
        # 알 수 없는 키는 무시
        engine.update_config(evil_key="x")
        self.assertFalse(hasattr(engine.config, "evil_key"))
        # config에서 DiscordProxyConfig 생성
        from aki_agent.discord_proxy import DiscordProxyConfig

        cfg = DiscordProxyConfig.from_mapping({"enabled": "true", "wake_word": " ", "sample_rate": 99999})
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.wake_word, "아키야")  # 빈 값은 기본값
        self.assertEqual(cfg.sample_rate, 16000)  # 범위 밖은 기본값

    def test_build_proxy_wake_config(self) -> None:
        from aki_agent.discord_proxy import build_discord_proxy_wake_config
        from aki_agent.wake_word import WakeWordConfig

        base = WakeWordConfig(enabled=True, phrases=["아키야", "헤이 아키"], input_device="USB Mic")
        wcfg = build_discord_proxy_wake_config(base, {"wake_word": "아키야"}, listen_device="스테레오 믹스")
        self.assertTrue(wcfg.enabled)
        # v1.19.5: 기본 호출어는 일반 마이크와 같은 유사 발음 변형까지 인식한다.
        # v1.20.0: 기본 호출어일 때는 하연님을 부르는 이름(기본 하연·희연)도 리스너 호출어에 함께 넣는다.
        self.assertEqual(wcfg.phrases[:6], ["아키야", "아키아", "아기야", "악기야", "아키", "aki"])
        self.assertEqual(wcfg.phrases[6:], ["하연", "하연아", "하연야", "하연님", "하연씨", "희연", "희연아", "희연야", "희연님", "희연씨"])
        self.assertEqual(wcfg.ack_phrases, [])
        self.assertEqual(wcfg.input_device, "스테레오 믹스")
        # 커스텀 호출어에는 아키 변형을 끌어오지 않는다.
        wcfg_custom = build_discord_proxy_wake_config(base, {"wake_word": "별이야"})
        self.assertEqual(wcfg_custom.phrases, ["별이야"])
        # 원본은 바뀌지 않는다
        self.assertEqual(base.input_device, "USB Mic")
        self.assertEqual(base.phrases, ["아키야", "헤이 아키"])


# ---------------------------------------------------------------------------
# 5. PySide6 오프스크린 — 나전칠기 HUD · 로비 · 디스코드 토글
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
        "discord_proxy": {"enabled": False, "state": "off", "state_label": "꺼짐"},
        "discord_devices": {
            "inputs": [
                {"name": "스테레오 믹스 (Realtek)", "is_loopback": True, "is_virtual": False},
                {"name": "마이크 (Realtek)", "is_loopback": False, "is_virtual": False},
            ],
            "outputs": [
                {"name": "CABLE Input (VB-Audio Virtual Cable)", "is_vb_cable": True, "is_virtual": True},
                {"name": "스피커 (Realtek)", "is_vb_cable": False, "is_virtual": False},
            ],
        },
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
            # 홈: 게이지 4개 + 상태 칩 5개 + 긴급 정지 + 디코 토글
            self.assertEqual(list(win.gauges), ["CPU", "RAM", "VRAM", "GPU"])
            self.assertEqual(list(win.chip_labels), ["ollama", "wake", "voice_id", "pilot", "browser"])
            self.assertIn("긴급 정지", win.stop_button.text())
            self.assertEqual(win.discord_toggle.objectName(), "discordToggle")
            self.assertFalse(win.discord_toggle.isChecked())
            self.assertEqual(win.discord_toggle.text(), "디코 대리 모드 OFF")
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

    def test_home_discord_toggle_and_devices(self) -> None:
        toggle_calls: list[bool] = []

        def _toggle(enabled: bool) -> dict:
            toggle_calls.append(enabled)
            if enabled:
                return {"enabled": True, "state": "listening", "state_label": "흘려듣기", "speak_device": "CABLE Input", "listen_device": "스테레오 믹스"}
            return {"enabled": False, "state": "off", "state_label": "꺼짐"}

        dev_calls: list[tuple] = []
        win = self._make(
            actions={
                "discord_toggle": _toggle,
                "set_discord_devices": lambda **kw: dev_calls.append(kw) or {"ok": True, "message": "장치 저장"},
            }
        )
        try:
            # show()를 부르면 백그라운드 스냅샷이 다시 들어와 상태가 되돌아갈 수 있으므로 보이지 않은 채로 버튼을 조작한다.
            self.app.processEvents()
            # 스냅샷의 장치 목록으로 콤보가 채워진다 (자동 + 2개씩)
            self.assertEqual(win.discord_listen_combo.count(), 3)
            self.assertEqual(win.discord_speak_combo.count(), 3)
            self.assertTrue(any("VB-Cable" in win.discord_speak_combo.itemText(i) for i in range(3)))
            # 토글 ON 클릭 → 액션 호출 + 상태 표시 갱신
            win.discord_toggle.click()
            self.app.processEvents()
            self.assertEqual(toggle_calls, [True])
            self.assertTrue(win.discord_toggle.isChecked())
            self.assertEqual(win.discord_toggle.text(), "디코 대리 모드 ON")
            self.assertIn("흘려듣기", win.discord_state_label.text())
            self.assertIn("샌드박스", win.discord_hint_label.text())
            # 토글 OFF
            win.discord_toggle.click()
            self.app.processEvents()
            self.assertEqual(toggle_calls, [True, False])
            self.assertFalse(win.discord_toggle.isChecked())
            self.assertEqual(win.discord_toggle.text(), "디코 대리 모드 OFF")
            self.assertIn("꺼짐", win.discord_state_label.text())
            # 장치 변경 → set_discord_devices 호출
            idx = win.discord_speak_combo.findData("CABLE Input (VB-Audio Virtual Cable)")
            self.assertGreaterEqual(idx, 0)
            win.discord_speak_combo.setCurrentIndex(idx)
            self.app.processEvents()
            self.assertTrue(any(c.get("speak_device") == "CABLE Input (VB-Audio Virtual Cable)" for c in dev_calls))

            # 장치 미설치 상태 스냅샷 → 안내 문구 표시
            snap_missing = _full_snapshot()
            snap_missing["discord_proxy"] = {
                "enabled": True,
                "state": "device_missing",
                "state_label": "장치 미설치",
                "hint": "VB-Cable 가상 마이크를 설치해 주세요.",
            }
            win.apply_snapshot(snap_missing)
            self.app.processEvents()
            self.assertTrue(win.discord_toggle.isChecked())
            self.assertIn("장치 미설치", win.discord_state_label.text())
            self.assertIn("VB-Cable", win.discord_hint_label.text())
            win.close()
            self.app.processEvents()
        finally:
            win.dispose()
            self.app.processEvents()

    def test_discord_devices_loaded_via_callback_when_snapshot_empty(self) -> None:
        snap = _full_snapshot()
        snap["discord_devices"] = {"inputs": [], "outputs": []}
        dev_calls: list[int] = []

        def _devices():
            dev_calls.append(1)
            return {
                "inputs": [{"name": "스테레오 믹스 (Realtek)", "is_loopback": True}],
                "outputs": [{"name": "CABLE Input (VB-Audio Virtual Cable)", "is_vb_cable": True}],
            }

        win = self._make(snap=snap, actions={"discord_devices": _devices})
        try:
            win.apply_snapshot(snap)
            self.app.processEvents()
            self.assertEqual(len(dev_calls), 1)
            self.assertEqual(win.discord_listen_combo.count(), 2)
            self.assertEqual(win.discord_speak_combo.count(), 2)
            # 다음 스냅샷(여전히 빈 목록)에서도 다시 호출하지 않는다
            win.apply_snapshot(snap)
            self.app.processEvents()
            self.assertEqual(len(dev_calls), 1)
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
