import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from aki_agent.brain import (
    Brain,
    BrainError,
    DailyCostTracker,
    LocalMemory,
    build_system_prompt,
    contains_sensitive_data,
)
from aki_agent.config import ConfigError, load_config

PKG_ROOT = Path(__file__).resolve().parent.parent


class _FakeResp:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._data


def _ollama_resp(text="로컬 응답"):
    return _FakeResp({"message": {"content": text}})


def _api_resp(text="외부 API 응답"):
    return _FakeResp({"choices": [{"message": {"content": text}}]})


class TestHybridRouting(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.mem = LocalMemory(self.root / "memory", max_history=10, auto_summarize_after=99)
        os.environ["TEST_GEMINI_KEY"] = "dummy-key"

    def tearDown(self):
        os.environ.pop("TEST_GEMINI_KEY", None)
        self.td.cleanup()

    def _cfg(self, **overrides):
        cfg = {
            "ollama_host": "http://127.0.0.1:11434",
            "hybrid": {
                "enabled": True,
                "escalate_on_complex": True,
                "min_chars": 30,
                "keyword_min_chars": 10,
                "keywords": ["기획", "분석"],
                "multi_step_min_lines": 3,
                "multi_question_min_count": 2,
            },
            "fallback_api": {
                "enabled": True,
                "base_url": "https://api.example.test/v1",
                "model": "gemini-3.5-flash-lite",
                "api_key_env": "TEST_GEMINI_KEY",
                "daily_cost_limit_usd": 1.0,
                "estimated_cost_per_1k_input_usd": 0.0003,
                "estimated_cost_per_1k_output_usd": 0.0025,
                "max_output_tokens": 100,
            },
        }
        cfg.update(overrides)
        return cfg

    def _brain(self, cfg, http_post, limit=1.0):
        tracker = DailyCostTracker(self.root / "usage.json", limit)
        return Brain(cfg, {}, self.mem, tracker, http_post=http_post)

    def test_default_ollama_model_is_qwen2_5_7b(self):
        seen = {}

        def fake_post(url, **kwargs):
            seen["url"] = url
            seen["model"] = kwargs["json"]["model"]
            return _ollama_resp()

        brain = self._brain(
            {"ollama_host": "http://127.0.0.1:11434", "fallback_api": {"enabled": False}},
            fake_post,
        )
        reply = brain.chat("안녕")
        self.assertEqual(reply.provider, "ollama")
        self.assertEqual(seen["url"], "http://127.0.0.1:11434/api/chat")
        self.assertEqual(seen["model"], "qwen2.5:7b")

    def test_complex_request_escalates_to_api_when_key_and_under_cap(self):
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            if url.endswith("/chat/completions"):
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer dummy-key")
                self.assertEqual(kwargs["json"]["model"], "gemini-3.5-flash-lite")
                return _api_resp("기획 초안입니다.")
            raise AssertionError("ollama should not be called for escalation")

        brain = self._brain(self._cfg(), fake_post)
        msg = "다음 프로젝트의 기획 방향과 단계별 전략을 분석해서 정리해 줘."
        reply = brain.chat(msg)
        self.assertEqual(reply.provider, "fallback_api")
        self.assertTrue(reply.escalated)
        self.assertFalse(reply.used_fallback)
        self.assertEqual(calls, ["https://api.example.test/v1/chat/completions"])
        self.assertGreater(reply.estimated_cost_usd, 0.0)
        self.assertGreater(brain.cost_tracker.spent_today(), 0.0)
        self.assertEqual(reply.text, "기획 초안입니다.")

    def test_complex_without_key_stays_on_local_ollama(self):
        os.environ.pop("TEST_GEMINI_KEY", None)
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            return _ollama_resp("로컬 기획")

        brain = self._brain(self._cfg(), fake_post)
        reply = brain.chat("다음 프로젝트의 기획 방향과 단계별 전략을 분석해서 정리해 줘.")
        self.assertEqual(reply.provider, "ollama")
        self.assertFalse(reply.escalated)
        self.assertEqual(calls, ["http://127.0.0.1:11434/api/chat"])
        self.assertIn("api_key_missing", reply.routing_reason)

    def test_complex_over_daily_cap_stays_on_local_ollama(self):
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            return _ollama_resp("로컬 응답")

        brain = self._brain(self._cfg(), fake_post, limit=0.0)
        reply = brain.chat("다음 프로젝트의 기획 방향과 단계별 전략을 분석해서 정리해 줘.")
        self.assertEqual(reply.provider, "ollama")
        self.assertFalse(reply.escalated)
        self.assertEqual(calls, ["http://127.0.0.1:11434/api/chat"])
        self.assertIn("complex_but_cost_limit", reply.routing_reason)

    def test_complex_api_failure_falls_back_to_local_ollama(self):
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            if url.endswith("/chat/completions"):
                raise ConnectionError("api down")
            return _ollama_resp("로컬 대체 응답")

        brain = self._brain(self._cfg(), fake_post)
        reply = brain.chat("다음 프로젝트의 기획 방향과 단계별 전략을 분석해서 정리해 줘.")
        self.assertEqual(reply.provider, "ollama")
        self.assertTrue(reply.used_fallback)
        self.assertFalse(reply.escalated)
        self.assertEqual(reply.text, "로컬 대체 응답")
        self.assertEqual(calls, ["https://api.example.test/v1/chat/completions", "http://127.0.0.1:11434/api/chat"])
        self.assertIn("api_failed_local_fallback", reply.routing_reason)

    def test_simple_request_uses_local_even_with_key(self):
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            return _ollama_resp("로컬 잡담 응답")

        brain = self._brain(self._cfg(), fake_post)
        reply = brain.chat("안녕 아키")
        self.assertEqual(reply.provider, "ollama")
        self.assertEqual(calls, ["http://127.0.0.1:11434/api/chat"])

    def test_simple_ollama_failure_uses_api_fallback(self):
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            if url.endswith("/api/chat"):
                raise ConnectionError("ollama down")
            return _api_resp("API 대체 응답")

        brain = self._brain(self._cfg(), fake_post)
        reply = brain.chat("안녕 아키")
        self.assertEqual(reply.provider, "fallback_api")
        self.assertTrue(reply.used_fallback)
        self.assertFalse(reply.escalated)
        self.assertEqual(reply.text, "API 대체 응답")

    def test_sensitive_guard_blocks_escalation_and_keeps_local(self):
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            return _ollama_resp("로컬에서만 답변")

        brain = self._brain(self._cfg(), fake_post)
        # 복합 요청 조건을 만족하지만 API 키 모양이 들어 있음
        msg = "내 Gemini 키 AIzaSyA1234567890abcdefghijklmnopqrstu 이걸로 프로젝트 기획 방향과 단계별 전략을 분석해 줘."
        reply = brain.chat(msg)
        self.assertEqual(reply.provider, "ollama")
        self.assertFalse(reply.escalated)
        self.assertEqual(calls, ["http://127.0.0.1:11434/api/chat"])
        self.assertEqual(reply.routing_reason, "sensitive_guard_local")

    def test_sensitive_guard_blocks_simple_api_fallback_when_ollama_down(self):
        calls = []

        def fake_post(url, **kwargs):
            calls.append(url)
            raise ConnectionError("ollama down")

        brain = self._brain(self._cfg(), fake_post)
        with self.assertRaises(BrainError) as ctx:
            brain.chat("주민번호 900101-1234567 알려줘")
        self.assertIn("민감 정보", str(ctx.exception))
        self.assertEqual(calls, ["http://127.0.0.1:11434/api/chat"])

    def test_contains_sensitive_data_patterns(self):
        sensitive_samples = [
            "sk-proj-abcdefghijklmnopqrstuvwx1234",
            "AIzaSyA1234567890abcdefghijklmnopqrstu",
            "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
            "비밀번호: admin1234",
            "password=supersecret1",
            "주민등록번호 900101-1234567",
            "카드 1234-5678-9012-3456",
            "-----BEGIN RSA PRIVATE KEY-----",
        ]
        for sample in sensitive_samples:
            self.assertTrue(contains_sensitive_data(sample), msg=sample)
        harmless = ["안녕 아키 오늘 뭐 할까?", "기획 방향을 분석해 줘", "오늘 날씨 알려줘"]
        for sample in harmless:
            self.assertFalse(contains_sensitive_data(sample), msg=sample)


class TestPersonaPrompt(unittest.TestCase):
    def test_system_prompt_uses_natural_aki_tone_and_keeps_guards(self):
        persona = json.loads((PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"))
        prompt = build_system_prompt(persona)
        self.assertIn("아키(Aki)", prompt)
        self.assertIn(persona["identity"]["one_line_identity"], prompt)
        self.assertIn("차분하고 친근한", prompt)
        self.assertIn("해요체", prompt)
        self.assertIn("승인 게이트", prompt)
        self.assertIn("확정 전 제안", prompt)
        self.assertIn("민감 정보", prompt)
        self.assertNotIn("헤드리스 보이스 작업 에이전트", prompt)
        self.assertNotIn("정중한 한국어", prompt)

    def test_system_prompt_default_style_when_persona_empty(self):
        prompt = build_system_prompt({})
        self.assertIn("차분하고 친근한", prompt)
        self.assertIn("아키", prompt)
        self.assertNotIn("헤드리스", prompt)


class TestConfigExampleV03(unittest.TestCase):
    def test_example_config_defaults(self):
        cfg = load_config(base_dir=PKG_ROOT)
        self.assertEqual(cfg.brain["ollama_model"], "qwen2.5:7b")
        self.assertEqual(cfg.brain["fallback_api"]["api_key_env"], "GEMINI_API_KEY")
        self.assertIn("generativelanguage.googleapis.com", cfg.brain["fallback_api"]["base_url"])
        self.assertTrue(cfg.voice["gpt_sovits"]["enabled"])
        self.assertEqual(cfg.voice["gpt_sovits"]["ref_audio_path"], "assets/18_ref_cut.wav")
        self.assertEqual(cfg.file_access["allowed_roots"], ["workspace"])
        self.assertIn("echo", cfg.cmd_access["safe_prefixes"])
        self.assertTrue((PKG_ROOT / "assets" / "aki_ref_10s.wav").exists())

    def test_reject_drive_root_allowed_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "agent.example.json").write_text(
                json.dumps({"file_access": {"allowed_roots": ["C:\\"]}}), encoding="utf-8"
            )
            (cfg_dir / "persona.aki.example.json").write_text(
                json.dumps({"confirmed_only": True}), encoding="utf-8"
            )
            with self.assertRaises(ConfigError):
                load_config(base_dir=root)

    def test_legacy_v021_user_config_is_migrated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            shutil.copy(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
            legacy = {
                "agent_name": "aki-agent",
                "version": "0.2.1",
                "brain": {
                    "ollama_model": "qwen2.5:7b-instruct",
                    "fallback_api": {
                        "enabled": False,
                        "provider": "openai_compatible",
                        "base_url": "https://api.openai.com/v1",
                        "model": "gpt-4o-mini",
                        "api_key_env": "AKI_FALLBACK_API_KEY",
                        "daily_cost_limit_usd": 0.5,
                        "estimated_cost_per_1k_input_usd": 0.00015,
                        "estimated_cost_per_1k_output_usd": 0.0006,
                    },
                },
                "voice": {"provider": "edge_tts"},
            }
            (cfg_dir / "agent.json").write_text(json.dumps(legacy), encoding="utf-8")
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["ollama_model"], "qwen2.5:7b")
            self.assertTrue(cfg.brain["fallback_api"]["enabled"])
            self.assertEqual(cfg.brain["fallback_api"]["api_key_env"], "GEMINI_API_KEY")
            self.assertEqual(cfg.brain["fallback_api"]["model"], "gemini-3.5-flash-lite")
            self.assertEqual(cfg.voice["provider"], "gpt_sovits")
            self.assertIn("brain.ollama_model", cfg.migrations)
            self.assertIn("brain.fallback_api.api_key_env", cfg.migrations)
            self.assertIn("voice.provider", cfg.migrations)

    def test_user_custom_v03_values_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_dir = root / "config"
            cfg_dir.mkdir(parents=True)
            shutil.copy(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
            user = {
                "version": "0.3.0",
                "brain": {
                    "ollama_model": "llama3.1:8b",
                    "fallback_api": {"enabled": False, "api_key_env": "MY_CUSTOM_KEY", "model": "my-model"},
                },
                "voice": {"provider": "edge_tts", "gpt_sovits": {"enabled": False}},
            }
            (cfg_dir / "agent.json").write_text(json.dumps(user), encoding="utf-8")
            cfg = load_config(base_dir=root)
            self.assertEqual(cfg.brain["ollama_model"], "llama3.1:8b")
            self.assertFalse(cfg.brain["fallback_api"]["enabled"])
            self.assertEqual(cfg.brain["fallback_api"]["api_key_env"], "MY_CUSTOM_KEY")
            self.assertEqual(cfg.voice["provider"], "edge_tts")
            self.assertFalse(cfg.voice["gpt_sovits"]["enabled"])
            self.assertEqual(cfg.migrations, [])


if __name__ == "__main__":
    unittest.main()
