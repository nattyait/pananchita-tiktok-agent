"""Voice-over clips: hands-on footage (<product>/งานมือ/) + voice lines taken from real talking clips.

Used only when a product has fewer talking clips than channels (the gaps are filled with
voice-over clips). Rules:
  * voice lines (snips) come from the product's own talking clips and may be reused, but a
    line is not used on the same channel again within VOICE_COOLDOWN_DAYS, and the same set
    of lines is never used twice;
  * hands-on pieces are used least-used first, never twice in one clip, and a hands-on file
    whose pieces have all been used is moved back to the product folder, where it becomes
    ordinary insert footage (ฟุตเทจแปะ);
  * lines that point at the picture ("ดูนี่", "แบบนี้"), or mention an ended promotion, are skipped;
  * a soft music bed from _เสียงประกอบ/เพลง/ plays under the voice when there is one.
"""
import json
import logging
import random
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

import anthropic

from . import config, planner, render

log = logging.getLogger("voiceover")

VISUAL_REFS = ("ดูนี่", "ดูสิ", "ดูตรงนี้", "แบบนี้นะ", "อันนี้", "ตรงนี้", "เห็นไหม", "เห็นมั้ย", "ตามที่เห็น")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------- voice lines --

def ensure_snips(con, product, transcribe_row, limit=None):
    """Transcribe the product's talking clips (a few per run) and cut them into voice lines."""
    limit = config.VOICE_TRANSCRIBE_PER_RUN if limit is None else limit
    todo = con.execute("""SELECT * FROM sources WHERE product=? AND kind='talk' AND missing=0
                          AND status!='promo_expired' AND transcript_json IS NULL ORDER BY id LIMIT ?""",
                       (product, limit)).fetchall()
    for row in todo:
        try:
            segs = transcribe_row(row)
            con.execute("UPDATE sources SET transcript_json=? WHERE id=?", (json.dumps(segs, ensure_ascii=False), row["id"]))
            con.commit()
        except Exception as e:
            log.warning("transcribe %s failed: %s", row["path"], e)
    rows = con.execute("""SELECT s.id, s.transcript_json FROM sources s WHERE s.product=? AND s.kind='talk'
                          AND s.missing=0 AND s.status!='promo_expired' AND s.transcript_json IS NOT NULL
                          AND NOT EXISTS (SELECT 1 FROM voice_snips v WHERE v.source_id=s.id)""", (product,)).fetchall()
    for r in rows:
        segs = json.loads(r["transcript_json"])
        cur = None
        for s, e, t in segs:
            t = (t or "").strip()
            if not t:
                continue
            if any(v in t for v in VISUAL_REFS):   # never glue a "look at this" line onto a good one
                if cur:
                    _add_snip(con, r["id"], product, cur)
                cur = None
                continue
            if cur and (e - cur[0] <= config.VOICE_SNIP_MAX) and (cur[1] - cur[0] < config.VOICE_SNIP_MIN) and s - cur[1] < 0.8:
                cur = [cur[0], e, cur[2] + " " + t]
            else:
                if cur:
                    _add_snip(con, r["id"], product, cur)
                cur = [s, e, t]
        if cur:
            _add_snip(con, r["id"], product, cur)
        con.commit()


def _add_snip(con, source_id, product, snip):
    s, e, text = snip
    if e - s < 1.2:
        return
    visual = int(any(v in text for v in VISUAL_REFS))
    con.execute("INSERT OR IGNORE INTO voice_snips(source_id, product, start, end, text, visual_ref) VALUES (?,?,?,?,?,?)",
                (source_id, product, round(s, 2), round(e, 2), text, visual))


def available_snips(con, product, channel_id, expired):
    since = (datetime.now(timezone.utc) - timedelta(days=config.VOICE_COOLDOWN_DAYS)).isoformat()
    rows = con.execute("""SELECT v.*, s.path FROM voice_snips v JOIN sources s ON s.id=v.source_id
                          WHERE v.product=? AND s.missing=0 AND v.visual_ref=0
                          AND v.id NOT IN (SELECT snip_id FROM voice_uses WHERE channel_id=? AND used_at>=?)""",
                       (product, channel_id, since)).fetchall()
    return [dict(r) for r in rows if not planner.mentions_expired(r["text"], expired)]


