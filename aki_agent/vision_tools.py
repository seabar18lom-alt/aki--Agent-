"""aki-agent v1.18.0 — 👁 화면 보기(비전) 도구 `screen.look`.

무엇
- 아키가 말로 부를 때(`screen.look` 도구 호출) **그 순간에만** 주 모니터 화면을 한 번 캡처해
  비전 모델(Gemini OpenAI 호환 `fallback_api`, 기본 모델 `gemini-3.5-flash-lite`)에게 보여 주고,
  "화면에 무엇이 보이는지 / 무엇을 눌러야 하는지"를 한국어로 돌려받는 읽기 전용 도구입니다.

프라이버시·안전
- 상시 캡처 없음: 도구가 호출될 때만 캡처합니다. 캡처 이미지는 메모리에서만 다루며
  디스크에 저장하지 않고(임시 파일도 만들지 않음) 로그·응답에 base64/전송 본문을 남기지 않습니다.
- 캡처 순서: Skydive MCP `screenshot` 원본 base64(디스크 저장 없음) → 실패 시 기존 폴백인
  PySide6 QScreen 메모리 캡처 → Pillow ImageGrab.
- 큰 화면은 `vision.max_width`·`vision.max_height` 안에 맞게 Pillow(없으면 Qt QImage)로 축소해 PNG로 인코딩하며,
  결과가 `vision.max_image_bytes`를 넘으면 더 줄입니다. 둘 다 없으면 원본 그대로 보냅니다.
- `brain.fallback_api`가 꺼져 있거나 API 키 환경 변수(기본 `GEMINI_API_KEY`)가 없으면 크래시 없이
  "비전 모델을 쓸 수 없어요"라는 한국어 안내를 돌려줍니다.
- 디코 대리 모드 샌드박스에서는 `screen.` 접두사 하드 차단(대화 전용) — `discord_proxy.py` 참고.
- 읽기 전용(`risk_level=read_only`)이라 승인 게이트 없이 기존 RiskPolicy 규칙을 따릅니다.
"""

from __future__ import annotations

import base64
import binascii
import io
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

import requests

from aki_agent.tool_registry import RISK_READ_ONLY

logger = logging.getLogger("aki_agent.vision_tools")

SCREEN_LOOK_TOOL_NAME = "screen.look"

VISION_DEFAULT_MODEL = "gemini-3.5-flash-lite"
VISION_LEGACY_MODEL = "gemini-2.5-flash"
VISION_DEFAULT_MAX_IMAGE_BYTES = 2_000_000
VISION_DEFAULT_MAX_WIDTH = 1600
VISION_DEFAULT_MAX_HEIGHT = 1200
VISION_DEFAULT_TIMEOUT_SEC = 45
VISION_DEFAULT_MAX_OUTPUT_TOKENS = 600
VISION_DEFAULT_TEMPERATURE = 0.2
VISION_DEFAULT_MONITOR = 1

VISION_MIN_IMAGE_BYTES = 50_000
VISION_MAX_IMAGE_BYTES_LIMIT = 8_000_000
VISION_MIN_WIDTH = 320
VISION_MAX_WIDTH_LIMIT = 4096
VISION_MIN_HEIGHT = 240
VISION_MAX_HEIGHT_LIMIT = 4096
VISION_MIN_TIMEOUT_SEC = 5
VISION_MAX_TIMEOUT_SEC = 180
VISION_MIN_OUTPUT_TOKENS = 64
VISION_MAX_OUTPUT_TOKENS_LIMIT = 4096
VISION_MIN_MONITOR = 1
VISION_MAX_MONITOR = 16

VISION_DISABLED_MESSAGE_KO = (
    "화면 보기 기능이 설정에서 꺼져 있어요(vision.enabled=false). "
    "설정을 켜면 화면을 보고 설명해 드릴 수 있어요."
)

VISION_SYSTEM_PROMPT_KO = (
    "당신은 사용자의 PC 화면을 대신 보는 눈입니다. 첨부된 스크린샷만 근거로 자연스러운 한국어로만 답하세요. "
    "사용자가 물은 것에 대한 결론을 먼저 한두 문장으로 짧게 말하고, 화면에 보이는 창·프로그램·주요 내용을 요약하세요. "
    "무엇을 눌러야 하는지 묻는다면 화면에서 찾은 버튼·메뉴의 이름과 대략적인 위치(스크린샷 이미지 기준 x, y)를 함께 알려 주세요. "
    "화면에 보이지 않는 내용은 추측하지 말고 '화면에 보이지 않아요'라고 말하세요. "
    "영어 문장으로 답하지 말고 짧고 명확한 한국어 문장으로 답하세요."
)

VISION_DEFAULT_QUESTION_KO = (
    "지금 이 PC 화면에 무엇이 보이는지 한국어로 간결하게 설명해 주세요. "
    "창·프로그램 이름, 주요 내용, 사용자가 다음에 할 수 있는 동작(눌러야 할 버튼이 있으면 위치)을 짧게 알려 주세요."
)

