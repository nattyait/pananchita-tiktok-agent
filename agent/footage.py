"""Probe a source video and cut it into short, reusable-once segments."""
import json
import math
import re
import subprocess
from pathlib import Path

from . import config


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


def segments_for(duration: float, cuts: list[float]):
    """Split [0, duration] at scene cuts, then into chunks of SEG_MIN..SEG_MAX seconds."""
    trim = 0.3  # skip the shaky first/last moment of each take
    edges = [trim] + [c for c in cuts if trim + config.SEG_MIN < c < duration - trim - config.SEG_MIN] + [duration - trim]
    out = []
    for a, b in zip(edges, edges[1:]):
        length = b - a
        if length < config.SEG_MIN:
            continue
        n = max(1, math.ceil(length / config.SEG_MAX))
        step = length / n
        for i in range(n):
            s, e = a + i * step, a + (i + 1) * step
            if e - s >= config.SEG_MIN:
                out.append((round(s, 3), round(e, 3)))
    return out
