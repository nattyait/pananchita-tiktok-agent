"""Video Editor: build the main talking clip, cut inserts, lay inserts + text over it."""
import logging
import subprocess
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

from . import config

W, H, FPS = config.WIDTH, config.HEIGHT, config.FPS
log = logging.getLogger("render")


def ff(args):
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def auto_wb(src: Path, ranges, samples=8):
    """Gray-world white balance gains (r, g, b) from a few frames, so warm indoor light does not
    turn the clip yellow. Only mid-tones count; the correction is partial and clamped."""
    import numpy as np
    times = []
    for s, e in ranges:
        times += [s + (e - s) * f for f in (0.25, 0.75)]
    times = times[:samples] or [1.0]
    acc = []
    for t in times:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1",
                              "-vf", "scale=96:170,format=rgb24", "-f", "rawvideo", "-"], capture_output=True).stdout
        if len(raw) >= 96 * 170 * 3:
            acc.append(np.frombuffer(raw[:96 * 170 * 3], np.uint8).reshape(-1, 3).astype(np.float32))
    if not acc:
        return None
    px = np.concatenate(acc)
    lum = px.mean(axis=1)
    px = px[(lum > 40) & (lum < 225)]
    if len(px) < 500:
        return None
    mean = px.mean(axis=0)
    gray = mean.mean()
    k = config.WB_STRENGTH
    gains = [float(min(max(1 + k * (gray / max(m, 1) - 1), 0.80), 1.25)) for m in mean]
    # exposure: brighten dim clips, leave bright ones alone (pushing them washes out and turns yellow)
    luma = float(np.concatenate(acc).mean(axis=1).mean())
    face = None
    try:
        from PIL import Image as _I
        from .smartcrop import _faces
        boxes = []
        for t in times[:4]:
            raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1", "-vf",
                                  f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},scale=360:640,format=rgb24",
                                  "-f", "rawvideo", "-"], capture_output=True).stdout
            if len(raw) >= 360 * 640 * 3:
                for b in _faces(_I.frombytes("RGB", (360, 640), raw[:360 * 640 * 3])) or []:
                    boxes.append([v * 3 for v in b[:4]])
        if boxes:
            bx = sorted(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))[-1]
            fw, fh = bx[2] - bx[0], bx[3] - bx[1]
            # face + neck + shoulders/arms below it; skin colour decides inside this area
            face = (int(max(0, bx[0] - fw * 1.2)), int(max(0, bx[1] - fh * 0.4)),
                    int(min(W, bx[2] + fw * 1.2)), int(min(H, bx[3] + fh * 3.5)))
    except Exception as e:
        log.info("face area for skin tone skipped: %s", e)
    lo, hi = config.LUMA_DIM, config.LUMA_BRIGHT
    f = min(max((hi - luma) / (hi - lo), 0.0), 1.0)          # 1 = dim clip, 0 = bright clip
    over = max(0.0, luma - hi)                                # very bright scene: tone it down a touch
    look = {"face": face, "skin": round(config.SKIN_LIFT * (0.5 + 0.5 * f), 3), "gains": tuple(gains), "brightness": round(config.BRIGHTNESS * f - min(config.DARKEN_MAX, over / 255 * 0.6), 3),
            "gamma": round(1 + (config.GAMMA - 1) * f, 3), "luma": round(luma)}
    log.info("colour: avg rgb %s, luma %d -> gains %s, brightness %.3f, gamma %.2f",
             [round(float(m)) for m in mean], luma, [round(g, 3) for g in gains], look["brightness"], look["gamma"])
    return look


