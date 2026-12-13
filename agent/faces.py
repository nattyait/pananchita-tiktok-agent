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


def face_tops(video: Path, duration: float):
    """[(t, top_y_in_1080x1920_or_None)] for t = 0, step, 2*step, ..."""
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
        g = raw[i * w * h:(i + 1) * w * h].reshape(h, w)
        g = cv2.equalizeHist(g)
        boxes = list(front.detectMultiScale(g, 1.1, 4, minSize=min_size))
        boxes += list(profile.detectMultiScale(g, 1.1, 4, minSize=min_size))
        flipped = cv2.flip(g, 1)
        boxes += list(profile.detectMultiScale(flipped, 1.1, 4, minSize=min_size))
        tops = [y for (x, y, bw, bh) in boxes]
        out.append((round(i * step, 2), int(min(tops) / SCALE) if tops else None))
    # fill gaps with the nearest known value
    known = [(t, y) for t, y in out if y is not None]
    if not known:
        return out
    filled = []
    for t, y in out:
        if y is None:
            y = min(known, key=lambda k: abs(k[0] - t))[1]
        filled.append((t, y))
    return filled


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