VISION_TOOL_DESCRIPTION_KO = (
    "화면 보기(`screen.look`) 도구: 현재 PC 주 모니터 화면을 그 순간 한 번 캡처해 비전 모델(Gemini Vision)에게 보여 주고, "
    "화면에 무엇이 보이는지·무엇을 눌러야 하는지 한국어로 답합니다(읽기 전용, 마우스·키보드·화면을 바꾸지 않음). "
    "사용자가 '화면에 뭐가 보여?', '이 화면에서 뭘 눌러야 해?', '화면 좀 봐 줘'처럼 화면 내용을 물을 때만 호출하세요. "
    "인사·농담·감탄·'그냥 쉬어' 같은 일반 잡담에서는 절대 호출하지 말고, 화면을 물은 적이 없는데 "
    "비전 모델·API 키·도구 설정 안내를 말하지 마세요. 상시 캡처·주기적 확인·미리보기 용도로 부르지 말고 "
    "같은 화면을 이유 없이 반복 호출하지 마세요."
)

VISION_TOOL_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "question": {
            "type": "string",
            "description": (
                "선택. 화면에서 무엇을 보고 싶은지/무엇을 눌러야 하는지 물어볼 내용(예: '지금 화면에 뭐가 보여?', "
                "'시작 버튼이 어디 있어?'). 비우면 화면 전체를 간결하게 설명합니다."
            ),
        },
        "monitor": {
            "type": "integer",
            "description": "선택. 볼 모니터 번호(기본 1 = 주 모니터).",
        },
    },
    "required": [],
}


class VisionCaptureError(RuntimeError):
    """화면 캡처 실패."""


# ---------------------------------------------------------------------------
# 설정
# ---------------------------------------------------------------------------


def _raw_dict(raw_cfg: Any) -> dict[str, Any]:
    if isinstance(raw_cfg, Mapping):
        return dict(raw_cfg)
    raw_val = getattr(raw_cfg, "raw", None)
    return dict(raw_val) if isinstance(raw_val, Mapping) else {}


def _fallback_cfg(raw: Mapping[str, Any]) -> dict[str, Any]:
    brain = raw.get("brain") if isinstance(raw.get("brain"), Mapping) else {}
    fb = brain.get("fallback_api") if isinstance(brain, Mapping) else {}
    return dict(fb) if isinstance(fb, Mapping) else {}


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    if value is None or isinstance(value, bool):
        return int(default)
    try:
        num = int(value)
    except (TypeError, ValueError):
        return int(default)
    return max(int(lo), min(int(hi), num))


def _clamp_float(value: Any, default: float, lo: float, hi: float) -> float:
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        num = float(value)
    except (TypeError, ValueError):
        return float(default)
    return max(float(lo), min(float(hi), num))


@dataclass(slots=True)
class VisionConfig:
    """`config.vision` 섹션 — 기본값은 켜짐, Gemini Vision 최소 설정."""

    enabled: bool = True
    model: str = VISION_DEFAULT_MODEL
    max_image_bytes: int = VISION_DEFAULT_MAX_IMAGE_BYTES
    max_width: int = VISION_DEFAULT_MAX_WIDTH
    max_height: int = VISION_DEFAULT_MAX_HEIGHT
    timeout_sec: int = VISION_DEFAULT_TIMEOUT_SEC
    max_output_tokens: int = VISION_DEFAULT_MAX_OUTPUT_TOKENS
    temperature: float = VISION_DEFAULT_TEMPERATURE
    monitor: int = VISION_DEFAULT_MONITOR

    @classmethod
    def from_agent(cls, raw_cfg: Any) -> "VisionConfig":
        data = _raw_dict(raw_cfg)
        v = data.get("vision") if isinstance(data.get("vision"), Mapping) else {}
        enabled_raw = v.get("enabled", True)
        enabled = enabled_raw if isinstance(enabled_raw, bool) else True
        model_raw = v.get("model")
        model = str(model_raw or VISION_DEFAULT_MODEL).strip()[:120] or VISION_DEFAULT_MODEL
        return cls(
            enabled=enabled,
            model=model,
            max_image_bytes=_clamp_int(
                v.get("max_image_bytes"),
                VISION_DEFAULT_MAX_IMAGE_BYTES,
                VISION_MIN_IMAGE_BYTES,
                VISION_MAX_IMAGE_BYTES_LIMIT,
            ),
            max_width=_clamp_int(v.get("max_width"), VISION_DEFAULT_MAX_WIDTH, VISION_MIN_WIDTH, VISION_MAX_WIDTH_LIMIT),
            max_height=_clamp_int(
                v.get("max_height"), VISION_DEFAULT_MAX_HEIGHT, VISION_MIN_HEIGHT, VISION_MAX_HEIGHT_LIMIT
            ),
            timeout_sec=_clamp_int(
                v.get("timeout_sec"), VISION_DEFAULT_TIMEOUT_SEC, VISION_MIN_TIMEOUT_SEC, VISION_MAX_TIMEOUT_SEC
            ),
            max_output_tokens=_clamp_int(
                v.get("max_output_tokens"),
                VISION_DEFAULT_MAX_OUTPUT_TOKENS,
                VISION_MIN_OUTPUT_TOKENS,
                VISION_MAX_OUTPUT_TOKENS_LIMIT,
            ),
            temperature=_clamp_float(v.get("temperature"), VISION_DEFAULT_TEMPERATURE, 0.0, 1.0),
            monitor=_clamp_int(v.get("monitor"), VISION_DEFAULT_MONITOR, VISION_MIN_MONITOR, VISION_MAX_MONITOR),
        )


