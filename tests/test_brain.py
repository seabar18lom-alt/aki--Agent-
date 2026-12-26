import os
import tempfile
import unittest
from pathlib import Path

from aki_agent.brain import Brain, BrainError, DailyCostTracker, LocalMemory


class _FakeResp:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._data


class TestBrain(unittest.TestCase):
    def test_ollama_chat_saves_memory(self):
        def fake_post(url, **kwargs):
            return _FakeResp({"message": {"content": "확인했습니다."}})

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mem = LocalMemory(root / "memory", max_history=10, auto_summarize_after=2)
            tracker = DailyCostTracker(root / "usage.json", 0.5)
            brain = Brain({"ollama_host": "http://127.0.0.1:11434"}, {}, mem, tracker, http_post=fake_post)
            reply = brain.chat("안녕")
            self.assertEqual(reply.provider, "ollama")
            self.assertEqual(reply.text, "확인했습니다.")
            self.assertEqual(len(mem.load_recent()), 2)
            self.assertTrue(mem.summary_file.exists())

    def test_fallback_api_daily_cost_limit_blocks(self):
        def fail_ollama(url, **kwargs):
            raise ConnectionError("ollama down")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mem = LocalMemory(root / "memory")
            tracker = DailyCostTracker(root / "usage.json", 0.00001)
            tracker.record(0.00001)
            os.environ["TEST_AKI_KEY"] = "dummy-key"
            try:
                brain = Brain(
                    {
                        "ollama_host": "http://127.0.0.1:11434",
                        "fallback_api": {
                            "enabled": True,
                            "api_key_env": "TEST_AKI_KEY",
                            "daily_cost_limit_usd": 0.00001,
                        },
                    },
                    {},
                    mem,
                    tracker,
                    http_post=fail_ollama,
                )
                with self.assertRaises(BrainError):
                    brain.chat("비용 상한 테스트")
            finally:
                os.environ.pop("TEST_AKI_KEY", None)


if __name__ == "__main__":
    unittest.main()
