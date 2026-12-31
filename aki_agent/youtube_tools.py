"""aki-agent v1.19.4 — YouTube 검색 후 바로 재생 도구 `youtube.search_and_play`.

무엇
- 사용자가 "유튜브 켜서 페이커 최신 영상 틀어 줘"처럼 말하면, YouTube Data API 키·Playwright 없이
  `https://www.youtube.com/results?search_query=...` HTML을 HTTP GET으로 받아 `ytInitialData` JSON의
  `videoRenderer` 목록에서 첫 영상의 videoId(11자)와 제목을 뽑고, `https://www.youtube.com/watch?v={video_id}`만
  조합해 기본 브라우저로 연다(재생).
- 최신 영상 요청(`latest=True`)이면 업로드 날짜순 정렬 파라미터(`sp`)를 붙인다.

보안 경계
- 외부로 여는 URL은 `https://www.youtube.com/watch?v={video_id}`(videoId는 `^[A-Za-z0-9_-]{11}$` 검증) 아니면
  실패 폴백용 검색 페이지(`https://www.youtube.com/results?...`) 하나뿐이다. 검색 결과에서 얻은 문자열을
  임의 URL로 조립하지 않는다.
- 디코 대리 모드(`discord_proxy.py`) 샌드박스에서는 `youtube.` 접두사가 하드 차단되므로 이 도구도 실행되지 않는다.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
import webbrowser
from typing import Any, Callable

YOUTUBE_SEARCH_TOOL_NAME = "youtube.search_and_play"
YOUTUBE_SEARCH_BASE_URL = "https://www.youtube.com/results"
YOUTUBE_WATCH_BASE_URL = "https://www.youtube.com/watch?v="

#: 업로드 날짜순 정렬 파라미터.
#: 계획서/공개 예시에는 `sp=CAI%253D`(이중 인코딩)로 적히기도 하지만, 실제 요청 URL에는 한 번 인코딩한
#: `CAI%3D`를 보내야 YouTube가 날짜순 정렬을 적용한다(2026-12-31 실측: `CAI%253D`는 '2년 전' 영상이
#: 두 번째에 섞였고 `CAI%3D`는 최근 영상만 정렬됐다). 입력으로 `CAI%253D`가 와도 같은 값으로 정규화한다.
YOUTUBE_UPLOAD_DATE_SP = "CAI%3D"
YOUTUBE_UPLOAD_DATE_SP_ALIASES = frozenset({"CAI%3D", "CAI%253D", "CAI%253d", "CAI%3d"})

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_VIDEO_ID_FALLBACK_RE = re.compile(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"')
_YT_INITIAL_DATA_RE = re.compile(r"ytInitialData\s*[=:]\s*\{")
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
DEFAULT_FETCH_TIMEOUT_SEC = 12.0
MAX_HTML_BYTES = 4 * 1024 * 1024
MAX_CANDIDATES = 5


class YouTubeToolError(ValueError):
    """잘못된 검색어·videoId 등 입력 오류."""


def validate_video_id(value: Any) -> str:
    """11자 YouTube videoId인지 검증한다. 아니면 YouTubeToolError."""
    text = str(value or "").strip()
    if not VIDEO_ID_RE.match(text):
        raise YouTubeToolError("유효한 YouTube 영상 ID(11자, 영문·숫자·-_)가 아니에요.")
    return text


def build_watch_url(video_id: Any) -> str:
    """검증된 videoId로만 `https://www.youtube.com/watch?v={video_id}`를 조합한다."""
    return YOUTUBE_WATCH_BASE_URL + validate_video_id(video_id)


def normalize_sort_sp(sp: Any) -> str:
    """정렬 파라미터를 정규화한다(빈 값이면 그대로 빈 문자열, CAI 계열은 단일 인코딩 CAI%3D)."""
    raw = str(sp or "").strip()
    if not raw:
        return ""
    if raw in YOUTUBE_UPLOAD_DATE_SP_ALIASES:
        return YOUTUBE_UPLOAD_DATE_SP
    return raw


def build_search_url(query: Any, *, latest: bool = False) -> str:
    """YouTube 검색 페이지 URL을 만든다. latest=True면 업로드 날짜순 정렬 파라미터를 붙인다."""
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        raise YouTubeToolError("검색어(query)가 비어 있어요.")
    params = urllib.parse.urlencode({"search_query": q})
    url = f"{YOUTUBE_SEARCH_BASE_URL}?{params}"
    if latest:
        url += f"&sp={YOUTUBE_UPLOAD_DATE_SP}"
    return url


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y", "on")
    return False


def _extract_balanced_json(html: str, start_brace: int) -> str | None:
    """start_brace 위치의 `{`부터 중괄호 짝이 맞는 JSON 문자열을 꺼낸다(문자열 리터럴 내부 무시)."""
    if start_brace < 0 or start_brace >= len(html) or html[start_brace] != "{":
        return None
    depth = 0
    in_string = False
    escaped = False
    for idx in range(start_brace, len(html)):
        ch = html[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return html[start_brace : idx + 1]
    return None


def parse_yt_initial_data(html: str) -> dict[str, Any] | None:
    """응답 HTML에서 `ytInitialData` JSON 객체를 꺼내 dict로 돌려준다. 없으면 None."""
    text = str(html or "")
    for match in _YT_INITIAL_DATA_RE.finditer(text):
        brace = text.find("{", match.start())
        blob = _extract_balanced_json(text, brace) if brace >= 0 else None
        if not blob:
            continue
        try:
            data = json.loads(blob)
        except Exception:  # noqa: BLE001 - 다음 후보/정규식 폴백으로
            continue
        if isinstance(data, dict):
            return data
    return None


def _renderer_text(node: Any) -> str:
    if isinstance(node, dict):
        if isinstance(node.get("simpleText"), str):
            return str(node["simpleText"]).strip()
        runs = node.get("runs")
        if isinstance(runs, list):
            parts = [str(r.get("text") or "") for r in runs if isinstance(r, dict)]
            return "".join(parts).strip()
        if isinstance(node.get("text"), str):
            return str(node["text"]).strip()
    if isinstance(node, str):
        return node.strip()
    return ""


def _walk_video_renderers(node: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(node, dict):
        renderer = node.get("videoRenderer")
        if isinstance(renderer, dict):
            video_id = str(renderer.get("videoId") or "").strip()
            if VIDEO_ID_RE.match(video_id):
                out.append(
                    {
                        "video_id": video_id,
                        "title": _renderer_text(renderer.get("title")),
                        "channel": _renderer_text(renderer.get("ownerText")),
                        "published": _renderer_text(renderer.get("publishedTimeText")),
                        "length": _renderer_text(renderer.get("lengthText")),
                    }
                )
        for value in node.values():
            _walk_video_renderers(value, out)
    elif isinstance(node, list):
        for item in node:
            _walk_video_renderers(item, out)


def extract_search_results(html: str, *, limit: int = MAX_CANDIDATES) -> list[dict[str, Any]]:
    """검색 결과 HTML에서 videoRenderer 목록(video_id·title·channel·published·length)을 순서대로 뽑는다.

    ytInitialData JSON이 없거나 비정상이면 `"videoId":"..."` 정규식 폴백으로 ID만이라도 모은다.
    유효하지 않은(11자 패턴이 아닌) ID는 버리고, 중복 ID는 첫 항목만 남긴다.
    """
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    data = parse_yt_initial_data(html)
    if data is not None:
        found: list[dict[str, Any]] = []
        _walk_video_renderers(data, found)
        for item in found:
            vid = str(item.get("video_id") or "")
            if vid in seen or not VIDEO_ID_RE.match(vid):
                continue
            seen.add(vid)
            results.append(item)
            if len(results) >= max(1, int(limit)):
                return results
    if results:
        return results
    for match in _VIDEO_ID_FALLBACK_RE.finditer(str(html or "")):
        vid = match.group(1)
        if vid in seen or not VIDEO_ID_RE.match(vid):
            continue
        seen.add(vid)
        results.append({"video_id": vid, "title": "", "channel": "", "published": "", "length": ""})
        if len(results) >= max(1, int(limit)):
            break
    return results


def default_fetch(url: str, timeout: float = DEFAULT_FETCH_TIMEOUT_SEC) -> str:
    """YouTube 검색 HTML을 표준 라이브러리로 GET한다(쿠키·로그인 없음)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5",
            "Accept": "text/html,application/xhtml+xml",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=float(timeout)) as resp:  # noqa: S310 - YouTube 검색 URL만
        raw = resp.read(MAX_HTML_BYTES)
    return raw.decode("utf-8", errors="replace")


