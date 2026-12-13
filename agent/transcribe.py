"""Speech-to-text of the main clip, so Claude knows what is being said and when."""
import logging
from pathlib import Path

from . import config

log = logging.getLogger("transcribe")
_model = None


def transcribe(path: Path):
    """Returns [(start, end, text)] on the clip's own timeline. Empty list on any failure."""
    global _model
    try:
        from faster_whisper import WhisperModel
        if _model is None:
            _model = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8",
                                  download_root=str(config.DATA_DIR / "models"))
        from .footage import decode_audio
        audio = decode_audio(path)
        if audio is None:
            return []
        segs, _ = _model.transcribe(audio, language="th", beam_size=1, vad_filter=False)
        return [(round(s.start, 1), round(s.end, 1), s.text.strip()) for s in segs if s.text.strip()]
    except Exception as e:
        log.warning("transcription failed (%s) – Claude will work from the pictures only", e)
        return []


def remap(segs, ranges):
    """Source-timeline transcript -> timeline of the clip made from `ranges` (pauses removed)."""
    out, offsets, acc = [], [], 0.0
    for a, b in ranges:
        offsets.append((a, b, acc))
        acc += b - a

    def conv(t):
        for a, b, off in offsets:
            if t < a:
                return off
            if t <= b:
                return off + (t - a)
        return acc

    for s, e, text in segs:
        ns, ne = conv(s), conv(e)
        if ne - ns >= 0.2:
            out.append((round(ns, 1), round(ne, 1), text))
    return out
