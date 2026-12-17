"""AI voice (ElevenLabs) in the brand owner's own cloned voice — she has agreed to its use.

* The voice is cloned once (Instant Voice Clone) from clean lines of her real talking clips, or
  ELEVENLABS_VOICE_ID is used when she made a (Professional) clone in ElevenLabs herself.
* Scripts come from น้องคำ's file <root>/_บทพูด/<product>.txt (hook + body + close); each script
  is used once per product (table ai_scripts).
* Every clip that uses this voice must carry TikTok's AI-generated label.
"""
import hashlib
import logging
import re
import time
from pathlib import Path

import requests

from . import config, dropbox_src, render

log = logging.getLogger("ai_voice")
API = "https://api.elevenlabs.io/v1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS ai_scripts (product TEXT, key TEXT, hook TEXT, used_at TEXT, UNIQUE(product, key));
"""


def _h():
    if not config.ELEVENLABS_API_KEY:
        raise RuntimeError("ELEVENLABS_API_KEY is not set")
    return {"xi-api-key": config.ELEVENLABS_API_KEY}


# ------------------------------------------------------------------ voice --

def voice_id(con, fetch, work: Path) -> str:
    if config.ELEVENLABS_VOICE_ID:
        return config.ELEVENLABS_VOICE_ID
    con.executescript(SCHEMA)
    row = con.execute("SELECT v FROM kv WHERE k='elevenlabs_voice_id'").fetchone()
    if row:
        return row["v"]
    vid = _clone(con, fetch, work)
    con.execute("INSERT OR REPLACE INTO kv(k, v) VALUES ('elevenlabs_voice_id', ?)", (vid,))
    con.commit()
    return vid


def _clone(con, fetch, work: Path) -> str:
    """Instant clone from ~2-3 minutes of her clean, complete voice lines (several clips and products)."""
    rows = con.execute("""SELECT v.*, s.path FROM voice_snips v JOIN sources s ON s.id=v.source_id
                          WHERE s.missing=0 AND v.visual_ref=0 AND (v.end - v.start) >= 4
                          ORDER BY (v.end - v.start) DESC LIMIT 80""").fetchall()
    per_src, chosen, total = {}, [], 0.0
    for r in rows:                     # spread over many source clips (different days / rooms)
        if per_src.get(r["source_id"], 0) >= 2:
            continue
        per_src[r["source_id"]] = per_src.get(r["source_id"], 0) + 1
        chosen.append(r)
        total += r["end"] - r["start"]
        if total >= config.CLONE_SECONDS:
            break
    if total < 45:
        raise RuntimeError(f"not enough clean voice lines to clone the voice ({total:.0f}s)")
    files = []
    for k, r in enumerate(chosen):
        src = fetch(r["path"], f"talk{r['source_id']}")
        out = work / f"clone_{k}.mp3"
        render.ff(["-ss", f"{r['start']:.3f}", "-t", f"{r['end'] - r['start']:.3f}", "-i", str(src), "-vn",
                   "-af", render.VOICE_CHAIN + ",aresample=44100", "-ac", "1", "-b:a", "192k", str(out)])
        files.append(out)
    log.info("cloning the voice from %d lines (%.0fs, %d clips)", len(files), total, len(per_src))
    handles = [("files", (f.name, f.open("rb"), "audio/mpeg")) for f in files[:25]]
    try:
        r = requests.post(f"{API}/voices/add", headers=_h(), files=handles, timeout=300,
                          data={"name": config.ELEVENLABS_VOICE_NAME,
                                "description": "Brand owner's own voice, cloned with her consent, for Pananchita clips"})
    finally:
        for _, (_, fh, _) in handles:
            fh.close()
    if r.status_code >= 300:
        raise RuntimeError(f"ElevenLabs clone failed: {r.status_code} {r.text[:300]}")
    vid = r.json()["voice_id"]
    log.info("voice cloned: %s", vid)
    return vid


def speak(text: str, vid: str, out: Path):
    """Text to speech; the same text in the same voice is made only once (kept on the volume)."""
    import shutil
    cache = config.DATA_DIR / "tts_cache"
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{vid}|{config.ELEVENLABS_MODEL}|{config.TTS_STABILITY}|{config.TTS_SIMILARITY}|{text}".encode()).hexdigest()
    hit = cache / f"{key}.mp3"
    if hit.exists() and hit.stat().st_size > 1000:
        shutil.copy(hit, out)
        return out
    _speak(text, vid, out)
    shutil.copy(out, hit)
    return out


def _speak(text: str, vid: str, out: Path):
    body = {"text": text, "model_id": config.ELEVENLABS_MODEL,
            "voice_settings": {"stability": config.TTS_STABILITY, "similarity_boost": config.TTS_SIMILARITY,
                               "style": 0.0, "use_speaker_boost": True}}
    for attempt in range(3):
        r = requests.post(f"{API}/text-to-speech/{vid}", params={"output_format": config.TTS_FORMAT},
                          headers=_h(), json=body, timeout=180)
        if r.status_code < 300:
            out.write_bytes(r.content)
            return out
        if r.status_code in (429, 500, 502, 503) and attempt < 2:
            time.sleep(5 * (attempt + 1))
            continue
        raise RuntimeError(f"ElevenLabs TTS failed: {r.status_code} {r.text[:300]}")


# ---------------------------------------------------------------- scripts --

FIELD = {"🎬": "hook", "💬": "body", "🛒": "cta"}


def scripts(dbx, product) -> list[dict]:
    try:
        txt = dropbox_src.read_text(dbx, f"{config.DROPBOX_ROOT.rstrip('/')}/{config.SCRIPTS_DIR_NAME}/{product}.txt")
    except Exception as e:
        log.info("no scripts for %s: %s", product, e)
        return []
    out, cur = [], None
    for ln in txt.splitlines():
        s = ln.strip()
        if s.startswith("บทที่"):
            cur = {"angle": s}
            out.append(cur)
        elif cur is not None and s[:1] in FIELD and ":" in s:
            cur[FIELD[s[:1]]] = s.split(":", 1)[1].strip()
    return [c for c in out if c.get("hook") and c.get("body")]


def key_of(sc) -> str:
    return hashlib.sha1((sc["hook"] + sc["body"]).encode()).hexdigest()[:16]


def next_scripts(con, dbx, product, n, expired=(), from_end=False):
    """from_end: take scripts from the bottom of the file, so the AI voice and the owner (who films from
    the top) do not use the same script."""
    con.executescript(SCHEMA)
    used = {r["key"] for r in con.execute("SELECT key FROM ai_scripts WHERE product=?", (product,))}
    got = []
    pool = scripts(dbx, product)
    for sc in (reversed(pool) if from_end else pool):
        whole = " ".join(sc.get(k, "") for k in ("hook", "body", "cta"))
        if key_of(sc) in used or any(e and e in whole for e in expired):
            continue
        got.append(sc)
        if len(got) >= n:
            break
    return got


def mark_used(con, product, sc, when):
    con.execute("INSERT OR IGNORE INTO ai_scripts(product, key, hook, used_at) VALUES (?,?,?,?)",
                (product, key_of(sc), sc["hook"][:200], when))
    con.commit()


# ------------------------------------------------------------------ track --

def _chunks(text: str, max_chars=34) -> list[str]:
    """Subtitle pieces: split on spaces / punctuation, then pack up to max_chars."""
    words = [w for w in re.split(r"[\s]+", text.replace("…", " ").strip()) if w]
    out, cur = [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > max_chars:
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        out.append(cur)
    return out


def track(sc, vid, work: Path, name: str) -> tuple[Path, list]:
    """Hook, body and close spoken separately (a short breath between), joined, levelled.
    Returns (wav, transcript) with subtitle timings spread over each part by its characters."""
    parts, transcript, t = [], [], 0.0
    gap = 0.25
    for k, field in enumerate(("hook", "body", "cta")):
        text = (sc.get(field) or "").strip()
        if not text:
            continue
        mp3 = speak(text, vid, work / f"{name}_ai{k}.mp3")
        wav = work / f"{name}_ai{k}.wav"
        render.ff(["-i", str(mp3), "-af", f"aresample=44100,aformat=channel_layouts=stereo,"
                                          f"silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
                                          f"silenceremove=start_periods=1:start_threshold=-45dB,areverse,apad=pad_dur={gap}",
                   str(wav)])
        d = render.duration_of(wav) - gap
        pieces = _chunks(text)
        total = sum(len(p) for p in pieces) or 1
        s = t
        for p in pieces:
            e = s + d * len(p) / total
            transcript.append((round(s, 2), round(e, 2), p))
            s = e
        parts.append(wav)
        t += d + gap
    lst = work / f"{name}_ai.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    joined = work / f"{name}_aijoin.wav"
    render.ff(["-f", "concat", "-safe", "0", "-i", str(lst), str(joined)])
    out = work / f"{name}_voice.wav"
    tempo = config.TTS_TEMPO
    render.ff(["-i", str(joined), "-af", f"atempo={tempo:.3f},loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100", str(out)])
    return out, [(round(a / tempo, 2), round(b / tempo, 2), x) for a, b, x in transcript]
