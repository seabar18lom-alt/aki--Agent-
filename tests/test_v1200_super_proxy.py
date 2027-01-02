"""aki-agent v1.21.0 테스트 — 🦸 디코 대리 모드 → 슈퍼 대리 모드.

1. 버전·문서 계약(1.21.0) · agent.example.json 새 키 · CHANGELOG/README/PWA 표기
2. 읽기 전용 조회 도구(`lookup_tools.py`) — 위키·날씨·환율·뉴스 (주입한 가짜 fetcher로 네트워크 없이 검증)
3. 이름 호출어(하연·희연) 분류 — 부르는 형태만, 3인칭 언급 무시, 커스텀 에이전트에 이름 비오염
4. 자리비움 안내 — LLM 없이 즉시, 문구 `{owner}` 치환, 쿨다운, away_mode OFF
5. 연속 대화 — 짧은 시간·횟수 제한, 맞장구 무시
6. TTS 정리(`sanitize_spoken_reply`) — 마크다운·URL·이모지 제거, 길이 제한
7. 샌드박스 — web.*만 추가 허용, memory.*·reminder.*는 비공개 차단, 파일·셸·브라우저 그대로 차단
8. 설정 저장(`update_discord_proxy_config`) — 닉네임·자리비움·연속 대화 키 보존·검증
9. 오디오 라우팅 점검(`audio_routing.py`) — 디스코드 클라이언트·설정 파일 미접촉 설계
10. 배선 계약 — HUD 세부 설정 버튼·트레이 다이얼로그·디코 전용 분리 기억
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import aki_agent
from aki_agent import audio_routing as ar
from aki_agent import discord_proxy as dp
from aki_agent import lookup_tools as lt

PKG_ROOT = Path(__file__).resolve().parent.parent


def _read(rel: str) -> str:
    return (PKG_ROOT / rel).read_text(encoding="utf-8")


def _example() -> dict:
    return json.loads(_read("config/agent.example.json"))


class _ReadyProbe:
    """디코 대리 모드 장치 준비 완료 상태(테스트용)."""

    @staticmethod
    def probe() -> dict:
        return {
            "ready": True,
            "vb_cable_present": True,
            "speak_device": "CABLE Input (VB-Audio Virtual Cable)",
            "listen_device": "스테레오 믹스 (Realtek)",
            "missing": [],
            "hint": "",
        }


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


# ---------------------------------------------------------------------------
# 1. 버전 · 문서 계약
# ---------------------------------------------------------------------------
class TestV1200Contract(unittest.TestCase):
    def test_version_and_example_keys(self) -> None:
        self.assertEqual(aki_agent.__version__, "1.21.0")
        example = _example()
        self.assertEqual(example["version"], "1.21.0")
        dp_cfg = example["discord_proxy"]
        self.assertTrue(dp_cfg["owner_wake_enabled"])
        self.assertEqual(dp_cfg["owner_nicknames"], ["하연", "희연"])
        self.assertTrue(dp_cfg["away_mode"])
        self.assertIn("{owner}", dp_cfg["away_reply"])
        self.assertGreaterEqual(dp_cfg["follow_up_sec"], 1)
        self.assertGreaterEqual(dp_cfg["follow_up_max"], 1)
        self.assertTrue(example["tools"]["web_lookup_enabled"])
        self.assertEqual(example["tools"]["web_default_place"], "광주광역시")

    def test_changelog_and_readme_and_pwa(self) -> None:
        changelog = PKG_ROOT / "CHANGELOG_v1.21.0.md"
        self.assertTrue(changelog.is_file(), changelog)
        text = changelog.read_text(encoding="utf-8")
        for token in (
            "슈퍼 대리 모드",
            "web.weather",
            "web.fx",
            "web.news",
            "web.wiki",
            "owner_nicknames",
            "away_reply",
            "follow_up_sec",
            "sanitize_spoken_reply",
            "SANDBOX_PRIVATE_TOOLS",
            "VoiceMeeter",
            "한계",
        ):
            self.assertIn(token, text)
        readme = _read("README.md")
        self.assertIn("v1.21.0", readme)
        self.assertIn("1.21.0", _read("web/index.html"))
        self.assertIn("1.21.0", _read("web/manifest.json"))
        self.assertIn("pc-remote-v1210", _read("web/sw.js"))


# ---------------------------------------------------------------------------
# 2. 읽기 전용 조회 도구
# ---------------------------------------------------------------------------
class TestLookupTools(unittest.TestCase):
    def test_wiki_uses_search_then_summary(self) -> None:
        seen: list[str] = []

        def fake_json(url: str, **_: object) -> dict:
            seen.append(url)
            if "w/api.php" in url:
                return {"query": {"search": [{"title": "광주광역시"}]}}
            return {
                "title": "광주광역시",
                "extract": "광주광역시는 대한민국 남부의 광역시이다.",
                "content_urls": {"desktop": {"page": "https://ko.wikipedia.org/wiki/광주광역시"}},
            }

        res = lt.wiki_lookup("광주", fetcher=fake_json)
        self.assertTrue(res["ok"])
        self.assertEqual(res["title"], "광주광역시")
        self.assertIn("광주광역시", res["summary"])
        self.assertEqual(len(seen), 2)
        self.assertIn("ko.wikipedia.org", seen[0])

    def test_wiki_empty_query_rejected(self) -> None:
        with self.assertRaises(lt.LookupInputError):
            lt.wiki_lookup("   ")

    def test_weather_summary_shape(self) -> None:
        def fake_json(url: str, **_: object) -> dict:
            if "geocoding-api" in url:
                return {"results": [{"name": "광주", "admin1": "광주광역시", "country": "대한민국", "latitude": 35.15, "longitude": 126.91}]}
            return {
                "current": {"temperature_2m": 3.4, "apparent_temperature": 0.5, "weather_code": 3, "precipitation": 0.0},
                "daily": {"temperature_2m_max": [7.1], "temperature_2m_min": [-2.0], "precipitation_probability_max": [20]},
            }

        res = lt.weather_lookup("광주", fetcher=fake_json)
        self.assertTrue(res["ok"])
        self.assertTrue(res["found"])
        self.assertIn("지금 3도", res["summary"])
        self.assertIn("흐림", res["summary"])
        self.assertIn("오늘 -2~7도", res["summary"])
        self.assertIn("강수 확률 20%", res["summary"])
        self.assertEqual(res["source"], "open-meteo.com")

    def test_weather_korean_city_table_skips_geocoding(self) -> None:
        urls: list[str] = []

        def fake_json(url: str, **_: object) -> dict:
            urls.append(url)
            return {
                "current": {"temperature_2m": -6.0, "apparent_temperature": -11.0, "weather_code": 73, "relative_humidity_2m": 80},
                "daily": {"temperature_2m_max": [0.0], "temperature_2m_min": [-6.0], "precipitation_probability_max": [76]},
            }

        res = lt.weather_lookup("광주", fetcher=fake_json)
        self.assertIn("광주", res["summary"])
        self.assertIn("눈", res["summary"])
        # '광주'는 표(KOREAN_CITY_COORDS)로 좌표를 잡아 지오코딩 호출 없이 예보만 부른다(충청남도 광주 오답 방지).
        self.assertEqual(len(urls), 1)
        self.assertIn("api.open-meteo.com", urls[0])
        self.assertIn("35.1595", urls[0])
        self.assertIn("126.8526", urls[0])

    def test_pick_geocode_result_prefers_capital_codes_then_population(self) -> None:
        items = [
            {"name": "부산", "admin1": "충청북도", "feature_code": "MT"},
            {"name": "Pusan", "admin1": "경상남도", "feature_code": "PPLA", "population": 3400000},
            {"name": "부산", "admin1": "전라남도", "feature_code": "PPL"},
        ]
        self.assertEqual(lt.pick_geocode_result(items, "부산")["name"], "Pusan")
        self.assertEqual(
            lt.pick_geocode_result([{"name": "A"}, {"name": "B", "population": 900}], "x")["name"], "B"
        )
        self.assertEqual(lt.pick_geocode_result([], "x"), {})

    def test_weather_place_missing_is_not_error(self) -> None:
        res = lt.weather_lookup("없는동네", fetcher=lambda *a, **k: {"results": []})
        self.assertTrue(res["ok"])
        self.assertFalse(res["found"])

    def test_fx_alias_and_rate(self) -> None:
        def fake_json(url: str, **_: object) -> dict:
            return {"rates": {"KRW": 1320.5}, "time_last_update_utc": "2027-01-01"}

        res = lt.fx_lookup("달러", "원", fetcher=fake_json)
        self.assertTrue(res["ok"])
        self.assertEqual(res["base"], "USD")
        self.assertEqual(res["quote"], "KRW")
        self.assertAlmostEqual(res["rate"], 1320.5)
        self.assertIn("1 USD = 1,320.50 KRW", res["summary"])

    def test_fx_invalid_currency(self) -> None:
        with self.assertRaises(lt.LookupInputError):
            lt.normalize_currency("달러러")

    def test_fx_fallback_source(self) -> None:
        calls: list[str] = []

        def fake_json(url: str, **_: object) -> dict:
            calls.append(url)
            if "open.er-api" in url:
                raise RuntimeError("boom")
            return {"rates": {"JPY": 0.11}, "date": "2027-01-01"}

        res = lt.fx_lookup("KRW", "JPY", fetcher=fake_json)
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "frankfurter.app")
        self.assertEqual(len(calls), 2)

    def test_news_rss_parsing_and_regex_fallback(self) -> None:
        xml = (
            "<?xml version='1.0'?><rss><channel><title>뉴스</title>"
            "<item><title>첫 번째 기사</title><source>연합뉴스</source><pubDate>Thu, 01 Jan 2027</pubDate></item>"
            "<item><title>두 번째 기사</title><source>한겨레</source><pubDate>Thu, 01 Jan 2027</pubDate></item>"
            "</channel></rss>"
        )
        items = lt.parse_news_rss(xml, limit=2)
        self.assertEqual([i["title"] for i in items], ["첫 번째 기사", "두 번째 기사"])
        self.assertEqual(items[0]["source"], "연합뉴스")
        broken = "<rss><channel><title>뉴스</title><item><title>깨진 XML 기사</title></item>"
        self.assertEqual(lt.parse_news_rss(broken, limit=1)[0]["title"], "깨진 XML 기사")

    def test_news_no_result(self) -> None:
        res = lt.news_lookup("아무거나", fetcher=lambda *a, **k: "", limit=3)
        self.assertTrue(res["ok"])
        self.assertFalse(res["found"])
        self.assertEqual(res["items"], [])

    def test_registration_and_risk_level(self) -> None:
        from aki_agent.tool_registry import RISK_READ_ONLY, ToolRegistry

        registry = ToolRegistry()
        lt.register_lookup_tools(registry, fetcher=lambda *a, **k: {})
        names = registry.names()
        for name in lt.WEB_LOOKUP_TOOL_NAMES:
            self.assertIn(name, names)
            spec = registry.get(name)
            self.assertEqual(spec.risk_level, RISK_READ_ONLY)
            self.assertFalse(spec.requires_approval)
        schemas = {s["function"]["name"]: s["function"] for s in registry.tool_schemas()}
        self.assertEqual(schemas["web.wiki"]["parameters"]["required"], ["query"])

    def test_registration_respects_config_flag(self) -> None:
        from aki_agent.tool_loop import build_assistant_tool_registry

        raw = {"tools": {"web_lookup_enabled": False, "shell_enabled": False, "browser_enabled": False}}
        registry = build_assistant_tool_registry(raw, base_dir=PKG_ROOT)
        for name in lt.WEB_LOOKUP_TOOL_NAMES:
            self.assertNotIn(name, registry.names())


# ---------------------------------------------------------------------------
# 3. 이름 호출어 분류
# ---------------------------------------------------------------------------
class TestOwnerPhrases(unittest.TestCase):
    def test_nicknames_normalized(self) -> None:
        self.assertEqual(dp.normalize_nicknames("하연, 희연 ,하연,, 김하연"), ["하연", "희연", "김하연"])
        self.assertEqual(dp.normalize_nicknames(None), [])
        self.assertEqual(dp.normalize_nicknames(["  ", "희연"]), ["희연"])

    def test_classification_three_way(self) -> None:
        cfg = dp.DiscordProxyConfig.from_mapping({"owner_nicknames": ["하연", "희연", "김하연"]})
        cases = {
            "아키야 오늘 날씨 어때": ("agent", "오늘 날씨 어때"),
            "아키 오늘 뭐 해": ("agent", "오늘 뭐 해"),
            "희연아 뭐 해": ("owner", "뭐 해"),
            "하연님 계세요?": ("owner", "계세요?"),
            "김하연씨!": ("owner", ""),
            "희 연 아 있니": ("owner", "있니"),
            "그냥 잡담": ("none", "그냥 잡담"),
            "희연이가 어디 갔어": ("none", "희연이가 어디 갔어"),
            "하연이는 바빠": ("none", "하연이는 바빠"),
        }
        for text, (kind, prompt) in cases.items():
            with self.subTest(text=text):
                res = dp.classify_proxy_utterance(text, cfg)
                self.assertEqual(res["kind"], kind, res)
                self.assertEqual(res["prompt"], prompt, res)

    def test_agent_wake_wins_when_both_present(self) -> None:
        cfg = dp.DiscordProxyConfig()
        res = dp.classify_proxy_utterance("아키야, 희연이 어디 갔어?", cfg)
        self.assertEqual(res["kind"], "agent")
        self.assertIn("희연", res["prompt"])

    def test_nicknames_disabled_and_removed(self) -> None:
        cfg = dp.DiscordProxyConfig.from_mapping({"owner_nicknames": ["희연"]})
        self.assertTrue(dp.contains_owner_name("희연아", cfg))
        self.assertFalse(dp.contains_owner_name("하연아", cfg))
        off = dp.DiscordProxyConfig.from_mapping({"owner_nicknames": ["희연"], "owner_wake_enabled": False})
        self.assertFalse(dp.contains_owner_name("희연아", off))
        self.assertEqual(dp.classify_proxy_utterance("희연아 뭐해", off)["kind"], "none")

    def test_custom_wake_word_does_not_get_owner_names(self) -> None:
        from aki_agent.wake_word import WakeWordConfig

        base = WakeWordConfig(enabled=True, phrases=["별이야"])
        wcfg = dp.build_discord_proxy_wake_config(base, {"wake_word": "별이야"})
        self.assertEqual(wcfg.phrases, ["별이야"])
        default_cfg = dp.build_discord_proxy_wake_config(base, {"wake_word": "아키야"})
        self.assertEqual(
            default_cfg.phrases[6:],
            ["하연", "하연아", "하연야", "하연님", "하연씨", "희연", "희연아", "희연야", "희연님", "희연씨"],
        )
        # 리스너의 '짧은 호출어는 단독일 때만' 규칙은 끄고(이름 호격은 엔진이 판정), 문장 맨 앞 규칙은 유지한다.
        self.assertFalse(default_cfg.short_phrase_alone)
        self.assertTrue(default_cfg.mention_guard)

    def test_listener_accepts_vocative_names(self) -> None:
        from aki_agent.wake_word import detect_wake

        cfg = dp.DiscordProxyConfig.from_mapping({"owner_nicknames": ["하연", "희연", "김하연"]})
        phrases = dp.owner_listener_phrases(cfg)
        self.assertIn("희연아", phrases)
        self.assertIn("김하연씨", phrases)
        for text in ("희연아 뭐해", "하연님 계세요", "김하연씨 계세요", "저기 하연아"):
            with self.subTest(text=text):
                det = detect_wake(text, phrases, mention_guard=True, short_phrase_alone=False)
                self.assertTrue(det.matched, det)
        # 3인칭 언급·문장 중간 스친 이름은 리스너 단계에서도 호출로 보지 않는다.
        self.assertFalse(detect_wake("희연이가 어디 갔어", phrases, mention_guard=True, short_phrase_alone=False).matched)
        self.assertFalse(detect_wake("그런데 희연아 말이야", phrases, mention_guard=True, short_phrase_alone=False).matched)

    def test_foreign_wake_word_is_not_continuation(self) -> None:
        clock = _FakeClock()
        engine = dp.DiscordProxyEngine(
            {"enabled": True, "wake_word": "별이야"},
            chat_fn=lambda p: "응",
            speak_fn=lambda t: True,
            device_probe=_ReadyProbe.probe,
            clock=clock,
        )
        engine.set_enabled(True)
        engine.handle_transcript("별이야 뭐해")
        clock.advance(1)
        res = engine.handle_transcript("아키야 뭐해")
        self.assertEqual(res["action"], "ignored")
        self.assertEqual(res["reason"], "foreign_wake_word")


# ---------------------------------------------------------------------------
# 4. 자리비움 안내
# ---------------------------------------------------------------------------
class TestAwayMode(unittest.TestCase):
    def _engine(self, **cfg_overrides):
        cfg = {"enabled": True}
        cfg.update(cfg_overrides)
        self.clock = _FakeClock()
        self.spoken: list[str] = []
        self.chat: list[str] = []
        engine = dp.DiscordProxyEngine(
            cfg,
            chat_fn=lambda p: self.chat.append(p) or "네!",
            speak_fn=lambda t: self.spoken.append(t) or True,
            device_probe=_ReadyProbe.probe,
            clock=self.clock,
        )
        engine.set_enabled(True)
        return engine

    def test_away_reply_without_llm(self) -> None:
        engine = self._engine()
        res = engine.handle_transcript("희연아 계세요?")
        self.assertTrue(res["handled"])
        self.assertEqual(res["action"], "away")
        self.assertEqual(res["kind"], "owner")
        self.assertFalse(res["llm_called"])
        self.assertTrue(res["spoken"])
        self.assertIn("하연님", res["reply"])
        self.assertIn("자리를 비웠", res["reply"])
        self.assertEqual(self.chat, [])
        self.assertEqual(self.spoken, [res["reply"]])
        self.assertEqual(engine.status()["away_count"], 1)

    def test_away_custom_reply_and_display_name(self) -> None:
        engine = self._engine(away_reply="{owner}님은 화장실!", owner_display_name="희연")
        res = engine.handle_transcript("하연아 있니")
        self.assertEqual(res["reply"], "희연님은 화장실!")

    def test_away_cooldown_blocks_repeat(self) -> None:
        engine = self._engine()
        engine.handle_transcript("희연아")
        res2 = engine.handle_transcript("희연아")
        self.assertEqual(res2["action"], "ignored")
        self.assertEqual(res2["reason"], "away_cooldown")
        self.clock.advance(61)
        res3 = engine.handle_transcript("희연아")
        self.assertEqual(res3["action"], "away")
        self.assertEqual(len(self.spoken), 2)

    def test_away_mode_off_ignores_name(self) -> None:
        engine = self._engine(away_mode=False)
        res = engine.handle_transcript("희연아 뭐해")
        self.assertEqual(res["action"], "ignored")
        self.assertEqual(res["reason"], "away_mode_off")
        self.assertEqual(self.spoken, [])

    def test_away_does_not_open_follow_up_window(self) -> None:
        engine = self._engine()
        engine.handle_transcript("희연아 있니")
        res = engine.handle_transcript("우리끼리 얘기하자")
        self.assertEqual(res["action"], "ignored")


# ---------------------------------------------------------------------------
# 5. 연속 대화
# ---------------------------------------------------------------------------
class TestFollowUp(unittest.TestCase):
    def _engine(self, **cfg_overrides):
        cfg = {"enabled": True}
        cfg.update(cfg_overrides)
        self.clock = _FakeClock()
        self.chat: list[str] = []
        engine = dp.DiscordProxyEngine(
            cfg,
            chat_fn=lambda p: self.chat.append(p) or "그렇구나!",
            speak_fn=lambda t: True,
            device_probe=_ReadyProbe.probe,
            clock=self.clock,
        )
        engine.set_enabled(True)
        return engine

    def test_follow_up_within_window(self) -> None:
        engine = self._engine()
        engine.handle_transcript("아키야 심심해")
        self.clock.advance(5)
        res = engine.handle_transcript("너는 뭐 좋아해?")
        self.assertEqual(res["kind"], "follow_up")
        self.assertTrue(res["llm_called"])
        self.assertEqual(engine.status()["follow_up_count"], 1)

    def test_follow_up_expires(self) -> None:
        engine = self._engine()
        engine.handle_transcript("아키야 심심해")
        self.clock.advance(21)
        res = engine.handle_transcript("너는 뭐 좋아해?")
        self.assertEqual(res["action"], "ignored")

    def test_follow_up_count_limited(self) -> None:
        engine = self._engine(follow_up_sec=60, follow_up_max=2)
        engine.handle_transcript("아키야 심심해")
        self.clock.advance(1)
        self.assertEqual(engine.handle_transcript("첫 번째 이어짐")["kind"], "follow_up")
        self.clock.advance(1)
        self.assertEqual(engine.handle_transcript("두 번째 이어짐")["kind"], "follow_up")
        self.clock.advance(1)
        self.assertEqual(engine.handle_transcript("세 번째는 무시")["action"], "ignored")

    def test_follow_up_disabled(self) -> None:
        engine = self._engine(follow_up_sec=0)
        engine.handle_transcript("아키야 심심해")
        self.clock.advance(1)
        self.assertEqual(engine.handle_transcript("너는 뭐 좋아해?")["action"], "ignored")

    def test_filler_not_continuation(self) -> None:
        engine = self._engine()
        engine.handle_transcript("아키야 심심해")
        for filler in ("어", "ㅇㅇ", "..."):
            with self.subTest(filler=filler):
                self.assertEqual(engine.handle_transcript(filler)["action"], "ignored")

    def test_history_is_included_in_prompt(self) -> None:
        engine = self._engine()
        engine.handle_transcript("아키야 오늘 뭐 했어")
        self.clock.advance(2)
        engine.handle_transcript("그거 재미있었어?")
        self.assertIn("[최근 대화]", self.chat[-1])
        self.assertIn("오늘 뭐 했어", self.chat[-1])
        self.assertIn("이어진 대화", self.chat[-1])

    def test_history_not_persisted_to_files(self) -> None:
        engine = self._engine()
        engine.handle_transcript("아키야 오늘 뭐 했어")
        self.assertEqual(engine.status()["saved_transcripts"], 0)
        self.assertEqual(engine.stats["saved"], 0)


# ---------------------------------------------------------------------------
# 6. TTS 정리
# ---------------------------------------------------------------------------
class TestSanitize(unittest.TestCase):
    def test_markdown_url_emoji_removed(self) -> None:
        raw = "**안녕하세요!** 😊\n- 첫째 항목\n- 둘째 항목\n자세한 건 https://example.com/a 에서 확인하세요."
        out = dp.sanitize_spoken_reply(raw)
        self.assertNotIn("*", out)
        self.assertNotIn("😊", out)
        self.assertNotIn("http", out)
        self.assertNotIn("\n", out)
        self.assertIn("안녕하세요!", out)
        self.assertIn("첫째 항목", out)

    def test_length_limit_sentence_boundary(self) -> None:
        long = "첫 문장이에요. " + "아주 긴 설명이 계속 이어집니다. " * 30
        out = dp.sanitize_spoken_reply(long, 120)
        self.assertLessEqual(len(out), 121)
        self.assertTrue(out.endswith(".") or out.endswith("…"))

    def test_empty(self) -> None:
        self.assertEqual(dp.sanitize_spoken_reply(""), "")
        self.assertEqual(dp.sanitize_spoken_reply("   "), "")

    def test_engine_applies_sanitize(self) -> None:
        engine = dp.DiscordProxyEngine(
            {"enabled": True, "max_reply_chars": 80},
            chat_fn=lambda p: "**네!** 오늘은 맑아요 😊 https://weather.example.com",
            speak_fn=lambda t: True,
            device_probe=_ReadyProbe.probe,
            clock=_FakeClock(),
        )
        engine.set_enabled(True)
        res = engine.handle_transcript("아키야 오늘 날씨 어때")
        self.assertNotIn("*", res["reply"])
        self.assertNotIn("http", res["reply"])
        self.assertNotIn("😊", res["reply"])
        self.assertIn("오늘은 맑아요", res["reply"])


# ---------------------------------------------------------------------------
# 7. 샌드박스
# ---------------------------------------------------------------------------
class TestSandboxV1200(unittest.TestCase):
    def test_web_tools_allowed_private_blocked(self) -> None:
        for name in lt.WEB_LOOKUP_TOOL_NAMES:
            self.assertFalse(dp.is_tool_blocked_in_discord_proxy(name), name)
        for name in ("memory.search", "memory.save", "memory.forget", "reminder.list", "reminder.status"):
            self.assertTrue(dp.is_tool_blocked_in_discord_proxy(name), name)
        self.assertIn("사적인", dp.discord_proxy_block_reason("memory.search"))

    def test_dangerous_tools_still_blocked(self) -> None:
        for name in (
            "file.read",
            "file.write",
            "shell.exec",
            "browser.open",
            "app.launch",
            "youtube.search_and_play",
            "screen.look",
            "pilot.execute",
            "approval.decide",
            "agent.update",
        ):
            self.assertTrue(dp.is_tool_blocked_in_discord_proxy(name), name)

    def test_schema_filter_and_registry(self) -> None:
        from aki_agent.tool_registry import ToolRegistry

        registry = ToolRegistry()
        lt.register_lookup_tools(registry, fetcher=lambda *a, **k: {"ok": True})

        def boom(**_: object) -> None:
            raise AssertionError("차단된 도구가 실행되면 안 된다")

        registry.register(name="shell.exec", risk_level="high_risk", handler=boom, requires_approval=True)
        registry.register(name="file.read", handler=boom)
        sandbox = dp.SandboxedToolRegistry(registry)
        self.assertIn("web.weather", sandbox.names())
        self.assertNotIn("shell.exec", sandbox.names())
        self.assertIsNone(sandbox.get("file.read"))
        blocked = sandbox.invoke("shell.exec", {"cmd": "dir"})
        status = getattr(blocked, "status", None) or (blocked.get("status") if isinstance(blocked, dict) else None)
        self.assertEqual(status, "blocked")
        self.assertEqual(len(sandbox.blocked_calls), 1)

    def test_handle_tool_call_records_block(self) -> None:
        engine = dp.DiscordProxyEngine({"enabled": True}, device_probe=_ReadyProbe.probe)
        engine.set_enabled(True)
        res = engine.handle_tool_call("shell.exec", {"cmd": "dir"})
        self.assertTrue(res["blocked"])
        self.assertEqual(engine.status()["blocked_count"], 1)
        allowed = engine.handle_tool_call("web.weather", {"place": "광주"}, invoker=lambda n, a: {"ok": True})
        self.assertFalse(allowed["blocked"])


# ---------------------------------------------------------------------------
# 8. 설정 저장
# ---------------------------------------------------------------------------
class TestConfigSaveV1200(unittest.TestCase):
    def _tree(self, root: Path, agent_json: dict | None = None) -> None:
        cfg_dir = root / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PKG_ROOT / "config" / "agent.example.json", cfg_dir / "agent.example.json")
        shutil.copyfile(PKG_ROOT / "config" / "persona.aki.example.json", cfg_dir / "persona.aki.example.json")
        if agent_json is not None:
            (cfg_dir / "agent.json").write_text(json.dumps(agent_json, ensure_ascii=False, indent=2), encoding="utf-8")

    def _user_agent(self) -> dict:
        return {
            "version": "1.21.0",
            "brain": {"concise_mode": False},
            "discord_proxy": {"enabled": True, "wake_word": "아키야"},
            "user_custom": {"keep": [1, 2, 3]},
        }

    def test_update_owner_settings(self) -> None:
        from aki_agent.config import load_config, update_discord_proxy_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, self._user_agent())
            changes = update_discord_proxy_config(
                root,
                owner_nicknames=["희연", "하연", "희연", " "],
                owner_display_name="희연",
                away_mode=False,
                away_reply="{owner}님 자리 비웠어요",
                away_cooldown_sec=30,
                follow_up_sec=15,
                follow_up_max=2,
                max_reply_chars=200,
            )
            self.assertEqual(changes["owner_nicknames"], ["희연", "하연"])
            after = json.loads((root / "config" / "agent.json").read_text(encoding="utf-8"))
            saved = after["discord_proxy"]
            self.assertEqual(saved["owner_nicknames"], ["희연", "하연"])
            self.assertEqual(saved["owner_display_name"], "희연")
            self.assertFalse(saved["away_mode"])
            self.assertEqual(saved["follow_up_sec"], 15)
            self.assertEqual(after["user_custom"], {"keep": [1, 2, 3]})
            self.assertTrue(saved["enabled"])
            cfg = load_config(base_dir=root)
            pcfg = dp.DiscordProxyConfig.from_agent(cfg)
            self.assertEqual(pcfg.owner_nicknames, ["희연", "하연"])
            self.assertEqual(pcfg.follow_up_max, 2)

    def test_invalid_values_rejected(self) -> None:
        from aki_agent.config import ConfigError, update_discord_proxy_config

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._tree(root, self._user_agent())
            with self.assertRaises(ConfigError):
                update_discord_proxy_config(root, away_reply="   ")
            with self.assertRaises(ConfigError):
                update_discord_proxy_config(root, follow_up_sec=999)
            with self.assertRaises(ConfigError):
                update_discord_proxy_config(root, owner_display_name="")

    def test_away_reply_formats_owner(self) -> None:
        cfg = dp.DiscordProxyConfig.from_mapping({"owner_display_name": "희연"})
        self.assertTrue(dp.format_away_reply(cfg).startswith("아, 희연님"))
        broken = dp.DiscordProxyConfig.from_mapping({"away_reply": "{owner}님 {없는키}"})
        self.assertIn("하연님", dp.format_away_reply(broken))


# ---------------------------------------------------------------------------
# 9. 오디오 라우팅 점검 (디스코드 클라이언트 미접촉)
# ---------------------------------------------------------------------------
class TestAudioRouting(unittest.TestCase):
    def test_voicemeeter_route_needs_no_switching(self) -> None:
        devices = {
            "inputs": [{"name": "VoiceMeeter Output (VB-Audio VoiceMeeter VAIO)"}, {"name": "마이크 (USB Audio)"}, {"name": "스테레오 믹스 (Realtek)"}],
            "outputs": [{"name": "CABLE Input (VB-Audio Virtual Cable)"}, {"name": "VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)"}],
        }
        report = ar.detect_routing(devices)
        self.assertEqual(report["route"], ar.ROUTE_VOICEMEETER)
        self.assertEqual(report["switch_needed"], 0)
        self.assertIn("VoiceMeeter Output", report["discord_input_hint"])
        self.assertTrue(any("한 번만" in s for s in report["steps"]))

    def test_vb_cable_only_route(self) -> None:
        devices = {
            "inputs": [{"name": "CABLE Output (VB-Audio Virtual Cable)"}, {"name": "마이크 (USB Audio)"}],
            "outputs": [{"name": "CABLE Input (VB-Audio Virtual Cable)"}],
        }
        report = ar.detect_routing(devices)
        self.assertEqual(report["route"], ar.ROUTE_VB_CABLE)
        self.assertEqual(report["discord_input_hint"], "CABLE Output (VB-Audio Virtual Cable)")
        self.assertTrue(any("들리지 않습니다" in w for w in report["warnings"]))

    def test_missing_devices(self) -> None:
        report = ar.detect_routing({"inputs": [{"name": "마이크 (USB Audio)"}], "outputs": [{"name": "스피커"}]})
        self.assertEqual(report["route"], ar.ROUTE_MISSING)
        self.assertTrue(any("VB-CABLE" in s for s in report["steps"]))

    def test_report_text_and_policy(self) -> None:
        report = ar.detect_routing({"inputs": [], "outputs": []})
        text = ar.format_routing_report_ko(report)
        self.assertIn("라우팅 점검", text)
        self.assertIn("디스코드 클라이언트", text)

    def test_module_never_touches_discord_client_files(self) -> None:
        source = _read("aki_agent/audio_routing.py")
        # 모듈 설명(docstring)에는 "건드리지 않는 대상"을 적어 두었으므로 코드 본문만 검사한다.
        body = source.split('"""', 2)[-1].lower()
        for forbidden in ("appdata", "settings.json", "subprocess", "discord.exe", "os.remove", "shutil."):
            self.assertNotIn(forbidden, body)
        self.assertNotIn("open(", body)
        self.assertNotIn("write_text", body)


