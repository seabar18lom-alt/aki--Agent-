"""aki-agent v1.19.0 — 「PC 리모컨」 에이전트 블루프린트(매니페스트) 로더·검증기.

리모컨 웹/PWA UI(`web/`)는 화면에 표시할 에이전트 이름·초상·강조색·엔드포인트·탭 구성을
코드에 박지 않고, PC 서버가 내려주는 **블루프린트 JSON(매니페스트)** 하나(`GET /api/blueprint`)로
주입받는다. 이렇게 하면 Agent Factory가 만든 다른 에이전트 패키지에서도 같은 리모컨 UI가
그 에이전트의 이름·초상·테마 색으로 자동으로 바뀐다.

우선순위(서버 로드):
1. `remote_api.blueprint_path` (있다면 그 JSON 파일)
2. `config/remote_blueprint.json` (있으면)
3. `config/agent.json`의 `agent_name`·`hud.theme`·`hud.avatar_path`에서 파생(Agent Factory 패키지 포함)
4. 기본값(아키 · 나전칠기 다크)

PC 단독 버튼판(잠금·볼륨·미디어·앱 실행)은 이 블루프린트와 무관하게 서버의 `pc_deck` 모듈이
독립적으로 처리한다. 블루프린트는 어디까지나 "표시(이름·초상·색·탭·기본 버튼판)"만 주입한다.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger("aki_agent.remote_blueprint")

REMOTE_BLUEPRINT_SCHEMA_VERSION = 1
DEFAULT_APP_NAME = "PC 리모컨"
DEFAULT_AGENT_NAME = "아키"
DEFAULT_AVATAR = "/aki-avatar.png"
DEFAULT_ACCENT = "#5CE1E6"
DEFAULT_ACCENT2 = "#B692F6"
DEFAULT_ENDPOINT = "/api/chat"
DEFAULT_GREETING = "안녕! PC 리모컨 아키 탭이야. 폰에서 바로 말 걸거나 명령을 보내 줘."
BLUEPRINT_FILENAME = "remote_blueprint.json"

#: 리모컨 4탭 — 순서·표시 이름의 정본. 블루프린트는 이 중 일부를 빼거나 순서를 바꿀 수 있다.
TAB_DEFS: dict[str, dict[str, str]] = {
    "deck": {"icon": "🖥️", "label": "PC 데크"},
    "agent": {"icon": "✨", "label": DEFAULT_AGENT_NAME},
    "approvals": {"icon": "🛡️", "label": "승인"},
    "settings": {"icon": "⚙️", "label": "설정"},
}
TAB_ORDER: tuple[str, ...] = ("deck", "agent", "approvals", "settings")

MAX_NAME_LEN = 24
MAX_GREETING_LEN = 120
MAX_LABEL_LEN = 24
MAX_ICON_LEN = 8
MAX_URL_LEN = 2048
MAX_BOARD_ITEMS = 16

_ACCENT_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_AVATAR_RE = re.compile(r"^/[A-Za-z0-9._\-/]{1,80}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

#: 기본 버튼판(사용자가 설정 탭에서 언제든 바꿀 수 있다). URL은 http/https만.
DEFAULT_BOARD: list[dict[str, str]] = [
    {"id": "youtube", "label": "YouTube", "icon": "▶️", "kind": "url", "target": "https://www.youtube.com"},
    {"id": "github", "label": "GitHub", "icon": "🐙", "kind": "url", "target": "https://github.com"},
]


def _clean_text(value: Any, max_len: int) -> str:
    text = str(value if value is not None else "")
    text = _CONTROL_RE.sub("", text)
    # 표시 전용 텍스트 — HTML 태그/속성 주입에 쓰이는 꺾쇠괄호는 제거한다(UI는 textContent로만 렌더).
    text = text.replace("<", "").replace(">", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len]


def normalize_accent(value: Any, default: str = DEFAULT_ACCENT) -> str:
    """`#RRGGBB`만 허용한다(CSS 주입 방지 — 영숫자 6자리 외 전부 거부)."""
    text = str(value if value is not None else "").strip()
    if _ACCENT_RE.match(text):
        return text.upper()
    return default


def sanitize_avatar(value: Any) -> str:
    """같은 출처의 절대 경로(`/aki-avatar.png` 등)만 허용한다. 외부 URL·상위 경로 차단."""
    text = str(value if value is not None else "").strip()
    if not text:
        return DEFAULT_AVATAR
    if ".." in text or "\\" in text or "//" in text or not text.startswith("/"):
        return DEFAULT_AVATAR
    if not _AVATAR_RE.match(text):
        return DEFAULT_AVATAR
    return text


def sanitize_endpoint(value: Any) -> str:
    """리모컨 UI가 호출할 에이전트 채팅 엔드포인트 — 같은 출처 상대 경로만 허용한다."""
    text = str(value if value is not None else "").strip()
    if not text:
        return DEFAULT_ENDPOINT
    if not text.startswith("/") or text.startswith("//") or ".." in text or "\\" in text:
        return DEFAULT_ENDPOINT
    if not re.match(r"^/[A-Za-z0-9/_\-]{1,80}$", text):
        return DEFAULT_ENDPOINT
    return text


def validate_board_item(item: Any) -> tuple[dict[str, str] | None, str]:
    """버튼판 항목 1개 검증 — 실패하면 (None, 한국어 사유)."""
    if not isinstance(item, Mapping):
        return None, "버튼 항목은 JSON 객체여야 합니다."
    label = _clean_text(item.get("label"), MAX_LABEL_LEN)
    if not label:
        return None, "버튼 이름(label)이 비어 있습니다."
    icon = _clean_text(item.get("icon"), MAX_ICON_LEN) or "▶"
    kind = str(item.get("kind") or "").strip().lower()
    target = str(item.get("target") if item.get("target") is not None else "").strip()
    if kind not in ("app", "url"):
        return None, "버튼 종류(kind)는 'app'(허용 앱 별칭) 또는 'url'만 가능합니다."
    if not target or len(target) > MAX_URL_LEN:
        return None, "버튼 대상(target)이 비어 있거나 너무 깁니다."
    if _CONTROL_RE.search(target):
        return None, "버튼 대상에 제어 문자를 넣을 수 없습니다."
    if kind == "url":
        if not is_safe_http_url(target):
            return None, "URL 버튼은 http:// 또는 https:// 주소만 허용합니다."
    else:
        if not re.match(r"^[A-Za-z0-9가-힣._\-]{1,40}$", target):
            return None, "앱 버튼 대상은 허용 앱 별칭(영문/숫자/한글/._-)만 가능합니다."
    raw_id = _clean_text(item.get("id"), 32)
    if not raw_id or not re.match(r"^[A-Za-z0-9_\-]{1,32}$", raw_id):
        raw_id = re.sub(r"[^A-Za-z0-9_\-]+", "-", label.lower()).strip("-")[:24] or "item"
    return {"id": raw_id, "label": label, "icon": icon, "kind": kind, "target": target}, ""


def is_safe_http_url(url: Any) -> bool:
    """http/https + 호스트 존재 + userinfo 금지 + 제어문자 금지."""
    text = str(url if url is not None else "").strip()
    if not text or len(text) > MAX_URL_LEN or _CONTROL_RE.search(text):
        return False
    if any(ch.isspace() for ch in text):
        return False
    low = text.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return False
    rest = text.split("://", 1)[1]
    hostport = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if not hostport or "@" in hostport:
        return False
    if hostport.startswith(":") or hostport.endswith(":"):
        return False
    return True


@dataclass
class RemoteBlueprint:
    """리모컨 UI에 주입할 블루프린트 값(표시 전용 · 실행 권한 없음)."""

    schema_version: int = REMOTE_BLUEPRINT_SCHEMA_VERSION
    blueprint_id: str = "aki-default"
    app_name: str = DEFAULT_APP_NAME
    agent_name: str = DEFAULT_AGENT_NAME
    agent_avatar: str = DEFAULT_AVATAR
    agent_accent: str = DEFAULT_ACCENT
    agent_accent2: str = DEFAULT_ACCENT2
    agent_endpoint: str = DEFAULT_ENDPOINT
    agent_greeting: str = DEFAULT_GREETING
    tabs: list[str] = field(default_factory=lambda: list(TAB_ORDER))
    deck_power_enabled: bool = True
    live_capture_enabled: bool = True
    screen_look_enabled: bool = True
    default_board: list[dict[str, str]] = field(default_factory=lambda: [dict(x) for x in DEFAULT_BOARD])

    # ------------------------------------------------------------------ 직렬화
    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": REMOTE_BLUEPRINT_SCHEMA_VERSION,
            "blueprint_id": self.blueprint_id,
            "app_name": self.app_name,
            "agent": {
                "name": self.agent_name,
                "avatar": self.agent_avatar,
                "accent": self.agent_accent,
                "accent2": self.agent_accent2,
                "endpoint": self.agent_endpoint,
                "greeting": self.agent_greeting,
            },
            "tabs": list(self.tabs),
            "features": {
                "deck_power": bool(self.deck_power_enabled),
                "live_capture": bool(self.live_capture_enabled),
                "screen_look": bool(self.screen_look_enabled),
            },
            "deck": {
                "power_enabled": bool(self.deck_power_enabled),
                "default_board": [dict(x) for x in self.default_board],
            },
        }

    def tab_manifest(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for tid in self.tabs:
            meta = TAB_DEFS.get(tid)
            if not meta:
                continue
            label = self.agent_name if tid == "agent" else meta["label"]
            out.append({"id": tid, "icon": meta["icon"], "label": label})
        return out

    def manifest(self, *, source: str = "default") -> dict[str, Any]:
        """`GET /api/blueprint` 응답 본문(탭 라벨·기본 버튼판 포함)."""
        data = self.to_dict()
        return {
            "ok": True,
            "schema_version": data["schema_version"],
            "blueprint_id": data["blueprint_id"],
            "app_name": data["app_name"],
            "agent": data["agent"],
            "tabs": self.tab_manifest(),
            "features": data["features"],
            "deck": data["deck"],
            "source": source,
        }

    # ------------------------------------------------------------------ 검증·정규화
    def normalized(self) -> "RemoteBlueprint":
        tabs: list[str] = []
        for raw in self.tabs or []:
            tid = str(raw.get("id") if isinstance(raw, Mapping) else raw).strip().lower()
            if tid in TAB_DEFS and tid not in tabs:
                tabs.append(tid)
        if "deck" not in tabs:
            tabs.insert(0, "deck")
        board: list[dict[str, str]] = []
        for item in self.default_board or []:
            checked, _err = validate_board_item(item)
            if checked is not None and len(board) < MAX_BOARD_ITEMS:
                board.append(checked)
        accent = normalize_accent(self.agent_accent, DEFAULT_ACCENT)
        return RemoteBlueprint(
            schema_version=REMOTE_BLUEPRINT_SCHEMA_VERSION,
            blueprint_id=_clean_text(self.blueprint_id, 48) or "aki-default",
            app_name=_clean_text(self.app_name, MAX_NAME_LEN) or DEFAULT_APP_NAME,
            agent_name=_clean_text(self.agent_name, MAX_NAME_LEN) or DEFAULT_AGENT_NAME,
            agent_avatar=sanitize_avatar(self.agent_avatar),
            agent_accent=accent,
            agent_accent2=normalize_accent(self.agent_accent2, DEFAULT_ACCENT2),
            agent_endpoint=sanitize_endpoint(self.agent_endpoint),
            agent_greeting=_clean_text(self.agent_greeting, MAX_GREETING_LEN) or DEFAULT_GREETING,
            tabs=tabs,
            deck_power_enabled=bool(self.deck_power_enabled),
            live_capture_enabled=bool(self.live_capture_enabled),
            screen_look_enabled=bool(self.screen_look_enabled),
            default_board=board,
        )

    @classmethod
    def from_dict(cls, data: Any) -> "RemoteBlueprint":
        """외부 JSON(dict)을 관대하게 읽어 정규화한다 — 잘못된 필드는 기본값으로 되돌린다."""
        if not isinstance(data, Mapping):
            return cls()
        agent = data.get("agent") if isinstance(data.get("agent"), Mapping) else {}
        features = data.get("features") if isinstance(data.get("features"), Mapping) else {}
        deck = data.get("deck") if isinstance(data.get("deck"), Mapping) else {}
        raw_tabs = data.get("tabs")
        if isinstance(raw_tabs, (list, tuple)):
            tabs = [str(t.get("id") if isinstance(t, Mapping) else t).strip().lower() for t in raw_tabs]
        else:
            tabs = list(TAB_ORDER)
        raw_board = deck.get("default_board") if isinstance(deck.get("default_board"), (list, tuple)) else DEFAULT_BOARD
        return cls(
            blueprint_id=_clean_text(data.get("blueprint_id"), 48) or "aki-default",
            app_name=_clean_text(data.get("app_name"), MAX_NAME_LEN) or DEFAULT_APP_NAME,
            agent_name=_clean_text(agent.get("name"), MAX_NAME_LEN) or DEFAULT_AGENT_NAME,
            agent_avatar=sanitize_avatar(agent.get("avatar")),
            agent_accent=normalize_accent(agent.get("accent"), DEFAULT_ACCENT),
            agent_accent2=normalize_accent(agent.get("accent2"), DEFAULT_ACCENT2),
            agent_endpoint=sanitize_endpoint(agent.get("endpoint")),
            agent_greeting=_clean_text(agent.get("greeting"), MAX_GREETING_LEN) or DEFAULT_GREETING,
            tabs=tabs,
            deck_power_enabled=bool(features.get("deck_power", deck.get("power_enabled", True))),
            live_capture_enabled=bool(features.get("live_capture", True)),
            screen_look_enabled=bool(features.get("screen_look", True)),
            default_board=[dict(x) for x in raw_board if isinstance(x, Mapping)],
        ).normalized()


def default_blueprint() -> RemoteBlueprint:
    return RemoteBlueprint().normalized()


def blueprint_from_agent(
    *,
    agent_name: Any = DEFAULT_AGENT_NAME,
    avatar: Any = DEFAULT_AVATAR,
    accent: Any = DEFAULT_ACCENT,
    accent2: Any = DEFAULT_ACCENT2,
    endpoint: Any = DEFAULT_ENDPOINT,
    greeting: Any = DEFAULT_GREETING,
    blueprint_id: Any = "agent-default",
) -> RemoteBlueprint:
    """Agent Factory 블루프린트(에이전트 이름·초상·테마)에서 리모컨 블루프린트를 만든다."""
    return RemoteBlueprint(
        blueprint_id=_clean_text(blueprint_id, 48) or "agent-default",
        agent_name=_clean_text(agent_name, MAX_NAME_LEN) or DEFAULT_AGENT_NAME,
        agent_avatar=sanitize_avatar(avatar),
        agent_accent=normalize_accent(accent, DEFAULT_ACCENT),
        agent_accent2=normalize_accent(accent2, DEFAULT_ACCENT2),
        agent_endpoint=sanitize_endpoint(endpoint),
        agent_greeting=_clean_text(greeting, MAX_GREETING_LEN) or DEFAULT_GREETING,
    ).normalized()


def _accent_from_hud_theme(theme: Any) -> tuple[str, str]:
    """`hud.theme`에서 강조색 2개를 뽑는다(모르는 테마는 나전칠기 다크 기본값)."""
    try:
        from aki_agent.factory_builder import theme_tokens

        tokens = theme_tokens(theme)
        return (
            normalize_accent(tokens.get("accent"), DEFAULT_ACCENT),
            normalize_accent(tokens.get("accent2"), DEFAULT_ACCENT2),
        )
    except Exception:  # pragma: no cover - 방어적
        return DEFAULT_ACCENT, DEFAULT_ACCENT2


def _read_json_mapping(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception as exc:  # noqa: BLE001 - 잘못된 파일은 기본값으로 폴백
        logger.warning("[RemoteBlueprint] 블루프린트 파일을 읽지 못했습니다(%s): %s", path, exc)
        return None


def load_remote_blueprint(
    base_dir: str | Path | None = None,
    *,
    api_cfg: Mapping[str, Any] | None = None,
) -> tuple[RemoteBlueprint, str]:
    """서버 기준 블루프린트를 로드한다 — (블루프린트, 출처 문자열)."""
    root = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
    cfg = api_cfg if isinstance(api_cfg, Mapping) else {}

    # 1) 명시 경로(remote_api.blueprint_path) — 절대 경로 또는 base_dir 기준 상대 경로
    explicit = str(cfg.get("blueprint_path") or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_absolute():
            p = root / p
        data = _read_json_mapping(p)
        if data is not None:
            return RemoteBlueprint.from_dict(data), f"file:{p.name}"

    # 2) config/remote_blueprint.json
    default_path = root / "config" / BLUEPRINT_FILENAME
    data = _read_json_mapping(default_path)
    if data is not None:
        return RemoteBlueprint.from_dict(data), f"file:{BLUEPRINT_FILENAME}"

    # 3) config/agent.json(실제 에이전트 설정 · Agent Factory 패키지 포함)의 이름·HUD 테마에서 파생
    agent_cfg = _read_json_mapping(root / "config" / "agent.json")
    if agent_cfg:
        hud = agent_cfg.get("hud") if isinstance(agent_cfg.get("hud"), Mapping) else {}
        accent, accent2 = _accent_from_hud_theme(hud.get("theme"))
        agent_name = _clean_text(agent_cfg.get("agent_name"), MAX_NAME_LEN) or DEFAULT_AGENT_NAME
        bp = blueprint_from_agent(
            agent_name=agent_name,
            avatar=DEFAULT_AVATAR,
            accent=accent,
            accent2=accent2,
            greeting=f"안녕! {agent_name} 탭이야. 폰에서 바로 말 걸거나 명령을 보내 줘.",
            blueprint_id="agent-config",
        )
        return bp, "agent-config"

    # 4) 기본값(아키 · 나전칠기 다크)
    return default_blueprint(), "default"