PICK_SYSTEM = """คุณเป็นคนตัดต่อเสียงพากย์คลิป TikTok ขายของ
มีประโยคเสียงพูดจริงของแบรนด์ (แต่ละอันมี id, ความยาว, ข้อความ) ให้เลือกและเรียงเป็นเสียงพากย์ 1 คลิป
ที่ฟังต่อกันรู้เรื่อง เหมือนพูดรวดเดียว: เปิดด้วยประโยคดึงความสนใจ → จุดเด่น/วิธีใช้ 2-3 เรื่อง → ปิดชวนกดตะกร้า
- ความยาวรวม {lo}-{hi} วินาที
- ห้ามเลือกประโยคที่ขาดกลางคัน ฟังไม่จบ หรืออ้างถึงภาพ ("อันนี้", "ตรงนี้")
- ห้ามเลือกประโยคพูดซ้ำความหมายเดียวกัน
- ห้ามเลือกประโยคที่ฟังแล้วไม่มั่นใจหรือลบ เช่น "ไม่รู้ยังมีไหม", "ไม่แน่ใจ", "หมดแล้ว", ประโยคบ่น หรือพูดกับคนหลังกล้อง
- ไม่ให้เลือกชุดเดียวกับชุดที่เคยใช้ (มีให้ดู) ต้องต่างกันอย่างน้อยครึ่งหนึ่ง
ตอบ JSON ล้วน: {{"ids":[...ตามลำดับ], "reason":"..."}}"""


def pick_voice(product, snips, used_combos, brief=None):
    if not snips:
        return []
    api = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    lo, hi = config.VOICE_MIN_SECONDS, config.VOICE_MAX_SECONDS
    listing = "\n".join(f"{s['id']} | {s['end'] - s['start']:.1f}s | {s['text']}" for s in snips[:160])
    prev = "\n".join(used_combos[-15:]) or "-"
    msg = (f"สินค้า: {product}\nประโยคที่ใช้ได้:\n{listing}\n\nชุดที่เคยใช้แล้ว (ห้ามซ้ำ):\n{prev}"
           + (f"\n\nบรีฟเจ้าของแบรนด์ (ให้ประโยคที่เลือกสอดคล้อง):\n{brief}" if brief else ""))
    by_id = {s["id"]: s for s in snips}
    for _ in range(2):
        r = api.messages.create(model=config.CLAUDE_MODEL, max_tokens=8000,
                                system=PICK_SYSTEM.format(lo=lo, hi=hi), messages=[{"role": "user", "content": msg}])
        text = "".join(getattr(b, "text", "") or "" for b in r.content if b.type == "text")
        try:
            ids = [int(i) for i in json.loads(text[text.index("{"): text.rindex("}") + 1])["ids"]]
        except (ValueError, KeyError, TypeError):
            continue
        chosen, seen = [], set()
        for i in ids:
            if i in by_id and i not in seen:
                chosen.append(by_id[i])
                seen.add(i)
        total = sum(s["end"] - s["start"] for s in chosen)
        if chosen and total >= lo * 0.75 and combo_key(chosen) not in used_combos:
            return chosen
        log.info("voice pick not usable (%.1fs, %d lines), retrying", total, len(chosen))
    return []


def combo_key(snips) -> str:
    return ",".join(str(i) for i in sorted(s["id"] for s in snips))


def used_combos(con, product):
    return [r["combo"] for r in con.execute("SELECT combo FROM vo_combos WHERE product=? ORDER BY rowid", (product,))]


# ---------------------------------------------------------- hands footage --

def pick_hands(con, product, need: float, run_reserved: set, allow_broll=False, piece_max=None, repeat=False):
    """product "*" = footage of any product (try-outs only)."""
    rows = con.execute("""
        SELECT g.id, g.source_id, g.start, g.end, s.path, s.width, s.height, s.kind,
               (SELECT COUNT(*) FROM hand_uses h WHERE h.seg_id=g.id) AS uses
        FROM segments g JOIN sources s ON s.id=g.source_id
        WHERE s.kind IN ('hand', ?) AND s.missing=0 AND (?='*' OR s.product=?) AND g.end-g.start >= 1.5""",
        ("broll" if allow_broll else "hand", product, product)).fetchall()
    rows = [dict(r) for r in rows if r["id"] not in run_reserved]
    random.shuffle(rows)
    rows.sort(key=lambda r: (r["kind"] != "hand", r["uses"]))
    picked, total, last_src = [], 0.0, None
    pool = list(rows)
    while total < need:
        if not pool:
            if not (repeat and rows):
                break
            pool = list(rows)        # not enough footage: use the pieces again (a different order)
            random.shuffle(pool)
        nxt = next((r for r in pool if r["source_id"] != last_src), pool[0])
        pool.remove(nxt)
        length = min(nxt["end"] - nxt["start"], piece_max or config.HAND_PIECE_MAX)
        picked.append({**nxt, "len": length})
        total += length
        last_src = nxt["source_id"]
    return picked if total >= need else []


