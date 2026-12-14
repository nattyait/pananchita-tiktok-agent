"""Probe a source video and cut it into short, reusable-once segments."""
import json
import math
import re
import subprocess
from pathlib import Path

import logging

from . import config

log = logging.getLogger("footage")


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def probe(path: Path):
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]).stdout
    info = json.loads(out)
    duration = float(info["format"].get("duration", 0) or 0)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    has_audio = any(s["codec_type"] == "audio" for s in info["streams"])
    w, h = (int(v["width"]), int(v["height"])) if v else (0, 0)
    rot = 0
    if v:
        rot = int(float(v.get("tags", {}).get("rotate", 0) or 0))
        for sd in v.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = int(float(sd["rotation"]))
    if abs(rot) % 180 == 90:
        w, h = h, w  # displayed orientation
    return {"duration": duration, "width": w, "height": h, "has_audio": has_audio}


def scene_cuts(path: Path):
    """Return timestamps (seconds) where the picture changes a lot."""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-an",
         "-vf", f"scale=320:-2,select='gt(scene,{config.SCENE_THRESHOLD})',showinfo",
         "-f", "null", "-"],
        capture_output=True, text=True,
    )
    return [float(m) for m in re.findall(r"pts_time:([0-9.]+)", proc.stderr)]


def segments_for(duration: float, cuts: list[float], seg_min=None, seg_max=None):
    """Split [0, duration] at scene cuts, then into chunks of SEG_MIN..SEG_MAX seconds."""
    seg_min = config.SEG_MIN if seg_min is None else seg_min
    seg_max = config.SEG_MAX if seg_max is None else seg_max
    trim = 0.3  # skip the shaky first/last moment of each take
    edges = [trim] + [c for c in cuts if trim + seg_min < c < duration - trim - seg_min] + [duration - trim]
    out = []
    for a, b in zip(edges, edges[1:]):
        length = b - a
        if length < seg_min:
            continue
        n = max(1, math.ceil(length / seg_max))
        step = length / n
        for i in range(n):
            s, e = a + i * step, a + (i + 1) * step
            if e - s >= seg_min:
                out.append((round(s, 3), round(e, 3)))
    return out


# ------------------------------------------------------------------ speech --

def decode_audio(path: Path, sr=16000):
    """Mono float32 samples via ffmpeg (no PyAV needed). None if there is no audio."""
    import numpy as np
    proc = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1",
                           "-ar", str(sr), "-f", "f32le", "-"], capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        return None
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()

def speech_ranges(path: Path):
    """Seconds where someone is speaking, via the Silero VAD bundled with faster-whisper."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    audio = decode_audio(path)
    sr = 16000
    if audio is None or len(audio) < sr // 2:
        return []
    opts = VadOptions(threshold=0.5, min_speech_duration_ms=250,
                      min_silence_duration_ms=int(config.GAP_KEEP_SECONDS * 1000), speech_pad_ms=0)
    return [(round(t["start"] / sr, 3), round(t["end"] / sr, 3)) for t in get_speech_timestamps(audio, opts)]


def classify(duration: float, speech: list) -> str:
    secs = sum(e - s for s, e in speech)
    if secs >= config.TALK_MIN_SPEECH_SECONDS and secs >= config.TALK_MIN_SPEECH_RATIO * max(duration, 0.1):
        return "talk"
    return "broll"


def keep_ranges(speech: list, duration: float):
    """Speech with a little padding; pauses longer than GAP_KEEP_SECONDS are dropped."""
    pad = config.SPEECH_PAD_SECONDS
    out = []
    for s, e in speech:
        s, e = max(0.0, s - pad), min(duration, e + pad)
        if out and s - out[-1][1] <= config.GAP_KEEP_SECONDS:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    # cap the total length at MAX_CLIP_SECONDS, cutting only between sentences
    total, capped = 0.0, []
    for s, e in out:
        if total + (e - s) > config.MAX_CLIP_SECONDS and capped:
            break
        capped.append((round(s, 3), round(e, 3)))
        total += e - s
    return capped


def motion_profile(path: Path, start: float, end: float, step: float = 0.1):
    """Frame-to-frame change (mean abs diff on a small grey image) between start and end."""
    import numpy as np
    dur = max(0.0, end - start)
    if dur <= 0:
        return []
    w, h = 64, 112
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(path),
                          "-vf", f"fps={1 / step:.3f},scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    frames = np.frombuffer(raw, np.uint8)
    n = len(frames) // (w * h)
    if n < 2:
        return []
    frames = frames[: n * w * h].reshape(n, h, w).astype(np.int16)
    diffs = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
    return [(start + (i + 1) * step, float(d)) for i, d in enumerate(diffs)]


def trim_edges(path: Path, ranges: list, window: float = None):
    """Cut a hand reaching for the phone at the start/end: big motion near the clip edges.

    Looks at the first/last `window` seconds of the kept speech; a spike well above the
    clip's normal movement means the camera was touched or a hand crossed the frame."""
    import numpy as np
    window = config.EDGE_TRIM_SECONDS if window is None else window
    if not ranges or window <= 0:
        return ranges
    ranges = [list(r) for r in ranges]
    s0, e0 = ranges[0][0], ranges[-1][1]
    mid = motion_profile(path, s0 + (e0 - s0) * 0.3, s0 + (e0 - s0) * 0.3 + min(6.0, (e0 - s0) * 0.4), 0.2)
    base = float(np.median([d for _, d in mid])) if mid else 2.0
    thr = max(config.EDGE_MOTION_MIN, base * config.EDGE_MOTION_FACTOR)
    head = motion_profile(path, s0, min(e0, s0 + window))
    spikes = [t for t, d in head if d > thr]
    if spikes and spikes[-1] + 0.15 < ranges[0][1] - 1.0:
        log.info("edge trim: start %.2f -> %.2f (motion %.1f > %.1f)", s0, spikes[-1] + 0.15,
                 max(d for _, d in head), thr)
        ranges[0][0] = spikes[-1] + 0.15
    tail = motion_profile(path, max(s0, e0 - window), e0)
    spikes = [t for t, d in tail if d > thr]
    if spikes and spikes[0] - 0.2 > ranges[-1][0] + 1.0:
        log.info("edge trim: end %.2f -> %.2f (motion %.1f > %.1f)", e0, spikes[0] - 0.2,
                 max(d for _, d in tail), thr)
        ranges[-1][1] = spikes[0] - 0.2
    return [(round(a, 3), round(b, 3)) for a, b in ranges if b - a > 0.3]

