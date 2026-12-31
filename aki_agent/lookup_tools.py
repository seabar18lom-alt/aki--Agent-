"""aki-agent v1.20.0 — 디코 대리 모드용 '간단한 조회' 읽기 전용 도구 (web.wiki · web.weather · web.fx · web.news).

하연님 요청(2027-01-01): "보통 이 사람들이 검색 용어로 쓰는 거라든가. 내가 자리비웠을 때 대신해 주는 거니까."
디스코드 음성 통화에서 친구들이 날씨·환율·뉴스·위키 같은 걸 물으면, 아키가 말로 답할 수 있게
공개 읽기 전용 HTTP API만 호출한다.

안전 경계
- 쓰기·실행·전송·결제 능력이 전혀 없는 **읽기 전용 GET 요청**만 한다(`RISK_READ_ONLY`).
- 요청 대상은 아래 4개 고정 호스트뿐이다. 모델(LLM)이 준비한 임의 URL을 여는 도구는 만들지 않는다.
  - `ko.wikipedia.org` (위키 요약)
  - `geocoding-api.open-meteo.com` · `api.open-meteo.com` (날씨)
  - `open.er-api.com` · `api.frankfurter.app` (환율)
  - `news.google.com` (뉴스 RSS)
- 디코 대리 모드 샌드박스(`discord_proxy.SANDBOX_SAFE_TOOLS`)에는 이 4개만 허용 목록으로 열려 있고,
  `file.*`·`shell.*`·`browser.*`·`app.*`·`youtube.*` 등은 그대로 하드 차단이다.
- 응답에는 출처(host)와 조회 시각만 담고, 사용자 PC 경로·계정·토큰 같은 정보는 넣지 않는다.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable, Mapping

WEB_WIKI_TOOL_NAME = "web.wiki"
WEB_WEATHER_TOOL_NAME = "web.weather"
WEB_FX_TOOL_NAME = "web.fx"
WEB_NEWS_TOOL_NAME = "web.news"
WEB_LOOKUP_TOOL_NAMES: tuple[str, ...] = (
    WEB_WIKI_TOOL_NAME,
    WEB_WEATHER_TOOL_NAME,
    WEB_FX_TOOL_NAME,
    WEB_NEWS_TOOL_NAME,
)

DEFAULT_LOOKUP_TIMEOUT_SEC = 8.0
DEFAULT_LOOKUP_PLACE = "광주광역시"
#: 자주 묻는 한국 주요 도시 좌표(위도, 경도). Open-Meteo 지오코딩이 한국어 지명에 약해(예: '서울' 결과 없음,
#: '부산'이 충청북도 산으로 잡힘) 정확한 값을 표로 고정하고, 표에 없는 지명만 지오코딩 API로 찾는다.
KOREAN_CITY_COORDS: dict[str, tuple[float, float]] = {
    "광주광역시": (35.1595, 126.8526),
    "광주": (35.1595, 126.8526),
    "서울": (37.5665, 126.9780),
    "서울특별시": (37.5665, 126.9780),
    "부산": (35.1796, 129.0756),
    "부산광역시": (35.1796, 129.0756),
    "대구": (35.8714, 128.6014),
    "인천": (37.4563, 126.7052),
    "대전": (36.3504, 127.3845),
    "울산": (35.5384, 129.3114),
    "세종": (36.4800, 127.2890),
    "수원": (37.2636, 127.0286),
    "성남": (37.4200, 127.1265),
    "고양": (37.6584, 126.8320),
    "용인": (37.2411, 127.1776),
    "부천": (37.5034, 126.7660),
    "안산": (37.3219, 126.8309),
    "청주": (36.6424, 127.4890),
    "천안": (36.8151, 127.1139),
    "전주": (35.8242, 127.1480),
    "익산": (35.9483, 126.9576),
    "목포": (34.8118, 126.3922),
    "여수": (34.7604, 127.6622),
    "순천": (34.9506, 127.4872),
    "광양": (34.9407, 127.6959),
    "나주": (35.0159, 126.7108),
    "해남": (34.5734, 126.5990),
    "무안": (34.9904, 126.4817),
    "제주": (33.4996, 126.5312),
    "서귀포": (33.2541, 126.5600),
    "춘천": (37.8813, 127.7300),
    "원주": (37.3422, 127.9202),
    "강릉": (37.7519, 128.8761),
    "포항": (36.0190, 129.3435),
    "경주": (35.8562, 129.2247),
    "구미": (36.1195, 128.3444),
    "창원": (35.2278, 128.6817),
    "진주": (35.1800, 128.1076),
    "김해": (35.2285, 128.8894),
    "양산": (35.3350, 129.0373),
    "거제": (34.8806, 128.6211),
    "통영": (34.8544, 128.4330),
}
MAX_RESULT_ITEMS = 5
MAX_TEXT_CHARS = 600
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
#: 위키미디어는 봇 정책상 '누가 쓰는 프로그램인지' 밝힌 UA를 요구한다(브라우저 UA로 위장한 반복 요청은 429).
#: 하연님 개인용 앱 이름과 공개 저장소 주소만 적는다(add: 2027-01-01 위키 429 실측).
_WIKIMEDIA_USER_AGENT = (
    "aki-agent/1.20.0 (personal voice assistant; +https://github.com/seabar18lom-alt/aki--Agent-)"
)

_WIKI_SUMMARY_URL = "https://ko.wikipedia.org/api/rest_v1/page/summary/{title}"
_WIKI_SEARCH_URL = "https://ko.wikipedia.org/w/api.php"
_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_FX_PRIMARY_URL = "https://open.er-api.com/v6/latest/{base}"
_FX_FALLBACK_URL = "https://api.frankfurter.app/latest"
_NEWS_RSS_URL = "https://news.google.com/rss/search"

#: WMO weather code → 한국어 설명 (Open-Meteo current.weather_code)
WMO_WEATHER_KO: dict[int, str] = {
    0: "맑음",
    1: "대체로 맑음",
    2: "구름 조금",
    3: "흐림",
    45: "안개",
    48: "서리 안개",
    51: "약한 이슬비",
    53: "이슬비",
    55: "강한 이슬비",
    56: "어는 이슬비",
    57: "강한 어는 이슬비",
    61: "약한 비",
    63: "비",
    65: "강한 비",
    66: "어는 비",
    67: "강한 어는 비",
    71: "약한 눈",
    73: "눈",
    75: "많은 눈",
    77: "싸락눈",
    80: "약한 소나기",
    81: "소나기",
    82: "강한 소나기",
    85: "약한 눈 소나기",
    86: "강한 눈 소나기",
    95: "천둥번개",
    96: "천둥번개·우박",
    99: "강한 천둥번개·우박",
}


class LookupInputError(ValueError):
    """조회 입력 오류(빈 검색어·지원하지 않는 통화 등)."""


# ---------------------------------------------------------------------------
# HTTP (표준 라이브러리 · 테스트에서 주입 가능)
# ---------------------------------------------------------------------------


def default_fetch_text(url: str, *, timeout: float = DEFAULT_LOOKUP_TIMEOUT_SEC) -> str:
    """공개 URL을 GET으로 읽어 텍스트로 돌려준다(리다이렉트 추적, 4MB 상한)."""
    ua = _WIKIMEDIA_USER_AGENT if "wikipedia.org" in url else _USER_AGENT
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=float(timeout)) as resp:  # noqa: S310 - 고정 https 호스트만 호출
        raw = resp.read(4 * 1024 * 1024)
    return raw.decode("utf-8", errors="replace")


def default_fetch_json(url: str, *, timeout: float = DEFAULT_LOOKUP_TIMEOUT_SEC) -> Any:
    return json.loads(default_fetch_text(url, timeout=timeout) or "{}")


def _clamp_text(text: Any, limit: int = MAX_TEXT_CHARS) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _strip_tags(html: Any) -> str:
    return re.sub(r"<[^>]+>", "", str(html or ""))


def _clean_query(query: Any, *, what: str = "검색어") -> str:
    text = str(query or "").strip()
    if not text:
        raise LookupInputError(f"{what}가 비어 있어요.")
    return text[:120]


# ---------------------------------------------------------------------------
# 위키 (web.wiki)
# ---------------------------------------------------------------------------


def wiki_lookup(
    query: Any,
    *,
    fetcher: Callable[..., Any] | None = None,
    timeout: float = DEFAULT_LOOKUP_TIMEOUT_SEC,
) -> dict[str, Any]:
    """한국어 위키백과에서 검색어의 요약을 찾는다(검색 → 첫 문서 요약)."""
    text = _clean_query(query, what="위키 검색어")
    fetch_json = fetcher or default_fetch_json
    search_params = {
        "action": "query",
        "list": "search",
        "srsearch": text,
        "format": "json",
        "srlimit": "1",
        "utf8": "1",
    }
    search_url = f"{_WIKI_SEARCH_URL}?{urllib.parse.urlencode(search_params)}"
    try:
        found = fetch_json(search_url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - 네트워크 실패는 결과로 알린다
        return {"ok": False, "tool": WEB_WIKI_TOOL_NAME, "error": f"위키 검색 실패: {exc}"}
    titles: list[str] = []
    hits = ((found or {}).get("query") or {}).get("search") or []
    for hit in hits if isinstance(hits, list) else []:
        if isinstance(hit, Mapping) and str(hit.get("title") or "").strip():
            titles.append(str(hit["title"]).strip())
    if not titles:
        return {"ok": True, "tool": WEB_WIKI_TOOL_NAME, "query": text, "title": "", "summary": "", "found": False}
    title = titles[0]
    summary_url = _WIKI_SUMMARY_URL.format(title=urllib.parse.quote(title.replace(" ", "_"), safe=""))
    try:
        summary = fetch_json(summary_url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": True,
            "tool": WEB_WIKI_TOOL_NAME,
            "query": text,
            "title": title,
            "summary": "",
            "found": True,
            "error": f"요약을 읽지 못했어요: {exc}",
            "url": f"https://ko.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}",
        }
    extract = _clamp_text((summary or {}).get("extract") or "")
    return {
        "ok": True,
        "tool": WEB_WIKI_TOOL_NAME,
        "query": text,
        "title": str((summary or {}).get("title") or title),
        "summary": extract,
        "found": bool(extract),
        "url": str(
            ((summary or {}).get("content_urls") or {}).get("desktop", {}).get("page")
            or f"https://ko.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
        ),
        "source": "ko.wikipedia.org",
    }


# ---------------------------------------------------------------------------
# 날씨 (web.weather)
# ---------------------------------------------------------------------------


def pick_geocode_result(results: Any, query: Any) -> dict[str, Any]:
    """지오코딩 후보 중 가장 그럴듯한 곳을 고른다.

    Open-Meteo 지오코딩은 한국어 지명에 약하다('부산'이 충청북도 산으로, '광주'가 충청남도 마을로 잡힘).
    그래서 feature_code가 PPLC/PPLA/ADM1(수도·도청 소재지·행정구역)인 후보를 먼저 고르고,
    그다음 인구가 가장 큰 후보를 고른다. 자주 쓰는 도시는 `KOREAN_CITY_COORDS` 표로 아예 우회한다.
    """
    items = [r for r in (results or []) if isinstance(r, Mapping)]
    if not items:
        return {}
    # 도청·광역시청 소재지(PPLA/PPLC)나 행정구역(ADM1)을 먼저 고르고, 그다음 인구가 큰 곳을 고른다.
    preferred_codes = ("PPLC", "PPLA", "ADM1")
    for code in preferred_codes:
        for item in items:
            if str(item.get("feature_code") or "").upper() == code:
                return dict(item)
    with_pop = [i for i in items if isinstance(i.get("population"), (int, float)) and i.get("population")]
    if with_pop:
        return dict(max(with_pop, key=lambda i: float(i.get("population") or 0)))
    return dict(items[0])


def weather_lookup(
    place: Any = "",
    *,
    fetcher: Callable[..., Any] | None = None,
    default_place: str = DEFAULT_LOOKUP_PLACE,
    timeout: float = DEFAULT_LOOKUP_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Open-Meteo로 지금 날씨·오늘 최고/최저·강수 확률을 조회한다(도시 이름만 사용)."""
    name = str(place or "").strip() or str(default_place or DEFAULT_LOOKUP_PLACE).strip()
    fetch_json = fetcher or default_fetch_json
    top: dict[str, Any] = {}
    fixed = KOREAN_CITY_COORDS.get(name)
    if fixed is not None:
        lat, lon = fixed
        label, region = name, "대한민국"
    else:
        geo_url = f"{_GEOCODE_URL}?{urllib.parse.urlencode({'name': name, 'count': '10', 'language': 'ko', 'format': 'json'})}"
        try:
            geo = fetch_json(geo_url, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "tool": WEB_WEATHER_TOOL_NAME, "place": name, "error": f"지역 검색 실패: {exc}"}
        results = (geo or {}).get("results") if isinstance(geo, Mapping) else None
        if not isinstance(results, list) or not results:
            return {"ok": True, "tool": WEB_WEATHER_TOOL_NAME, "place": name, "found": False, "summary": ""}
        top = pick_geocode_result(results, name)
        try:
            lat = float(top.get("latitude"))
            lon = float(top.get("longitude"))
        except (TypeError, ValueError):
            return {"ok": False, "tool": WEB_WEATHER_TOOL_NAME, "place": name, "error": "좌표를 읽지 못했어요."}
        label = str(top.get("name") or name)
        region = ", ".join(
            str(part) for part in (top.get("admin1"), top.get("country")) if str(part or "").strip()
        )
    forecast_params = {
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "current": "temperature_2m,apparent_temperature,weather_code,precipitation,relative_humidity_2m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": "Asia/Seoul",
        "forecast_days": "1",
    }
    forecast_url = f"{_FORECAST_URL}?{urllib.parse.urlencode(forecast_params)}"
    try:
        data = fetch_json(forecast_url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "tool": WEB_WEATHER_TOOL_NAME, "place": label, "error": f"날씨 조회 실패: {exc}"}
    cur = (data or {}).get("current") if isinstance(data, Mapping) else None
    daily = (data or {}).get("daily") if isinstance(data, Mapping) else None
    cur = cur if isinstance(cur, Mapping) else {}
    daily = daily if isinstance(daily, Mapping) else {}

    def _num(value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    code = None
    try:
        code = int(cur.get("weather_code"))
    except (TypeError, ValueError):
        code = None
    temp = _num(cur.get("temperature_2m"))
    feels = _num(cur.get("apparent_temperature"))
    tmax = _num((daily.get("temperature_2m_max") or [None])[0])
    tmin = _num((daily.get("temperature_2m_min") or [None])[0])
    pop = _num((daily.get("precipitation_probability_max") or [None])[0])
    cond = WMO_WEATHER_KO.get(code if code is not None else -1, "")
    parts: list[str] = []
    if temp is not None:
        parts.append(f"지금 {temp:.0f}도")
    if cond:
        parts.append(cond)
    if feels is not None and temp is not None and abs(feels - temp) >= 1.5:
        parts.append(f"체감 {feels:.0f}도")
    if tmin is not None and tmax is not None:
        parts.append(f"오늘 {tmin:.0f}~{tmax:.0f}도")
    if pop is not None:
        parts.append(f"강수 확률 {pop:.0f}%")
    summary = f"{label}{('(' + region + ')') if region else ''}: " + ", ".join(parts) if parts else ""
    return {
        "ok": True,
        "tool": WEB_WEATHER_TOOL_NAME,
        "place": label,
        "region": region,
        "found": bool(parts),
        "summary": _clamp_text(summary),
        "temperature_c": temp,
        "apparent_c": feels,
        "humidity": cur.get("relative_humidity_2m"),
        "condition": cond,
        "temp_max_c": tmax,
        "temp_min_c": tmin,
        "precipitation_probability_max": pop,
        "timezone": "Asia/Seoul",
        "source": "open-meteo.com",
    }


# ---------------------------------------------------------------------------
# 환율 (web.fx)
# ---------------------------------------------------------------------------

_FX_ALIASES: dict[str, str] = {
    "달러": "USD",
    "미국달러": "USD",
    "엔": "JPY",
    "엔화": "JPY",
    "일본엔": "JPY",
    "유로": "EUR",
    "위안": "CNY",
    "중국위안": "CNY",
    "원": "KRW",
    "원화": "KRW",
    "파운드": "GBP",
    "호주달러": "AUD",
    "캐나다달러": "CAD",
}


def normalize_currency(value: Any, default: str = "USD") -> str:
    """'달러'·'usd'·' 엔 ' 같은 입력을 ISO 3자 코드로 정리한다."""
    text = str(value or "").strip()
    if not text:
        return default
    code = _FX_ALIASES.get(text.replace(" ", ""), text.upper())
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise LookupInputError(f"통화 코드를 알 수 없어요: {value!r} (예: USD, JPY, EUR)")
    return code


def fx_lookup(
    base: Any = "USD",
    quote: Any = "KRW",
    *,
    fetcher: Callable[..., Any] | None = None,
    timeout: float = DEFAULT_LOOKUP_TIMEOUT_SEC,
) -> dict[str, Any]:
    """환율 조회(1 base = ? quote). open.er-api 실패 시 frankfurter로 한 번 더 시도한다."""
    base_code = normalize_currency(base, "USD")
    quote_code = normalize_currency(quote, "KRW")
    fetch_json = fetcher or default_fetch_json
    errors: list[str] = []
    rate: float | None = None
    updated = ""
    source = ""
    try:
        data = fetch_json(_FX_PRIMARY_URL.format(base=base_code), timeout=timeout)
        rates = (data or {}).get("rates") if isinstance(data, Mapping) else None
        if isinstance(rates, Mapping) and quote_code in rates:
            rate = float(rates[quote_code])
            updated = str((data or {}).get("time_last_update_utc") or "")
            source = "open.er-api.com"
        else:
            errors.append("open.er-api 응답에 해당 통화가 없어요")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"open.er-api 실패: {exc}")
    if rate is None:
        try:
            params = {"from": base_code, "to": quote_code}
            data = fetch_json(f"{_FX_FALLBACK_URL}?{urllib.parse.urlencode(params)}", timeout=timeout)
            rates = (data or {}).get("rates") if isinstance(data, Mapping) else None
            if isinstance(rates, Mapping) and quote_code in rates:
                rate = float(rates[quote_code])
                updated = str((data or {}).get("date") or "")
                source = "frankfurter.app"
        except Exception as exc:  # noqa: BLE001
            errors.append(f"frankfurter 실패: {exc}")
    if rate is None:
        return {
            "ok": False,
            "tool": WEB_FX_TOOL_NAME,
            "base": base_code,
            "quote": quote_code,
            "error": "; ".join(errors) or "환율을 읽지 못했어요.",
        }
    return {
        "ok": True,
        "tool": WEB_FX_TOOL_NAME,
        "base": base_code,
        "quote": quote_code,
        "rate": rate,
        "summary": f"1 {base_code} = {rate:,.2f} {quote_code}",
        "updated": updated,
        "source": source,
    }