def hands_seconds(con, product, allow_broll=False) -> float:
    r = con.execute("""SELECT COALESCE(SUM(MIN(g.end-g.start, ?)),0) FROM segments g JOIN sources s ON s.id=g.source_id
                       WHERE s.kind IN ('hand', ?) AND s.missing=0 AND s.product=?""",
                    (config.HAND_PIECE_MAX, "broll" if allow_broll else "hand", product)).fetchone()
    return float(r[0] or 0)


# ------------------------------------------------------------------ render --

def _voice_track(snips, fetch, work: Path, name: str) -> tuple[Path, list]:
    """Join the voice lines (short breath between), clean and level them. Returns (wav, transcript)."""
    parts, transcript, t = [], [], 0.0
    gap = 0.18
    for k, s in enumerate(snips):
        src = fetch(s["path"], f"talk{s['source_id']}")
        p = work / f"{name}_v{k}.wav"
        d = s["end"] - s["start"]
        render.ff(["-ss", f"{max(0, s['start'] - 0.05):.3f}", "-t", f"{d + 0.1:.3f}", "-i", str(src), "-vn",
                   "-af", f"aresample=44100,aformat=channel_layouts=stereo,afade=t=in:d=0.03,afade=t=out:st={d + 0.05:.3f}:d=0.05,"
                          f"apad=pad_dur={gap}", str(p)])
        parts.append(p)
        transcript.append((round(t, 2), round(t + d, 2), s["text"]))
        t += d + 0.1 + gap
    lst = work / f"{name}_v.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    joined = work / f"{name}_vjoin.wav"
    render.ff(["-f", "concat", "-safe", "0", "-i", str(lst), str(joined)])
    out = work / f"{name}_voice.wav"
    render.ff(["-i", str(joined), "-af", render.VOICE_CHAIN + ",aresample=44100", str(out)])
    return out, transcript


def _music_bed(lib_files, dbx, dur: float, work: Path, name: str):
    music = [(p, h) for p, h in (lib_files or []) if "/เพลง/" in p and p.lower().endswith((".mp3", ".wav", ".m4a", ".aac"))]
    if not music:
        return None
    path, chash = random.choice(music)
    from . import knowledge
    local = knowledge._cached(dbx, path, chash)
    out = work / f"{name}_music.wav"
    render.ff(["-stream_loop", "-1", "-i", str(local), "-t", f"{dur:.2f}",
               "-af", f"aresample=44100,aformat=channel_layouts=stereo,afade=t=in:d=1,afade=t=out:st={max(0, dur - 1.5):.2f}:d=1.5",
               str(out)])
    return out


