"""aki-agent v1.20.0 테스트 — 공개 읽기 전용 조회 도구(`lookup_tools.py`) — 위키·날씨·환율·뉴스.

v1.22.0: 디코 대리 모드(슈퍼 대리 모드) 제거와 함께 조회 도구는 일반 대화 도구로 계속 등록된다.
주입한 가짜 fetcher로 네트워크 없이 파싱·폴백·오류 경로를 검증한다.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from aki_agent import lookup_tools as lt

PKG_ROOT = Path(__file__).resolve().parent.parent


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
