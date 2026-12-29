#!/usr/bin/env python3
"""아키 리모컨 런처 아이콘 생성기.

입력: <repo>/assets/aki_mini_avatar.png (512x512 RGBA 업스케일 공식 아키 초상, v1.15.1)
출력:
  - mipmap-{mdpi,hdpi,xhdpi,xxhdpi,xxxhdpi}/ic_launcher.png          (다크 네이비 #0A1624 배경 + 원형 초상 여백)
  - mipmap-{...}/ic_launcher_round.png                               (같은 디자인의 원형 런처용)
  - mipmap-{...}/ic_launcher_foreground.png                          (적응형 아이콘 foreground, 투명 배경 + 안전 영역 원형 초상)

사용법: python3 android/tools/generate_icons.py
"""
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "assets" / "aki_mini_avatar.png"
RES = Path(__file__).resolve().parents[1] / "app" / "src" / "main" / "res"

NAVY = (0x0A, 0x16, 0x24, 255)
ACCENT = (0x5C, 0xE1, 0xE6, 255)

LEGACY = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
ADAPTIVE = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}

SS = 4  # supersampling factor


def circular_portrait(avatar: Image.Image, diameter: int, ring_alpha: int, ring_width_ratio: float) -> Image.Image:
    """투명 배경 위에 원형으로 잘라낸 초상 + 나전빛 얇은 링을 그린다."""
    canvas = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    portrait = avatar.resize((diameter, diameter), Image.LANCZOS)
    mask = Image.new("L", (diameter, diameter), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    canvas.paste(portrait, (0, 0), mask)
    ring_w = max(1, int(round(diameter * ring_width_ratio)))
    ring = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    ImageDraw.Draw(ring).ellipse(
        (0, 0, diameter - 1, diameter - 1), outline=(ACCENT[0], ACCENT[1], ACCENT[2], ring_alpha), width=ring_w
    )
    canvas = Image.alpha_composite(canvas, ring)
    # 원 밖은 완전 투명으로 다시 보정
    out_mask = Image.new("L", (diameter, diameter), 0)
    ImageDraw.Draw(out_mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    result = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    result.paste(canvas, (0, 0), out_mask)
    return result


def make_legacy(avatar: Image.Image, size: int, round_mask: bool) -> Image.Image:
    big = size * SS
    bg = Image.new("RGBA", (big, big), NAVY)
    diameter = int(round(big * 0.72))
    portrait = circular_portrait(avatar, diameter, ring_alpha=120, ring_width_ratio=0.030)
    off = (big - diameter) // 2
    bg.alpha_composite(portrait, (off, off))
    if round_mask:
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, big - 1, big - 1), fill=255)
        out = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        out.paste(bg, (0, 0), mask)
        bg = out
    return bg.resize((size, size), Image.LANCZOS)


def make_foreground(avatar: Image.Image, size: int) -> Image.Image:
    big = size * SS
    fg = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    # 적응형 아이콘 안전 영역(108dp 중 66dp) 안에 들어오도록 초상 원형 지름을 60%로 둔다.
    diameter = int(round(big * 0.60))
    portrait = circular_portrait(avatar, diameter, ring_alpha=100, ring_width_ratio=0.020)
    off = (big - diameter) // 2
    fg.alpha_composite(portrait, (off, off))
    return fg.resize((size, size), Image.LANCZOS)


def main() -> None:
    avatar = Image.open(SRC).convert("RGBA")
    for density, size in LEGACY.items():
        d = RES / f"mipmap-{density}"
        d.mkdir(parents=True, exist_ok=True)
        make_legacy(avatar, size, round_mask=False).save(d / "ic_launcher.png", optimize=True)
        make_legacy(avatar, size, round_mask=True).save(d / "ic_launcher_round.png", optimize=True)
        make_foreground(avatar, ADAPTIVE[density]).save(d / "ic_launcher_foreground.png", optimize=True)
        print(f"{d.name}: legacy={size}px adaptive_fg={ADAPTIVE[density]}px")


if __name__ == "__main__":
    main()