# ---------------------------------------------------------------------------
# 뉴스 (web.news)
# ---------------------------------------------------------------------------

_NEWS_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def news_lookup(
    query: Any = "",
    *,
    fetcher: Callable[..., str] | None = None,
    limit: int = 3,
    timeout: float = DEFAULT_LOOKUP_TIMEOUT_SEC,
) -> dict[str, Any]:
    """구글 뉴스 RSS에서 검색어 관련 헤드라인을 읽는다(제목·출처만)."""
    text = str(query or "").strip()[:80]
    fetch_text = fetcher or default_fetch_text
    count = max(1, min(int(limit or 3), MAX_RESULT_ITEMS))
    params = {"q": text, "hl": "ko", "gl": "KR", "ceid": "KR:ko"}
    url = f"{_NEWS_RSS_URL}?{urllib.parse.urlencode(params)}"
    try:
        xml_text = fetch_text(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "tool": WEB_NEWS_TOOL_NAME, "query": text, "error": f"뉴스 조회 실패: {exc}"}
    items = parse_news_rss(xml_text, limit=count)
    return {
        "ok": True,
        "tool": WEB_NEWS_TOOL_NAME,
        "query": text,
        "found": bool(items),
        "items": items,
        "summary": _clamp_text(
            " / ".join(item.get("title", "") for item in items) if items else ""
        ),
        "source": "news.google.com",
    }