def default_opener(url: str) -> bool:
    """기본 브라우저로 URL을 연다(watch URL 또는 검색 페이지 URL만)."""
    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:  # noqa: BLE001
        return False


def _call_fetch(fetcher: Callable[..., str], url: str, timeout: float) -> str:
    try:
        return str(fetcher(url, timeout) or "")
    except TypeError:
        return str(fetcher(url) or "")


def _short_title(text: str, limit: int = 80) -> str:
    title = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(title) <= limit:
        return title
    return title[: limit - 1].rstrip() + "…"


def search_and_play(
    query: Any,
    latest: Any = False,
    *,
    opener: Callable[[str], Any] | None = None,
    fetcher: Callable[..., str] | None = None,
    timeout: float = DEFAULT_FETCH_TIMEOUT_SEC,
    max_candidates: int = MAX_CANDIDATES,
) -> dict[str, Any]:
    """유튜브에서 query를 검색해 첫 영상을 브라우저로 바로 연다(재생).

    - 검색 결과가 있으면 `https://www.youtube.com/watch?v={video_id}`만 연다.
    - 결과가 없거나 HTML을 해석하지 못하면 검색 페이지 URL로 폴백한다(검색 결과를 열어 둠).
    - opener/fetcher는 테스트에서 주입할 수 있다.
    """
    q = re.sub(r"\s+", " ", str(query or "")).strip()
    if not q:
        raise YouTubeToolError("검색어(query)가 비어 있어요.")
    latest_flag = _as_bool(latest)
    search_url = build_search_url(q, latest=latest_flag)
    do_open = opener or default_opener
    do_fetch = fetcher or default_fetch

    html = ""
    fetch_error = ""
    try:
        html = _call_fetch(do_fetch, search_url, float(timeout))
    except Exception as exc:  # noqa: BLE001 - 네트워크 실패도 검색 페이지 폴백으로 이어 간다
        fetch_error = f"{type(exc).__name__}: {str(exc)[:160]}"

    results = extract_search_results(html, limit=max_candidates) if html else []
    candidates: list[dict[str, Any]] = []
    for item in results[: max(1, int(max_candidates))]:
        try:
            watch = build_watch_url(item.get("video_id"))
        except YouTubeToolError:
            continue
        candidates.append(
            {
                "video_id": item["video_id"],
                "title": item.get("title", ""),
                "channel": item.get("channel", ""),
                "published": item.get("published", ""),
                "url": watch,
            }
        )

    if candidates:
        best = candidates[0]
        watch_url = best["url"]
        try:
            opened = bool(do_open(watch_url))
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "query": q,
                "latest": latest_flag,
                "opened": False,
                "fallback": False,
                "video_id": best["video_id"],
                "title": best["title"],
                "url": watch_url,
                "candidates": candidates,
                "message": f"유튜브 영상을 찾았지만 브라우저를 열지 못했어요: {exc}",
            }
        title_short = _short_title(best["title"])
        label = f"'{q}' 최신 영상" if latest_flag else f"'{q}' 영상"
        if title_short:
            message = f"유튜브에서 {label}을 찾아 바로 틀었어요: {title_short}"
        else:
            message = f"유튜브에서 {label}을 찾아 바로 틀었어요."
        if not opened:
            message = f"유튜브에서 {label}을 찾았지만 브라우저를 열지 못했어요: {watch_url}"
        return {
            "ok": opened,
            "query": q,
            "latest": latest_flag,
            "opened": opened,
            "fallback": False,
            "video_id": best["video_id"],
            "title": best["title"],
            "channel": best.get("channel", ""),
            "published": best.get("published", ""),
            "url": watch_url,
            "fallback_url": search_url,
            "candidates": candidates,
            "message": message,
        }

    # 검색 결과 없음/해석 실패 → 검색 페이지 URL로 폴백(외부로 여는 URL은 검색 페이지 하나뿐)
    try:
        opened = bool(do_open(search_url))
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "query": q,
            "latest": latest_flag,
            "opened": False,
            "fallback": True,
            "video_id": "",
            "title": "",
            "url": search_url,
            "candidates": [],
            "message": f"유튜브 검색 페이지를 열지 못했어요: {exc}",
        }
    if fetch_error:
        message = "유튜브 검색 결과를 불러오지 못해 검색 페이지를 대신 열었어요. 화면에서 영상을 골라 주세요."
    else:
        message = "유튜브 검색 결과가 비어 있어 검색 페이지를 열었어요. 화면에서 영상을 골라 주세요."
    return {
        "ok": opened,
        "query": q,
        "latest": latest_flag,
        "opened": opened,
        "fallback": True,
        "video_id": "",
        "title": "",
        "url": search_url,
        "candidates": [],
        "message": message,
        "fetch_error": fetch_error,
    }