# ---------------------------------------------------------------------------
# 이미지: 형식 판별 · 축소 · PNG 인코딩 (메모리 전용, 디스크 저장 없음)
# ---------------------------------------------------------------------------


def sniff_image_mime(data: bytes) -> str:
    raw = bytes(data or b"")
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:2] == b"BM":
        return "image/bmp"
    return ""


def sniff_image_dims(data: bytes) -> tuple[int, int]:
    """이미지 바이트에서 (width, height)를 헤더만으로 읽는다. 모르면 (0, 0)."""
    raw = bytes(data or b"")
    try:
        if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
            return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
        if raw[:2] == b"\xff\xd8":
            i = 2
            n = len(raw)
            while i + 9 < n:
                if raw[i] != 0xFF:
                    i += 1
                    continue
                marker = raw[i + 1]
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                if i + 4 > n:
                    break
                seg_len = int.from_bytes(raw[i + 2 : i + 4], "big")
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if i + 9 <= n:
                        h = int.from_bytes(raw[i + 5 : i + 7], "big")
                        w = int.from_bytes(raw[i + 7 : i + 9], "big")
                        return w, h
                    break
                if seg_len < 2:
                    break
                i += 2 + seg_len
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" and len(raw) >= 30:
            chunk = raw[12:16]
            if chunk == b"VP8X":
                w = 1 + int.from_bytes(raw[24:27], "little")
                h = 1 + int.from_bytes(raw[27:30], "little")
                return w, h
    except Exception:  # noqa: BLE001 - 손상된 헤더는 (0, 0)
        pass
    return 0, 0


def _prepare_with_pillow(
    data: bytes,
    *,
    max_width: int,
    max_height: int,
    max_image_bytes: int,
) -> tuple[bytes, str, dict[str, Any]]:
    from PIL import Image  # type: ignore[import-not-found]

    try:
        resample = Image.Resampling.LANCZOS
    except AttributeError:  # Pillow < 9.1
        resample = Image.LANCZOS  # type: ignore[attr-defined]

    with Image.open(io.BytesIO(data)) as opened:
        opened.load()
        orig_w, orig_h = int(opened.size[0]), int(opened.size[1])
        img = opened
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            img = img.convert("RGBA")
        elif img.mode != "RGB":
            img = img.convert("RGB")
        scale = min(1.0, float(max_width) / max(1, orig_w), float(max_height) / max(1, orig_h))
        resized = scale < 0.999
        if resized:
            img = img.resize(
                (max(1, int(round(orig_w * scale))), max(1, int(round(orig_h * scale)))),
                resample,
            )

        def _encode(im: Any) -> bytes:
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()

        out = _encode(img)
        guard = 0
        while len(out) > max_image_bytes and min(img.width, img.height) > 64 and guard < 12:
            ratio = (float(max_image_bytes) / max(1, len(out))) ** 0.5
            ratio = max(0.5, min(0.9, ratio))
            new_w = max(64, int(img.width * ratio))
            new_h = max(64, int(img.height * ratio))
            if (new_w, new_h) == (img.width, img.height):
                break
            img = img.resize((new_w, new_h), resample)
            out = _encode(img)
            resized = True
            guard += 1
        meta = {
            "width": int(img.width),
            "height": int(img.height),
            "original_width": orig_w,
            "original_height": orig_h,
            "bytes": len(out),
            "resized": bool(resized),
            "resampler": "pillow",
        }
        return out, "image/png", meta


def _encode_qimage_png(img: Any) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice  # type: ignore[import-not-found]

    ba = QByteArray()
    buf = QBuffer(ba)
    if not buf.open(QIODevice.OpenModeFlag.WriteOnly):
        raise RuntimeError("Qt 버퍼 열기 실패")
    ok = bool(img.save(buf, "PNG"))
    buf.close()
    if not ok:
        raise RuntimeError("Qt PNG 인코딩 실패")
    return bytes(ba.data())