def parse_news_rss(xml_text: Any, *, limit: int = 3) -> list[dict[str, str]]:
    """구글 뉴스 RSS XML → [{title, source, published}] (파싱 실패 시 정규식 폴백)."""
    raw = str(xml_text or "")
    if not raw.strip():
        return []
    out: list[dict[str, str]] = []
    try:
        root = ET.fromstring(raw)
        for item in root.iter("item"):
            title = _strip_tags(item.findtext("title") or "").strip()
            if not title:
                continue
            source_el = item.find("source")
            out.append(
                {
                    "title": _clamp_text(title, 200),
                    "source": _strip_tags(source_el.text if source_el is not None else "").strip(),
                    "published": str(item.findtext("pubDate") or "").strip(),
                }
            )
            if len(out) >= limit:
                break
        return out
    except Exception:  # noqa: BLE001 - XML이 깨졌으면 정규식으로 제목만
        pass
    titles = _NEWS_TITLE_RE.findall(raw)
    for title in titles[1:]:  # 첫 title은 채널 제목
        clean = _strip_tags(title).strip()
        if not clean:
            continue
        out.append({"title": _clamp_text(clean, 200), "source": "", "published": ""})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# 도구 등록
# ---------------------------------------------------------------------------

_WEB_WIKI_DESCRIPTION = (
    "한국어 위키백과에서 낱말·인물·개념의 뜻을 찾아 짧게 요약해 줍니다. "
    "'○○가 뭐야?', '△△ 누구야?'처럼 뜻이나 설명을 물을 때 사용하세요."
)
_WEB_WIKI_PARAMETERS = {
    "type": "object",
    "properties": {"query": {"type": "string", "description": "위키백과에서 찾을 낱말(한국어)"}},
    "required": ["query"],
}
_WEB_WEATHER_DESCRIPTION = (
    "도시 이름으로 지금 날씨와 오늘 최고·최저 기온, 강수 확률을 조회합니다. "
    "'오늘 날씨 어때?', '광주 추워?' 같은 질문에 사용하세요. 지명이 없으면 기본 지역으로 조회합니다."
)
_WEB_WEATHER_PARAMETERS = {
    "type": "object",
    "properties": {"place": {"type": "string", "description": "도시·지역 이름(예: 광주, 서울, 도쿄). 비워도 됩니다."}},
}
_WEB_FX_DESCRIPTION = (
    "환율을 조회합니다(1 base = ? quote). '달러 환율 얼마야?', '엔화로 바꾸면?' 같은 질문에 사용하세요."
)
_WEB_FX_PARAMETERS = {
    "type": "object",
    "properties": {
        "base": {"type": "string", "description": "기준 통화(USD·JPY·EUR 등 또는 '달러'·'엔')"},
        "quote": {"type": "string", "description": "비교 통화(기본 KRW)"},
    },
}
_WEB_NEWS_DESCRIPTION = (
    "구글 뉴스에서 검색어 관련 최신 헤드라인 1~5개를 읽어 옵니다. "
    "'○○ 뉴스 있어?', '요즘 무슨 일 있어?' 같은 질문에 사용하세요."
)
_WEB_NEWS_PARAMETERS = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "뉴스 검색어(비우면 오늘 주요 뉴스)"},
        "limit": {"type": "integer", "description": "가져올 기사 수(1~5, 기본 3)"},
    },
}


