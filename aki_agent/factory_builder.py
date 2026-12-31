"""aki-agent v1.14.0 — Agent Factory 패키지 빌더 (순수 Python · Qt 독립).

v1.14.0 (2026-12-30, 하연님 확정):
- 아키를 만들었던 과정(이름·호출어·성격·목소리·초상·테마 → 패키지 1개)을 누구나 클릭 몇 번으로
  따라 해 자기만의 AI 에이전트를 만들 수 있도록 **패키지 빌더**만 따로 떼어 낸 모듈이다.
- `AgentBlueprint` dataclass(직렬화·검증) + `safe_slug` + `build_agent_package()`:
  - `output_dir/{safe_slug}/config/agent.json` — 기존 `validate_config()`를 실제로 통과하는 설정
  - `output_dir/{safe_slug}/config/persona.{slug}.json` — 이름·성격 한 줄을 페르소나로 반영
  - `output_dir/{safe_slug}/assets/aki_mini_avatar.png` — 고른 초상(256×256 RGBA 중앙 크롭) 또는 모노그램 폴백
  - `output_dir/{safe_slug}/assets/voice/` — GPT-SoVITS 선택 시 `.pth`/`.ckpt`/`.wav` 복사
  - `output_dir/{safe_slug}/manifest.json` — 생성 시각·factory_version·블루프린트 요약·파일 SHA-256 목록
  - `output_dir/{safe_slug}/README_START.md` — 비개발자용 3줄 실행 안내 + VB-Cable/Obscura 선택 안내
  - `output_dir/{safe_slug}/run_agent.bat` — Windows UTF-8 안전 실행 스크립트(셸 인젝션 문자 제거)
  - 선택 시 `output_dir/{safe_slug}.zip` 자동 압축(경로 탈출·심볼릭 링크·중복 덮어쓰기 방지)

원칙
- 이 모듈은 Qt를 import 하지 않는다(헤드리스 단위 테스트·CLI 안전). 이미지 처리는 Pillow → PySide6(QImage)
  → 순수 Python PNG 디코더 순으로 시도하고, 초상 미선택 시에는 순수 Python으로 모노그램 PNG를 만든다.
- 성인/NSFW 모드나 숨은 성인 토글은 없다. Obscura 73MB 바이너리는 패키지에 넣지 않는다(안내만).
- 소스 파일 복사 시 심볼릭 링크를 거부하고, 패키지 안의 모든 상대 경로가 패키지 폴더 밖으로 나가지 않는지 검사한다.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import struct
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Mapping

FACTORY_VERSION = "1.14.0"

# ---------------------------------------------------------------------------
# 선택지 · HUD 테마 토큰
# ---------------------------------------------------------------------------

PERSONA_TONES: tuple[str, ...] = ("default", "friendly", "night")
PERSONA_TONE_LABELS_KO: dict[str, str] = {
    "default": "기본 비서",
    "friendly": "친근(반말·장난)",
    "night": "야간(잔잔)",
}
WIDGET_ANCHORS: tuple[str, ...] = ("top_center", "bottom_right")
WIDGET_ANCHOR_LABELS_KO: dict[str, str] = {
    "top_center": "화면 위 가운데",
    "bottom_right": "화면 우하단",
}
TTS_MODES: tuple[str, ...] = ("edge_tts", "gpt_sovits")
TTS_MODE_LABELS_KO: dict[str, str] = {
    "edge_tts": "기본 TTS (바로 사용)",
    "gpt_sovits": "GPT-SoVITS 내 목소리",
}
OLLAMA_MODELS: tuple[str, ...] = ("qwen2.5:7b", "qwen2.5:14b-instruct-q4_K_M")
BROWSER_BACKENDS: tuple[str, ...] = ("auto", "obscura", "playwright", "stdlib")
SUPPORTED_LANGUAGES: tuple[str, ...] = ("ko",)

#: 나전칠기 계열 HUD 테마 3종 토큰 — 생성된 config/agent.json의 `hud.theme`와 manifest에 기록된다.
HUD_THEMES: dict[str, dict[str, Any]] = {
    "najeon_dark": {
        "label_ko": "나전칠기 다크",
        "description": "자개 무지개 홀로그램",
        "colors": ("#5CE1E6", "#B692F6", "#7EE7C8", "#F4A8C7"),
        "stops": (0.0, 0.36, 0.68, 1.0),
        "glass_rgba": ((8, 26, 36, 196), (11, 37, 48, 190), (8, 24, 34, 196), (6, 18, 27, 199)),
        "title": "#C8F5F6",
        "text": "#E5F7FA",
        "subtext": "#9CB7C6",
        "accent": "#5CE1E6",
        "accent2": "#B692F6",
        "border_rgba": (92, 225, 230, 90),
        "panel_rgba": (9, 30, 42, 150),
    },
    "midnight_cyan": {
        "label_ko": "미드나잇 시안",
        "description": "시안·인디고 홀로그램",
        "colors": ("#22D3EE", "#38BDF8", "#818CF8", "#A5F3FC"),
        "stops": (0.0, 0.34, 0.70, 1.0),
        "glass_rgba": ((4, 14, 34, 200), (7, 24, 52, 193), (5, 18, 42, 198), (3, 10, 26, 202)),
        "title": "#A5F3FC",
        "text": "#E0F2FE",
        "subtext": "#93C5FD",
        "accent": "#22D3EE",
        "accent2": "#818CF8",
        "border_rgba": (56, 189, 248, 100),
        "panel_rgba": (7, 22, 46, 152),
    },
    "warm_hanji": {
        "label_ko": "웜 한지",
        "description": "먹빛 한지 + 금박 자개",
        "colors": ("#F4C27A", "#E8A87C", "#F6E7C1", "#D9A7C7"),
        "stops": (0.0, 0.38, 0.70, 1.0),
        "glass_rgba": ((40, 28, 20, 200), (52, 36, 25, 192), (36, 25, 18, 198), (26, 18, 14, 202)),
        "title": "#FBE8C2",
        "text": "#FFF4E2",
        "subtext": "#D9BE9E",
        "accent": "#F4C27A",
        "accent2": "#E8A87C",
        "border_rgba": (244, 194, 122, 105),
        "panel_rgba": (48, 33, 22, 150),
    },
}
THEME_CHOICES: tuple[str, ...] = ("najeon_dark", "midnight_cyan", "warm_hanji")

AVATAR_FILENAME = "aki_mini_avatar.png"
AVATAR_SIZE = 256
AVATAR_EXTENSIONS: tuple[str, ...] = (".png", ".jpg", ".jpeg")
VOICE_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "sovits_pth_path": (".pth",),
    "gpt_ckpt_path": (".ckpt",),
    "ref_wav_path": (".wav",),
}
MAX_AVATAR_BYTES = 20 * 1024 * 1024
MAX_WEIGHT_BYTES = 1024 * 1024 * 1024  # 1GB — 실수로 거대한 파일을 복사하지 않도록 상한만 둔다
MAX_TEXT_LEN = 40
MAX_WAKE_LEN = 30
MAX_PERSONA_LEN = 500
MAX_PNG_PIXELS = 40_000_000

_WINDOWS_RESERVED: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_AGENT_NAME_INVALID = set('<>:"/\\|?*')
_BAT_UNSAFE = set('&|<>^%!"\'`\r\n\t')


class BlueprintValidationError(ValueError):
    """블루프린트 검증 실패(여러 오류를 함께 담는다)."""

    def __init__(self, errors: list[str] | str) -> None:
        if isinstance(errors, str):
            errors = [errors]
        self.errors: list[str] = [str(e) for e in errors if str(e).strip()]
        super().__init__("; ".join(self.errors) if self.errors else "블루프린트가 올바르지 않습니다.")


# ---------------------------------------------------------------------------
# 유틸 함수
# ---------------------------------------------------------------------------


def _clean_text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def safe_slug(name: Any, *, fallback: str = "agent", max_len: int = 48) -> str:
    """한글/영문/숫자만 남긴 안전한 파일·폴더 이름을 만든다.

    - 공백·문장부호·경로 구분자·점(`..`)은 `-`로 접거나 제거한다(경로 탈출 불가).
    - Windows 예약어(`CON/PRN/AUX/NUL/COM1..9/LPT1..9`)는 뒤에 `-agent`를 붙여 차단한다.
    - 비었으면 `fallback`을 돌려준다.
    """
    text = unicodedata.normalize("NFC", _clean_text(name))
    out: list[str] = []
    prev_dash = False
    for ch in text:
        if ch.isalnum() or ("가" <= ch <= "힣") or ("ㄱ" <= ch <= "ㅣ") or ch in ("-", "_"):
            out.append(ch)
            prev_dash = False
        else:
            if not prev_dash:
                out.append("-")
                prev_dash = True
    slug = "".join(out).strip("-_.")
    slug = re.sub(r"-{2,}", "-", slug)
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-_.")
    if not slug or slug in (".", ".."):
        slug = fallback
    base = slug.split(".", 1)[0].upper()
    if base in _WINDOWS_RESERVED:
        slug = f"{slug}-agent"
        if len(slug) > max_len + 6:
            slug = slug[: max_len + 6]
    return slug


def theme_tokens(theme: Any) -> dict[str, Any]:
    """HUD 테마 토큰을 깊은 복사로 돌려준다(모르는 값은 나전칠기 다크)."""
    key = str(theme or "").strip().lower()
    if key not in HUD_THEMES:
        key = "najeon_dark"
    return copy.deepcopy(HUD_THEMES[key])


def sanitize_bat_text(text: Any, *, max_len: int = 80) -> str:
    """배치 파일에 넣을 문구에서 cmd.exe 메타문자(인젝션 문자)를 제거한다."""
    clean = "".join(ch for ch in str(text if text is not None else "") if ch not in _BAT_UNSAFE)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:max_len]


def _safe_relpath(rel: Any) -> str:
    """패키지 안 상대 경로인지 검사하고 POSIX 표기로 돌려준다(경로 탈출 거부)."""
    raw = str(rel if rel is not None else "")
    if not raw or "\x00" in raw:
        raise BlueprintValidationError("빈 경로 또는 잘못된 경로입니다.")
    posix = raw.replace("\\", "/")
    if posix.startswith("/") or re.match(r"^[A-Za-z]:", posix):
        raise BlueprintValidationError(f"절대 경로는 패키지에 넣을 수 없습니다: {raw}")
    parts = [p for p in posix.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise BlueprintValidationError(f"경로 탈출(..)은 허용되지 않습니다: {raw}")
    for part in parts:
        if ":" in part or part.strip().endswith("."):
            raise BlueprintValidationError(f"안전하지 않은 경로 조각입니다: {raw}")
        if part.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
            raise BlueprintValidationError(f"Windows 예약어 폴더/파일 이름은 쓸 수 없습니다: {raw}")
    return "/".join(parts)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# PNG 순수 Python 인코더/디코더 (초상 크롭·모노그램 폴백용)
# ---------------------------------------------------------------------------


def encode_png_rgba(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    """RGBA(8bit) 픽셀 배열을 PNG 바이트로 만든다(순수 Python, zlib)."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0 or len(rgba) != w * h * 4:
        raise ValueError("RGBA 픽셀 크기가 이미지 크기와 맞지 않습니다.")
    stride = w * 4
    raw = bytearray()
    for y in range(h):
        raw.append(0)  # filter type 0 (None)
        raw.extend(rgba[y * stride : (y + 1) * stride])

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _chunk(b"IEND", b"")
    )


