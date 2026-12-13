"""Video Editor: build the main talking clip, cut inserts, lay inserts + text over it."""
import subprocess
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

from . import config

W, H, FPS = config.WIDTH, config.HEIGHT, config.FPS


def ff(args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def _video_filter(src_w, src_h):
    portrait = src_h and src_w and (src_w / src_h) < 0.8
    if portrait:
        return (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                f"fps={FPS},setsar=1,format=yuv420p[v]")
    return (f"[0:v]fps={FPS},split[a][b];"
            f"[a]scale={W//4}:{H//4}:force_original_aspect_ratio=increase,crop={W//4}:{H//4},boxblur=10,scale={W}:{H}[bg];"
            f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[v]")


ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-r", str(FPS)]


def cut_piece(src: Path, start: float, end: float, src_w: int, src_h: int, out: Path, audio=True, fade=0.02):
    dur = end - start
    args = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src)]
    fc = _video_filter(src_w, src_h)
    maps = ["-map", "[v]"]
    if audio:
        fade = min(fade, dur / 4)
        fc += f";[0:a]aresample=44100,aformat=channel_layouts=stereo,afade=t=in:d={fade},afade=t=out:st={dur - fade:.3f}:d={fade}[a]"
        maps += ["-map", "[a]", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2"]
    ff(args + ["-filter_complex", fc, *maps, *ENC, str(out)])


def concat(parts: list[Path], out: Path):
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    ff(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(out)])
    lst.unlink(missing_ok=True)


def duration_of(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def build_main(src: Path, ranges, src_w, src_h, work: Path, name: str):
    """Join the speech ranges of one talking video. Returns (path, duration, junction times)."""
    parts, junctions, t = [], [], 0.0
    for i, (s, e) in enumerate(ranges):
        p = work / f"{name}_m{i:03d}.mp4"
        cut_piece(src, s, e, src_w, src_h, p, audio=True)
        parts.append(p)
        t += duration_of(p)
        junctions.append(round(t, 3))
    out = work / f"{name}_main.mp4"
    concat(parts, out)
    for p in parts:
        p.unlink(missing_ok=True)
    return out, duration_of(out), junctions[:-1]


def extract_frames(video: Path, n: int, out_dir: Path, duration: float):
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for i in range(n):
        t = duration * (i + 0.5) / n
        f = out_dir / f"f{i:02d}.jpg"
        ff(["-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=432:-2", "-q:v", "5", str(f)])
        frames.append((round(t, 1), f))
    return frames


# ------------------------------------------------------------------ photos --

def photo_piece(img_path: Path, dur: float, out: Path):
    """Product photo as a short video: blurred backdrop + whole photo, slow zoom."""
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    im = ImageOps.exif_transpose(Image.open(img_path)).convert("RGB")
    bg = ImageOps.fit(im, (W, H)).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", (W, H), (0, 0, 0)), 0.25)
    fg = im.copy()
    fg.thumbnail((W - 80, H - 360))
    bg.paste(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
    still = out.with_suffix(".jpg")
    bg.save(still, quality=92)
    frames = int(round(dur * FPS))
    ff(["-loop", "1", "-i", str(still), "-t", f"{dur:.3f}",
        "-vf", f"scale={int(W*1.1)}:{int(H*1.1)},zoompan=z='min(1+0.0015*on,1.08)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
               f":d={frames}:s={W}x{H}:fps={FPS},format=yuv420p",
        "-an", *ENC, str(out)])
    still.unlink(missing_ok=True)


# ----------------------------------------------------------------- compose --

def compose(main: Path, inserts: list[dict], texts: list[dict], out: Path):
    """inserts: [{"file", "at", "end"}] video pieces laid over the main picture (main audio keeps playing)
    texts:   [{"png", "at", "end"}] full-frame transparent PNGs."""
    args = ["-i", str(main)]
    fc, cur, n = [], "[0:v]", 1
    fade = 0.12
    for k, ins in enumerate(inserts):
        dur = ins["end"] - ins["at"]
        args += ["-i", str(ins["file"])]
        fc.append(f"[{n}:v]format=yuva420p,trim=0:{dur:.3f},fade=t=in:st=0:d={fade}:alpha=1,"
                  f"fade=t=out:st={dur - fade:.3f}:d={fade}:alpha=1,setpts=PTS-STARTPTS+{ins['at']:.3f}/TB[i{k}]")
        fc.append(f"{cur}[i{k}]overlay=eof_action=pass:enable='between(t,{ins['at']:.3f},{ins['end']:.3f})'[v{n}]")
        cur, n = f"[v{n}]", n + 1
    for k, tx in enumerate(texts):
        dur = tx["end"] - tx["at"]
        args += ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(tx["png"])]
        fc.append(f"[{n}:v]format=rgba,fade=t=in:st=0:d=0.18:alpha=1,fade=t=out:st={max(0, dur - 0.18):.3f}:d=0.18:alpha=1,"
                  f"setpts=PTS-STARTPTS+{tx['at']:.3f}/TB[t{k}]")
        fc.append(f"{cur}[t{k}]overlay=eof_action=pass:enable='between(t,{tx['at']:.3f},{tx['end']:.3f})'[v{n}]")
        cur, n = f"[v{n}]", n + 1
    if not fc:
        ff(["-i", str(main), "-c", "copy", "-movflags", "+faststart", str(out)])
        return
    fc.append(f"{cur}format=yuv420p[vout]")
    ff(args + ["-filter_complex", ";".join(fc), "-map", "[vout]", "-map", "0:a?", *ENC,
               "-c:a", "copy", "-movflags", "+faststart", str(out)])