def register_lookup_tools(
    registry: Any,
    *,
    fetcher: Callable[..., Any] | None = None,
    default_place: str = DEFAULT_LOOKUP_PLACE,
    replace: bool = False,
) -> Any:
    """v1.20.0: 읽기 전용 조회 도구 4종을 레지스트리에 등록한다(디코 대리 모드 허용 목록과 같은 이름)."""
    from aki_agent.tool_registry import RISK_READ_ONLY

    def _wiki(query: Any = "", **_: Any) -> dict[str, Any]:
        return wiki_lookup(query, fetcher=fetcher)

    def _weather(place: Any = "", **_: Any) -> dict[str, Any]:
        return weather_lookup(place, fetcher=fetcher, default_place=default_place)

    def _fx(base: Any = "USD", quote: Any = "KRW", **_: Any) -> dict[str, Any]:
        return fx_lookup(base, quote, fetcher=fetcher)

    def _news(query: Any = "", limit: Any = 3, **_: Any) -> dict[str, Any]:
        return news_lookup(query, fetcher=fetcher, limit=int(limit or 3))

    registry.register(
        name=WEB_WIKI_TOOL_NAME,
        description=_WEB_WIKI_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=_wiki,
        timeout_s=20.0,
        tags=("web", "lookup", "wiki", "read_only"),
        parameters=_WEB_WIKI_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=WEB_WEATHER_TOOL_NAME,
        description=_WEB_WEATHER_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=_weather,
        timeout_s=20.0,
        tags=("web", "lookup", "weather", "read_only"),
        parameters=_WEB_WEATHER_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=WEB_FX_TOOL_NAME,
        description=_WEB_FX_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=_fx,
        timeout_s=20.0,
        tags=("web", "lookup", "fx", "read_only"),
        parameters=_WEB_FX_PARAMETERS,
        replace=replace,
    )
    registry.register(
        name=WEB_NEWS_TOOL_NAME,
        description=_WEB_NEWS_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=_news,
        timeout_s=20.0,
        tags=("web", "lookup", "news", "read_only"),
        parameters=_WEB_NEWS_PARAMETERS,
        replace=replace,
    )
    return registry


__all__ = [
    "DEFAULT_LOOKUP_PLACE",
    "KOREAN_CITY_COORDS",
    "DEFAULT_LOOKUP_TIMEOUT_SEC",
    "LookupInputError",
    "WEB_FX_TOOL_NAME",
    "WEB_LOOKUP_TOOL_NAMES",
    "WEB_NEWS_TOOL_NAME",
    "WEB_WEATHER_TOOL_NAME",
    "WEB_WIKI_TOOL_NAME",
    "WMO_WEATHER_KO",
    "default_fetch_json",
    "default_fetch_text",
    "fx_lookup",
    "news_lookup",
    "normalize_currency",
    "pick_geocode_result",
    "parse_news_rss",
    "register_lookup_tools",
    "weather_lookup",
    "wiki_lookup",
]