def build(con, dbx, fetch, product, ci, channel_id, work: Path, expired, brief, sfx_files, run_reserved: set,
          allow_broll=False, ai_script=None):
    """Make the main video of one voice-over clip. Returns a clip dict like the talking clips, or None.
    ai_script: speak this script (from _บทพูด/) in the AI clone of her voice instead of reusing real lines."""
    snips = [] if ai_script else available_snips(con, product, channel_id, expired)
    if not ai_script and sum(s["end"] - s["start"] for s in snips) < config.VOICE_MIN_SECONDS:
        log.info("voice-over %s: not enough voice lines (%d)", product, len(snips))
        return None
    if hands_seconds(con, product, allow_broll) < config.VOICE_MIN_SECONDS:
        log.info("voice-over %s: not enough hands-on footage in %s/", product, config.HANDS_DIR_NAME)
        return None
    name = f"c{ci}"
    if ai_script:
        from . import ai_voice
        chosen = []
        voice, transcript = ai_voice.track(ai_script, ai_voice.voice_id(con, fetch, work), work, name)
    else:
        chosen = pick_voice(product, snips, used_combos(con, product), brief)
        if not chosen:
            return None
        voice, transcript = _voice_track(chosen, fetch, work, name)
    vdur = render.duration_of(voice)
    if ai_script and allow_broll:   # try-out: any footage of any product will do, repeats are fine
        hands = pick_hands(con, "*", vdur + 0.8, set(), True, repeat=True)
    else:
        hands = pick_hands(con, product, vdur + 0.8, run_reserved, allow_broll)
    if not hands and ai_script:   # AI-voice clips run longer: allow longer pieces, then any footage of the product
        hands = (pick_hands(con, product, vdur + 0.8, run_reserved, True, piece_max=12.0)
                 or pick_hands(con, product, vdur + 0.8, set(), True, piece_max=12.0, repeat=True))
        if hands:
            log.info("voice-over %s: %d footage pieces (some repeated)", product, len(hands))
    if not hands:
        log.info("voice-over %s: hands-on footage too short for %.1fs", product, vdur)
        return None
    pieces = []
    for k, h in enumerate(hands):
        src = fetch(h["path"], f"hand{h['source_id']}")
        if allow_broll:
            log.info("preview: using %s (%s)", PurePosixPath(h["path"]).name, "งานมือ" if f"/{config.HANDS_DIR_NAME}/" in h["path"] else "ฟุตเทจในโฟลเดอร์สินค้า")
        p = work / f"{name}_h{k}.mp4"
        render.cut_piece(src, h["start"], h["start"] + h["len"], h["width"], h["height"], p, audio=False,
                         beauty=False)
        pieces.append(p)
    silent = work / f"{name}_hands.mp4"
    render.concat(pieces, silent)
    sdur = duration_of_video(silent)
    if sdur < vdur:
        log.warning("voice-over %s: joined footage only %.1fs for %.1fs of voice", product, sdur, vdur)
        return None
    main = work / f"{name}_main.mp4"
    dur = vdur + 0.6
    render.ff(["-i", str(silent), "-i", str(voice), "-map", "0:v", "-map", "1:a", "-t", f"{dur:.2f}",
               "-c:v", "copy", "-af", "apad", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
               "-movflags", "+faststart", str(main)])
    for p in pieces:
        p.unlink(missing_ok=True)
    run_reserved.update(h["id"] for h in hands)
    music = _music_bed(sfx_files, dbx, dur, work, name)
    log.info("voice-over clip %d: %s (%.1fs) over %d hands-on pieces%s", ci,
             "AI voice: " + ai_script["hook"][:40] if ai_script else f"{len(chosen)} lines", vdur, len(hands),
             ", with music" if music else "")
    label = "เสียง AI (บทน้องคำ)" if ai_script else f"เสียงพากย์ {len(chosen)} ประโยค"
    return {"no": ci, "vo": True, "ai_voice": bool(ai_script), "ai_script": ai_script,
            "talk": {"path": f"{label} + {config.HANDS_DIR_NAME}"},
            "main": main, "duration": render.duration_of(main), "inserts": [], "boxes": [],
            "frames": render.extract_frames(main, 8, work / f"frames{ci}", dur),
            "transcript": transcript, "vo_snips": [s["id"] for s in chosen], "vo_hands": [h["id"] for h in hands],
            "vo_combo": ("ai:" + __import__("agent.ai_voice", fromlist=["x"]).key_of(ai_script)) if ai_script
            else combo_key(chosen), "music": music}


# ------------------------------------------------------------------ ledger --

def duration_of_video(path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout.strip()
    try:
        return float(out.splitlines()[0])
    except (ValueError, IndexError):
        return render.duration_of(path)


def commit(con, clip, run_id, channel_id):
    t = now_iso()
    con.executemany("INSERT INTO voice_uses(snip_id, channel_id, run_id, clip_no, used_at) VALUES (?,?,?,?,?)",
                    [(s, channel_id, run_id, clip["no"], t) for s in clip["vo_snips"]])
    con.executemany("INSERT INTO hand_uses(seg_id, run_id, clip_no, used_at) VALUES (?,?,?,?)",
                    [(h, run_id, clip["no"], t) for h in clip["vo_hands"]])
    product = con.execute("SELECT product FROM runs WHERE id=?", (run_id,)).fetchone()["product"]
    con.execute("INSERT OR IGNORE INTO vo_combos(product, combo) VALUES (?,?)", (product, clip["vo_combo"]))
    con.commit()


def retire_used_hands(con, dbx):
    """Move hands-on files whose pieces have all been used back to the product folder (→ insert footage)."""
    rows = con.execute("""SELECT s.id, s.path, s.product FROM sources s WHERE s.kind='hand' AND s.missing=0
                          AND EXISTS (SELECT 1 FROM segments g WHERE g.source_id=s.id)
                          AND NOT EXISTS (SELECT 1 FROM segments g WHERE g.source_id=s.id
                                          AND NOT EXISTS (SELECT 1 FROM hand_uses h WHERE h.seg_id=g.id))""").fetchall()
    for r in rows:
        dest = f"{config.DROPBOX_ROOT.rstrip('/')}/{r['product']}/{PurePosixPath(r['path']).name}"
        try:
            dbx.files_move_v2(r["path"], dest, autorename=True)
            con.execute("UPDATE sources SET missing=1 WHERE id=?", (r["id"],))
            con.commit()
            log.info("hands-on file used up, moved to inserts: %s", dest)
        except Exception as e:
            log.warning("could not move %s: %s", r["path"], e)
