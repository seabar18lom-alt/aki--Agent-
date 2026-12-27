"""v0.7.2 두뇌 프롬프트: 현재 날짜·시각·시간대 주입 + 한국어 응답 고정 테스트."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aki_agent.brain import (
    Brain,
    DailyCostTracker,
    LocalMemory,
    build_system_prompt,
    format_current_datetime_ko,
)

PKG_ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9), "KST")


class _FakeResp:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._data


class TestPromptTimeInjection(unittest.TestCase):
    def test_format_datetime_ko(self):
        now = datetime(2026, 12, 28, 2, 45, tzinfo=KST)
        text = format_current_datetime_ko(now)
        self.assertIn("2026년 12월 28일(월요일) 02:45", text)
        self.assertIn("KST", text)
        self.assertIn("UTC+09:00", text)

    def test_build_system_prompt_includes_time_and_korean_rule(self):
        persona = json.loads((PKG_ROOT / "config" / "persona.aki.example.json").read_text(encoding="utf-8"))
        now = datetime(2026, 12, 28, 2, 45, tzinfo=KST)
        prompt = build_system_prompt(persona, now=now)
        self.assertIn("현재 날짜와 시각: 2026년 12월 28일(월요일) 02:45", prompt)
        self.assertIn("날짜·요일·시각을 묻는 질문에는", prompt)
        self.assertIn("항상 한국어로만 답하세요", prompt)
        # 기존 페르소나·안전 가드는 유지
        self.assertIn("아키(Aki)", prompt)
        self.assertIn("승인 게이트", prompt)

    def test_time_is_recomputed_per_call_not_cached(self):
        persona = {}
        first = build_system_prompt(persona, now=datetime(2026, 12, 28, 2, 45, tzinfo=KST))
        second = build_system_prompt(persona, now=datetime(2026, 12, 28, 3, 5, tzinfo=KST))
        self.assertIn("02:45", first)
        self.assertNotIn("03:05", first)
        self.assertIn("03:05", second)
        # 인자 없이 호출해도 항상 '현재 날짜와 시각' 줄이 들어간다
        live = build_system_prompt(persona)
        self.assertIn("현재 날짜와 시각:", live)
        self.assertIn("시간대", live)


class TestBrainCurrentTime(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.mem = LocalMemory(self.root / "memory", max_history=10, auto_summarize_after=99)
        self.tracker = DailyCostTracker(self.root / "usage.json", 0.5)
        self.cfg = {
            "ollama_host": "http://127.0.0.1:11434",
            "ollama_model": "qwen2.5:7b",
            "hybrid": {"enabled": False},
            "fallback_api": {"enabled": False},
        }

    def tearDown(self):
        self.td.cleanup()

    def _brain(self, now_provider, http_post):
        return Brain(self.cfg, {}, self.mem, self.tracker, http_post=http_post, now_provider=now_provider)

    def test_build_messages_uses_now_provider_each_call(self):
        times = iter([datetime(2026, 12, 28, 2, 45, tzinfo=KST), datetime(2026, 12, 28, 4, 10, tzinfo=KST)])
        brain = self._brain(lambda: next(times), lambda url, **kw: _FakeResp({"message": {"content": "응"}}))
        m1 = brain._build_messages("지금 몇 시지")
        m2 = brain._build_messages("지금 몇 시지")
        self.assertIn("2026년 12월 28일(월요일) 02:45", m1[0]["content"])
        self.assertIn("2026년 12월 28일(월요일) 04:10", m2[0]["content"])
        self.assertNotIn("04:10", m1[0]["content"])

    def test_what_time_is_it_dummy_reply_with_time_in_system_prompt(self):
        captured = {}

        def fake_post(url, **kwargs):
            captured["url"] = url
            captured["messages"] = kwargs.get("json", {}).get("messages", [])
            # 시스템 프롬프트의 현재 시각을 근거로 답하는 모델 응답(더미)
            sys_text = captured["messages"][0]["content"]
            reply = "지금은 2026년 12월 28일 월요일 오전 2시 45분이에요." if "02:45" in sys_text else "모르겠어요"
            return _FakeResp({"message": {"content": reply}})

        brain = self._brain(lambda: datetime(2026, 12, 28, 2, 45, tzinfo=KST), fake_post)
        res = brain.chat("지금 몇 시지")
        self.assertIn("2시 45분", res.text)
        sys_msg = captured["messages"][0]
        self.assertEqual(sys_msg["role"], "system")
        self.assertIn("2026년 12월 28일(월요일) 02:45", sys_msg["content"])
        self.assertIn("KST", sys_msg["content"])
        self.assertIn("항상 한국어로만 답하세요", sys_msg["content"])
        self.assertIn("절대 추측하거나 지어내지 마세요", sys_msg["content"])
        self.assertEqual(captured["messages"][-1], {"role": "user", "content": "지금 몇 시지"})

    def test_second_call_gets_fresh_time(self):
        seen = []

        def fake_post(url, **kwargs):
            seen.append(kwargs["json"]["messages"][0]["content"])
            return _FakeResp({"message": {"content": "네"}})

        times = iter([datetime(2026, 12, 28, 2, 45, tzinfo=KST), datetime(2026, 12, 28, 2, 46, tzinfo=KST)])
        brain = self._brain(lambda: next(times), fake_post)
        brain.chat("안녕")
        brain.chat("안녕")
        self.assertIn("02:45", seen[0])
        self.assertIn("02:46", seen[1])


if __name__ == "__main__":
    unittest.main()