# --------------------------------------------------------------------------- 도구 등록

YOUTUBE_SEARCH_DESCRIPTION = (
    "유튜브에서 특정 인물·주제·최신 영상을 검색해서 첫 번째 영상을 브라우저로 바로 틀어 줍니다(재생). "
    "유튜브에서 '~ 최신 영상 틀어 줘', '유튜브 켜서 ~ 찾아서 재생해 줘'처럼 말할 때 사용하세요. "
    "`browser.open`으로 유튜브를 열지 말 것 — browser.open은 동적 페이지 내용을 읽지 못하고 유튜브만 열고 끝납니다. "
    "query에는 검색어(인물·주제)만 넣고, 최신 영상을 원하면 latest=true로 넣으세요. "
    "Use this tool when the user asks to search YouTube for a person/topic/latest video and play it right away. "
    "Do NOT use browser.open for YouTube searches or playback."
)

YOUTUBE_SEARCH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "유튜브 검색어(인물·주제·곡명 등. 예: '페이커', '아이유 밤편지')",
        },
        "latest": {
            "type": "boolean",
            "description": "선택. true면 업로드 날짜순(최신) 정렬로 첫 영상을 고릅니다(기본 false).",
        },
    },
    "required": ["query"],
}


def register_youtube_tools(
    registry: Any,
    *,
    opener: Callable[[str], Any] | None = None,
    fetcher: Callable[..., str] | None = None,
    replace: bool = False,
) -> Any:
    """v1.19.4: 읽기/브라우저 열기 도구 `youtube.search_and_play`를 레지스트리에 등록한다."""
    from aki_agent.tool_registry import RISK_READ_ONLY

    def _handler(query: Any = "", latest: Any = False, **_: Any) -> dict[str, Any]:
        return search_and_play(query, latest, opener=opener, fetcher=fetcher)

    registry.register(
        name=YOUTUBE_SEARCH_TOOL_NAME,
        description=YOUTUBE_SEARCH_DESCRIPTION,
        risk_level=RISK_READ_ONLY,
        handler=_handler,
        timeout_s=30.0,
        tags=("youtube", "media", "search", "play", "open"),
        parameters=YOUTUBE_SEARCH_PARAMETERS,
        replace=replace,
    )
    return registry


__all__ = [
    "DEFAULT_FETCH_TIMEOUT_SEC",
    "VIDEO_ID_RE",
    "YOUTUBE_SEARCH_DESCRIPTION",
    "YOUTUBE_SEARCH_PARAMETERS",
    "YOUTUBE_SEARCH_TOOL_NAME",
    "YOUTUBE_UPLOAD_DATE_SP",
    "YOUTUBE_UPLOAD_DATE_SP_ALIASES",
    "YouTubeToolError",
    "build_search_url",
    "build_watch_url",
    "default_fetch",
    "default_opener",
    "extract_search_results",
    "normalize_sort_sp",
    "parse_yt_initial_data",
    "register_youtube_tools",
    "search_and_play",
    "validate_video_id",
]
