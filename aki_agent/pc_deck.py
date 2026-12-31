"""aki-agent v1.19.0 — 「PC 리모컨」 PC 데크(볼륨·미디어·화면 잠금·절전·앱/URL 열기·버튼판).

PC 단독 제어라 에이전트(아키)나 블루프린트와 **독립적으로** 동작한다.
표준 라이브러리만 사용한다(Qt·외부 패키지 없음).

안전 원칙:
- 화면 잠금(`lock`)·절전(`sleep`)은 요청 본문에 `confirm: true`가 없으면 실행하지 않는다(서버측 2차 확인).
  설정 `remote_api.deck_allow_power`(기본 true)이 false면 아예 거부한다(403).
- 앱 실행(`open_app`)은 `remote_jobs.allowed_apps`에 등록된 별칭만 허용하고, 셸 실행기·스크립트는
  기존 `JobWatcher._handle_app_launch`가 그대로 차단한다(이 모듈은 임의 실행 경로를 만들지 않는다).
- URL 열기(`open_url`)는 `http://`·`https://` + 호스트 존재 + userinfo(`@`) 금지 + 2048자 이하만 허용한다
  (`file:`·`javascript:`·`data:`·UNC/로컬 경로 차단).
- 버튼판은 최대 16개, 항목마다 `kind`(`app`|`url`)·이름·아이콘·대상 검증 후 `data/remote_deck_board.json`에
  원자적으로 저장한다. 토큰·비밀번호 같은 값은 저장·로그하지 않는다.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import sys
import tempfile
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable, Mapping

from aki_agent.remote_blueprint import (
    DEFAULT_BOARD,
    MAX_BOARD_ITEMS,
    is_safe_http_url,
    validate_board_item,
)

logger = logging.getLogger("aki_agent.pc_deck")

BOARD_STORE_FILENAME = "remote_deck_board.json"

#: Windows 가상 키 코드(볼륨·미디어)
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3

KEYEVENTF_KEYUP = 0x0002

#: action → (가상 키, 한국어 안내)
KEY_ACTIONS: dict[str, tuple[int, str]] = {
    "volume_up": (VK_VOLUME_UP, "볼륨을 올렸어요."),
    "volume_down": (VK_VOLUME_DOWN, "볼륨을 내렸어요."),
    "mute": (VK_VOLUME_MUTE, "음소거를 전환했어요."),
    "media_play_pause": (VK_MEDIA_PLAY_PAUSE, "재생/일시정지를 전환했어요."),
    "media_next": (VK_MEDIA_NEXT_TRACK, "다음 트랙으로 넘겼어요."),
    "media_prev": (VK_MEDIA_PREV_TRACK, "이전 트랙으로 돌아갔어요."),
    "media_stop": (VK_MEDIA_STOP, "재생을 멈췄어요."),
}
POWER_ACTIONS: tuple[str, ...] = ("lock", "sleep")
OPEN_ACTIONS: tuple[str, ...] = ("open_url", "open_app")
ALL_DECK_ACTIONS: tuple[str, ...] = tuple(KEY_ACTIONS.keys()) + POWER_ACTIONS + OPEN_ACTIONS

VOLUME_STEPS_DEFAULT = 2
VOLUME_STEPS_MAX = 10
_ALIAS_RE = re.compile(r"^[A-Za-z0-9가-힣._\-]{1,40}$")


class DeckActionError(ValueError):
    """PC 데크 동작 오류 — status_code(HTTP)와 error_code를 함께 나른다."""

    def __init__(self, error_code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.error_code = str(error_code)
        self.message = str(message)
        self.status_code = int(status_code)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error_code": self.error_code, "error": self.message}


# --------------------------------------------------------------------------- 기본 구현(Windows)
def _default_key_sender(vk: int) -> None:
    """Windows `keybd_event`로 미디어/볼륨 가상 키를 한 번 누른다."""
    if sys.platform != "win32":
        raise DeckActionError(
            "unsupported_platform",
            "볼륨·미디어 키는 Windows PC에서만 동작해요.",
            status_code=501,
        )
    import ctypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.keybd_event(int(vk), 0, 0, 0)
    user32.keybd_event(int(vk), 0, KEYEVENTF_KEYUP, 0)


def _default_lock() -> dict[str, Any]:
    if sys.platform != "win32":
        raise DeckActionError("unsupported_platform", "화면 잠금은 Windows PC에서만 동작해요.", status_code=501)
    import ctypes

    ok = bool(ctypes.windll.user32.LockWorkStation())  # type: ignore[attr-defined]
    if not ok:
        raise DeckActionError("lock_failed", "화면 잠금에 실패했어요.", status_code=500)
    return {"locked": True}


def _default_sleep() -> dict[str, Any]:
    if sys.platform != "win32":
        raise DeckActionError("unsupported_platform", "절전은 Windows PC에서만 동작해요.", status_code=501)
    import ctypes

    ok = bool(ctypes.windll.powrprof.SetSuspendState(False, True, False))  # type: ignore[attr-defined]
    if not ok:
        raise DeckActionError("sleep_failed", "절전 전환에 실패했어요.", status_code=500)
    return {"sleeping": True}


def _default_url_opener(url: str) -> dict[str, Any]:
    opened = bool(webbrowser.open(url, new=2))
    return {"opened": opened}


class DeckController:
    """PC 데크 동작 실행기 — 테스트에서는 콜백을 주입해 플랫폼 없이 검증한다."""

    def __init__(
        self,
        *,
        key_sender: Callable[[int], Any] | None = None,
        lock_fn: Callable[[], dict[str, Any]] | None = None,
        sleep_fn: Callable[[], dict[str, Any]] | None = None,
        url_opener: Callable[[str], dict[str, Any]] | None = None,
        platform_name: str | None = None,
        allow_power: bool = True,
        board_store_path: str | Path | None = None,
        base_dir: str | Path | None = None,
    ) -> None:
        self._key_sender = key_sender
        self._lock_fn = lock_fn
        self._sleep_fn = sleep_fn
        self._url_opener = url_opener
        self.platform_name = str(platform_name or sys.platform)
        self.allow_power = bool(allow_power)
        self.base_dir = Path(base_dir).resolve() if base_dir else Path(__file__).resolve().parent.parent
        if board_store_path is not None and str(board_store_path).strip():
            self.board_store_path = Path(board_store_path).resolve()
        else:
            self.board_store_path = (self.base_dir / "data" / BOARD_STORE_FILENAME).resolve()

    # ------------------------------------------------------------------ 상태
    def key_controls_supported(self) -> bool:
        return self._key_sender is not None or self.platform_name == "win32"

    def available_actions(self) -> list[str]:
        return list(ALL_DECK_ACTIONS)

    # ------------------------------------------------------------------ 실행
    def execute(
        self,
        action: Any,
        payload: Mapping[str, Any] | None = None,
        *,
        app_alias_launcher: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        name = str(action or "").strip().lower()
        body = payload if isinstance(payload, Mapping) else {}
        if name not in ALL_DECK_ACTIONS:
            raise DeckActionError(
                "unknown_action",
                f"알 수 없는 PC 데크 동작입니다: {name or '(비어 있음)'}",
                status_code=400,
            )

        if name in KEY_ACTIONS:
            vk, message = KEY_ACTIONS[name]
            steps = 1
            if name in ("volume_up", "volume_down"):
                steps = self._parse_steps(body.get("steps"))
            sender = self._key_sender or _default_key_sender
            for _ in range(steps):
                sender(vk)
            out: dict[str, Any] = {"ok": True, "action": name, "message": message}
            if steps > 1:
                out["steps"] = steps
            return out

        if name in POWER_ACTIONS:
            if not self.allow_power:
                raise DeckActionError(
                    "power_disabled",
                    "설정에서 PC 전원(잠금·절전) 원격 제어가 꺼져 있어요.",
                    status_code=403,
                )
            # v1.19.0 안전 확인: UI 확인창과 별개로 서버도 confirm=true를 요구한다.
            if body.get("confirm") is not True:
                raise DeckActionError(
                    "confirm_required",
                    "확인(confirm=true) 없이는 화면 잠금·절전을 실행하지 않아요.",
                    status_code=400,
                )
            if name == "lock":
                fn = self._lock_fn or _default_lock
                res = fn()
                return {"ok": True, "action": "lock", "message": "PC 화면을 잠갔어요.", **dict(res or {})}
            fn = self._sleep_fn or _default_sleep
            res = fn()
            return {"ok": True, "action": "sleep", "message": "PC를 절전 모드로 전환했어요.", **dict(res or {})}

        if name == "open_url":
            url = str(body.get("url") or "").strip()
            if not is_safe_http_url(url):
                raise DeckActionError(
                    "invalid_url",
                    "http:// 또는 https:// 주소만 열 수 있어요.",
                    status_code=400,
                )
            opener = self._url_opener or _default_url_opener
            try:
                res = opener(url) or {}
            except Exception as exc:  # noqa: BLE001
                raise DeckActionError("open_url_failed", f"URL을 열지 못했어요: {exc}", status_code=500) from exc
            return {"ok": True, "action": "open_url", "url": url, "message": "PC 브라우저에서 열었어요.", **dict(res)}

        # open_app — 허용 앱 별칭만. 실제 화이트리스트·차단 검사는 JobWatcher가 담당한다.
        alias = str(body.get("alias") or "").strip()
        if not alias or not _ALIAS_RE.match(alias):
            raise DeckActionError("invalid_alias", "허용된 앱 별칭(alias)이 필요합니다.", status_code=400)
        if app_alias_launcher is None:
            raise DeckActionError(
                "app_launcher_unavailable",
                "PC 앱 실행기가 연결되어 있지 않아요.",
                status_code=503,
            )
        try:
            res = app_alias_launcher(alias)
        except DeckActionError:
            raise
        except Exception as exc:  # noqa: BLE001 - JobWatcherError 포함
            raise DeckActionError("app_not_allowed", str(exc) or "허용되지 않은 앱입니다.", status_code=403) from exc
        return {"ok": True, "action": "open_app", "alias": alias, "message": f"PC에서 '{alias}' 앱을 열었어요.", **dict(res or {})}

    @staticmethod
    def _parse_steps(raw: Any) -> int:
        if raw is None:
            return VOLUME_STEPS_DEFAULT
        if isinstance(raw, bool):
            raise DeckActionError("invalid_steps", "steps는 1~10 사이 정수여야 합니다.")
        try:
            steps = int(raw)
        except (TypeError, ValueError) as exc:
            raise DeckActionError("invalid_steps", "steps는 1~10 사이 정수여야 합니다.") from exc
        if steps < 1 or steps > VOLUME_STEPS_MAX:
            raise DeckActionError("invalid_steps", "steps는 1~10 사이 정수여야 합니다.")
        return steps

    # ------------------------------------------------------------------ 버튼판 저장
    def load_board(self, default_board: list[dict[str, str]] | None = None) -> list[dict[str, str]]:
        """저장된 버튼판을 읽는다 — 없거나 깨졌으면 기본 버튼판(또는 빈 목록)."""
        defaults = self._normalize_defaults(default_board)
        try:
            path = self.board_store_path
            if not path.is_file():
                return defaults
            data = json.loads(path.read_text(encoding="utf-8"))
            raw_items = data.get("items") if isinstance(data, Mapping) else None
            if not isinstance(raw_items, list):
                return defaults
            items: list[dict[str, str]] = []
            seen: set[str] = set()
            for raw in raw_items:
                checked, _err = validate_board_item(raw)
                if checked is None:
                    continue
                item_id = self._unique_id(checked["id"], seen)
                checked["id"] = item_id
                seen.add(item_id)
                items.append(checked)
                if len(items) >= MAX_BOARD_ITEMS:
                    break
            return items
        except Exception as exc:  # noqa: BLE001
            logger.warning("[PCDeck] 버튼판 저장소를 읽지 못했습니다: %s", exc)
            return defaults

    def save_board(self, raw_items: Any) -> list[dict[str, str]]:
        """검증된 버튼판을 원자적으로 저장하고 정규화된 목록을 돌려준다."""
        items = self.normalize_board_items(raw_items)
        path = self.board_store_path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "items": items}
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(prefix=".board-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except OSError:
                    pass
        return items

    @staticmethod
    def _unique_id(base: str, seen: set[str]) -> str:
        clean = re.sub(r"[^A-Za-z0-9_\-]+", "-", str(base or "item")).strip("-")[:24] or "item"
        if clean not in seen:
            return clean
        idx = 2
        while f"{clean}-{idx}" in seen:
            idx += 1
        return f"{clean}-{idx}"

    def normalize_board_items(self, raw_items: Any) -> list[dict[str, str]]:
        if not isinstance(raw_items, (list, tuple)):
            raise DeckActionError("invalid_board", "버튼판은 항목 배열이어야 합니다.")
        if len(raw_items) > MAX_BOARD_ITEMS:
            raise DeckActionError("too_many_items", f"버튼판은 최대 {MAX_BOARD_ITEMS}개까지 넣을 수 있어요.")
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for idx, raw in enumerate(raw_items, 1):
            checked, err = validate_board_item(raw)
            if checked is None:
                raise DeckActionError("invalid_board_item", f"{idx}번 버튼: {err}")
            checked["id"] = self._unique_id(checked["id"], seen)
            seen.add(checked["id"])
            out.append(checked)
        return out

    def _normalize_defaults(self, default_board: list[dict[str, str]] | None) -> list[dict[str, str]]:
        raw = default_board if isinstance(default_board, list) else DEFAULT_BOARD
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in raw:
            checked, _err = validate_board_item(item)
            if checked is None:
                continue
            checked["id"] = self._unique_id(checked["id"], seen)
            seen.add(checked["id"])
            out.append(checked)
            if len(out) >= MAX_BOARD_ITEMS:
                break
        return out


def default_board_copy() -> list[dict[str, str]]:
    return [dict(x) for x in copy.deepcopy(DEFAULT_BOARD)]