def _prepare_with_qt(
    data: bytes,
    *,
    max_width: int,
    max_height: int,
    max_image_bytes: int,
) -> tuple[bytes, str, dict[str, Any]] | None:
    from PySide6.QtCore import Qt  # type: ignore[import-not-found]
    from PySide6.QtGui import QImage  # type: ignore[import-not-found]

    img = QImage.fromData(data)
    if img.isNull():
        return None
    orig_w, orig_h = int(img.width()), int(img.height())
    if orig_w <= 0 or orig_h <= 0:
        return None
    scale = min(1.0, float(max_width) / orig_w, float(max_height) / orig_h)
    resized = scale < 0.999
    if resized:
        img = img.scaled(
            max(1, int(round(orig_w * scale))),
            max(1, int(round(orig_h * scale))),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    out = _encode_qimage_png(img)
    guard = 0
    while len(out) > max_image_bytes and min(img.width(), img.height()) > 64 and guard < 12:
        ratio = (float(max_image_bytes) / max(1, len(out))) ** 0.5
        ratio = max(0.5, min(0.9, ratio))
        new_w = max(64, int(img.width() * ratio))
        new_h = max(64, int(img.height() * ratio))
        if (new_w, new_h) == (img.width(), img.height()):
            break
        img = img.scaled(
            new_w,
            new_h,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        out = _encode_qimage_png(img)
        resized = True
        guard += 1
    meta = {
        "width": int(img.width()),
        "height": int(img.height()),
        "original_width": orig_w,
        "original_height": orig_h,
        "bytes": len(out),
        "resized": bool(resized),
        "resampler": "qt",
    }
    return out, "image/png", meta


def prepare_image_for_vision(
    data: bytes,
    mime_type: str = "",
    *,
    max_width: int = VISION_DEFAULT_MAX_WIDTH,
    max_height: int = VISION_DEFAULT_MAX_HEIGHT,
    max_image_bytes: int = VISION_DEFAULT_MAX_IMAGE_BYTES,
) -> tuple[bytes, str, dict[str, Any]]:
    """캡처 이미지를 비전 전송용으로 준비한다: Pillow → Qt QImage → 원본 그대로.

    반환: (image_bytes, mime_type, meta). meta에는 width/height/original_width/original_height/
    bytes/resized/resampler만 담고 이미지 바이트·base64는 담지 않는다.
    """
    raw = bytes(data or b"")
    if not raw:
        raise ValueError("이미지 데이터가 비어 있어요.")
    mw = max(VISION_MIN_WIDTH, int(max_width))
    mh = max(VISION_MIN_HEIGHT, int(max_height))
    mb = max(VISION_MIN_IMAGE_BYTES, int(max_image_bytes))
    try:
        return _prepare_with_pillow(raw, max_width=mw, max_height=mh, max_image_bytes=mb)
    except Exception:  # noqa: BLE001 - Pillow 미설치·디코딩 실패 시 다음 경로
        pass
    try:
        qt_result = _prepare_with_qt(raw, max_width=mw, max_height=mh, max_image_bytes=mb)
        if qt_result is not None:
            return qt_result
    except Exception:  # noqa: BLE001 - Qt 미설치·실패 시 원본 그대로
        pass
    w, h = sniff_image_dims(raw)
    mime = sniff_image_mime(raw) or (str(mime_type or "").strip().lower() or "image/png")
    meta = {
        "width": int(w),
        "height": int(h),
        "original_width": int(w),
        "original_height": int(h),
        "bytes": len(raw),
        "resized": False,
        "resampler": "none",
    }
    return raw, mime, meta


# ---------------------------------------------------------------------------
# 캡처: Skydive 원본(디스크 저장 없음) → PySide6 QScreen → Pillow ImageGrab
# ---------------------------------------------------------------------------


def _capture_with_qt_grab() -> tuple[bytes, str, str]:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice  # type: ignore[import-not-found]
    from PySide6.QtGui import QGuiApplication  # type: ignore[import-not-found]

    app = QGuiApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    if screen is None:
        raise RuntimeError("Qt 화면 객체 없음")
    pix = screen.grabWindow(0)
    if pix is None or pix.isNull():
        raise RuntimeError("QScreen 캡처 실패")
    ba = QByteArray()
    buf = QBuffer(ba)
    if not buf.open(QIODevice.OpenModeFlag.WriteOnly):
        raise RuntimeError("Qt 버퍼 열기 실패")
    ok = bool(pix.save(buf, "PNG"))
    buf.close()
    if not ok:
        raise RuntimeError("QScreen PNG 인코딩 실패")
    return bytes(ba.data()), "image/png", "qt_qscreen"


def _capture_with_pil_grab() -> tuple[bytes, str, str]:
    from PIL import ImageGrab  # type: ignore[import-not-found]

    im = ImageGrab.grab()
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue(), "image/png", "pillow_imagegrab"


def _unavailable_message_ko(reason: str, api_key_env: str) -> str:
    if reason == "fallback_api_disabled":
        detail = "설정에서 brain.fallback_api가 꺼져 있어요(fallback_api.enabled=false)."
    elif reason.startswith("api_key_missing"):
        detail = (
            f"API 키 환경 변수({api_key_env})가 설정되어 있지 않아요. "
            f"Windows 환경 변수 {api_key_env}를 등록한 뒤 다시 시도해 주세요."
        )
    else:
        detail = f"이유: {reason}"
    return f"비전 모델을 쓸 수 없어요. {detail} 화면 보기는 Gemini 같은 비전 모델이 필요합니다."


def _format_api_error_ko(exc: Exception, model: str, api_key_env: str, timeout: int) -> str:
    if isinstance(exc, (requests.exceptions.Timeout, TimeoutError)):
        return f"비전 모델({model}) 응답 시간이 초과({int(timeout)}초)되었어요. 잠시 후 다시 시도해 주세요."
    if isinstance(exc, requests.exceptions.HTTPError):
        resp = getattr(exc, "response", None)
        code = getattr(resp, "status_code", None)
        if code in (401, 403):
            return (
                f"비전 모델 인증이 거부되었어요(HTTP {code}). "
                f"환경 변수 {api_key_env} 값이 올바른지 확인해 주세요."
            )
        if code == 404:
            return (
                f"비전 모델({model})을 이 API 키로 쓸 수 없어요(HTTP 404). "
                "설정 vision.model을 사용 가능한 모델로 바꿔 주세요."
            )
        if code == 429:
            return f"비전 모델({model}) 호출 한도를 초과했어요(HTTP 429). 잠시 후 다시 시도해 주세요."
        return f"비전 모델({model}) HTTP 오류({code or 'unknown'}): {str(exc)[:200]}"
    if isinstance(exc, (requests.exceptions.ConnectionError, ConnectionError, OSError)):
        return "비전 모델 서버에 연결할 수 없어요. 인터넷 연결을 확인해 주세요."
    if isinstance(exc, ValueError):
        return f"비전 모델({model}) 응답을 해석하지 못했어요: {str(exc)[:200]}"
    return f"비전 모델({model}) 호출에 실패했어요: {type(exc).__name__}: {str(exc)[:200]}"


def _extract_vision_text(data: Any) -> str:
    """OpenAI 호환 chat/completions 응답에서 텍스트를 꺼낸다(content 문자열 또는 파트 배열)."""
    if not isinstance(data, Mapping):
        return ""
    choices = data.get("choices")
    if not isinstance(choices, (list, tuple)) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, Mapping):
        return ""
    message = first.get("message")
    if not isinstance(message, Mapping):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, (list, tuple)):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                if item.strip():
                    parts.append(item.strip())
            elif isinstance(item, Mapping):
                item_type = str(item.get("type") or "text").lower()
                if item_type in ("text", "output_text"):
                    txt = item.get("text")
                    if isinstance(txt, str) and txt.strip():
                        parts.append(txt.strip())
                elif isinstance(item.get("content"), str) and item["content"].strip():
                    parts.append(item["content"].strip())
        return "\n".join(parts).strip()
    return ""


