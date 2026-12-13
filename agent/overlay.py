"""Draw on-screen text as transparent 1080x1920 PNGs (Thai shaping via Pillow/raqm).

hook  : big white headline with black outline, *words* in the accent colour
point : white rounded card with dark text
cta   : coloured pill with white text
Lines are split with "|" (Claude decides the breaks); long lines shrink to fit.
"""
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import config

W, H = config.WIDTH, config.HEIGHT
MAX_W = 940


def _font(name, size):
    return ImageFont.truetype(str(config.FONTS_DIR / name), size)


def _lines(text):
    return [ln.strip() for ln in (text or "").split("|") if ln.strip()]


def _runs(line):
    """'ผิว *ฉ่ำ* ทันที' -> [('ผิว ', False), ('ฉ่ำ', True), (' ทันที', False)]"""
    parts = re.split(r"(\*[^*]+\*)", line)
    return [(p.strip("*"), p.startswith("*")) for p in parts if p]


def _fit(lines, font_name, size, min_size=44):
    while size > min_size:
        f = _font(font_name, size)
        if max(f.getlength("".join(t for t, _ in _runs(ln))) for ln in lines) <= MAX_W:
            return f
        size -= 4
    return _font(font_name, min_size)


def _shadow(layer, radius=10, offset=(0, 6), opacity=140):
    a = layer.getchannel("A").filter(ImageFilter.GaussianBlur(radius))
    a = a.point(lambda v: v * opacity // 255)
    sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    sh.putalpha(a)
    out = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    out.alpha_composite(sh, offset)
    out.alpha_composite(layer)
    return out


def hook(text, out: Path, y=None):
    y = config.HOOK_Y if y is None else y
    lines = _lines(text)
    if not lines:
        return None
    f = _fit(lines, config.FONT_HEADLINE, 104)
    lh = int(f.size * 1.32)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    stroke = max(6, f.size // 10)
    for i, ln in enumerate(lines):
        runs = _runs(ln)
        total = sum(f.getlength(t) for t, _ in runs)
        x = (W - total) / 2
        cy = y + i * lh
        for t, hl in runs:
            d.text((x, cy), t, font=f, fill=config.ACCENT_COLOR if hl else "white",
                   stroke_width=stroke, stroke_fill=(20, 20, 20), anchor="ls")
            x += f.getlength(t)
    _shadow(layer, radius=14, offset=(0, 8), opacity=120).save(out)
    return out


def _card(text, out, y, fill, color, font_name, size, accent=None):
    lines = [ln.replace("*", "") for ln in _lines(text)]
    if not lines:
        return None
    f = _fit(lines, font_name, size, min_size=40)
    lh = int(f.size * 1.38)
    tw = max(f.getlength(ln) for ln in lines)
    pad_x, pad_y = 44, 26
    bw, bh = int(tw + pad_x * 2), int(lh * len(lines) + pad_y * 2 - (lh - f.size * 1.15))
    x0 = (W - bw) // 2
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle((x0, y, x0 + bw, y + bh), radius=min(40, bh // 2), fill=fill)
    if accent:
        d.rounded_rectangle((x0, y, x0 + 14, y + bh), radius=7, fill=accent)
    for i, ln in enumerate(lines):
        d.text((W / 2, y + pad_y + i * lh + f.size * 0.58), ln, font=f, fill=color, anchor="mm")
    _shadow(layer, radius=16, offset=(0, 10), opacity=110).save(out)
    return out


def point(text, out: Path, y=None):
    y = config.POINT_Y if y is None else y
    return _card(text, out, y, fill=(255, 255, 255, 240), color=(28, 28, 32), font_name=config.FONT_BODY,
                 size=66, accent=config.CTA_COLOR)


def cta(text, out: Path, y=None):
    y = config.CTA_Y if y is None else y
    return _card(text, out, y, fill=config.CTA_COLOR, color="white", font_name=config.FONT_HEADLINE, size=72)
