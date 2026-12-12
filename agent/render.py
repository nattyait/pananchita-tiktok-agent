"""Video Editor: cut segments, join them into a 9:16 clip, burn Thai text on top."""
import subprocess
from pathlib import Path

from . import config

W, H, FPS = config.WIDTH, config.HEIGHT, config.FPS


def ff(args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def cut_segment(src: Path, start: float, end: float, src_w: int, src_h: int, has_audio: bool, out: Path):
    dur = end - start
    portrait = src_h and src_w and (src_w / src_h) < 0.8
    if portrait:
        vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
              f"fps={FPS},setsar=1,format=yuv420p[v]")
    else:  # landscape/square: fit inside with a blurred copy behind
        vf = (f"[0:v]fps={FPS},split[a][b];"
              f"[a]scale={W//4}:{H//4}:force_original_aspect_ratio=increase,crop={W//4}:{H//4},boxblur=10,scale={W}:{H}[bg];"
              f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[v]")
    fade = min(0.06, dur / 4)
    args = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src)]
    if has_audio:
        af = f"[0:a]aresample=44100,aformat=channel_layouts=stereo,afade=t=in:d={fade},afade=t=out:st={dur - fade:.3f}:d={fade}[a]"
    else:
        args += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
        af = "[1:a]anull[a]"
    args += ["-filter_complex", f"{vf};{af}", "-map", "[v]", "-map", "[a]",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS),
             "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", str(out)]
    ff(args)


def concat(parts: list[Path], out: Path):
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    ff(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(out)])
    lst.unlink(missing_ok=True)


def extract_frames(video: Path, n: int, out_dir: Path, duration: float):
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for i in range(n):
        t = duration * (i + 0.5) / n
        f = out_dir / f"f{i:02d}.jpg"
        ff(["-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=432:-2", "-q:v", "5", str(f)])
        frames.append((round(t, 1), f))
    return frames


# ---------------------------------------------------------------- overlay --

def _ass_time(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _ass_text(text):
    text = (text or "").replace("\\", "").replace("{", "(").replace("}", ")").strip()
    return "\\N".join(part.strip() for part in text.split("|") if part.strip())


def build_ass(plan: dict, duration: float, out: Path):
    """plan = {hook, points:[{text,start,end}], cta}"""
    font = config.FONT_NAME
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hook,{font},112,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,8,3,8,60,60,300,1
Style: Point,{font},84,&H00000000,&H00000000,&H0000E5FF,&H00000000,-1,0,0,0,100,100,0,0,3,20,0,2,80,80,820,1
Style: Cta,{font},80,&H00FFFFFF,&H00FFFFFF,&H004B2BFF,&H00000000,-1,0,0,0,100,100,0,0,3,20,0,2,80,80,640,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    hook_end = min(3.5, duration)
    if plan.get("hook"):
        lines.append((0.0, hook_end, "Hook", "{\\fad(150,200)}" + _ass_text(plan["hook"])))
    cta_start = max(hook_end, duration - 4.0)
    for p in plan.get("points", []):
        s = max(hook_end, float(p.get("start", hook_end)))
        e = min(cta_start, float(p.get("end", s + 4)))
        if e - s >= 1.0 and p.get("text"):
            lines.append((s, e, "Point", "{\\fad(120,120)}" + _ass_text(p["text"])))
    if plan.get("cta"):
        lines.append((cta_start, duration, "Cta", "{\\fad(150,0)}" + _ass_text(plan["cta"])))
    body = "".join(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},{st},,0,0,0,,{tx}\n" for s, e, st, tx in lines)
    out.write_text(header + body, encoding="utf-8")


def burn_text(raw: Path, ass: Path, out: Path):
    vf = f"subtitles='{ass}':fontsdir='{config.FONTS_DIR}'"
    ff(["-i", str(raw), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "copy", "-movflags", "+faststart", str(out)])