def _looks_non_korean(text: str) -> bool:
    """간단 언어 확인 — 한글 없는 영어·중국어·일본어 위주면 True(한국어 재요청 대상).

    tool_loop.is_non_korean_response와 같은 기준을 쓰되 vision_tools 단독으로도 동작하게 한다.
    """
    try:
        from aki_agent.tool_loop import is_non_korean_response

        return bool(is_non_korean_response(text))
    except Exception:  # noqa: BLE001
        return False


class VisionLookController:
    """`screen.look` 도구 실행기 — 호출될 때만 캡처 → 축소 → 비전 모델 1회 호출."""

    def __init__(
        self,
        raw_cfg: Any,
        *,
        skydive_client: Any | None = None,
        http_post: Callable[..., Any] | None = None,
        capture_fn: Callable[[int], tuple[bytes, str, str]] | None = None,
        api_key: str | None = None,
        cost_check: Callable[[float], bool] | None = None,
        cost_record: Callable[[float], None] | None = None,
    ) -> None:
        self.raw = _raw_dict(raw_cfg)
        self.cfg = VisionConfig.from_agent(self.raw)
        self.fallback = _fallback_cfg(self.raw)
        self._skydive_client = skydive_client
        self._http_post = http_post or requests.post
        self._capture_fn = capture_fn
        self._api_key = api_key
        self._cost_check = cost_check
        self._cost_record = cost_record

    # -- 공개 속성 --------------------------------------------------------
    @property
    def model(self) -> str:
        return self.cfg.model

    @property
    def timeout_s(self) -> float:
        return max(30.0, float(self.cfg.timeout_sec) + 15.0)

    def _api_key_env(self) -> str:
        return str(self.fallback.get("api_key_env", "GEMINI_API_KEY") or "GEMINI_API_KEY")

    def _resolve_api(self) -> tuple[bool, str, str]:
        if not bool(self.fallback.get("enabled", False)):
            return False, "fallback_api_disabled", ""
        env_name = self._api_key_env()
        key = str(self._api_key).strip() if self._api_key is not None else os.environ.get(env_name, "").strip()
        if not key:
            return False, f"api_key_missing({env_name})", ""
        return True, "ok", key

    # -- 캡처 -------------------------------------------------------------
    def _capture_from_skydive(self, monitor: int) -> tuple[bytes, str]:
        client = self._skydive_client
        args: dict[str, Any] = {"monitor": int(monitor)}
        if self.cfg.max_width:
            args["max_width"] = int(self.cfg.max_width)
        if self.cfg.max_height:
            args["max_height"] = int(self.cfg.max_height)
        res = client.call_tool("screenshot", args, retry=True)
        if bool(getattr(res, "is_error", False)):
            text_attr = getattr(res, "text", "")
            try:
                raw_msg = text_attr() if callable(text_attr) else text_attr
            except Exception:  # noqa: BLE001
                raw_msg = ""
            msg = str(raw_msg or "응답 오류")[:160]
            raise VisionCaptureError(f"Skydive 스크린샷 오류: {msg}")
        images = list(getattr(res, "images", []) or [])
        if not images:
            raise VisionCaptureError("Skydive 스크린샷 응답에 이미지가 없어요.")
        img = images[0] if isinstance(images[0], Mapping) else {}
        b64 = str(img.get("data") or "").strip()
        if not b64:
            raise VisionCaptureError("Skydive 스크린샷 이미지가 비어 있어요.")
        try:
            raw = base64.b64decode(b64, validate=False)
        except (binascii.Error, ValueError) as exc:
            raise VisionCaptureError("스크린샷 base64를 해석하지 못했어요.") from exc
        if not raw:
            raise VisionCaptureError("스크린샷 이미지가 비어 있어요.")
        mime = str(img.get("mime_type") or "").strip().lower() or sniff_image_mime(raw) or "image/png"
        return raw, mime

    def capture(self, monitor: int | None = None) -> tuple[bytes, str, str, int]:
        """캡처 체인: 주입 capture_fn → Skydive(디스크 저장 없음) → Qt QScreen → Pillow ImageGrab."""
        mon = int(monitor) if monitor not in (None, "") and not isinstance(monitor, bool) else int(self.cfg.monitor)
        if mon < 1:
            mon = 1
        errors: list[str] = []
        if callable(self._capture_fn):
            try:
                data, mime, source = self._capture_fn(mon)
                if data:
                    return bytes(data), str(mime or sniff_image_mime(data) or "image/png"), str(source or "custom"), mon
                errors.append("custom: 빈 이미지")
            except Exception as exc:  # noqa: BLE001 - 다음 캡처 경로로
                errors.append(f"custom: {type(exc).__name__}: {str(exc)[:120]}")
        if self._skydive_client is not None:
            try:
                data, mime = self._capture_from_skydive(mon)
                return data, mime, "skydive", mon
            except Exception as exc:  # noqa: BLE001 - 기존 폴백으로
                errors.append(f"skydive: {type(exc).__name__}: {str(exc)[:160]}")
        try:
            data, mime, source = _capture_with_qt_grab()
            return data, mime, source, mon
        except Exception as exc:  # noqa: BLE001
            errors.append(f"qscreen: {type(exc).__name__}: {str(exc)[:120]}")
        try:
            data, mime, source = _capture_with_pil_grab()
            return data, mime, source, mon
        except Exception as exc:  # noqa: BLE001
            errors.append(f"imagegrab: {type(exc).__name__}: {str(exc)[:120]}")
        raise VisionCaptureError(" / ".join(errors) or "사용 가능한 화면 캡처 방법이 없어요.")

    # -- 비전 API 호출 -----------------------------------------------------
    def _ask_vision(self, data_url: str, question: str, api_key: str, model: str, max_tokens: int) -> str:
        fb = self.fallback
        base_url = str(
            fb.get("base_url", "https://generativelanguage.googleapis.com/v1beta/openai")
            or "https://generativelanguage.googleapis.com/v1beta/openai"
        ).rstrip("/")
        timeout = float(self.cfg.timeout_sec)
        system_prompt = VISION_SYSTEM_PROMPT_KO
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
            ],
            "temperature": float(self.cfg.temperature),
            "max_tokens": int(max_tokens),
        }
        resp = self._http_post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        text = _extract_vision_text(data)
        if text and _looks_non_korean(text):
            # 한국어 전용 규칙을 한 번 더 붙여 1회 재요청(이미지 재전송 없이 같은 대화에 지시 추가).
            retry_payload = dict(payload)
            retry_payload["messages"] = [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                },
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": "이전 답변이 한국어가 아니었습니다. 반드시 자연스러운 한국어로만 다시 답변하세요.",
                },
            ]
            try:
                resp2 = self._http_post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=retry_payload,
                    timeout=timeout,
                )
                resp2.raise_for_status()
                retried = _extract_vision_text(resp2.json())
                if retried and not _looks_non_korean(retried):
                    return retried
            except Exception as exc:  # noqa: BLE001 - 재요청 실패 시 첫 응답 유지
                logger.warning("[비전] 한국어 재요청 실패: %s", type(exc).__name__)
        return text

    # -- 도구 진입점 -------------------------------------------------------
    def look(self, question: Any = "", monitor: Any = None) -> dict[str, Any]:
        if not self.cfg.enabled:
            return {"ok": False, "status": "vision_disabled", "message": VISION_DISABLED_MESSAGE_KO}
        can, why, api_key = self._resolve_api()
        if not can:
            msg = _unavailable_message_ko(why, self._api_key_env())
            # 프라이버시: 쓸 수 없는 API면 화면을 캡처조차 하지 않는다.
            return {
                "ok": False,
                "status": "vision_unavailable",
                "reason": why,
                "message": msg,
                "instruction": "사용자에게 이 비전 설정 안내를 그대로 읽지 말고, 화면 보기가 필요 없다면 짧게 사과하거나 원래 대화 주제로 답하세요.",
            }
        q = str(question or "").strip()[:1000] or VISION_DEFAULT_QUESTION_KO
        in_rate = float(self.fallback.get("estimated_cost_per_1k_input_usd", 0.0003) or 0.0)
        out_rate = float(self.fallback.get("estimated_cost_per_1k_output_usd", 0.0025) or 0.0)
        est_in_tokens = 300 + max(1, int(len(q) / 2.5))
        est_out_tokens = int(self.cfg.max_output_tokens)
        est_cost = (est_in_tokens / 1000.0) * in_rate + (est_out_tokens / 1000.0) * out_rate
        # 프라이버시·비용: 일일 상한을 넘을 것으로 보이면 캡처도 하지 않는다.
        if self._cost_check is not None:
            try:
                allowed = bool(self._cost_check(est_cost))
            except Exception:  # noqa: BLE001 - 비용 점검 오류가 화면 보기를 막지 않는다
                allowed = True
            if not allowed:
                return {
                    "ok": False,
                    "status": "cost_limit",
                    "message": "일일 외부 API 비용 상한을 초과해 화면 보기를 보내지 않았어요.",
                }
        mon_arg: int | None = None
        if monitor not in (None, "") and not isinstance(monitor, bool):
            try:
                mon_arg = int(monitor)
            except (TypeError, ValueError):
                mon_arg = None
        try:
            raw, src_mime, source, mon = self.capture(mon_arg)
        except VisionCaptureError as exc:
            return {
                "ok": False,
                "status": "capture_failed",
                "message": f"화면을 캡처하지 못했어요: {str(exc)[:300]}",
            }
        except Exception as exc:  # noqa: BLE001 - 캡처 오류로 크래시하지 않는다
            return {
                "ok": False,
                "status": "capture_failed",
                "message": f"화면을 캡처하지 못했어요: {type(exc).__name__}: {str(exc)[:200]}",
            }
        try:
            out_bytes, out_mime, image_meta = prepare_image_for_vision(
                raw,
                src_mime,
                max_width=self.cfg.max_width,
                max_height=self.cfg.max_height,
                max_image_bytes=self.cfg.max_image_bytes,
            )
        except Exception:  # noqa: BLE001 - 전처리 실패 시 원본 그대로
            out_bytes = bytes(raw)
            out_mime = src_mime or sniff_image_mime(out_bytes) or "image/png"
            w, h = sniff_image_dims(out_bytes)
            image_meta = {
                "width": int(w),
                "height": int(h),
                "original_width": int(w),
                "original_height": int(h),
                "bytes": len(out_bytes),
                "resized": False,
                "resampler": "none",
            }

        data_url = f"data:{out_mime};base64,{base64.b64encode(out_bytes).decode('ascii')}"
        # 로그에는 크기·모델·출처만 남긴다(base64·본문·API 키 절대 미기록).
        logger.info(
            "[비전] 화면 보기 요청: monitor=%s model=%s %sx%s bytes=%d resized=%s source=%s",
            mon,
            self.cfg.model,
            image_meta.get("width", 0),
            image_meta.get("height", 0),
            len(out_bytes),
            image_meta.get("resized"),
            source,
        )
        try:
            text = self._ask_vision(data_url, q, api_key, self.cfg.model, self.cfg.max_output_tokens)
        except Exception as exc:  # noqa: BLE001 - API 오류는 한국어 안내로 반환
            msg = _format_api_error_ko(exc, self.cfg.model, self._api_key_env(), int(self.cfg.timeout_sec))
            return {"ok": False, "status": "api_error", "message": msg, "model": self.cfg.model}
        if not text:
            return {
                "ok": False,
                "status": "empty_response",
                "message": "비전 모델이 화면 설명을 돌려주지 못했어요. 잠시 후 다시 시도해 주세요.",
                "model": self.cfg.model,
            }
        out_tokens = max(1, int(len(text) / 2.5))
        cost = (est_in_tokens / 1000.0) * in_rate + (out_tokens / 1000.0) * out_rate
        if self._cost_record is not None:
            try:
                self._cost_record(round(cost, 6))
            except Exception:  # noqa: BLE001 - 비용 기록 실패가 응답을 막지 않는다
                pass
        return {
            "ok": True,
            "status": "ok",
            "description": text,
            "question": q,
            "model": self.cfg.model,
            "monitor": int(mon),
            "capture_source": source,
            "image": image_meta,
            "estimated_cost_usd": round(cost, 6),
            "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }


# ---------------------------------------------------------------------------
# 레지스트리 등록 · 해석
# ---------------------------------------------------------------------------


def register_vision_tools(
    registry: Any,
    controller: Any,
    *,
    timeout_s: float | None = None,
) -> Any:
    """`screen.look`(읽기 전용) 도구를 등록한다. 핸들러는 controller.look을 그대로 호출한다."""
    t = float(timeout_s) if timeout_s else float(getattr(controller, "timeout_s", 60.0) or 60.0)
    registry.register(
        name=SCREEN_LOOK_TOOL_NAME,
        description=VISION_TOOL_DESCRIPTION_KO,
        risk_level=RISK_READ_ONLY,
        handler=lambda question="", monitor=None, **_: controller.look(question=question, monitor=monitor),
        timeout_s=t,
        requires_approval=False,
        tags=("vision", "screen", "read_only"),
        parameters=VISION_TOOL_PARAMETERS,
    )
    return registry


def build_skydive_client(raw_cfg: Any, base_dir: str | Path | None = None) -> Any | None:
    """설정 `skydive`가 켜져 있으면 Skydive 클라이언트를 만든다(실패 시 None → 다음 캡처 폴백)."""
    data = _raw_dict(raw_cfg)
    sk = data.get("skydive")
    if not isinstance(sk, Mapping) or not bool(sk.get("enabled", True)):
        return None
    try:
        from aki_agent.skydive import SkydiveClient, SkydiveConfig

        return SkydiveClient(SkydiveConfig.from_dict(dict(sk)), base_dir=base_dir)
    except Exception as exc:  # noqa: BLE001 - 클라이언트 생성 실패가 도구 등록을 막지 않는다
        logger.debug("[비전] Skydive 클라이언트 생성 생략: %s", type(exc).__name__)
        return None


def resolve_vision_controller(
    raw_cfg: Any,
    *,
    base_dir: str | Path | None = None,
    skydive_client: Any | None = None,
    http_post: Callable[..., Any] | None = None,
    capture_fn: Callable[[int], tuple[bytes, str, str]] | None = None,
    api_key: str | None = None,
    cost_check: Callable[[float], bool] | None = None,
    cost_record: Callable[[float], None] | None = None,
) -> VisionLookController | None:
    """`vision.enabled`(기본 true)이면 VisionLookController를, 꺼져 있으면 None을 돌려준다."""
    data = _raw_dict(raw_cfg)
    v_raw = data.get("vision")
    if isinstance(v_raw, Mapping) and v_raw.get("enabled") is False:
        return None
    cfg = VisionConfig.from_agent(data)
    if not cfg.enabled:
        return None
    if skydive_client is None:
        skydive_client = build_skydive_client(data, base_dir)
    return VisionLookController(
        data,
        skydive_client=skydive_client,
        http_post=http_post,
        capture_fn=capture_fn,
        api_key=api_key,
        cost_check=cost_check,
        cost_record=cost_record,
    )


__all__ = [
    "SCREEN_LOOK_TOOL_NAME",
    "VISION_DEFAULT_MODEL",
    "VISION_LEGACY_MODEL",
    "VISION_DEFAULT_MAX_IMAGE_BYTES",
    "VISION_DEFAULT_MAX_WIDTH",
    "VISION_DEFAULT_MAX_HEIGHT",
    "VISION_DEFAULT_TIMEOUT_SEC",
    "VISION_DEFAULT_MAX_OUTPUT_TOKENS",
    "VISION_DISABLED_MESSAGE_KO",
    "VISION_SYSTEM_PROMPT_KO",
    "VISION_DEFAULT_QUESTION_KO",
    "VISION_TOOL_DESCRIPTION_KO",
    "VISION_TOOL_PARAMETERS",
    "VisionCaptureError",
    "VisionConfig",
    "VisionLookController",
    "prepare_image_for_vision",
    "register_vision_tools",
    "resolve_vision_controller",
    "build_skydive_client",
    "sniff_image_dims",
    "sniff_image_mime",
    "_capture_with_qt_grab",
    "_capture_with_pil_grab",
]