def _beauty(wb=None):
    """White balance, brighter, smoother skin, slightly slimmer (vertical stretch)."""
    parts = []
    bright, gamma = config.BRIGHTNESS, config.GAMMA
    if wb:
        g = wb["gains"]
        parts.append(f"colorchannelmixer=rr={g[0]:.3f}:gg={g[1]:.3f}:bb={g[2]:.3f}")
        bright, gamma = wb["brightness"], wb["gamma"]
    if config.SLIM > 0:
        parts.append(f"scale={W}:{int(H * (1 + config.SLIM)) // 2 * 2},crop={W}:{H}")
    parts.append(f"eq=brightness={bright}:contrast={config.CONTRAST}:saturation={config.SATURATION}:gamma={gamma}")
    if config.SKIN_LIFT > 0:
        # one shade lighter on skin only: a soft mask (skin colour, and near the face when we know where
        # it is) blends in a lighter, slightly less saturated copy, so skin brightens without turning yellow
        q = f"{W // 4}:{H // 4}"
        cb, cr = config.SKIN_CB, config.SKIN_CR
        area = ""
        if wb and wb.get("face"):
            x0, y0, x1, y1 = (v // 4 for v in wb["face"])
            area = f"*between(X,{x0},{x1})*between(Y,{y0},{y1})"
        parts.append(
            "format=yuv444p,split=3[sk0][sk1][sk2];"
            f"[sk1]eq=brightness={(wb or {}).get('skin', config.SKIN_LIFT)}:gamma=1.04:saturation=0.94[sklit];"
            f"[sk2]scale={q},format=yuv444p,extractplanes=y+u+v[sky][sku][skv];"
            f"[sku]lut=y='255*between(val,{cb[0]},{cb[1]})'[mu];[skv]lut=y='255*between(val,{cr[0]},{cr[1]})'[mv];"
            "[sky]lut=y='255*gt(val,60)'[my];[mu][mv]blend=all_mode=multiply[muv];[muv][my]blend=all_mode=multiply,"
            + (f"geq=lum='lum(X,Y){area}'," if area else "")
            + f"boxblur=6,scale={W}:{H},"
            "split=3[m1][m2][m3];[m1][m2][m3]mergeplanes=0x001020:yuv444p[skm];"
            "[sk0][sklit][skm]maskedmerge")
    if config.SMOOTH > 0:
        parts.append(f"bilateral=sigmaS=8:sigmaR={config.SMOOTH}:planes=1,unsharp=5:5:0.25")
    return "," + ",".join(parts)


def _video_filter(src_w, src_h, beauty=False, wb=None):
    portrait = src_h and src_w and (src_w / src_h) < 0.8
    look = _beauty(wb) if beauty else ""
    if portrait:
        return (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}{look},"
                f"fps={FPS},setsar=1,format=yuv420p[v]")
    return (f"[0:v]fps={FPS},split[a][b];"
            f"[a]scale={W//4}:{H//4}:force_original_aspect_ratio=increase,crop={W//4}:{H//4},boxblur=10,scale={W}:{H}[bg];"
            f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2{look},setsar=1,format=yuv420p[v]")


ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-r", str(FPS), "-threads", "8"]


def cut_piece(src: Path, start: float, end: float, src_w: int, src_h: int, out: Path, audio=True, fade=0.02,
              beauty=False, wb=None):
    dur = end - start
    args = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src)]
    fc = _video_filter(src_w, src_h, beauty, wb)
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
    wb = None
    if config.BEAUTY_ON and config.AUTO_WB:
        try:
            wb = auto_wb(src, ranges)
        except Exception as e:
            log.warning("white balance skipped: %s", e)
    for i, (s, e) in enumerate(ranges):
        p = work / f"{name}_m{i:03d}.mp4"
        cut_piece(src, s, e, src_w, src_h, p, audio=True, beauty=config.BEAUTY_ON, wb=wb)
        parts.append(p)
        t += duration_of(p)
        junctions.append(round(t, 3))
    out = work / f"{name}_main.mp4"
    joined = work / f"{name}_joined.mp4" if config.AUDIO_CLEAN else out
    concat(parts, joined)
    for p in parts:
        p.unlink(missing_ok=True)
    if config.AUDIO_CLEAN:
        clean_voice(joined, out)
        joined.unlink(missing_ok=True)
    return out, duration_of(out), junctions[:-1]


VOICE_CHAIN = ("highpass=f=80,"                                   # rumble, handling noise
               "afftdn=nr=14:nf=-35:tn=1,"                          # steady background noise (fans, hum, hiss)
               "equalizer=f=250:t=q:w=1.0:g=-2,"                    # less boxy
               "equalizer=f=3500:t=q:w=1.2:g=3,"                    # clearer voice
               "acompressor=threshold=-20dB:ratio=3:attack=10:release=200:makeup=2,"
               "loudnorm=I=-14:TP=-1.5:LRA=11")                     # even, phone-loud level


