"""aki-agent v1.21.0 테스트 — 🎙️ 디코 대리 모드 호출어 유사 발음 변형 인식.

1. 버전/문서/체인지로그/README/예시 설정/PWA 계약(1.21.0)
2. 변형 6개(아키야·아키아·아기야·악기야·아키·aki) 인식 — 대소문자·공백·문장부호 무시 + 긴 구문 우선 strip
3. 무관한 단어 거부(아키텍처·making) · 조사 결합(아키가)
4. 커스텀 wake_word 비오염(별이야) · 선택적 wake_phrases
5. DiscordProxyEngine 종단 — 변형 발화 응답 / 호출어 없는 문장 ignored_count·llm_calls 0·saved_transcripts 0
6. 샌드박스 하드 차단 유지(file.*·shell.*·pilot.* 등)
7. 설정 저장(update_discord_proxy_config(wake_phrases=...)) 다른 키 보존
8. build_discord_proxy_wake_config — 기본 변형 6개 / 커스텀 이름만
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import aki_agent
from aki_agent.config import ConfigError, load_config, update_discord_proxy_config
from aki_agent import discord_proxy as dp

PKG_ROOT = Path(__file__).resolve().parent.parent
TEST_TOKEN = "v1193-secret-token-0123456789abcdef"


def _example() -> dict:
    return json.loads((PKG_ROOT / "config" / "agent.example.json").read_text(encoding="utf-8"))


def _web(name: str) -> str:
    return (PKG_ROOT / "web" / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. 버전/문서 계약
# ---------------------------------------------------------------------------
class TestV1193Contract(unittest.TestCase):
    def test_version_example_changelog_readme_web_contract(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.21.0")
        example = _example()
        self.assertEqual(example["version"], "1.21.0")
        dp_ex = example["discord_proxy"]
        self.assertEqual(dp_ex["wake_word"], "아키야")
        self.assertEqual(dp_ex["wake_phrases"], [])
        # v1.21.0: 디코 대리 모드 자체는 바뀌지 않았다 — 예시 설정의 discord_proxy.note는 v1.19.5 문구 그대로다.
        self.assertIn("v1.19.5", dp_ex["note"])
        for token in ("wake_phrases", "아키아", "악기야", "aki", "별이야", "샌드박스"):
            self.assertIn(token, dp_ex["note"], token)

        changelog = PKG_ROOT / "CHANGELOG_v1.21.0.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "아키야",
            "아키아",
            "아기야",
            "악기야",
            "아키",
            "aki",
            "긴 구문",
            "wake_phrases",
            "별이야",
            "saved_transcripts",
            "샌드박스",
            "pc-remote-v1210",
            "한계",
        ):
            self.assertIn(token, text, token)

        readme = (PKG_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("# aki-agent v1.21.0", readme)
        self.assertIn("v1.21.0 핵심 변경", readme)
        self.assertIn("CHANGELOG_v1.21.0.md", readme)
        self.assertIn("wake_phrases", readme)
        self.assertIn("아키아", readme)
        # 이전 버전 기록은 그대로 남아 있어야 한다.
        self.assertIn("CHANGELOG_v1.19.2.md", readme)
        self.assertIn("CHANGELOG_v1.13.0.md", readme)

        index = _web("index.html")
        self.assertIn("aki-agent v1.21.0", index)
        self.assertIn(">v1.21.0<", index)
        for name in ("manifest.json", "manifest.webmanifest"):
            manifest = json.loads(_web(name))
            self.assertIn("v1.21.0", manifest["description"])
        sw = _web("sw.js")
        self.assertIn("pc-remote-v1210", sw)
        self.assertNotIn("pc-remote-v1192", sw)

    def test_default_variant_list_matches_normal_mic(self) -> None:
        from aki_agent.wake_word import DEFAULT_WAKE_PHRASES

        self.assertEqual(tuple(dp.DISCORD_PROXY_DEFAULT_WAKE_PHRASES), tuple(DEFAULT_WAKE_PHRASES))
        self.assertEqual(
            tuple(dp.DISCORD_PROXY_DEFAULT_WAKE_PHRASES),
            ("아키야", "아키아", "아기야", "악기야", "아키", "aki"),
        )


# ---------------------------------------------------------------------------
# 2. 변형 인식 · 긴 구문 우선 strip
# ---------------------------------------------------------------------------
class TestWakeWordVariants(unittest.TestCase):
    def test_all_six_default_variants_recognized(self) -> None:
        cases = [
            ("아키야 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("아키아 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("아기야 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("악기야 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("아키 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("aki what time is it?", "what time is it?"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertTrue(dp.contains_wake_word(text))
                has, rest = dp.strip_wake_word(text)
                self.assertTrue(has)
                self.assertEqual(rest, expected)

    def test_punctuation_case_and_spacing_ignored(self) -> None:
        cases = [
            ("아키야, 뭐해?", "뭐해?"),
            ("아키야!", ""),
            ("아키야", ""),
            ("아 키 야 뭐해", "뭐해"),
            ("아키 야 뭐해", "뭐해"),
            ("어 아키야, 오늘 뭐 해?", "어 오늘 뭐 해?"),
            ("AKI, what's up?", "what's up?"),
            ("Aki야 뭐해", "뭐해"),
            ("aki!! 알려줘", "알려줘"),
            ("아키가 뭐해", "뭐해"),
            ("오늘 날씨 알려줘 아키야", "오늘 날씨 알려줘"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertTrue(dp.contains_wake_word(text))
                has, rest = dp.strip_wake_word(text)
                self.assertTrue(has)
                self.assertEqual(rest, expected)

    def test_longest_phrase_removed_first(self) -> None:
        # "아키"가 먼저 매칭돼 "야 오늘 날씨"가 남던 회귀 방지
        self.assertEqual(dp.strip_wake_word("아키야 오늘 날씨"), (True, "오늘 날씨"))
        self.assertEqual(dp.strip_wake_word("아키아 오늘 날씨"), (True, "오늘 날씨"))
        self.assertEqual(dp.strip_wake_word("아기야 오늘 날씨"), (True, "오늘 날씨"))
        self.assertEqual(dp.strip_wake_word("악기야 오늘 날씨"), (True, "오늘 날씨"))
        for text in ("아키야 뭐해", "아키아 뭐해", "아기야 뭐해", "악기야 뭐해", "아키 뭐해"):
            with self.subTest(text=text):
                self.assertEqual(dp.strip_wake_word(text)[1], "뭐해")
        # 긴 구문이 문장 중간에 있어도 온전히 제거된다.
        self.assertEqual(dp.strip_wake_word("어 아키야 오늘 뭐해")[1], "어 오늘 뭐해")

    def test_unrelated_words_are_not_wake_words(self) -> None:
        for text in (
            "오늘 날씨 어때?",
            "하하하 그렇구나",
            "아키텍처 좋다",
            "making a song",
            "그냥 대화",
            "",
            "   ",
            "!!!",
        ):
            with self.subTest(text=text):
                self.assertFalse(dp.contains_wake_word(text))
                has, rest = dp.strip_wake_word(text)
                self.assertFalse(has)
                self.assertEqual(rest, str(text or "").strip())

    # --------------------------------------------------------------------
    # 3. 커스텀 wake_word 비오염 · 선택적 wake_phrases
    # --------------------------------------------------------------------
    def test_custom_wake_word_does_not_pull_aki_variants(self) -> None:
        self.assertEqual(dp.resolve_wake_phrases("별이야"), ["별이야"])
        for text in (
            "아키야 오늘 뭐해",
            "아키아 오늘 뭐해",
            "아기야 오늘 뭐해",
            "악기야 오늘 뭐해",
            "아키 오늘 뭐해",
            "aki hello",
        ):
            with self.subTest(text=text):
                self.assertFalse(dp.contains_wake_word(text, "별이야"))
                self.assertFalse(dp.strip_wake_word(text, "별이야")[0])
        self.assertTrue(dp.contains_wake_word("별이야 오늘 뭐해", "별이야"))
        self.assertEqual(dp.strip_wake_word("별이야 오늘 뭐해", "별이야"), (True, "오늘 뭐해"))
        self.assertEqual(dp.strip_wake_word("별이야", "별이야"), (True, ""))

    def test_explicit_wake_phrases_supported(self) -> None:
        self.assertEqual(dp.resolve_wake_phrases("별이야", ["별아", "별이"]), ["별이야", "별아", "별이"])
        # 중복·빈 항목·문자열 아닌 값 정리
        self.assertEqual(
            dp.resolve_wake_phrases("별이야", ["별아", " 별아 ", "", 123, None, "별이야"]),
            ["별이야", "별아"],
        )
        self.assertTrue(dp.contains_wake_word("별아 뭐해", "별이야", ["별아"]))
        self.assertEqual(dp.strip_wake_word("별아 뭐해", "별이야", ["별아"]), (True, "뭐해"))
        self.assertFalse(dp.contains_wake_word("아키야 뭐해", "별이야", ["별아"]))
        # 기본 호출어에 명시 목록을 주면 호출어 + 명시 목록
        self.assertEqual(dp.resolve_wake_phrases("아키야", "아키짱, 아키님"), ["아키야", "아키짱", "아키님"])

    def test_default_wake_word_resolves_to_six_variants(self) -> None:
        self.assertEqual(
            dp.resolve_wake_phrases("아키야"),
            ["아키야", "아키아", "아기야", "악기야", "아키", "aki"],
        )
        self.assertEqual(
            dp.resolve_wake_phrases(" 아키야 "),
            ["아키야", "아키아", "아기야", "악기야", "아키", "aki"],
        )


# ---------------------------------------------------------------------------
# 4. DiscordProxyEngine 종단
# ---------------------------------------------------------------------------
class TestDiscordProxyEngineV1193(unittest.TestCase):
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

    def _engine(self, *, config=None, chat=None, speak=None):
        cfg = {"enabled": True, "wake_word": "아키야", "llm_model": "qwen2.5:7b", "tts_profile": "v3"}
        if config:
            cfg.update(config)
        return dp.DiscordProxyEngine(
            cfg, chat_fn=chat, speak_fn=speak, device_probe=self._ready_probe
        )

    def test_variant_transcripts_trigger_llm_and_tts(self) -> None:
        chat_calls: list[str] = []
        speak_calls: list[str] = []
        engine = self._engine(
            chat=lambda p: chat_calls.append(p) or "네, 알려드릴게요.",
            speak=lambda t: speak_calls.append(t) or True,
        )
        status = engine.set_enabled(True)
        self.assertEqual(status["state"], dp.STATE_LISTENING)
        self.assertEqual(
            status["wake_phrases"], ["아키야", "아키아", "아기야", "악기야", "아키", "aki"]
        )
        variants = [
            ("아키야, 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("아키아 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("아기야 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("악기야 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("아키 오늘 날씨 어때?", "오늘 날씨 어때?"),
            ("AKI, what time is it?", "what time is it?"),
        ]
        for text, expected_prompt in variants:
            with self.subTest(text=text):
                res = engine.handle_transcript(text)
                self.assertTrue(res["handled"])
                self.assertEqual(res["action"], "responded")
                self.assertTrue(res["llm_called"])
                self.assertEqual(res["prompt"], expected_prompt)
                # v1.21.0: chat_fn에는 지침·최근 대화가 붙은 프롬프트가 간다(발화는 그대로 포함).
                self.assertIn(expected_prompt, chat_calls[-1])
                self.assertFalse(res["saved"])
                self.assertTrue(res["spoken"])
        # v1.21.0: 지침·최근 대화가 붙은 프롬프트가 가므로 발화 포함 여부로 확인한다.
        self.assertEqual(len(chat_calls), 6)
        for call, expected in zip(chat_calls, ["오늘 날씨 어때?"] * 5 + ["what time is it?"]):
            self.assertIn(expected, call)
        self.assertEqual(len(speak_calls), 6)
        self.assertEqual(engine.stats["llm_calls"], 6)
        self.assertEqual(engine.stats["ignored"], 0)
        self.assertEqual(engine.status()["saved_transcripts"], 0)
        self.assertEqual(engine.state, dp.STATE_LISTENING)

        # 호출어만 부르는 변형도 LLM 없이 짧은 대답
        res_only = engine.handle_transcript("아키야")
        self.assertTrue(res_only["handled"])
        self.assertEqual(res_only["action"], "called")
        self.assertFalse(res_only["llm_called"])
        self.assertEqual(res_only["reply"], dp.DEFAULT_CALL_REPLY)
        res_only2 = engine.handle_transcript("악기야!")
        self.assertTrue(res_only2["handled"])
        self.assertEqual(res_only2["action"], "called")
        self.assertEqual(len(chat_calls), 6)

    def test_no_wake_word_increments_ignored_no_llm_no_save(self) -> None:
        chat_calls: list[str] = []
        speak_calls: list[str] = []
        engine = self._engine(
            chat=lambda p: chat_calls.append(p) or "답",
            speak=lambda t: speak_calls.append(t) or True,
        )
        engine.set_enabled(True)
        lines = [
            "오늘 날씨 어때?",
            "하하하 그렇구나",
            "아키텍처 좋다",
            "making a song",
            "",
            "   ",
        ]
        for line in lines:
            with self.subTest(line=line):
                res = engine.handle_transcript(line)
                self.assertFalse(res["handled"])
                self.assertEqual(res["action"], "ignored")
                self.assertFalse(res["llm_called"])
                self.assertFalse(res["saved"])
                self.assertFalse(res["spoken"])
        self.assertEqual(chat_calls, [])
        self.assertEqual(speak_calls, [])
        status = engine.status()
        self.assertEqual(status["ignored_count"], len(lines))
        self.assertEqual(status["llm_calls"], 0)
        self.assertEqual(status["saved_transcripts"], 0)
        self.assertEqual(status["reply_count"], 0)
        self.assertEqual(engine.stats["saved"], 0)
        self.assertEqual(engine.state, dp.STATE_LISTENING)

    def test_custom_wake_word_engine_ignores_aki_variants(self) -> None:
        chat_calls: list[str] = []
        engine = self._engine(
            config={"wake_word": "별이야"},
            chat=lambda p: chat_calls.append(p) or "별이예요",
            speak=lambda t: True,
        )
        status = engine.set_enabled(True)
        self.assertEqual(status["wake_phrases"], ["별이야"])
        for text in ("아키야 뭐해", "아키아 뭐해", "아키 뭐해", "aki hello"):
            res = engine.handle_transcript(text)
            self.assertEqual(res["action"], "ignored", text)
        self.assertEqual(chat_calls, [])
        self.assertEqual(engine.status()["ignored_count"], 4)
        res2 = engine.handle_transcript("별이야 뭐해")
        self.assertTrue(res2["handled"])
        self.assertEqual(res2["prompt"], "뭐해")
        self.assertEqual(len(chat_calls), 1)
        self.assertIn("뭐해", chat_calls[0])
        self.assertEqual(engine.status()["saved_transcripts"], 0)

    def test_explicit_wake_phrases_in_engine_config(self) -> None:
        chat_calls: list[str] = []
        engine = self._engine(
            config={"wake_word": "별이야", "wake_phrases": ["별아", "별이"]},
            chat=lambda p: chat_calls.append(p) or "응",
            speak=lambda t: True,
        )
        status = engine.set_enabled(True)
        self.assertEqual(status["wake_phrases"], ["별이야", "별아", "별이"])
        res = engine.handle_transcript("별아 오늘 뭐해?")
        self.assertTrue(res["handled"])
        self.assertEqual(len(chat_calls), 1)
        self.assertIn("오늘 뭐해?", chat_calls[0])
        self.assertEqual(engine.handle_transcript("아키야 오늘 뭐해?")["action"], "ignored")


# ---------------------------------------------------------------------------
# 5. 샌드박스 하드 차단 유지
# ---------------------------------------------------------------------------
class TestSandboxStillHardBlocked(unittest.TestCase):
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

    def test_engine_blocks_hard_risk_tools_even_from_variant_wake(self) -> None:
        invoker_calls: list[tuple] = []
        engine = dp.DiscordProxyEngine(
            {"enabled": True, "wake_word": "아키야"},
            chat_fn=lambda p: {
                "reply": "못 해요",
                "tool_calls": [
                    {"name": "file.read", "arguments": {"path": "C:/Windows/win.ini"}},
                    {"name": "shell.exec", "arguments": {"cmd": "dir"}},
                    {"name": "pilot.execute", "arguments": {}},
                    {"name": "agent.update", "arguments": {}},
                ],
            },
            speak_fn=lambda t: True,
            device_probe=self._ready_probe,
        )
        engine._tool_invoker = lambda name, args: invoker_calls.append((name, args))
        engine.set_enabled(True)
        res = engine.handle_transcript("악기야 내 파일 Read 해줘")
        self.assertTrue(res["handled"])
        self.assertEqual(res["blocked_tools"], ["file.read", "shell.exec", "pilot.execute", "agent.update"])
        self.assertEqual(invoker_calls, [])
        for name in ("file.delete", "shell.read", "pilot.hotkey", "browser.open", "approval.decide", "mystery.unknown"):
            r = engine.handle_tool_call(name, {"cmd": "rm -rf /"})
            self.assertFalse(r["ok"], name)
            self.assertTrue(r["blocked"], name)
            self.assertIsNone(r["result"])
        self.assertEqual(invoker_calls, [])

    def test_sandboxed_registry_only_allows_safe_tools(self) -> None:
        from aki_agent.tool_registry import ToolRegistry

        calls: list[str] = []
        inner = ToolRegistry()
        inner.register(name="time.now", handler=lambda: {"now": "12:00"}, description="현재 시각")
        for name in ("file.read", "shell.exec", "pilot.execute", "agent.update"):
            inner.register(
                name=name,
                handler=lambda _n=name: calls.append(_n) or {"ran": _n},
                description=name,
                risk_level="read_only",
            )
        blocked_seen: list[str] = []
        sandbox = dp.SandboxedToolRegistry(inner, on_block=lambda name, _reason: blocked_seen.append(name))
        self.assertEqual(sandbox.names(include_disabled=False), ["time.now"])
        self.assertEqual([s["function"]["name"] for s in sandbox.tool_schemas()], ["time.now"])
        self.assertIsNone(sandbox.get("file.read"))
        self.assertIsNotNone(sandbox.get("time.now"))
        for name in ("file.read", "shell.exec", "pilot.execute", "agent.update", "nope.unknown"):
            res = sandbox.invoke(name, {})
            self.assertFalse(res.ok, name)
            self.assertEqual(res.status, "blocked", name)
        self.assertEqual(calls, [])
        self.assertEqual(len(blocked_seen), 5)
        ok = sandbox.invoke("time.now", {})
        self.assertTrue(ok.ok)
        self.assertEqual(ok.output, {"now": "12:00"})


# ---------------------------------------------------------------------------
# 6. 설정 저장 · 다른 키 보존
# ---------------------------------------------------------------------------
class TestDiscordProxyConfigV1193(unittest.TestCase):
    def _tree(self, root: Path, agent_json: dict | None = None) -> None:
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        shutil.copyfile(PKG_ROOT / "config" / "persona.aki.example.json", cfg_dir / "persona.aki.example.json")
        if agent_json is not None:
            (cfg_dir / "agent.json").write_text(json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8")

    def _user_agent(self) -> dict:
        return {
            "version": "1.19.2",
            "agent_name": "아키",
            "brain": {"ollama_model": "qwen2.5:14b-instruct-q4_K_M", "concise_mode": False},
            "remote_api": {"enabled": True, "token": TEST_TOKEN, "host": "100.101.102.103", "port": 8765},
            "voice": {"enabled": True, "provider": "gpt_sovits", "output_volume": 0.7},
            "discord_proxy": {
                "enabled": True,
                "wake_word": "아키야",
                "listen_device": "Playback Mix(2- Razer Seiren V3 Chroma)",
                "speak_device": "스피커(VB-Audio Virtual Cable)",
            },
            "user_custom": {"keep": ["me", 1, 2]},
        }

    def test_update_wake_phrases_preserves_everything_else(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            before = self._user_agent()
            self._tree(root, before)
            changes = update_discord_proxy_config(root, wake_phrases=["아키짱", "아키야", "아키짱", " "])
            self.assertEqual(changes["wake_phrases"], ["아키짱", "아키야"])
            after = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(after["discord_proxy"]["wake_phrases"], ["아키짱", "아키야"])
            self.assertEqual(after["brain"]["ollama_model"], "qwen2.5:14b-instruct-q4_K_M")
            self.assertEqual(after["remote_api"]["token"], TEST_TOKEN)
            self.assertEqual(after["voice"]["output_volume"], 0.7)
            self.assertEqual(after["user_custom"], {"keep": ["me", 1, 2]})
            self.assertTrue(after["discord_proxy"]["enabled"])
            self.assertEqual(after["discord_proxy"]["wake_word"], "아키야")
            self.assertEqual(after["discord_proxy"]["listen_device"], "Playback Mix(2- Razer Seiren V3 Chroma)")
            self.assertEqual(after["discord_proxy"]["speak_device"], "스피커(VB-Audio Virtual Cable)")
            self.assertEqual(list((root / "config").glob("*.tmp")), [])
            cfg = load_config(base_dir=root)
            pcfg = dp.DiscordProxyConfig.from_agent(cfg)
            self.assertEqual(pcfg.wake_phrases, ["아키짱", "아키야"])
            self.assertEqual(dp.resolve_wake_phrases(pcfg.wake_word, pcfg.wake_phrases), ["아키야", "아키짱"])

    def test_comma_string_and_clear_and_invalid_type(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, self._user_agent())
            update_discord_proxy_config(root, wake_phrases="별아, 별이")
            after = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(after["discord_proxy"]["wake_phrases"], ["별아", "별이"])
            # 빈 목록 → 자동(기본 호출어일 때 변형 6개)으로 되돌림
            update_discord_proxy_config(root, wake_phrases=[])
            after2 = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            self.assertEqual(after2["discord_proxy"]["wake_phrases"], [])
            pcfg = dp.DiscordProxyConfig.from_mapping(after2["discord_proxy"])
            self.assertEqual(len(dp.resolve_wake_phrases(pcfg.wake_word, pcfg.wake_phrases)), 6)
            with self.assertRaises(ConfigError):
                update_discord_proxy_config(root, wake_phrases=12345)

    def test_discord_proxy_config_roundtrip_and_update(self) -> None:
        cfg = dp.DiscordProxyConfig.from_mapping(
            {"enabled": "true", "wake_word": "별이야", "wake_phrases": ["별아", 7, None, " 별이 "]}
        )
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.wake_word, "별이야")
        self.assertEqual(cfg.wake_phrases, ["별아", "별이"])
        self.assertEqual(cfg.to_dict()["wake_phrases"], ["별아", "별이"])
        # 기본 예시 설정은 wake_phrases가 비어 있어 기본 변형 6개로 해석된다.
        cfg_ex = dp.DiscordProxyConfig.from_mapping(_example()["discord_proxy"])
        self.assertEqual(cfg_ex.wake_phrases, [])
        self.assertEqual(
            dp.resolve_wake_phrases(cfg_ex.wake_word, cfg_ex.wake_phrases),
            ["아키야", "아키아", "아기야", "악기야", "아키", "aki"],
        )
        # update_config에서도 wake_phrases가 보존·전달된다.
        engine = dp.DiscordProxyEngine({"enabled": False, "wake_word": "아키야"})
        st = engine.update_config(enabled=True, wake_phrases=["해치야"])
        self.assertTrue(st["enabled"])
        self.assertEqual(st["wake_phrases"], ["아키야", "해치야"])
        self.assertTrue(engine.handle_transcript("해치야 뭐해")["handled"])


# ---------------------------------------------------------------------------
# 7. 전용 리스너 설정
# ---------------------------------------------------------------------------
class TestBuildProxyWakeConfigV1193(unittest.TestCase):
    def test_default_uses_six_variants_and_custom_uses_own_only(self) -> None:
        from aki_agent.wake_word import WakeWordConfig

        base = WakeWordConfig(enabled=True, phrases=["아키야", "헤이 아키"], input_device="USB Mic")
        wcfg = dp.build_discord_proxy_wake_config(base, {"wake_word": "아키야"}, listen_device="스테레오 믹스")
        # v1.21.0: 기본 호출어 뒤에 하연님을 부르는 이름(기본 하연·희연)이 이어진다.
        self.assertEqual(wcfg.phrases[:6], ["아키야", "아키아", "아기야", "악기야", "아키", "aki"])
        self.assertEqual(wcfg.phrases[6:], ["하연", "하연아", "하연야", "하연님", "하연씨", "희연", "희연아", "희연야", "희연님", "희연씨"])
        self.assertEqual(base.phrases, ["아키야", "헤이 아키"])  # 원본 불변
        self.assertEqual(wcfg.ack_phrases, [])
        self.assertEqual(wcfg.input_device, "스테레오 믹스")
        self.assertEqual(base.phrases, ["아키야", "헤이 아키"])  # 원본 불변

        wcfg_custom = dp.build_discord_proxy_wake_config(base, {"wake_word": "별이야", "wake_phrases": []})
        self.assertEqual(wcfg_custom.phrases, ["별이야"])

        wcfg_explicit = dp.build_discord_proxy_wake_config(
            base, {"wake_word": "별이야", "wake_phrases": ["별아"]}
        )
        self.assertEqual(wcfg_explicit.phrases, ["별이야", "별아"])


if __name__ == "__main__":
    unittest.main()