# ---------------------------------------------------------------------------
# 10. 배선 계약
# ---------------------------------------------------------------------------
class TestWiring(unittest.TestCase):
    def test_tray_wires_proxy_brain_and_actions(self) -> None:
        source = _read("aki_agent/tray_app.py")
        self.assertIn("PROXY_SYSTEM_NOTE_KO", source)
        self.assertIn('cfg.memory_dir / "discord_proxy"', source)
        self.assertIn("SandboxedToolRegistry", source)
        self.assertIn('"open_discord_settings"', source)
        self.assertIn('"discord_routing"', source)
        self.assertIn("_open_discord_settings_dialog", source)
        self.assertIn("normalize_nicknames", source)
        # 외부 유료 API는 디코 대리 모드에서 끈다.
        self.assertIn('fb["enabled"] = False', source)

    def test_hud_has_settings_button(self) -> None:
        source = _read("aki_agent/hud_window.py")
        self.assertIn("discord_settings_button", source)
        self.assertIn("_on_discord_settings_clicked", source)
        self.assertIn("open_discord_settings", source)
        view_src = _read("aki_agent/hud_window.py")
        self.assertIn("owner_nicknames", view_src)
        self.assertIn("자리비움", view_src)

    def test_status_exposes_new_fields(self) -> None:
        engine = dp.DiscordProxyEngine({"enabled": True}, device_probe=_ReadyProbe.probe, clock=_FakeClock())
        engine.set_enabled(True)
        status = engine.status()
        for key in (
            "owner_wake_enabled",
            "owner_nicknames",
            "owner_phrases",
            "away_mode",
            "away_reply",
            "follow_up_sec",
            "follow_up_max",
            "away_count",
            "follow_up_count",
        ):
            self.assertIn(key, status)
        self.assertEqual(status["owner_phrases"], ["하연", "희연"])

    def test_proxy_prompt_contains_rules(self) -> None:
        prompt = dp.build_proxy_prompt("오늘 날씨 어때", [("user", "안녕"), ("assistant", "안녕하세요!")], None)
        for token in ("디스코드 대리 모드", "web.weather", "개인정보", "1~3문장", "[최근 대화]", "안녕하세요!"):
            self.assertIn(token, prompt)


if __name__ == "__main__":
    unittest.main()