def clean_voice(src: Path, out: Path):
    """Denoise and enhance the speech of the joined talking clip; video is copied untouched."""
    ff(["-i", str(src), "-map", "0:v", "-map", "0:a", "-c:v", "copy", "-af", VOICE_CHAIN + ",aresample=44100",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", "-movflags", "+faststart", str(out)])


def extract_frames(video: Path, n: int, out_dir: Path, duration: float):
    out_dir.mkdir(parents=True, exist_ok=True)
    frames = []
    for i in range(n):
        t = duration * (i + 0.5) / n
        f = out_dir / f"f{i:02d}.jpg"
        ff(["-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=432:-2", "-q:v", "5", str(f)])
        frames.append((round(t, 1), f))
    return frames


def product_crop(video: Path, t: float, fx: float, fy: float, out: Path, frac=0.62):
    """Cut the product out of a frame (focus fx, fy in 0..1) for the header pictures."""
    full = out.with_suffix(".full.png")
    ff(["-ss", f"{max(0, t):.2f}", "-i", str(video), "-frames:v", "1", str(full)])
    im = Image.open(full).convert("RGB")
    cw = int(im.width * frac)
    ch = int(cw / 1.2)
    cx, cy = int(fx * im.width), int(fy * im.height)
    x0 = min(max(0, cx - cw // 2), im.width - cw)
    y0 = min(max(0, cy - ch // 2), im.height - ch)
    im.crop((x0, y0, x0 + cw, y0 + ch)).save(out, quality=92)
    full.unlink(missing_ok=True)
    return out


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


# ------------------------------------------------- small boxes (PiP, tiles) --

def box_video(src: Path, start: float, dur: float, w: int, h: int, out: Path):
    """A short piece of footage filling a w x h box without cutting faces, no sound."""
    w, h = int(w) // 2 * 2, int(h) // 2 * 2   # x264 / yuv420 need even sizes
    from .smartcrop import video_filter
    fit = video_filter(src, w, h, at=max(0, start) + min(0.5, dur / 2))
    ff(["-ss", f"{max(0, start):.3f}", "-t", f"{dur:.3f}", "-i", str(src),
        "-vf", f"{fit},fps={FPS},setsar=1,format=yuv420p", "-an", *ENC, str(out)])


def box_photo(img_path: Path, dur: float, w: int, h: int, out: Path):
    """A photo filling a w x h box with a slow zoom."""
    w, h = int(w) // 2 * 2, int(h) // 2 * 2   # x264 / yuv420 need even sizes
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    from .smartcrop import fit_image
    im = fit_image(Image.open(img_path), int(w * 1.1) // 2 * 2, int(h * 1.1) // 2 * 2)
    still = out.with_suffix(".jpg")
    im.save(still, quality=92)
    frames = int(round(dur * FPS))
    ff(["-loop", "1", "-i", str(still), "-t", f"{dur:.3f}",
        "-vf", f"zoompan=z='min(1+0.0012*on,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={FPS},format=yuv420p",
        "-an", *ENC, str(out)])
    still.unlink(missing_ok=True)


def round_mask(w: int, h: int, out: Path, radius=26):
    m = Image.new("L", (w, h), 0)
    from PIL import ImageDraw
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    m.save(out)
    return out


def box_frame(x: int, y: int, w: int, h: int, out: Path, border=8, radius=30):
    """White rounded border + soft shadow behind a PiP box (full-frame transparent PNG)."""
    from PIL import ImageDraw
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((x - border, y - border + 10, x + w + border, y + h + border + 10),
                                         radius=radius, fill=(0, 0, 0, 120))
    sh = sh.filter(ImageFilter.GaussianBlur(14))
    layer.alpha_composite(sh)
    ImageDraw.Draw(layer).rounded_rectangle((x - border, y - border, x + w + border, y + h + border),
                                            radius=radius, fill=(255, 255, 255, 255))
    layer.save(out)
    return out


def _enable(windows):
    return "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in windows) or "0"


# ----------------------------------------------------------------- compose --

def _zoom_filter(zooms):
    """Punch-in on the product: ease in, hold, ease out. zooms = [{start, end, x, y}] (x, y = focus 0..1)."""
    if not zooms:
        return None
    zf, r = config.ZOOM_FACTOR - 1, 0.35
    z_terms, x_terms, y_terms, inside = [], [], [], []
    for zm in zooms:
        s_, e_ = zm["start"], zm["end"]
        fx, fy = min(max(zm.get("x", 0.5), 0.0), 1.0), min(max(zm.get("y", 0.5), 0.0), 1.0)
        b = f"between(it,{s_:.3f},{e_:.3f})"
        z_terms.append(f"{b}*min(min(1,(it-{s_:.3f})/{r}),({e_:.3f}-it)/{r})")
        x_terms.append(f"{b}*{fx:.3f}")
        y_terms.append(f"{b}*{fy:.3f}")
        inside.append(b)
    any_ = "+".join(inside)
    z = f"1+{zf:.3f}*(" + "+".join(z_terms) + ")"
    fx = "(" + "+".join(x_terms) + f")+0.5*(1-({any_}))"
    fy = "(" + "+".join(y_terms) + f")+0.5*(1-({any_}))"
    return f"zoompan=z='{z}':x='(iw-iw/zoom)*({fx})':y='(ih-ih/zoom)*({fy})':d=1:s={W}x{H}:fps={FPS}"


def _even_size(png) -> tuple[int, int]:
    """Width/height of a mask image rounded down to even numbers (yuv420 needs even sizes)."""
    from PIL import Image
    with Image.open(png) as im:
        w, h = im.size
    return w // 2 * 2, h // 2 * 2


def compose(main: Path, inserts: list[dict], texts: list[dict], out: Path, zooms=None, sounds=None, tiles=None):
    """inserts: [{"file", "at", "end"}] video pieces laid over the main picture (main audio keeps playing)
    texts:   [{"png", "at", "end"}] full-frame transparent PNGs
    zooms:   [{"start", "end", "x", "y"}] punch-in on the main picture
    sounds:  [{"file", "at", "volume"}] sound effects mixed under the voice"""
    args = ["-i", str(main)]
    fc, n = [], 1
    zf = _zoom_filter(zooms or [])
    if zf:
        fc.append(f"[0:v]{zf}[z0]")
        cur = "[z0]"
    else:
        cur = "[0:v]"
    fade = 0.12
    vi = 0
    for k, ins in enumerate(inserts):
        dur = ins["end"] - ins["at"]
        x, y = ins.get("x", 0), ins.get("y", 0)
        if ins.get("frame"):  # white border + shadow under a PiP box
            args += ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(ins["frame"])]
            fc.append(f"[{n}:v]format=rgba,fade=t=in:st=0:d={fade}:alpha=1,fade=t=out:st={dur - fade:.3f}:d={fade}:alpha=1,"
                      f"setpts=PTS-STARTPTS+{ins['at']:.3f}/TB[f{k}]")
            fc.append(f"{cur}[f{k}]overlay=eof_action=pass:enable='between(t,{ins['at']:.3f},{ins['end']:.3f})'[v{vi}]")
            cur, n, vi = f"[v{vi}]", n + 1, vi + 1
        args += ["-i", str(ins["file"])]
        src = f"[{n}:v]" if ins.get("mask") else f"[{n}:v]scale='trunc(iw/2)*2':'trunc(ih/2)*2',setsar=1,"
        n += 1
        if ins.get("mask"):
            args += ["-loop", "1", "-i", str(ins["mask"])]
            mw, mh = _even_size(ins["mask"])
            fc.append(f"[{n}:v]scale={mw}:{mh},format=gray[mk{k}]")
            fc.append(f"{src}trim=0:{dur:.3f},scale={mw}:{mh},setsar=1,format=yuva420p[ib{k}]")
            fc.append(f"[ib{k}][mk{k}]alphamerge[im{k}]")
            src = f"[im{k}]"
            n += 1
        fc.append(f"{src}format=yuva420p,trim=0:{dur:.3f},fade=t=in:st=0:d={fade}:alpha=1,"
                  f"fade=t=out:st={dur - fade:.3f}:d={fade}:alpha=1,setpts=PTS-STARTPTS+{ins['at']:.3f}/TB[i{k}]")
        fc.append(f"{cur}[i{k}]overlay=x={x}:y={y}:eof_action=pass:enable='between(t,{ins['at']:.3f},{ins['end']:.3f})'[v{vi}]")
        cur, vi = f"[v{vi}]", vi + 1
    for k, tl in enumerate(tiles or []):   # looping video inside a header picture slot
        if not tl.get("windows"):
            continue
        # loop the tile video into a file of the full length first: a looping input inside the big graph can stall it
        looped = Path(str(out)).with_name(f"{Path(str(out)).stem}_tile{k}_loop.mp4")
        ff(["-stream_loop", "-1", "-i", str(tl["file"]), "-t", f"{tl['duration']:.3f}", "-an",
            "-vf", "setsar=1,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "4",
            str(looped)])
        args += ["-i", str(looped)]
        args += ["-loop", "1", "-t", f"{tl['duration']:.3f}", "-i", str(tl["mask"])]
        tw, th = _even_size(tl["mask"])
        fc.append(f"[{n + 1}:v]scale={tw}:{th},format=gray[tm{k}]")
        fc.append(f"[{n}:v]scale={tw}:{th},setsar=1,format=yuva420p[tb{k}]")
        fc.append(f"[tb{k}][tm{k}]alphamerge,setpts=PTS-STARTPTS[tv{k}]")
        fc.append(f"{cur}[tv{k}]overlay=x={tl['x']}:y={tl['y']}:shortest=0:eof_action=pass:"
                  f"enable='{_enable(tl['windows'])}'[v{vi}]")
        cur, n, vi = f"[v{vi}]", n + 2, vi + 1
    for k, tx in enumerate(texts):
        dur = tx["end"] - tx["at"]
        args += ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(tx["png"])]
        fc.append(f"[{n}:v]format=rgba,fade=t=in:st=0:d=0.18:alpha=1,fade=t=out:st={max(0, dur - 0.18):.3f}:d=0.18:alpha=1,"
                  f"setpts=PTS-STARTPTS+{tx['at']:.3f}/TB[t{k}]")
        fc.append(f"{cur}[t{k}]overlay=eof_action=pass:enable='between(t,{tx['at']:.3f},{tx['end']:.3f})'[v{vi}]")
        cur, n, vi = f"[v{vi}]", n + 1, vi + 1
    fc.append(f"{cur}sidedata=mode=delete,scale={W}:{H}:out_range=tv,setsar=1,format=yuv420p,"
              f"setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709[vout]")

    sounds = [s_ for s_ in (sounds or []) if s_.get("file")]
    if sounds:
        mix = ["[0:a]"]
        for k, snd in enumerate(sounds):
            args += ["-i", str(snd["file"])]
            ms = int(max(0.0, snd["at"]) * 1000)
            fc.append(f"[{n}:a]aresample=44100,aformat=channel_layouts=stereo,volume={snd.get('volume', 0.5):.2f},"
                      f"adelay={ms}|{ms}[s{k}]")
            mix.append(f"[s{k}]")
            n += 1
        fc.append("".join(mix) + f"amix=inputs={len(mix)}:duration=first:normalize=0:dropout_transition=0[aout]")
        amap = ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k", "-ar", "44100"]
    else:
        amap = ["-map", "0:a?", "-c:a", "copy"]
    # every input gets its own decoder; with the host's many cores each would start dozens of threads and a
    # clip with 30+ inputs runs out of threads (libx264 then fails to open with no message)
    lim = []
    for a in args:
        if a == "-i":
            lim += ["-threads", "2"]
        lim.append(a)
    args = lim
    cmd = args + ["-filter_complex", ";".join(fc), "-map", "[vout]", *amap, *ENC, "-pix_fmt", "yuv420p",
                  "-movflags", "+faststart", str(out)]
    try:
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", "-y", *cmd],
                           capture_output=True, text=True, timeout=config.COMPOSE_TIMEOUT)
    except subprocess.TimeoutExpired as e:   # never let one clip hang the whole daily run
        import logging
        lg = logging.getLogger("render")
        err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        lg.error("compose timed out after %ss; filter: %s", config.COMPOSE_TIMEOUT, ";".join(fc))
        for line in err.splitlines()[-40:]:
            lg.error("ffmpeg| %s", line)
        raise RuntimeError("ffmpeg compose timed out")
    if r.returncode:
        import logging
        lg = logging.getLogger("render")
        lg.error("compose failed; filter: %s", ";".join(fc))
        pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1",
                             "-show_entries", "stream=pix_fmt,color_range,color_space,color_transfer,color_primaries,"
                             "time_base,r_frame_rate:stream_side_data:frame_side_data", "-of", "compact", str(main)],
                            capture_output=True, text=True)
        lg.error("main probe: %s %s", pr.stdout.strip().replace("\n", " || "), pr.stderr.strip()[:300])
        keep = [l for l in r.stderr.splitlines() if "Input #0" in l or "Stream #0:0" in l or "x264" in l
                or "rror" in l or "fail" in l.lower()]
        for line in keep[-80:]:
            lg.error("ffmpeg| %s", line)
        raise subprocess.CalledProcessError(r.returncode, "ffmpeg compose")
