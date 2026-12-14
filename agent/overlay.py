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


# --------------------------------------------- TikTok-shop "header" style --
# Top: 1-2 product pictures side by side, then a big headline, a product/offer
# line and a benefits line — white text with a thick black outline, no box.
# Bottom: captions in the same outline style.

def _outline_line(d, f, text, cy, fill="white"):
    """Draw one centred line; *word* parts use the accent colour."""
    runs = _runs(text)
    total = sum(f.getlength(t) for t, _ in runs)
    x = (W - total) / 2
    stroke = max(5, f.size // 9)
    for t, hl in runs:
        d.text((x, cy), t, font=f, fill=config.ACCENT_COLOR if hl else fill,
               stroke_width=stroke, stroke_fill=(15, 15, 15), anchor="ls")
        x += f.getlength(t)


def _fit_line(text, font_name, size, min_size, max_w=1010):
    clean = "".join(t for t, _ in _runs(text))
    while size > min_size and _font(font_name, size).getlength(clean) > max_w:
        size -= 3
    return _font(font_name, size)


def _rounded(im, radius):
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, im.width - 1, im.height - 1), radius=radius, fill=255)
    im = im.convert("RGBA")
    im.putalpha(mask)
    return im


def _rounded_bottom(im, radius):
    """Pictures touching the top edge: square top corners, rounded bottom."""
    mask = Image.new("L", im.size, 0)
    d = ImageDraw.Draw(mask)
    d.rounded_rectangle((0, -radius, im.width - 1, im.height - 1), radius=radius, fill=255)
    im = im.convert("RGBA")
    im.putalpha(mask)
    return im


def header(headline, subline, benefits, images, out: Path, top=False):
    """images: up to 2 items, each a path (photo) or {"video": path} (slot left empty for a looping video).
    Returns (PNG path, bottom y, video slots [(x, y, w, h, item)]) or (None, 0, [])."""
    if not (headline or subline or benefits or images):
        return None, 0, []
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    y = config.HEADER_TOP
    imgs = [p for p in images or [] if p][:2]
    slots = []
    if imgs:
        # wide rectangles that together fill almost the full width (even sizes: a slot may hold a video)
        gap, side = 16, config.HEADER_SIDE
        ih = config.HEADER_IMG_H // 2 * 2
        iw = ((W - 2 * side - gap) // 2) // 2 * 2
        total = len(imgs) * iw + (len(imgs) - 1) * gap
        x = (W - total) // 2
        for p in imgs:
            if isinstance(p, dict):
                slots.append((x, y, iw, ih, p))
            else:
                try:
                    from .smartcrop import fit_image
                    im = fit_image(Image.open(p), iw, ih)
                    layer.alpha_composite(_rounded(im, 22) if y > 0 else _rounded_bottom(im, 22), (x, y))
                except Exception:
                    pass
            x += iw + gap
        y += ih + 22
    else:
        y = config.HEADER_TOP + 6 if top else config.HOOK_Y - 110
    d = ImageDraw.Draw(layer)
    for text, font_name, size, min_size, lead in (
            (headline, config.FONT_HEADLINE, config.HEADLINE_SIZE, 54, 1.05),
            (subline, config.FONT_HEADLINE, config.SUBLINE_SIZE, 36, 1.25),
            (benefits, config.FONT_BODY, config.BENEFITS_SIZE, 30, 1.3)):
        if not text:
            continue
        f = _fit_line(text, font_name, size, min_size)
        y += int(f.size * lead) if y else f.size
        _outline_line(d, f, text, y)
        y += 10
    _shadow(layer, radius=10, offset=(0, 5), opacity=110).save(out)
    return out, y + 16, slots


def note(text, out: Path, y=None):
    """Small outlined line, e.g. **ตรวจสอบโปรโมชั่นในตะกร้าก่อนกดสั่ง"""
    y = config.CAPTION_Y + 70 if y is None else y
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    f = _font(config.FONT_BODY, config.NOTE_SIZE)
    stroke = max(3, f.size // 9)
    d.text((W / 2, y), text, font=f, fill="white", stroke_width=stroke, stroke_fill=(15, 15, 15), anchor="ms")
    _shadow(layer, radius=8, offset=(0, 4), opacity=100).save(out)
    return out


def caption(text, out: Path, y=None, accent=False):
    """Bottom caption: big white outlined text, no box (CTA can use the accent colour)."""
    lines = _lines(text)
    if not lines:
        return None
    y = config.CAPTION_Y if y is None else y
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    f = _fit(lines, config.FONT_HEADLINE, config.CAPTION_SIZE, min_size=46)
    lh = int(f.size * 1.25)
    for i, ln in enumerate(lines):
        _outline_line(d, f, ln, y + i * lh, fill=config.ACCENT_COLOR if accent else "white")
    _shadow(layer, radius=10, offset=(0, 5), opacity=110).save(out)
    return out
