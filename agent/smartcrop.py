"""Fit a photo / video into a box without cutting off people's faces.

Finds faces, keeps every face (plus room for the hair above and the chin below)
inside the box. If the faces cannot fit while filling the box, the whole picture
is shrunk and placed on a blurred copy of itself instead of being cropped.
"""
import logging
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

log = logging.getLogger("smartcrop")


def _faces(im: Image.Image):
    """[(x0, y0, x1, y1)] in the image's own pixels."""
    try:
        import cv2
    except ImportError:
        return []
    small = im.convert("L")
    scale = min(1.0, 640 / max(small.size))
    if scale < 1:
        small = small.resize((int(small.width * scale), int(small.height * scale)))
    g = cv2.equalizeHist(np.asarray(small))
    d = cv2.data.haarcascades
    found = []
    for name in ("haarcascade_frontalface_alt2.xml", "haarcascade_profileface.xml"):
        casc = cv2.CascadeClassifier(d + name)
        found += [tuple(b) for b in casc.detectMultiScale(g, 1.1, 5, minSize=(30, 30))]
        if "profile" in name:
            w = g.shape[1]
            found += [(w - x - bw, y, bw, bh) for x, y, bw, bh in casc.detectMultiScale(cv2.flip(g, 1), 1.1, 5, minSize=(30, 30))]
    return [(int(x / scale), int(y / scale), int((x + bw) / scale), int((y + bh) / scale)) for x, y, bw, bh in found]


def _keep_box(faces, iw, ih):
    """Area that must stay visible: all faces + hair above + chin/neck below."""
    x0 = min(f[0] for f in faces)
    y0 = min(f[1] for f in faces)
    x1 = max(f[2] for f in faces)
    y1 = max(f[3] for f in faces)
    fh = max(f[3] - f[1] for f in faces)
    fw = max(f[2] - f[0] for f in faces)
    return (max(0, x0 - 0.25 * fw), max(0, y0 - 0.55 * fh), min(iw, x1 + 0.25 * fw), min(ih, y1 + 0.35 * fh))


def window(iw, ih, faces, tw, th):
    """Crop window (x, y, w, h) in source pixels with the box's aspect ratio,
    or None when the faces cannot all fit (then: shrink + blurred background)."""
    aspect = tw / th
    cw, ch = (iw, iw / aspect) if iw / ih < aspect else (ih * aspect, ih)   # biggest window that fits
    if not faces:
        cx, cy = iw / 2, ih * (0.42 if ih > iw else 0.5)   # portraits: a little above centre
    else:
        kx0, ky0, kx1, ky1 = _keep_box(faces, iw, ih)
        if kx1 - kx0 > cw or ky1 - ky0 > ch:
            return None
        cx, cy = (kx0 + kx1) / 2, (ky0 + ky1) / 2
        # keep the whole keep-box inside after clamping
    x = min(max(0, cx - cw / 2), iw - cw)
    y = min(max(0, cy - ch / 2), ih - ch)
    if faces:
        kx0, ky0, kx1, ky1 = _keep_box(faces, iw, ih)
        x = min(max(x, kx1 - cw), kx0)
        y = min(max(y, ky1 - ch), ky0)
        x = min(max(0, x), iw - cw)
        y = min(max(0, y), ih - ch)
    return int(x), int(y), int(cw), int(ch)


def fit_image(im: Image.Image, tw: int, th: int) -> Image.Image:
    im = ImageOps.exif_transpose(im).convert("RGB")
    faces = _faces(im)
    ratio = (im.width / im.height) / (tw / th)
    win = window(im.width, im.height, faces, tw, th)
    if not faces and not 0.7 <= ratio <= 1.4:
        win = None   # very different shape, no people: show the whole picture (promo text stays readable)
    if win:
        x, y, w, h = win
        return im.crop((x, y, x + w, y + h)).resize((tw, th), Image.LANCZOS)
    # faces too big to crop safely: whole picture on a blurred copy of itself
    bg = ImageOps.fit(im, (tw, th)).filter(ImageFilter.GaussianBlur(24))
    fg = im.copy()
    fg.thumbnail((tw, th), Image.LANCZOS)
    bg.paste(fg, ((tw - fg.width) // 2, (th - fg.height) // 2))
    return bg


def video_filter(src: Path, tw: int, th: int, at: float = 0.5):
    """ffmpeg -vf chain that fits a video into tw x th without cutting faces
    (decided from one frame near `at` seconds)."""
    probe = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", str(src),
                            "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    try:
        from io import BytesIO
        frame = Image.open(BytesIO(probe.stdout)).convert("RGB")
    except Exception:
        return f"scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th}"
    faces = _faces(frame)
    win = window(frame.width, frame.height, faces, tw, th)
    if win:
        x, y, w, h = win
        return f"crop={w}:{h}:{x}:{y},scale={tw}:{th}"
    return (f"split[a][b];[a]scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th},boxblur=20[bg];"
            f"[b]scale={tw}:{th}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
