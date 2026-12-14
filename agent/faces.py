"""Find where the speaker's face is, so the header never covers it.

Samples the main clip every FACE_STEP seconds, detects faces (OpenCV Haar:
frontal + profile both ways) and returns the top edge of the highest face.
Samples with no detection take the nearest known value (the person is usually
still there, just turned away or blurred).
"""
import logging
import subprocess
from pathlib import Path

import numpy as np

from . import config

log = logging.getLogger("faces")
W, H = config.WIDTH, config.HEIGHT
SCALE = 0.4  # detect on a 432x768 copy: fast and good enough


def _cascades():
    import cv2
    d = cv2.data.haarcascades
    return cv2, cv2.CascadeClassifier(d + "haarcascade_frontalface_alt2.xml"), cv2.CascadeClassifier(d + "haarcascade_profileface.xml")


def face_boxes(video: Path, duration: float):
    """[(t, (x0, y0, x1, y1)) in 1080x1920 coords] of the speaker (largest face), gaps filled
    with the nearest detection. Empty list if no face is ever found."""
    try:
        cv2, front, profile = _cascades()
    except Exception as e:
        log.warning("face detection unavailable (%s): header stays on the whole clip", e)
        return []
    step = config.FACE_STEP
    w, h = int(W * SCALE), int(H * SCALE)
    proc = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(video),
                           "-vf", f"fps=1/{step},scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
                          capture_output=True)
    raw = np.frombuffer(proc.stdout, dtype=np.uint8)
    n = len(raw) // (w * h)
    out = []
    min_size = (int(70 * SCALE * 2), int(70 * SCALE * 2))
    for i in range(n):
        g = cv2.equalizeHist(raw[i * w * h:(i + 1) * w * h].reshape(h, w))
        boxes = [tuple(b) for b in front.detectMultiScale(g, 1.1, 4, minSize=min_size)]
        boxes += [tuple(b) for b in profile.detectMultiScale(g, 1.1, 4, minSize=min_size)]
        for (x, y, bw, bh) in profile.detectMultiScale(cv2.flip(g, 1), 1.1, 4, minSize=min_size):
            boxes.append((w - x - bw, y, bw, bh))
        if boxes:
            x, y, bw, bh = max(boxes, key=lambda b: b[2] * b[3])   # the speaker = biggest face
            out.append((round(i * step, 2), (int(x / SCALE), int(y / SCALE), int((x + bw) / SCALE), int((y + bh) / SCALE))))
        else:
            out.append((round(i * step, 2), None))
    known = [(t, b) for t, b in out if b is not None]
    if not known:
        return []
    return [(t, b if b is not None else min(known, key=lambda k: abs(k[0] - t))[1]) for t, b in out]


def face_tops(video: Path, duration: float):
    return [(t, b[1]) for t, b in face_boxes(video, duration)]


def clear_of_face(boxes, rect, start, end, margin=24):
    """True if rect (x0, y0, x1, y1) stays off the face for the whole [start, end]."""
    x0, y0, x1, y1 = rect
    for t, b in boxes:
        if start - config.FACE_STEP <= t <= end + config.FACE_STEP and b:
            if not (x1 + margin < b[0] or b[2] + margin < x0 or y1 + margin < b[1] or b[3] + margin < y0):
                return False
    return True


def header_windows(tops, header_bottom: int, duration: float, inserts=()):
    """Time windows where the header can be shown without covering the face.
    During inserts (B-roll / photos) the face is not on screen, so the header may show."""
    if not tops or header_bottom <= 0:
        return [(0.0, duration)]
    step = config.FACE_STEP
    limit = header_bottom + config.FACE_MARGIN

    def in_insert(t):
        return any(i["at"] - 0.1 <= t <= i["end"] + 0.1 for i in inserts)

    ok = [(t, (y is None or y > limit or in_insert(t))) for t, y in tops]
    windows, start = [], None
    for t, good in ok + [(duration, False)]:
        if good and start is None:
            start = t
        elif not good and start is not None:
            windows.append([start, min(t, duration)])
            start = None
    # bridge short hides, drop very short shows
    merged = []
    for w in windows:
        if merged and w[0] - merged[-1][1] < config.FACE_MIN_HIDE:
            merged[-1][1] = w[1]
        else:
            merged.append(w)
    merged = [(round(a, 2), round(min(b + step * 0.5, duration), 2)) for a, b in merged if b - a >= config.FACE_MIN_SHOW]
    return merged


def text_only_windows(boxes, text_bottom: int, duration: float, full_windows):
    """When the full header (pictures + text) must hide, the text alone may still show at the top:
    it may cross hair/forehead but not reach the eyes (top 30% of the face box)."""
    step = config.FACE_STEP

    def in_full(t):
        return any(a <= t < b for a, b in full_windows)

    def text_ok(b):
        return b is None or text_bottom + 8 <= b[1] + 0.30 * (b[3] - b[1])

    samples = [(t, b) for t, b in boxes] or [(0.0, None)]
    ok = [(t, (not in_full(t)) and text_ok(b)) for t, b in samples]
    out, start = [], None
    for t, good in ok + [(duration, False)]:
        if good and start is None:
            start = t
        elif not good and start is not None:
            out.append([start, min(t, duration)])
            start = None
    out = [(round(a, 2), round(min(b + step * 0.5, duration), 2)) for a, b in out if b - a >= config.FACE_MIN_SHOW]
    # never overlap the full header
    clean = []
    for a, b in out:
        for fa, fb in full_windows:
            if fa < b and a < fb:
                if fa <= a:
                    a = max(a, fb)
                else:
                    b = min(b, fa)
        if b - a >= config.FACE_MIN_SHOW:
            clean.append((a, b))
    return clean


def high_face_share(boxes, limit_y: int) -> float:
    """Share of the clip where the face reaches above limit_y (the full header area)."""
    with_face = [b for _, b in boxes if b]
    if not boxes:
        return 0.0
    return sum(1 for b in with_face if b[1] < limit_y) / len(boxes)