class PngUnsupportedError(ValueError):
    """순수 Python PNG 디코더가 지원하지 않는 형식(인터레이스·저비트 팔레트 등)."""


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_rgba(data: bytes) -> tuple[int, int, bytearray]:
    """8/16bit 비인터레이스 PNG를 RGBA로 디코드한다(순수 Python)."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("PNG 시그니처가 아닙니다.")
    pos = 8
    ihdr: tuple[int, ...] | None = None
    palette = b""
    trns = b""
    idat_parts: list[bytes] = []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", payload[:13])
        elif ctype == b"PLTE":
            palette = payload
        elif ctype == b"tRNS":
            trns = payload
        elif ctype == b"IDAT":
            idat_parts.append(payload)
        elif ctype == b"IEND":
            break
    if ihdr is None:
        raise ValueError("PNG IHDR이 없습니다.")
    w, h, bit_depth, color_type, comp, filt, interlace = ihdr
    if w <= 0 or h <= 0 or w * h > MAX_PNG_PIXELS:
        raise PngUnsupportedError("PNG 크기가 지원 범위를 벗어났습니다.")
    if comp != 0 or filt != 0 or interlace != 0:
        raise PngUnsupportedError("인터레이스/비표준 PNG는 순수 디코더에서 지원하지 않습니다.")
    if bit_depth not in (8, 16):
        raise PngUnsupportedError("8/16bit PNG만 순수 디코더에서 지원합니다.")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if channels is None:
        raise PngUnsupportedError(f"지원하지 않는 PNG color_type: {color_type}")
    if color_type == 3 and not palette:
        raise PngUnsupportedError("팔레트 PNG에 PLTE가 없습니다.")
    bps = bit_depth // 8
    raw_bpp = channels * bps
    stride = w * raw_bpp
    try:
        decomp = zlib.decompressobj()
        raw = decomp.decompress(b"".join(idat_parts), (stride + 1) * h + 1)
    except zlib.error as exc:
        raise PngUnsupportedError(f"PNG 압축 해제 실패: {exc}") from exc
    if len(raw) < (stride + 1) * h:
        raise PngUnsupportedError("PNG 데이터가 잘렸습니다.")
    pixels = bytearray(w * h * raw_bpp)
    prev = bytearray(stride)
    p = 0
    for y in range(h):
        ft = raw[p]
        p += 1
        line = bytearray(raw[p : p + stride])
        p += stride
        if ft == 1:
            for i in range(raw_bpp, stride):
                line[i] = (line[i] + line[i - raw_bpp]) & 255
        elif ft == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif ft == 3:
            for i in range(stride):
                a = line[i - raw_bpp] if i >= raw_bpp else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = line[i - raw_bpp] if i >= raw_bpp else 0
                b = prev[i]
                c = prev[i - raw_bpp] if i >= raw_bpp else 0
                line[i] = (line[i] + _paeth(a, b, c)) & 255
        elif ft != 0:
            raise PngUnsupportedError(f"알 수 없는 PNG 필터: {ft}")
        pixels[y * stride : (y + 1) * stride] = line
        prev = line
    if color_type == 6 and bit_depth == 8:
        return w, h, pixels
    rgba = bytearray(w * h * 4)
    o = 0
    if color_type == 3:
        pal: list[tuple[int, int, int, int]] = []
        for i in range(0, len(palette), 3):
            alpha = trns[i // 3] if i // 3 < len(trns) else 255
            pal.append((palette[i], palette[i + 1], palette[i + 2], alpha))
        step = bps
        for i in range(0, len(pixels), step):
            idx = pixels[i]
            r, g, b, a = pal[idx] if idx < len(pal) else (0, 0, 0, 255)
            rgba[o : o + 4] = bytes((r, g, b, a))
            o += 4
        return w, h, rgba
    for i in range(0, len(pixels), raw_bpp):
        if bit_depth == 16:
            vals = [pixels[i + k * 2] for k in range(channels)]
        else:
            vals = [pixels[i + k] for k in range(channels)]
        if color_type == 0:
            v = vals[0]
            rgba[o : o + 4] = bytes((v, v, v, 255))
        elif color_type == 2:
            rgba[o : o + 4] = bytes((vals[0], vals[1], vals[2], 255))
        elif color_type == 4:
            v = vals[0]
            rgba[o : o + 4] = bytes((v, v, v, vals[1]))
        else:  # pragma: no cover - 위에서 처리
            rgba[o : o + 4] = bytes((vals[0], vals[1], vals[2], vals[3]))
        o += 4
    return w, h, rgba


def _center_crop_square(rgba: bytes | bytearray, w: int, h: int) -> tuple[bytearray, int]:
    side = min(int(w), int(h))
    x0 = (int(w) - side) // 2
    y0 = (int(h) - side) // 2
    if side == w and side == h:
        return bytearray(rgba), side
    out = bytearray(side * side * 4)
    for y in range(side):
        src_start = ((y0 + y) * w + x0) * 4
        out[y * side * 4 : (y + 1) * side * 4] = rgba[src_start : src_start + side * 4]
    return out, side


def _resize_bilinear_rgba(rgba: bytes | bytearray, side: int, out_size: int = AVATAR_SIZE) -> bytearray:
    if side == out_size:
        return bytearray(rgba)
    out = bytearray(out_size * out_size * 4)
    scale = side / float(out_size)
    # 각 목적지 행의 소스 y와 보간 가중치를 미리 계산
    y_table: list[tuple[int, int, float]] = []
    for oy in range(out_size):
        sy = (oy + 0.5) * scale - 0.5
        if sy < 0:
            sy = 0.0
        if sy > side - 1:
            sy = float(side - 1)
        y0 = int(math.floor(sy))
        y1 = min(side - 1, y0 + 1)
        fy = sy - y0
        y_table.append((y0, y1, fy))
    x_table: list[tuple[int, int, float]] = []
    for ox in range(out_size):
        sx = (ox + 0.5) * scale - 0.5
        if sx < 0:
            sx = 0.0
        if sx > side - 1:
            sx = float(side - 1)
        x0 = int(math.floor(sx))
        x1 = min(side - 1, x0 + 1)
        fx = sx - x0
        x_table.append((x0, x1, fx))
    for oy in range(out_size):
        y0, y1, fy = y_table[oy]
        row0 = y0 * side * 4
        row1 = y1 * side * 4
        dst_row = oy * out_size * 4
        for ox in range(out_size):
            x0, x1, fx = x_table[ox]
            i00 = row0 + x0 * 4
            i01 = row0 + x1 * 4
            i10 = row1 + x0 * 4
            i11 = row1 + x1 * 4
            w00 = (1 - fx) * (1 - fy)
            w01 = fx * (1 - fy)
            w10 = (1 - fx) * fy
            w11 = fx * fy
            di = dst_row + ox * 4
            for c in range(4):
                out[di + c] = int(
                    rgba[i00 + c] * w00 + rgba[i01 + c] * w01 + rgba[i10 + c] * w10 + rgba[i11 + c] * w11 + 0.5
                ) & 255
    return out


def _load_with_pillow(path: Path, out_size: int = AVATAR_SIZE) -> bytearray | None:
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except Exception:
        return None
    try:
        with Image.open(path) as im:
            im = im.convert("RGBA")
            w, h = im.size
            side = min(w, h)
            x0 = (w - side) // 2
            y0 = (h - side) // 2
            im = im.crop((x0, y0, x0 + side, y0 + side)).resize((out_size, out_size), Image.LANCZOS)
            return bytearray(im.tobytes())
    except Exception:
        return None


def _load_with_qt(path: Path, out_size: int = AVATAR_SIZE) -> bytearray | None:
    """PySide6 QImage 폴백(Pillow 미설치 Windows CI용). Qt는 이 순간에만 지연 import 한다."""
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage
    except Exception:
        return None
    try:
        img = QImage(str(path))
        if img.isNull():
            return None
        img = img.convertToFormat(QImage.Format.Format_RGBA8888)
        w, h = img.width(), img.height()
        side = min(w, h)
        x0 = (w - side) // 2
        y0 = (h - side) // 2
        cropped = img.copy(x0, y0, side, side)
        scaled = cropped.scaled(
            out_size,
            out_size,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled = scaled.convertToFormat(QImage.Format.Format_RGBA8888)
        ptr = scaled.constBits()
        data = ptr.tobytes() if hasattr(ptr, "tobytes") else bytes(ptr)
        expected = out_size * out_size * 4
        if len(data) < expected:
            return None
        # QImage 행 정렬이 4바이트라 RGBA8888은 빈틈이 없지만 안전하게 행별로 복사한다.
        bpl = scaled.bytesPerLine()
        if bpl == out_size * 4:
            return bytearray(data[:expected])
        out = bytearray()
        for y in range(out_size):
            out.extend(data[y * bpl : y * bpl + out_size * 4])
        return out
    except Exception:
        return None


def _load_with_pure_png(path: Path, out_size: int = AVATAR_SIZE) -> bytearray:
    data = path.read_bytes()
    w, h, rgba = decode_png_rgba(data)
    cropped, side = _center_crop_square(rgba, w, h)
    return _resize_bilinear_rgba(cropped, side, out_size)


def load_avatar_rgba(path: str | Path, out_size: int = AVATAR_SIZE) -> bytearray:
    """초상 이미지(PNG/JPG)를 256×256 RGBA 정사각형 중앙 크롭 배열로 읽는다."""
    src = Path(path)
    ext = src.suffix.lower()
    if ext not in AVATAR_EXTENSIONS:
        raise BlueprintValidationError("초상 이미지는 PNG 또는 JPG만 지원합니다.")
    if not src.exists() or not src.is_file():
        raise BlueprintValidationError(f"초상 이미지 파일을 찾을 수 없습니다: {src.name}")
    if src.is_symlink():
        raise BlueprintValidationError("심볼릭 링크 초상 파일은 사용할 수 없습니다. 실제 파일을 선택해 주세요.")
    rgba = _load_with_pillow(src, out_size)
    if rgba is None:
        rgba = _load_with_qt(src, out_size)
    if rgba is None:
        if ext == ".png":
            try:
                rgba = _load_with_pure_png(src, out_size)
            except Exception as exc:  # noqa: BLE001
                raise BlueprintValidationError(f"초상 PNG를 읽지 못했습니다: {exc}") from exc
        else:
            raise BlueprintValidationError(
                "JPG 초상은 Pillow 또는 PySide6(Qt)가 필요합니다. PNG로 바꿔서 선택해 주세요."
            )
    if len(rgba) != out_size * out_size * 4:
        raise BlueprintValidationError("초상 이미지 크롭 결과가 올바르지 않습니다.")
    return rgba


# ---------------------------------------------------------------------------
# 모노그램 폴백 (초상 미선택 시 256×256 RGBA)
# ---------------------------------------------------------------------------

_BITMAP_FONT: dict[str, tuple[str, ...]] = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01111", "10000", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("11111", "00100", "00100", "00100", "00100", "00100", "11111"),
    "J": ("00111", "00010", "00010", "00010", "00010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "10101", "01010"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
}

#: 한글 자모(초성/중성/종성)를 간단한 선분으로 그리기 위한 표 — (x0,y0,x1,y1) 0..1 정규화 좌표
_JAMO_STROKES: dict[str, list[tuple[float, float, float, float]]] = {
    # 초성 19
    "ㄱ": [(0.0, 0.0, 1.0, 0.0), (1.0, 0.0, 1.0, 1.0)],
    "ㄲ": [(0.0, 0.0, 1.0, 0.0), (1.0, 0.0, 1.0, 1.0), (0.35, 0.0, 0.35, 1.0), (0.75, 0.0, 0.75, 1.0)],
    "ㄴ": [(0.0, 0.0, 0.0, 1.0), (0.0, 1.0, 1.0, 1.0)],
    "ㄷ": [(1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0), (0.0, 1.0, 1.0, 1.0)],
    "ㄸ": [(1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0), (0.0, 1.0, 1.0, 1.0), (0.5, 0.0, 0.5, 1.0)],
    "ㄹ": [(0.0, 0.0, 1.0, 0.0), (1.0, 0.0, 1.0, 0.5), (1.0, 0.5, 0.0, 0.5), (0.0, 0.5, 0.0, 1.0), (0.0, 1.0, 1.0, 1.0)],
    "ㅁ": [(0.0, 0.0, 1.0, 0.0), (1.0, 0.0, 1.0, 1.0), (1.0, 1.0, 0.0, 1.0), (0.0, 1.0, 0.0, 0.0)],
    "ㅂ": [(0.0, 0.0, 0.0, 1.0), (1.0, 0.0, 1.0, 1.0), (0.0, 0.5, 1.0, 0.5), (0.0, 1.0, 1.0, 1.0)],
    "ㅃ": [(0.0, 0.0, 0.0, 1.0), (0.4, 0.0, 0.4, 1.0), (0.6, 0.0, 0.6, 1.0), (1.0, 0.0, 1.0, 1.0), (0.0, 0.5, 1.0, 0.5), (0.0, 1.0, 1.0, 1.0)],
    "ㅅ": [(0.5, 0.0, 0.0, 1.0), (0.5, 0.0, 1.0, 1.0)],
    "ㅆ": [(0.35, 0.0, 0.0, 1.0), (0.35, 0.0, 0.7, 1.0), (0.65, 0.0, 0.3, 1.0), (0.65, 0.0, 1.0, 1.0)],
    "ㅇ": [],  # 원은 별도 처리
    "ㅈ": [(0.0, 0.0, 1.0, 0.0), (0.5, 0.0, 0.0, 1.0), (0.5, 0.0, 1.0, 1.0)],
    "ㅉ": [(0.0, 0.0, 1.0, 0.0), (0.3, 0.0, 0.0, 1.0), (0.3, 0.0, 0.6, 1.0), (0.7, 0.0, 0.4, 1.0), (0.7, 0.0, 1.0, 1.0)],
    "ㅊ": [(0.35, -0.1, 0.65, -0.1), (0.0, 0.1, 1.0, 0.1), (0.5, 0.1, 0.0, 1.0), (0.5, 0.1, 1.0, 1.0)],
    "ㅋ": [(0.0, 0.0, 1.0, 0.0), (1.0, 0.0, 1.0, 1.0), (0.0, 0.5, 1.0, 0.5)],
    "ㅌ": [(1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0), (0.0, 1.0, 1.0, 1.0), (0.0, 0.5, 1.0, 0.5)],
    "ㅍ": [(0.0, 0.0, 1.0, 0.0), (0.0, 1.0, 1.0, 1.0), (0.3, 0.0, 0.3, 1.0), (0.7, 0.0, 0.7, 1.0)],
    "ㅎ": [(0.3, -0.05, 0.7, -0.05), (0.5, 0.05, 0.1, 0.45), (0.5, 0.05, 0.9, 0.45), (0.3, 0.55, 0.7, 0.55), (0.3, 0.55, 0.3, 0.95), (0.7, 0.55, 0.7, 0.95), (0.3, 0.95, 0.7, 0.95)],
}
_INITIALS = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_MEDIAL_VERTICAL = {0: "ㅏ", 1: "ㅐ", 2: "ㅑ", 3: "ㅒ", 4: "ㅓ", 5: "ㅔ", 6: "ㅕ", 7: "ㅖ", 20: "ㅣ"}
_MEDIAL_HORIZONTAL = {8: "ㅗ", 12: "ㅛ", 13: "ㅜ", 17: "ㅠ", 18: "ㅡ"}
_FINAL_MAP = {
    1: "ㄱ", 2: "ㄲ", 3: "ㄱ", 4: "ㄴ", 5: "ㄴ", 6: "ㄴ", 7: "ㄷ", 8: "ㄹ", 9: "ㄹ", 10: "ㄹ",
    11: "ㄹ", 12: "ㄹ", 13: "ㄹ", 14: "ㄹ", 15: "ㄹ", 16: "ㅁ", 17: "ㅂ", 18: "ㅂ", 19: "ㅅ",
    20: "ㅆ", 21: "ㅇ", 22: "ㅈ", 23: "ㅊ", 24: "ㅋ", 25: "ㅌ", 26: "ㅍ", 27: "ㅎ",
}


def _blend_px(buf: bytearray, idx: int, r: int, g: int, b: int, a: float) -> None:
    if a <= 0.0:
        return
    if a > 1.0:
        a = 1.0
    inv = 1.0 - a
    dr = buf[idx]
    dg = buf[idx + 1]
    db = buf[idx + 2]
    da = buf[idx + 3]
    buf[idx] = int(r * a + dr * inv + 0.5)
    buf[idx + 1] = int(g * a + dg * inv + 0.5)
    buf[idx + 2] = int(b * a + db * inv + 0.5)
    buf[idx + 3] = int(255 * a + da * inv + 0.5) if da < 255 else 255


def _draw_segment(
    buf: bytearray,
    size: int,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    width: float,
    color: tuple[int, int, int],
    alpha: float = 1.0,
) -> None:
    """정규화 픽셀 좌표 선분을 두껍게 그린다(거리 기반 + 부드러운 가장자리)."""
    min_x = max(0, int(math.floor(min(x0, x1) - width - 2)))
    max_x = min(size - 1, int(math.ceil(max(x0, x1) + width + 2)))
    min_y = max(0, int(math.floor(min(y0, y1) - width - 2)))
    max_y = min(size - 1, int(math.ceil(max(y0, y1) + width + 2)))
    dx = x1 - x0
    dy = y1 - y0
    seg_len2 = dx * dx + dy * dy
    half = width / 2.0
    r, g, b = color
    for py in range(min_y, max_y + 1):
        for px in range(min_x, max_x + 1):
            if seg_len2 <= 1e-9:
                t = 0.0
            else:
                t = ((px - x0) * dx + (py - y0) * dy) / seg_len2
                t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
            cx = x0 + dx * t
            cy = y0 + dy * t
            dist = math.hypot(px - cx, py - cy)
            if dist <= half + 0.9:
                edge = 1.0 if dist <= half - 0.2 else max(0.0, (half + 0.9 - dist) / 1.1)
                _blend_px(buf, (py * size + px) * 4, r, g, b, alpha * min(1.0, edge))


def _draw_circle(
    buf: bytearray,
    size: int,
    cx: float,
    cy: float,
    radius: float,
    width: float,
    color: tuple[int, int, int],
    alpha: float = 1.0,
) -> None:
    half = width / 2.0
    r, g, b = color
    for py in range(max(0, int(cy - radius - half - 2)), min(size - 1, int(cy + radius + half + 2)) + 1):
        for px in range(max(0, int(cx - radius - half - 2)), min(size - 1, int(cx + radius + half + 2)) + 1):
            d = math.hypot(px - cx, py - cy)
            dist = abs(d - radius)
            if dist <= half + 0.9:
                edge = 1.0 if dist <= half - 0.2 else max(0.0, (half + 0.9 - dist) / 1.1)
                _blend_px(buf, (py * size + px) * 4, r, g, b, alpha * min(1.0, edge))


def _draw_box_strokes(
    buf: bytearray,
    size: int,
    strokes: list[tuple[float, float, float, float]],
    bx: float,
    by: float,
    bw: float,
    bh: float,
    width: float,
    color: tuple[int, int, int],
    alpha: float = 1.0,
) -> None:
    for sx0, sy0, sx1, sy1 in strokes:
        _draw_segment(
            buf,
            size,
            bx + sx0 * bw,
            by + sy0 * bh,
            bx + sx1 * bw,
            by + sy1 * bh,
            width,
            color,
            alpha,
        )


def _draw_jamo_vertical_vowel(
    buf: bytearray,
    size: int,
    vowel: str,
    bx: float,
    by: float,
    bw: float,
    bh: float,
    width: float,
    color: tuple[int, int, int],
) -> None:
    vx = bx + bw * 0.55
    _draw_segment(buf, size, vx, by, vx, by + bh, width, color)
    if vowel in ("ㅏ", "ㅐ"):
        _draw_segment(buf, size, vx, by + bh * 0.5, bx + bw, by + bh * 0.5, width, color)
    if vowel in ("ㅑ", "ㅒ"):
        _draw_segment(buf, size, vx, by + bh * 0.35, bx + bw, by + bh * 0.35, width, color)
        _draw_segment(buf, size, vx, by + bh * 0.65, bx + bw, by + bh * 0.65, width, color)
    if vowel in ("ㅓ", "ㅔ"):
        _draw_segment(buf, size, vx, by + bh * 0.5, bx, by + bh * 0.5, width, color)
    if vowel in ("ㅕ", "ㅖ"):
        _draw_segment(buf, size, vx, by + bh * 0.35, bx, by + bh * 0.35, width, color)
        _draw_segment(buf, size, vx, by + bh * 0.65, bx, by + bh * 0.65, width, color)
    if vowel in ("ㅐ", "ㅒ", "ㅔ", "ㅖ"):
        _draw_segment(buf, size, bx + bw * 0.92, by, bx + bw * 0.92, by + bh, width, color)


def _draw_jamo_horizontal_vowel(
    buf: bytearray,
    size: int,
    vowel: str,
    bx: float,
    by: float,
    bw: float,
    bh: float,
    width: float,
    color: tuple[int, int, int],
) -> None:
    hy = by + bh * 0.55
    _draw_segment(buf, size, bx, hy, bx + bw, hy, width, color)
    if vowel == "ㅗ":
        _draw_segment(buf, size, bx + bw * 0.5, by, bx + bw * 0.5, hy, width, color)
    if vowel == "ㅛ":
        _draw_segment(buf, size, bx + bw * 0.32, by, bx + bw * 0.32, hy, width, color)
        _draw_segment(buf, size, bx + bw * 0.68, by, bx + bw * 0.68, hy, width, color)
    if vowel == "ㅜ":
        _draw_segment(buf, size, bx + bw * 0.5, hy, bx + bw * 0.5, by + bh, width, color)
    if vowel == "ㅠ":
        _draw_segment(buf, size, bx + bw * 0.32, hy, bx + bw * 0.32, by + bh, width, color)
        _draw_segment(buf, size, bx + bw * 0.68, hy, bx + bw * 0.68, by + bh, width, color)


def _draw_hangul_syllable(
    buf: bytearray,
    size: int,
    ch: str,
    box_x: float,
    box_y: float,
    box_size: float,
    width: float,
    color: tuple[int, int, int],
) -> bool:
    code = ord(ch) - 0xAC00
    if not (0 <= code < 11172):
        return False
    initial_idx = code // 588
    medial_idx = (code % 588) // 28
    final_idx = code % 28
    initial = _INITIALS[initial_idx]
    vertical = medial_idx in _MEDIAL_VERTICAL
    horizontal = medial_idx in _MEDIAL_HORIZONTAL
    if not vertical and not horizontal:
        return False
    vowel = _MEDIAL_VERTICAL.get(medial_idx) or _MEDIAL_HORIZONTAL.get(medial_idx) or ""

    def _draw_consonant(cons: str, bx: float, by: float, bw: float, bh: float) -> None:
        if cons == "ㅇ":
            _draw_circle(buf, size, bx + bw * 0.5, by + bh * 0.5, min(bw, bh) * 0.42, width, color)
        else:
            _draw_box_strokes(buf, size, _JAMO_STROKES.get(cons, []), bx, by, bw, bh, width, color)

    if final_idx:
        if vertical:
            _draw_consonant(initial, box_x, box_y, box_size * 0.54, box_size * 0.40)
            _draw_jamo_vertical_vowel(
                buf, size, vowel, box_x + box_size * 0.58, box_y, box_size * 0.40, box_size * 0.56, width, color
            )
        else:
            _draw_consonant(initial, box_x + box_size * 0.16, box_y, box_size * 0.68, box_size * 0.42)
            _draw_jamo_horizontal_vowel(
                buf, size, vowel, box_x, box_y + box_size * 0.46, box_size, box_size * 0.26, width, color
            )
        _draw_consonant(
            _FINAL_MAP.get(final_idx, "ㅁ"),
            box_x + box_size * 0.18,
            box_y + box_size * 0.72,
            box_size * 0.64,
            box_size * 0.28,
        )
    else:
        if vertical:
            _draw_consonant(initial, box_x + box_size * 0.02, box_y + box_size * 0.14, box_size * 0.52, box_size * 0.72)
            _draw_jamo_vertical_vowel(
                buf, size, vowel, box_x + box_size * 0.58, box_y, box_size * 0.40, box_size, width, color
            )
        else:
            _draw_consonant(initial, box_x + box_size * 0.16, box_y, box_size * 0.68, box_size * 0.48)
            _draw_jamo_horizontal_vowel(
                buf, size, vowel, box_x, box_y + box_size * 0.52, box_size, box_size * 0.46, width, color
            )
    return True


def make_monogram_rgba(agent_name: Any, theme: Any = "najeon_dark", size: int = AVATAR_SIZE) -> bytearray:
    """초상을 고르지 않았을 때 쓰는 256×256 RGBA 모노그램(테마 그라데이션 + 링 + 첫 글자)."""
    tokens = theme_tokens(theme)
    colors = [tuple(int(c[i : i + 2], 16) for i in (1, 3, 5)) for c in tokens["colors"]]
    glass = tokens["glass_rgba"]
    # 1) 배경: 테마 옻칠 유리 그라데이션(불투명)
    c0 = glass[0]
    c1 = glass[1]
    c2 = glass[3]
    buf = bytearray(size * size * 4)
    for y in range(size):
        ty = y / float(size - 1)
        for x in range(size):
            tx = x / float(size - 1)
            t = min(1.0, max(0.0, tx * 0.45 + ty * 0.75))
            if t < 0.5:
                k = t / 0.5
                r = c0[0] + (c1[0] - c0[0]) * k
                g = c0[1] + (c1[1] - c0[1]) * k
                b = c0[2] + (c1[2] - c0[2]) * k
            else:
                k = (t - 0.5) / 0.5
                r = c1[0] + (c2[0] - c1[0]) * k
                g = c1[1] + (c2[1] - c1[1]) * k
                b = c1[2] + (c2[2] - c1[2]) * k
            idx = (y * size + x) * 4
            buf[idx] = int(r)
            buf[idx + 1] = int(g)
            buf[idx + 2] = int(b)
            buf[idx + 3] = 255
    cx = cy = size / 2.0
    # 2) 은은한 자개빛 글로우(왼쪽 위)
    ac = colors[0]
    for y in range(size):
        for x in range(size):
            d = math.hypot(x - size * 0.25, y - size * 0.2) / (size * 0.7)
            if d < 1.0:
                a = (1.0 - d) ** 2 * 0.22
                _blend_px(buf, (y * size + x) * 4, ac[0], ac[1], ac[2], a)
    # 3) 무지개 자개 링
    ring_r = size * 0.40
    for py in range(size):
        for px in range(size):
            dx = px - cx
            dy = py - cy
            d = math.hypot(dx, dy)
            dist_to_ring = abs(d - ring_r)
            if dist_to_ring <= 4.0:
                ang = (math.atan2(dy, dx) + math.pi) / (2.0 * math.pi)
                pos = ang * len(colors)
                i0 = int(pos) % len(colors)
                i1 = (i0 + 1) % len(colors)
                k = pos - int(pos)
                r = colors[i0][0] + (colors[i1][0] - colors[i0][0]) * k
                g = colors[i0][1] + (colors[i1][1] - colors[i0][1]) * k
                b = colors[i0][2] + (colors[i1][2] - colors[i0][2]) * k
                edge = 1.0 if dist_to_ring <= 2.2 else max(0.0, (4.0 - dist_to_ring) / 1.8)
                _blend_px(buf, (py * size + px) * 4, int(r), int(g), int(b), 0.92 * edge)
    # 4) 첫 글자 모노그램
    first = _clean_text(agent_name)[:1] if _clean_text(agent_name) else "A"
    glyph_box = size * 0.46
    bx = cx - glyph_box / 2.0
    by = cy - glyph_box / 2.0
    ink = (246, 251, 255)
    width = max(2.4, size * 0.028)
    drawn = False
    if first.isascii() and first.upper() in _BITMAP_FONT:
        rows = _BITMAP_FONT[first.upper()]
        cell = glyph_box / 7.0
        for ry, row in enumerate(rows):
            for rx, bit in enumerate(row):
                if bit == "1":
                    _draw_segment(
                        buf,
                        size,
                        bx + rx * cell + cell * 0.5,
                        by + ry * cell + cell * 0.5,
                        bx + rx * cell + cell * 0.5,
                        by + ry * cell + cell * 0.5 + 0.01,
                        cell * 0.78,
                        ink,
                        0.96,
                    )
        drawn = True
    elif "가" <= first <= "힣":
        drawn = _draw_hangul_syllable(buf, size, first, bx, by, glyph_box, width, ink)
    if not drawn:
        # 알 수 없는 문자는 나전 마름모 문장으로 폴백
        d = glyph_box * 0.36
        for seg in (
            (cx, cy - d, cx + d, cy),
            (cx + d, cy, cx, cy + d),
            (cx, cy + d, cx - d, cy),
            (cx - d, cy, cx, cy - d),
        ):
            _draw_segment(buf, size, seg[0], seg[1], seg[2], seg[3], width, colors[0], 0.95)
        _draw_circle(buf, size, cx, cy, glyph_box * 0.14, width, ink, 0.9)
    return buf


# ---------------------------------------------------------------------------
# AgentBlueprint
# ---------------------------------------------------------------------------


@dataclass
class AgentBlueprint:
    """5단계 생성 마법사의 입력 값 전체와 그 검증·직렬화."""

    # 1) 기본 설정
    agent_name: str = ""
    wake_phrase: str = ""
    persona_tone: str = "default"
    persona_prompt: str = ""
    language: str = "ko"
    # 2) 외형
    avatar_image_path: str = ""
    hud_theme: str = "najeon_dark"
    widget_anchor: str = "top_center"
    # 3) 목소리
    tts_mode: str = "edge_tts"
    sovits_pth_path: str = ""
    gpt_ckpt_path: str = ""
    ref_wav_path: str = ""
    # 4) 기능 스위치
    ollama_model: str = "qwen2.5:7b"
    browser_backend: str = "auto"
    discord_proxy_enabled: bool = False
    concise_mode: bool = False
    pilot_enabled: bool = True
    allow_remote_mailbox: bool = False

    #: 검증 오류가 어느 단계에 속하는지(1~4, 5는 전체)
    FIELD_STEPS: ClassVar[dict[str, int]] = {
        "agent_name": 1,
        "wake_phrase": 1,
        "persona_tone": 1,
        "persona_prompt": 1,
        "language": 1,
        "avatar_image_path": 2,
        "hud_theme": 2,
        "widget_anchor": 2,
        "tts_mode": 3,
        "sovits_pth_path": 3,
        "gpt_ckpt_path": 3,
        "ref_wav_path": 3,
        "ollama_model": 4,
        "browser_backend": 4,
        "discord_proxy_enabled": 4,
        "concise_mode": 4,
        "pilot_enabled": 4,
        "allow_remote_mailbox": 4,
    }

    # ------------------------------------------------------------------
    # 직렬화
    # ------------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_name": _clean_text(self.agent_name),
            "wake_phrase": _clean_text(self.wake_phrase),
            "persona_tone": _clean_text(self.persona_tone).lower(),
            "persona_prompt": _clean_text(self.persona_prompt),
            "language": _clean_text(self.language).lower(),
            "avatar_image_path": _clean_text(self.avatar_image_path),
            "hud_theme": _clean_text(self.hud_theme).lower(),
            "widget_anchor": _clean_text(self.widget_anchor).lower(),
            "tts_mode": _clean_text(self.tts_mode).lower(),
            "sovits_pth_path": _clean_text(self.sovits_pth_path),
            "gpt_ckpt_path": _clean_text(self.gpt_ckpt_path),
            "ref_wav_path": _clean_text(self.ref_wav_path),
            "ollama_model": _clean_text(self.ollama_model),
            "browser_backend": _clean_text(self.browser_backend).lower(),
            "discord_proxy_enabled": bool(self.discord_proxy_enabled),
            "concise_mode": bool(self.concise_mode),
            "pilot_enabled": bool(self.pilot_enabled),
            "allow_remote_mailbox": bool(self.allow_remote_mailbox),
        }

    def summary_dict(self) -> dict[str, Any]:
        """manifest에 남길 블루프린트 요약(원본 PC의 절대 경로는 남기지 않는다)."""
        data = self.to_dict()
        avatar = data.pop("avatar_image_path", "")
        data["avatar_source"] = "custom" if avatar else "monogram"
        data["avatar_file"] = Path(avatar).name if avatar else ""
        data["voice_files"] = {
            "pth": Path(data.pop("sovits_pth_path", "")).name if self.tts_mode == "gpt_sovits" else "",
            "ckpt": Path(data.pop("gpt_ckpt_path", "")).name if self.tts_mode == "gpt_sovits" else "",
            "wav": Path(data.pop("ref_wav_path", "")).name if self.tts_mode == "gpt_sovits" else "",
        }
        data["hud_theme_label"] = HUD_THEMES.get(data["hud_theme"], HUD_THEMES["najeon_dark"])["label_ko"]
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, validate: bool = True) -> "AgentBlueprint":
        if not isinstance(data, Mapping):
            raise BlueprintValidationError("블루프린트 데이터는 JSON 객체(dict)여야 합니다.")
        errors: list[str] = []
        str_fields = (
            "agent_name",
            "wake_phrase",
            "persona_tone",
            "persona_prompt",
            "language",
            "avatar_image_path",
            "hud_theme",
            "widget_anchor",
            "tts_mode",
            "sovits_pth_path",
            "gpt_ckpt_path",
            "ref_wav_path",
            "ollama_model",
            "browser_backend",
        )
        bool_fields = (
            "discord_proxy_enabled",
            "concise_mode",
            "pilot_enabled",
            "allow_remote_mailbox",
        )
        kwargs: dict[str, Any] = {}
        for key in str_fields:
            if key in data:
                val = data[key]
                if val is None:
                    val = ""
                if not isinstance(val, str):
                    errors.append(f"{key}는 문자열이어야 합니다.")
                    continue
                kwargs[key] = val
        for key in bool_fields:
            if key in data:
                val = data[key]
                if not isinstance(val, bool):
                    errors.append(f"{key}는 true/false여야 합니다.")
                    continue
                kwargs[key] = val
        if errors:
            raise BlueprintValidationError(errors)
        bp = cls(**kwargs)
        if validate:
            errs = bp.validate()
            if errs:
                raise BlueprintValidationError(errs)
        return bp

    # ------------------------------------------------------------------
    # 검증
    # ------------------------------------------------------------------
    def _field_errors(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        name = _clean_text(self.agent_name)
        if not name:
            out.append(("agent_name", "에이전트 이름을 입력해 주세요."))
        elif len(name) > MAX_TEXT_LEN:
            out.append(("agent_name", f"에이전트 이름은 {MAX_TEXT_LEN}자 이하여야 합니다."))
        elif ".." in name or any(ch in _AGENT_NAME_INVALID for ch in name) or any(ord(ch) < 32 for ch in name):
            out.append(("agent_name", "에이전트 이름에 경로 문자(.. / \\ : * ? \" < > |)나 제어 문자는 쓸 수 없어요."))

        wake = _clean_text(self.wake_phrase)
        if not wake:
            out.append(("wake_phrase", "호출어를 입력해 주세요."))
        elif len(wake) > MAX_WAKE_LEN:
            out.append(("wake_phrase", f"호출어는 {MAX_WAKE_LEN}자 이하여야 합니다."))
        elif any(ch.isspace() for ch in wake) or ".." in wake or any(ch in _AGENT_NAME_INVALID for ch in wake):
            out.append(("wake_phrase", "호출어에는 공백이나 경로 문자를 넣을 수 없어요(예: 루나야)."))
        elif any(not (ch.isalnum() or "가" <= ch <= "힣" or "ㄱ" <= ch <= "ㅣ" or ch in "-_") for ch in wake):
            out.append(("wake_phrase", "호출어에는 한글·영문·숫자만 넣을 수 있어요(예: 루나야)."))

        tone = _clean_text(self.persona_tone).lower()
        if tone not in PERSONA_TONES:
            out.append(("persona_tone", "분위기는 default / friendly / night 중 하나여야 합니다."))

        prompt = _clean_text(self.persona_prompt)
        if len(prompt) > MAX_PERSONA_LEN:
            out.append(("persona_prompt", f"성격 설명은 {MAX_PERSONA_LEN}자 이하여야 합니다."))

        lang = _clean_text(self.language).lower()
        if lang not in SUPPORTED_LANGUAGES:
            out.append(("language", "v1.14.0은 한국어(ko)만 지원합니다."))

        # 2) 외형
        avatar = _clean_text(self.avatar_image_path)
        if avatar:
            avatar_p = Path(avatar)
            if avatar_p.suffix.lower() not in AVATAR_EXTENSIONS:
                out.append(("avatar_image_path", "초상 이미지는 PNG 또는 JPG(.png/.jpg/.jpeg)만 지원합니다."))
            elif not avatar_p.exists() or not avatar_p.is_file():
                out.append(("avatar_image_path", "선택한 초상 이미지 파일을 찾을 수 없습니다."))
            elif avatar_p.is_symlink():
                out.append(("avatar_image_path", "심볼릭 링크 초상 파일은 사용할 수 없습니다."))
            else:
                try:
                    if avatar_p.stat().st_size > MAX_AVATAR_BYTES:
                        out.append(("avatar_image_path", "초상 이미지는 20MB 이하여야 합니다."))
                    elif avatar_p.stat().st_size <= 0:
                        out.append(("avatar_image_path", "초상 이미지 파일이 비어 있습니다."))
                except OSError:
                    out.append(("avatar_image_path", "초상 이미지 파일을 읽을 수 없습니다."))

        theme = _clean_text(self.hud_theme).lower()
        if theme not in HUD_THEMES:
            out.append(("hud_theme", "HUD 테마는 najeon_dark / midnight_cyan / warm_hanji 중 하나여야 합니다."))

        anchor = _clean_text(self.widget_anchor).lower()
        if anchor not in WIDGET_ANCHORS:
            out.append(("widget_anchor", "위젯 위치는 top_center / bottom_right 중 하나여야 합니다."))

        # 3) 목소리
        tts = _clean_text(self.tts_mode).lower()
        if tts not in TTS_MODES:
            out.append(("tts_mode", "목소리 모드는 edge_tts / gpt_sovits 중 하나여야 합니다."))
        elif tts == "gpt_sovits":
            for field_name, label in (
                ("sovits_pth_path", "SoVITS 가중치(.pth)"),
                ("gpt_ckpt_path", "GPT 가중치(.ckpt)"),
                ("ref_wav_path", "참조 음성(.wav)"),
            ):
                raw = _clean_text(getattr(self, field_name))
                exts = VOICE_EXTENSIONS[field_name]
                if not raw:
                    out.append((field_name, f"GPT-SoVITS 모드에는 {label} 파일이 필요합니다."))
                    continue
                p = Path(raw)
                if p.suffix.lower() not in exts:
                    out.append((field_name, f"{label} 파일 확장자가 올바르지 않습니다({', '.join(exts)})."))
                elif not p.exists() or not p.is_file():
                    out.append((field_name, f"{label} 파일을 찾을 수 없습니다."))
                elif p.is_symlink():
                    out.append((field_name, f"{label} 파일은 심볼릭 링크일 수 없습니다."))
                else:
                    try:
                        size = p.stat().st_size
                        if size <= 0:
                            out.append((field_name, f"{label} 파일이 비어 있습니다."))
                        elif size > MAX_WEIGHT_BYTES:
                            out.append((field_name, f"{label} 파일이 너무 큽니다(1GB 이하)."))
                    except OSError:
                        out.append((field_name, f"{label} 파일을 읽을 수 없습니다."))

        # 4) 기능 스위치
        if _clean_text(self.ollama_model) not in OLLAMA_MODELS:
            out.append(("ollama_model", "Ollama 모델은 qwen2.5:7b 또는 qwen2.5:14b-instruct-q4_K_M 중 하나여야 합니다."))

        backend = _clean_text(self.browser_backend).lower()
        if backend not in BROWSER_BACKENDS:
            out.append(("browser_backend", "브라우저 백엔드는 auto / obscura / playwright / stdlib 중 하나여야 합니다."))

        for field_name, label in (
            ("discord_proxy_enabled", "디코 대리 모드"),
            ("concise_mode", "간결 답변 모드"),
            ("pilot_enabled", "파일럿"),
            ("allow_remote_mailbox", "원격 우체통 허용"),
        ):
            if not isinstance(getattr(self, field_name), bool):
                out.append((field_name, f"{label} 값은 true/false여야 합니다."))
        return out

    def validate(self) -> list[str]:
        """모든 검증 오류를 한국어 메시지 목록으로 돌려준다(오류 없으면 빈 목록)."""
        return [msg for _field, msg in self._field_errors()]

    def validate_step(self, step: int) -> list[str]:
        """특정 단계(1~5, 5는 전체)의 검증 오류만 돌려준다."""
        try:
            step_no = int(step)
        except (TypeError, ValueError):
            step_no = 5
        if step_no not in (1, 2, 3, 4):
            return self.validate()
        field_steps = self.FIELD_STEPS
        return [msg for field_name, msg in self._field_errors() if field_steps.get(field_name) == step_no]

    def first_error_step(self) -> int:
        """첫 번째 오류가 속한 단계(1~4), 오류가 없으면 5."""
        field_steps = self.FIELD_STEPS
        for field_name, _msg in self._field_errors():
            step = field_steps.get(field_name)
            if step:
                return step
        return 5

    def ensure_valid(self) -> None:
        errs = self.validate()
        if errs:
            raise BlueprintValidationError(errs)

    @property
    def slug(self) -> str:
        return safe_slug(self.agent_name)


# ---------------------------------------------------------------------------
# 패키지 파일 렌더링
# ---------------------------------------------------------------------------


def _default_template_path(template_dir: str | Path | None = None) -> Path:
    candidates: list[Path] = []
    if template_dir:
        td = Path(template_dir)
        candidates += [td / "config" / "agent.example.json", td / "agent.example.json", td]
    pkg_root = Path(__file__).resolve().parent.parent
    candidates.append(pkg_root / "config" / "agent.example.json")
    for c in candidates:
        if c.is_file():
            return c
    raise BlueprintValidationError("agent.example.json 템플릿을 찾을 수 없습니다.")


def _load_template(template_dir: str | Path | None = None) -> dict[str, Any]:
    path = _default_template_path(template_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise BlueprintValidationError(f"설정 템플릿을 읽지 못했습니다: {exc}") from exc
    if not isinstance(data, dict):
        raise BlueprintValidationError("설정 템플릿 최상위가 객체가 아닙니다.")
    return copy.deepcopy(data)


def render_persona_dict(bp: AgentBlueprint, slug: str) -> dict[str, Any]:
    """생성된 에이전트의 페르소나 파일 내용(dict)."""
    name = _clean_text(bp.agent_name)
    prompt = _clean_text(bp.persona_prompt)
    style = prompt or (
        f"{name}는 사용자의 PC에서 함께 일하는 개인 AI 비서입니다. "
        "차분하고 친근한 존댓말로 핵심부터 간결하게 답하고, 모르는 것은 솔직하게 말합니다."
    )
    return {
        "source_document": f"aki-agent Agent Factory v{FACTORY_VERSION}",
        "confirmed_only": True,
        "agent_mode": "headless_local_assistant",
        "identity": {
            "name_ko": name,
            "name_en": slug,
            "role": "개인 AI 비서",
            "one_line_identity": prompt or f"{name}만의 개성으로 함께 일하는 개인 비서",
        },
        "response_style_default": style,
        "tone_guide_v0_3": [
            "확인된 사실과 제안을 구분하고, 모르는 것은 솔직하게 말한다",
            "외부 변경(업로드·댓글·파일 덮어쓰기/삭제·명령 실행)은 승인 게이트를 거친다",
        ],
        "system_prompt_notes": [
            f"Agent Factory v{FACTORY_VERSION}로 생성된 페르소나입니다. 이름 '{name}', 호출어 '{_clean_text(bp.wake_phrase)}'.",
        ],
        "user_display_name": "",
        "persona_tone": _clean_text(bp.persona_tone).lower() or "default",
        "factory_version": FACTORY_VERSION,
    }


def render_agent_config(bp: AgentBlueprint, slug: str, template: dict[str, Any] | None = None) -> dict[str, Any]:
    """템플릿(agent.example.json)을 기초로 블루프린트를 반영한 config/agent.json 내용."""
    cfg = copy.deepcopy(template) if template is not None else _load_template()
    wake = _clean_text(bp.wake_phrase)
    tone = _clean_text(bp.persona_tone).lower()
    theme = _clean_text(bp.hud_theme).lower() if _clean_text(bp.hud_theme).lower() in HUD_THEMES else "najeon_dark"
    anchor = _clean_text(bp.widget_anchor).lower() if _clean_text(bp.widget_anchor).lower() in WIDGET_ANCHORS else "top_center"
    tts = _clean_text(bp.tts_mode).lower()
    model = _clean_text(bp.ollama_model)
    backend = _clean_text(bp.browser_backend).lower()
    persona_rel = f"config/persona.{slug}.json"

    cfg["agent_name"] = _clean_text(bp.agent_name)
    cfg["version"] = FACTORY_VERSION
    cfg["persona_tone"] = tone
    paths = cfg.setdefault("paths", {})
    if isinstance(paths, dict):
        paths["persona_file"] = persona_rel

    # 호출어: 정확히 입력한 호출어(+ 소문자 변형)만 사용한다
    wake_cfg = cfg.setdefault("wake_word", {})
    if isinstance(wake_cfg, dict):
        phrases = [wake]
        if wake.lower() != wake:
            phrases.append(wake.lower())
        wake_cfg["phrases"] = phrases
        wake_cfg["language"] = "ko-KR"
        wake_cfg["enabled"] = True

    # 두뇌 모델·간결 모드
    brain = cfg.setdefault("brain", {})
    if isinstance(brain, dict):
        brain["ollama_model"] = model
        brain["concise_mode"] = bool(bp.concise_mode)

    # 목소리
    voice = cfg.setdefault("voice", {})
    if isinstance(voice, dict):
        voice["enabled"] = True
        if tts == "gpt_sovits":
            voice["provider"] = "gpt_sovits"
            gs = voice.setdefault("gpt_sovits", {})
            if isinstance(gs, dict):
                gs["enabled"] = True
                gs["ref_audio_path"] = f"assets/voice/{Path(_clean_text(bp.ref_wav_path)).name}"
                gs["sovits_weights_path"] = f"assets/voice/{Path(_clean_text(bp.sovits_pth_path)).name}"
                gs["gpt_weights_path"] = f"assets/voice/{Path(_clean_text(bp.gpt_ckpt_path)).name}"
                gs["fallback_to_edge_tts"] = True
        else:
            voice["provider"] = "edge_tts"
            gs = voice.get("gpt_sovits")
            if isinstance(gs, dict):
                gs["enabled"] = False
                gs["ref_audio_path"] = ""
                gs["sovits_weights_path"] = ""
                gs["gpt_weights_path"] = ""
                gs["fallback_to_edge_tts"] = True

    # HUD · 외형 · 위젯 위치
    hud = cfg.setdefault("hud", {})
    if isinstance(hud, dict):
        hud["avatar_path"] = f"assets/{AVATAR_FILENAME}"
        hud["widget_anchor"] = anchor
        hud["theme"] = theme
        hud["mini_widget_enabled"] = True
        hud["always_on_top"] = True
        hud["click_through"] = False
        hud["widget_x"] = None
        hud["widget_y"] = None
        hud["position_version"] = 2

    # 기능 스위치
    tools = cfg.setdefault("tools", {})
    if isinstance(tools, dict):
        tools["browser_backend"] = backend

    pilot = cfg.setdefault("pilot", {})
    if isinstance(pilot, dict):
        pilot["enabled"] = bool(bp.pilot_enabled)

    dp = cfg.setdefault("discord_proxy", {})
    if isinstance(dp, dict):
        dp["enabled"] = bool(bp.discord_proxy_enabled)
        dp["wake_word"] = wake[:40]
        dp["llm_model"] = model[:120]
        if not str(dp.get("tts_profile") or "").strip():
            dp["tts_profile"] = "v3"

    rj = cfg.setdefault("remote_jobs", {})
    if isinstance(rj, dict):
        rj["enabled"] = bool(bp.allow_remote_mailbox)

    # 업데이터는 이 에이전트 패키지에 자동 적용하지 않는다(다른 PC 설정 덮어쓰기 방지).
    upd = cfg.get("updater")
    if isinstance(upd, dict):
        upd["auto_apply"] = False

    # Agent Factory 메타 정보(참고용 — 알 수 없는 최상위 키는 기존 검증이 무시한다)
    cfg["agent_factory"] = {
        "factory_version": FACTORY_VERSION,
        "slug": slug,
        "agent_name": _clean_text(bp.agent_name),
        "wake_phrase": wake,
        "persona_tone": tone,
        "persona_prompt": _clean_text(bp.persona_prompt),
        "language": "ko",
        "hud_theme": theme,
        "widget_anchor": anchor,
        "tts_mode": tts,
        "ollama_model": model,
        "browser_backend": backend,
        "discord_proxy_enabled": bool(bp.discord_proxy_enabled),
        "concise_mode": bool(bp.concise_mode),
        "pilot_enabled": bool(bp.pilot_enabled),
        "allow_remote_mailbox": bool(bp.allow_remote_mailbox),
        "avatar_source": "custom" if _clean_text(bp.avatar_image_path) else "monogram",
    }
    return cfg


def _render_readme_start(bp: AgentBlueprint, slug: str) -> str:
    name = _clean_text(bp.agent_name)
    wake = _clean_text(bp.wake_phrase)
    tts = _clean_text(bp.tts_mode).lower()
    if tts == "gpt_sovits":
        voice_line = (
            "목소리: GPT-SoVITS — `assets/voice/`에 복사한 `.pth`·`.ckpt`·`.wav` 가중치를 씁니다. "
            "로컬 GPT-SoVITS 서버가 필요하고, 목소리 자동 학습은 포함되지 않아요."
        )
    else:
        voice_line = "목소리: 기본 TTS(edge-tts) — 추가 가중치·GPU 없이 바로 말해요."
    discord_line = "디코 대리 모드는 켜져 있어요(VB-Cable 가상 마이크 필요)." if bp.discord_proxy_enabled else "디코 대리 모드는 꺼져 있어요(기본 OFF)."
    theme_label = HUD_THEMES.get(_clean_text(bp.hud_theme).lower(), HUD_THEMES["najeon_dark"])["label_ko"]
    anchor_label = WIDGET_ANCHOR_LABELS_KO.get(_clean_text(bp.widget_anchor).lower(), WIDGET_ANCHOR_LABELS_KO["top_center"])
    return (
        f"# {name} — 시작하기\n"
        f"\n"
        f"aki-agent v{FACTORY_VERSION} Agent Factory({slug})로 만든 에이전트 패키지예요.\n"
        f"\n"
        f"## 3줄 실행 안내\n"
        f"1. aki-agent-{FACTORY_VERSION}.zip을 풀고, 이 폴더의 `run_agent.bat \"<aki-agent 폴더 경로>\"`를 더블클릭하세요.\n"
        f"   (전체 경로를 모르면 이 폴더의 `config`와 `assets` 폴더를 aki-agent 폴더에 직접 복사해도 돼요.)\n"
        f"2. aki-agent가 켜지면 트레이 아이콘의 `📊 HUD 상태창` 또는 `🧩 새 에이전트 만들기 (Factory)`를 눌러요.\n"
        f"3. `{wake}` 하고 불러 보세요. 분위기: {PERSONA_TONE_LABELS_KO.get(_clean_text(bp.persona_tone).lower(), '기본 비서')} · "
        f"HUD 테마: {theme_label} · 위젯 위치: {anchor_label}.\n"
        f"\n"
        f"## 이 패키지에 들어 있는 것\n"
        f"- `config/agent.json` — 이 에이전트 설정(이름·호출어·모델·목소리·HUD 테마)\n"
        f"- `config/persona.{slug}.json` — 이름·성격 한 줄을 반영한 페르소나\n"
        f"- `assets/{AVATAR_FILENAME}` — 초상(256×256 RGBA) 또는 모노그램 폴백\n"
        f"- `assets/voice/` — GPT-SoVITS 가중치(선택한 경우에만)\n"
        f"- `manifest.json` — 생성 시각·버전·파일 SHA-256 목록\n"
        f"\n"
        f"## 목소리 · 선택 부품 안내\n"
        f"- {voice_line}\n"
        f"- {discord_line}\n"
        f"- **VB-Cable**(선택): 디코 대리 모드로 디스코드에 말을 보내려면 VB-Audio Virtual Cable을 설치하세요.\n"
        f"- **Obscura**(선택): 초경량 브라우저 백엔드. 73MB 바이너리는 aki-agent zip에 들어 있지 않아요. "
        f"필요하면 aki-agent 폴더에서 `aki-agent install-obscura`로 직접(수동) 설치하세요.\n"
        f"\n"
        f"## 솔직한 한계\n"
        f"- 목소리 자동 학습은 포함되지 않습니다(이미 학습된 GPT-SoVITS 가중치 3개를 복사만 함).\n"
        f"- 뮤즈 v0.4 파츠 팩 자동 호환은 추후 지원입니다.\n"
        f"- 성인/NSFW 모드나 숨은 성인 토글은 없습니다.\n"
    )


def _render_run_bat(bp: AgentBlueprint, slug: str) -> str:
    safe_name = sanitize_bat_text(_clean_text(bp.agent_name))
    persona_rel = f"config\\persona.{slug}.json"
    lines = [
        "@echo off",
        "setlocal EnableExtensions",
        "chcp 65001 >nul",
        "set \"PYTHONUTF8=1\"",
        "set \"PYTHONIOENCODING=utf-8\"",
        f"rem aki-agent v{FACTORY_VERSION} Agent Factory - {safe_name} ({slug})",
        "rem 1) run_agent.bat \"C:\\aki-agent 폴더\" 처럼 aki-agent 폴더를 인자로 주면 설정을 복사한 뒤 실행합니다.",
        "rem 2) 이 파일이 aki-agent 폴더 안에 있으면 그 폴더로 바로 실행합니다.",
        "cd /d \"%~dp0\"",
        "set \"PKG_DIR=%~dp0\"",
        "set \"TARGET=\"",
        "if not \"%~1\"==\"\" set \"TARGET=%~1\"",
        "if \"%TARGET%\"==\"\" if exist \"%PKG_DIR%aki_agent\\__init__.py\" set \"TARGET=%PKG_DIR%\"",
        "if \"%TARGET%\"==\"\" if exist \"%PKG_DIR%..\\aki-agent\\aki_agent\\__init__.py\" set \"TARGET=%PKG_DIR%..\\aki-agent\"",
        "if \"%TARGET%\"==\"\" (",
        "  echo [안내] aki-agent 폴더를 찾지 못했어요. run_agent.bat \"C:\\경로\\aki-agent\" 처럼 폴더를 인자로 주세요.",
        "  echo [안내] 또는 이 폴더의 config 폴더와 assets 폴더를 aki-agent 폴더에 직접 복사해도 됩니다.",
        "  pause",
        "  exit /b 1",
        ")",
        "if \"%TARGET:~-1%\"==\"\\\" set \"TARGET=%TARGET:~0,-1%\"",
        "if not exist \"%TARGET%\\aki_agent\\__init__.py\" (",
        "  echo [오류] aki-agent 폴더가 아니에요: %TARGET%",
        "  pause",
        "  exit /b 1",
        ")",
        "if not exist \"%TARGET%\\config\" mkdir \"%TARGET%\\config\"",
        "if exist \"%TARGET%\\config\\agent.json\" if not exist \"%TARGET%\\config\\agent.json.bak\" copy /y \"%TARGET%\\config\\agent.json\" \"%TARGET%\\config\\agent.json.bak\" >nul",
        "copy /y \"%PKG_DIR%config\\agent.json\" \"%TARGET%\\config\\agent.json\" >nul",
        f"if exist \"%PKG_DIR%{persona_rel}\" copy /y \"%PKG_DIR%{persona_rel}\" \"%TARGET%\\{persona_rel}\" >nul",
        "if not exist \"%TARGET%\\assets\" mkdir \"%TARGET%\\assets\"",
        f"copy /y \"%PKG_DIR%assets\\{AVATAR_FILENAME}\" \"%TARGET%\\assets\\{AVATAR_FILENAME}\" >nul",
        "if exist \"%PKG_DIR%assets\\voice\" (",
        "  if not exist \"%TARGET%\\assets\\voice\" mkdir \"%TARGET%\\assets\\voice\"",
        "  copy /y \"%PKG_DIR%assets\\voice\\*\" \"%TARGET%\\assets\\voice\\\" >nul",
        ")",
        "if exist \"%TARGET%\\dist\\AkiAgent.exe\" (",
        "  start \"\" \"%TARGET%\\dist\\AkiAgent.exe\"",
        "  exit /b 0",
        ")",
        "if exist \"%TARGET%\\.venv\\Scripts\\pythonw.exe\" (",
        "  start \"\" \"%TARGET%\\.venv\\Scripts\\pythonw.exe\" \"%TARGET%\\run_tray.py\"",
        "  exit /b 0",
        ")",
        "echo [안내] AkiAgent.exe 또는 .venv를 찾지 못했어요. aki-agent 폴더에서 run.bat을 먼저 실행해 주세요.",
        "pause",
        "exit /b 1",
    ]
    return "\r\n".join(lines) + "\r\n"


# ---------------------------------------------------------------------------
# 패키지 빌드
# ---------------------------------------------------------------------------


def _allocate_unique_target(output_dir: Path, base_slug: str) -> tuple[str, Path, Path]:
    """같은 이름의 폴더/zip이 있으면 `-2`, `-3`을 붙여 중복 덮어쓰기를 막는다."""
    for i in range(1, 1000):
        slug = base_slug if i == 1 else f"{base_slug}-{i}"
        pkg_dir = output_dir / slug
        zip_path = output_dir / f"{slug}.zip"
        if not pkg_dir.exists() and not zip_path.exists():
            return slug, pkg_dir, zip_path
    raise BlueprintValidationError("같은 이름의 패키지가 너무 많습니다. 출력 폴더를 정리해 주세요.")


def _assert_within(path: Path, root: Path) -> None:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise BlueprintValidationError(f"경로가 패키지 폴더 밖으로 벗어났습니다: {path}") from exc


def _write_text_utf8(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _copy_file_checked(src: Path, dest: Path, *, max_bytes: int | None = None) -> int:
    """심볼릭 링크를 거부하고 원본을 복사한다(대상은 항상 패키지 안)."""
    if src.is_symlink():
        raise BlueprintValidationError(f"심볼릭 링크 파일은 패키지에 넣을 수 없습니다: {src.name}")
    if not src.exists() or not src.is_file():
        raise BlueprintValidationError(f"복사할 파일을 찾을 수 없습니다: {src.name}")
    size = src.stat().st_size
    if size <= 0:
        raise BlueprintValidationError(f"빈 파일은 복사할 수 없습니다: {src.name}")
    if max_bytes is not None and size > max_bytes:
        raise BlueprintValidationError(f"파일이 너무 큽니다: {src.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as rf, dest.open("wb") as wf:
        for chunk in iter(lambda: rf.read(1024 * 1024), b""):
            wf.write(chunk)
    return size


def _collect_package_files(pkg_dir: Path) -> list[tuple[str, Path]]:
    """패키지 폴더 안의 모든 일반 파일을 (상대 POSIX 경로, 절대경로)로 돌려준다.

    - 심볼릭 링크가 하나라도 있으면 거부한다.
    - 모든 상대 경로는 `_safe_relpath`를 통과해야 한다(경로 탈출 불가).
    """
    out: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(pkg_dir, followlinks=False):
        base = Path(dirpath)
        for d in list(dirnames):
            dp = base / d
            if dp.is_symlink():
                raise BlueprintValidationError(f"패키지 안에 심볼릭 링크 폴더가 있습니다: {dp.name}")
        for f in filenames:
            fp = base / f
            if fp.is_symlink():
                raise BlueprintValidationError(f"패키지 안에 심볼릭 링크 파일이 있습니다: {f}")
            rel = _safe_relpath(fp.relative_to(pkg_dir).as_posix())
            _assert_within(fp, pkg_dir)
            out.append((rel, fp))
    out.sort(key=lambda item: item[0])
    return out


def _remote_blueprint_summary(bp: AgentBlueprint) -> dict[str, Any]:
    """v1.19.0: Agent Factory 블루프린트 →「PC 리모컨」 UI 주입용 매니페스트 요약.

    생성된 에이전트 패키지의 `manifest.json["remote_blueprint"]`에 들어가며, 같은 리모컨 UI의
    에이전트 탭 이름·초상·강조색이 이 값으로 자동으로 바뀐다(표시 전용 · 실행 권한 없음).
    """
    try:
        from aki_agent.remote_blueprint import blueprint_from_agent

        tokens = theme_tokens(_clean_text(bp.hud_theme))
        rb = blueprint_from_agent(
            agent_name=_clean_text(bp.agent_name),
            accent=tokens.get("accent"),
            accent2=tokens.get("accent2"),
            blueprint_id=f"factory-{safe_slug(_clean_text(bp.agent_name))}",
        )
        return rb.manifest(source="agent-factory")
    except Exception:  # noqa: BLE001 - 요약 실패가 패키지 생성을 막지 않는다
        return {}


def _build_manifest(
    bp: AgentBlueprint,
    slug: str,
    pkg_dir: Path,
    files: list[dict[str, Any]],
    *,
    created_at: str,
) -> dict[str, Any]:
    return {
        "factory_version": FACTORY_VERSION,
        "created_at": created_at,
        "agent_name": _clean_text(bp.agent_name),
        "slug": slug,
        "blueprint": bp.summary_dict(),
        "hud_theme": theme_tokens(_clean_text(bp.hud_theme)),
        "remote_blueprint": _remote_blueprint_summary(bp),
        "files": files,
        "file_count": len(files),
        "total_bytes": sum(int(f["size"]) for f in files),
    }


def _create_zip(pkg_dir: Path, slug: str, zip_path: Path, files: list[tuple[str, Path]]) -> tuple[str, int]:
    """패키지를 `{slug}/...` 구조로 압축한다(경로 탈출·중복 엔트리 거부)."""
    tmp_zip = zip_path.with_name(zip_path.name + ".tmp")
    if tmp_zip.exists():
        tmp_zip.unlink()
    seen: set[str] = set()
    prefix = f"{slug}/"
    entries: list[tuple[str, Path]] = [(rel, fp) for rel, fp in files if rel != "manifest.json"]
    manifest_path = pkg_dir / "manifest.json"
    if manifest_path.is_file():
        entries.append(("manifest.json", manifest_path))
    entries.sort(key=lambda item: item[0])
    _assert_within(pkg_dir, pkg_dir)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel, fp in entries:
                safe_rel = _safe_relpath(rel)
                arc = prefix + safe_rel
                if arc in seen:
                    raise BlueprintValidationError(f"zip에 중복 엔트리가 있습니다: {arc}")
                if fp.is_symlink():
                    raise BlueprintValidationError(f"심볼릭 링크는 zip에 넣을 수 없습니다: {rel}")
                _assert_within(fp, pkg_dir)
                seen.add(arc)
                zf.write(fp, arc)
        # 압축 후 엔트리 재검증(경로 탈출 0건)
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            names = zf.namelist()
            for name in names:
                norm = name.replace("\\", "/")
                if not norm.startswith(prefix):
                    raise BlueprintValidationError(f"zip 엔트리가 패키지 폴더 밖에 있습니다: {name}")
                rel_part = norm[len(prefix) :]
                _safe_relpath(rel_part)
        os.replace(tmp_zip, zip_path)
    finally:
        if tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass
    return _sha256_file(zip_path), zip_path.stat().st_size


def build_agent_package(
    blueprint: AgentBlueprint,
    output_dir: str | Path,
    *,
    template_dir: str | Path | None = None,
    create_zip: bool = True,
) -> dict[str, Any]:
    """`AgentBlueprint`로 실행 가능한 에이전트 패키지 1개를 만든다.

    반환값(dict): ok, slug, package_dir, manifest_path, manifest_sha256, files, zip_path,
    zip_sha256, zip_bytes, blueprint, config_path, persona_path, avatar_path.
    """
    if not isinstance(blueprint, AgentBlueprint):
        raise BlueprintValidationError("AgentBlueprint 객체가 필요합니다.")
    blueprint.ensure_valid()
    slug_base = safe_slug(blueprint.agent_name)
    out_root = Path(output_dir).expanduser()
    out_root.mkdir(parents=True, exist_ok=True)
    out_root = out_root.resolve()

    template = _load_template(template_dir)
    slug, pkg_dir, zip_path = _allocate_unique_target(out_root, slug_base)
    _assert_within(pkg_dir, out_root)
    pkg_dir.mkdir(parents=True, exist_ok=False)

    try:
        # 1) config/agent.json + config/persona.{slug}.json
        cfg_dir = pkg_dir / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        agent_cfg = render_agent_config(blueprint, slug, template)
        agent_cfg_path = cfg_dir / "agent.json"
        _write_text_utf8(agent_cfg_path, json.dumps(agent_cfg, ensure_ascii=False, indent=2) + "\n")

        persona = render_persona_dict(blueprint, slug)
        persona_path = cfg_dir / f"persona.{slug}.json"
        _write_text_utf8(persona_path, json.dumps(persona, ensure_ascii=False, indent=2) + "\n")

        # 2) assets/aki_mini_avatar.png — 고른 초상 크롭 복사 또는 모노그램 폴백
        assets_dir = pkg_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        avatar_dest = assets_dir / AVATAR_FILENAME
        avatar_src_text = _clean_text(blueprint.avatar_image_path)
        if avatar_src_text:
            rgba = load_avatar_rgba(avatar_src_text, AVATAR_SIZE)
            avatar_source = "custom"
        else:
            rgba = make_monogram_rgba(blueprint.agent_name, blueprint.hud_theme, AVATAR_SIZE)
            avatar_source = "monogram"
        avatar_dest.write_bytes(encode_png_rgba(AVATAR_SIZE, AVATAR_SIZE, rgba))

        # 3) assets/voice/ — GPT-SoVITS 가중치 3개 복사
        voice_files: list[str] = []
        if _clean_text(blueprint.tts_mode).lower() == "gpt_sovits":
            voice_dir = assets_dir / "voice"
            voice_dir.mkdir(parents=True, exist_ok=True)
            used_names: set[str] = set()
            for field_name in ("sovits_pth_path", "gpt_ckpt_path", "ref_wav_path"):
                src = Path(_clean_text(getattr(blueprint, field_name)))
                dest_name = safe_slug(src.stem) + src.suffix.lower()
                if dest_name.lower() in used_names:
                    dest_name = f"{safe_slug(src.stem)}-{len(used_names) + 1}{src.suffix.lower()}"
                used_names.add(dest_name.lower())
                _copy_file_checked(src, voice_dir / dest_name, max_bytes=MAX_WEIGHT_BYTES)
                voice_files.append(f"assets/voice/{dest_name}")

        # 4) README_START.md · run_agent.bat
        _write_text_utf8(pkg_dir / "README_START.md", _render_readme_start(blueprint, slug))
        bat_text = _render_run_bat(blueprint, slug)
        (pkg_dir / "run_agent.bat").write_bytes(bat_text.encode("utf-8"))

        # 5) manifest.json — 파일 SHA-256 목록
        entries = [(rel, fp) for rel, fp in _collect_package_files(pkg_dir) if rel != "manifest.json"]
        file_hashes: list[dict[str, Any]] = []
        for rel, fp in entries:
            file_hashes.append({"path": rel, "size": int(fp.stat().st_size), "sha256": _sha256_file(fp)})
        created_at = datetime.now().astimezone().isoformat(timespec="seconds")
        manifest = _build_manifest(blueprint, slug, pkg_dir, file_hashes, created_at=created_at)
        manifest_path = pkg_dir / "manifest.json"
        _write_text_utf8(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

        result: dict[str, Any] = {
            "ok": True,
            "factory_version": FACTORY_VERSION,
            "slug": slug,
            "agent_name": _clean_text(blueprint.agent_name),
            "package_dir": str(pkg_dir),
            "config_path": str(agent_cfg_path),
            "persona_path": str(persona_path),
            "avatar_path": str(avatar_dest),
            "avatar_source": avatar_source,
            "voice_files": voice_files,
            "manifest_path": str(manifest_path),
            "manifest_sha256": _sha256_file(manifest_path),
            "files": [dict(item) for item in file_hashes] + [
                {
                    "path": "manifest.json",
                    "size": int(manifest_path.stat().st_size),
                    "sha256": _sha256_file(manifest_path),
                }
            ],
            "zip_path": "",
            "zip_sha256": "",
            "zip_bytes": 0,
            "blueprint": blueprint.to_dict(),
            "created_at": created_at,
        }

        # 6) 선택: zip 자동 압축
        if create_zip:
            pkg_files = _collect_package_files(pkg_dir)
            zip_sha, zip_bytes = _create_zip(pkg_dir, slug, zip_path, pkg_files)
            result["zip_path"] = str(zip_path)
            result["zip_sha256"] = zip_sha
            result["zip_bytes"] = int(zip_bytes)
        return result
    except Exception:
        # 실패한 반쪽 패키지는 남기지 않는다(단, 이미 있던 다른 패키지는 건드리지 않음).
        try:
            for p in sorted(pkg_dir.rglob("*"), reverse=True):
                if p.is_file() or p.is_symlink():
                    p.unlink()
                elif p.is_dir():
                    p.rmdir()
            if pkg_dir.exists():
                pkg_dir.rmdir()
            if zip_path.exists():
                zip_path.unlink()
        except OSError:
            pass
        raise


def blueprint_summary_rows(bp: AgentBlueprint) -> list[tuple[str, str]]:
    """5단계 최종 요약 카드에 표시할 (항목, 값) 목록(순수 함수)."""
    name = _clean_text(bp.agent_name) or "—"
    wake = _clean_text(bp.wake_phrase) or "—"
    tone = PERSONA_TONE_LABELS_KO.get(_clean_text(bp.persona_tone).lower(), _clean_text(bp.persona_tone) or "—")
    prompt = _clean_text(bp.persona_prompt) or "기본 성격"
    if len(prompt) > 42:
        prompt = prompt[:41] + "…"
    avatar = Path(_clean_text(bp.avatar_image_path)).name if _clean_text(bp.avatar_image_path) else "미선택 · 모노그램 폴백"
    theme_key = _clean_text(bp.hud_theme).lower()
    theme_label = HUD_THEMES.get(theme_key, HUD_THEMES["najeon_dark"])["label_ko"]
    anchor = WIDGET_ANCHOR_LABELS_KO.get(_clean_text(bp.widget_anchor).lower(), WIDGET_ANCHOR_LABELS_KO["top_center"])
    tts = _clean_text(bp.tts_mode).lower()
    if tts == "gpt_sovits":
        tts_label = "GPT-SoVITS · " + " / ".join(
            Path(_clean_text(getattr(bp, f))).name
            for f in ("sovits_pth_path", "gpt_ckpt_path", "ref_wav_path")
            if _clean_text(getattr(bp, f))
        )
    else:
        tts_label = "기본 TTS (edge-tts · 무료, 바로 사용)"
    model = _clean_text(bp.ollama_model) or "—"
    backend = _clean_text(bp.browser_backend).lower() or "auto"
    discord = "ON (VB-Cable 필요)" if bp.discord_proxy_enabled else "OFF (안전 기본값)"
    concise = "ON" if bp.concise_mode else "OFF"
    pilot = "ON" if bp.pilot_enabled else "OFF"
    slug = safe_slug(name) if name != "—" else "—"
    return [
        ("에이전트 이름", f"{name}  (폴더: {slug})"),
        ("호출어", wake),
        ("분위기", tone),
        ("성격 한 줄", prompt),
        ("초상", avatar),
        ("HUD 테마", theme_label),
        ("위젯 위치", anchor),
        ("목소리", tts_label),
        ("Ollama 모델", model),
        ("브라우저", backend),
        ("디코 대리 모드", discord),
        ("간결 답변 모드", concise),
        ("파일럿", pilot),
        ("원격 우체통", "허용" if bp.allow_remote_mailbox else "허용 안 함"),
    ]
