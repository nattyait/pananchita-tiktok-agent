"""Sound effects: built-in synthesized ones, or your own files from Dropbox.

Put your own sounds in <root>/_เสียงประกอบ/ named by type, e.g. wow.mp3, ding.wav,
typing.m4a, whoosh.mp3 — they replace the built-in sound of that type.

  typing : soft keyboard clicks when a caption appears
  ding   : "ติ๊งหน่อง" two-tone chime for a good point
  wow    : sparkle (built-in) — replace with a real "wow" voice if you like
  whoosh : soft air sweep when the camera zooms
"""
import logging
import wave
from pathlib import Path, PurePosixPath

import numpy as np

from . import config

log = logging.getLogger("sfx")
SR = 44100
TYPES = ("typing", "ding", "wow", "whoosh")
VOLUME = {"typing": 0.3, "ding": 0.25, "wow": 0.28, "whoosh": 0.15}


def _write(path: Path, x: np.ndarray):
    x = np.clip(x, -1, 1)
    pcm = (x * 32767).astype("<i2")
    stereo = np.stack([pcm, pcm], axis=1).ravel()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(stereo.tobytes())


def _env(n, attack=0.004, decay=0.3):
    t = np.arange(n) / SR
    return np.minimum(1, t / attack) * np.exp(-t / decay)


def _tone(freq, dur, decay, partials=((1, 1.0), (2, 0.35), (3, 0.12))):
    n = int(dur * SR)
    t = np.arange(n) / SR
    x = sum(a * np.sin(2 * np.pi * freq * k * t) for k, a in partials)
    return x * _env(n, decay=decay)


def _ding():
    out = np.zeros(int(1.4 * SR))
    a = _tone(1318.5, 0.9, 0.35)          # E6
    b = _tone(1046.5, 1.1, 0.45)          # C6
    out[: len(a)] += a
    off = int(0.22 * SR)
    out[off: off + len(b)] += b
    return 0.45 * out / np.abs(out).max()


def _wow(seed=7):
    rng = np.random.default_rng(seed)
    out = np.zeros(int(0.9 * SR))
    for i in range(10):
        f = rng.uniform(1800, 4200)
        p = _tone(f, 0.35, 0.09, partials=((1, 1.0), (2, 0.2)))
        off = int((0.04 * i + rng.uniform(0, 0.02)) * SR)
        out[off: off + len(p)] += p * (0.6 + 0.4 * (i / 9))
    return 0.4 * out / np.abs(out).max()


def _typing(seed=3, dur=0.7):
    rng = np.random.default_rng(seed)
    out = np.zeros(int(dur * SR))
    t = 0.0
    while t < dur - 0.03:
        n = int(0.012 * SR)
        click = rng.normal(0, 1, n) * _env(n, attack=0.0005, decay=0.003)
        click = np.convolve(click, np.ones(6) / 6, mode="same")       # soften
        thump = _tone(rng.uniform(140, 220), 0.03, 0.008, partials=((1, 1.0),))
        i = int(t * SR)
        out[i: i + n] += click * rng.uniform(0.5, 1.0)
        out[i: i + len(thump)] += 0.4 * thump
        t += rng.uniform(0.055, 0.12)
    return 0.5 * out / np.abs(out).max()


def _whoosh(seed=5, dur=0.45):
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    noise = rng.normal(0, 1, n)
    k = 40
    noise = np.convolve(noise, np.ones(k) / k, mode="same")             # dark, airy
    t = np.arange(n) / n
    env = np.sin(np.pi * t) ** 2
    return 0.5 * noise * env / np.abs(noise * env).max()


BUILTIN = {"typing": _typing, "ding": _ding, "wow": _wow, "whoosh": _whoosh}


def library(dbx=None, files=None) -> dict:
    """{type: Path to a wav/mp3}. Custom Dropbox files win over built-ins."""
    folder = config.DATA_DIR / "sfx"
    folder.mkdir(parents=True, exist_ok=True)
    lib = {}
    for name, make in BUILTIN.items():
        p = folder / f"builtin_{name}.wav"
        if not p.exists():
            _write(p, make())
        lib[name] = p
    for path, chash in files or []:
        stem = PurePosixPath(path).stem.lower()
        if stem in TYPES and dbx is not None:
            local = folder / f"custom_{chash}{PurePosixPath(path).suffix.lower()}"
            try:
                if not local.exists():
                    from . import dropbox_src
                    dropbox_src.download(dbx, path, local)
                lib[stem] = local
                log.info("using your own %s sound: %s", stem, PurePosixPath(path).name)
            except Exception as e:
                log.warning("could not load %s: %s", path, e)
    return lib
