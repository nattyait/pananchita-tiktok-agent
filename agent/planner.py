"""Index footage, pick today's product, choose main talking clips and inserts."""
import hashlib
import json
import logging
import random

from . import config, dropbox_src, footage
from .db import now_iso

log = logging.getLogger("planner")


def _tmp_name(path):
    return f"src_{hashlib.md5(path.encode()).hexdigest()}{path[path.rfind('.'):]}"


def sync_index(con, dbx):
    """Add new/changed videos and photos from Dropbox to the ledger. Returns knowledge files."""
    videos, knowledge, images = dropbox_src.scan(dbx)

    # ---- photos
    seen_img = set()
    for path, product, chash in images:
        seen_img.add(path)
        con.execute("""INSERT INTO images(path, product, content_hash) VALUES (?,?,?)
                       ON CONFLICT(path) DO UPDATE SET product=excluded.product, content_hash=excluded.content_hash, missing=0""",
                    (path, product, chash))
    for row in con.execute("SELECT id, path FROM images WHERE missing=0").fetchall():
        if row["path"] not in seen_img:
            con.execute("UPDATE images SET missing=1 WHERE id=?", (row["id"],))
    con.commit()

    # ---- videos
    seen = set()
    for path, product, chash in videos:
        seen.add(path)
        row = con.execute("SELECT id, content_hash FROM sources WHERE path=?", (path,)).fetchone()
        if row and row["content_hash"] == chash:
            con.execute("UPDATE sources SET missing=0, product=? WHERE id=?", (product, row["id"]))
            continue
        if row:  # replaced file: forget its unused pieces, keep the used history
            con.execute("DELETE FROM segments WHERE source_id=? AND status='free'", (row["id"],))
        log.info("indexing %s", path)
        local = config.WORK_DIR / "index" / _tmp_name(path)
        try:
            dropbox_src.download(dbx, path, local)
            info = footage.probe(local)
            speech = footage.speech_ranges(local) if info["has_audio"] else []
            hands = f"/{config.HANDS_DIR_NAME}/" in path
            kind = "hand" if hands else footage.classify(info["duration"], speech)
            if kind == "talk":
                segs = []
            elif hands:
                segs = footage.segments_for(info["duration"], footage.scene_cuts(local), config.HAND_SEG_MIN, config.HAND_SEG_MAX)
            else:
                segs = footage.segments_for(info["duration"], footage.scene_cuts(local))
        finally:
            local.unlink(missing_ok=True)
        vals = (product, chash, info["duration"], info["width"], info["height"], int(info["has_audio"]),
                kind, json.dumps(speech), sum(e - s for s, e in speech), now_iso())
        if row:
            sid = row["id"]
            con.execute("""UPDATE sources SET product=?, content_hash=?, duration=?, width=?, height=?, has_audio=?,
                           kind=?, speech_json=?, speech_secs=?, indexed_at=?, missing=0, status='free' WHERE id=?""", vals + (sid,))
        else:
            sid = con.execute("""INSERT INTO sources(product, content_hash, duration, width, height, has_audio,
                                 kind, speech_json, speech_secs, indexed_at, path) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                              vals + (path,)).lastrowid
        con.executemany("INSERT INTO segments(source_id, start, end) VALUES (?,?,?)", [(sid, s, e) for s, e in segs])
        con.commit()
        log.info("  %s: %s %.1fs (speech %.1fs), %d insert pieces", product, kind, info["duration"],
                 sum(e - s for s, e in speech), len(segs))
    for row in con.execute("SELECT id, path FROM sources WHERE missing=0").fetchall():
        if row["path"] not in seen:
            con.execute("UPDATE sources SET missing=1 WHERE id=?", (row["id"],))
    con.commit()
    return knowledge


# ------------------------------------------------------------------ choose --

def free_talks(con, product=None):
    q = "SELECT * FROM sources WHERE kind='talk' AND status='free' AND missing=0 AND speech_secs >= ?"
    args = (config.MIN_MAIN_SPEECH,)
    if product:
        q += " AND product=?"
        args = (config.MIN_MAIN_SPEECH, product)
    return con.execute(q + " ORDER BY path", args).fetchall()


def stock(con):
    """{product: {"talk": n_free_talk_clips, "broll": free_insert_seconds, "images": n}}"""
    out = {}
    for r in con.execute("SELECT product, COUNT(*) n FROM sources WHERE kind='talk' AND status='free' AND missing=0 "
                         "AND speech_secs >= ? GROUP BY product", (config.MIN_MAIN_SPEECH,)):
        out.setdefault(r["product"], {"talk": 0, "broll": 0.0, "images": 0})["talk"] = r["n"]
    for r in con.execute("""SELECT s.product, SUM(g.end-g.start) secs FROM segments g JOIN sources s ON s.id=g.source_id
                            WHERE g.status='free' AND s.missing=0 GROUP BY s.product"""):
        out.setdefault(r["product"], {"talk": 0, "broll": 0.0, "images": 0})["broll"] = r["secs"] or 0
    for r in con.execute("SELECT product, COUNT(*) n FROM images WHERE missing=0 AND expired=0 GROUP BY product"):
        out.setdefault(r["product"], {"talk": 0, "broll": 0.0, "images": 0})["images"] = r["n"]
    return out


def pick_product(con):
    st = stock(con)
    if config.PRODUCT_ONLY:
        p = config.PRODUCT_ONLY
        return (p if st.get(p, {}).get("talk") else None), st
    last_used = {r["product"]: r["last"] for r in con.execute(
        "SELECT product, MAX(started_at) AS last FROM runs WHERE status IN ('done','partial') GROUP BY product")}
    full = [p for p, v in st.items() if v["talk"] >= config.CLIPS_PER_RUN]
    pool = full or [p for p, v in st.items() if v["talk"] > 0]
    if not pool:
        return None, st
    pool.sort(key=lambda p: (last_used.get(p) or "", -st[p]["talk"]))
    return pool[0], st


def _norm(text):
    import re
    thai_digits = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
    return re.sub(r"[\s,.\-–:]+", "", (text or "").translate(thai_digits).lower())


def mentions_expired(text, expired):
    t = _norm(text)
    return any(_norm(e) and _norm(e) in t for e in expired)


def apply_expired(con, product, expired):
    """Flag photos / talking clips of this product that show or mention an ended promotion.
    Re-evaluated every run, so removing a line from the file brings them back."""
    for r in con.execute("SELECT id, promo FROM images WHERE product=? AND promo_checked=1", (product,)).fetchall():
        con.execute("UPDATE images SET expired=? WHERE id=?", (int(mentions_expired(r["promo"], expired)), r["id"]))
    for r in con.execute("""SELECT id, status, transcript_json FROM sources WHERE product=? AND kind='talk'
                            AND transcript_json IS NOT NULL AND status IN ('free','promo_expired')""", (product,)).fetchall():
        said = " ".join(seg[2] for seg in json.loads(r["transcript_json"]))
        new = "promo_expired" if mentions_expired(said, expired) else "free"
        if new != r["status"]:
            con.execute("UPDATE sources SET status=? WHERE id=?", (new, r["id"]))
    con.commit()


def choose_talks(con, product, run_id, expired, transcribe_source):
    """Reserve up to CLIPS_PER_RUN talking clips that do not mention an ended promotion.
    transcribe_source(row) -> [(start, end, text)] on the source timeline (cached in the ledger)."""
    chosen = []
    for t in free_talks(con, product):
        if len(chosen) == config.CLIPS_PER_RUN:
            break
        if t["transcript_json"] is None:
            segs = transcribe_source(t)
            con.execute("UPDATE sources SET transcript_json=? WHERE id=?", (json.dumps(segs, ensure_ascii=False), t["id"]))
            con.commit()
        else:
            segs = json.loads(t["transcript_json"])
        said = " ".join(seg[2] for seg in segs)
        if expired and mentions_expired(said, expired):
            log.info("skip %s: mentions an ended promotion", t["path"])
            con.execute("UPDATE sources SET status='promo_expired' WHERE id=?", (t["id"],))
            con.commit()
            continue
        con.execute("UPDATE sources SET status='reserved', run_id=?, clip_no=? WHERE id=?", (run_id, len(chosen) + 1, t["id"]))
        con.commit()
        chosen.append((t, segs))
    return chosen


def rotation(con):
    """Every product that still has talking clips, least recently posted first."""
    st = stock(con)
    last_used = {r["product"]: r["last"] for r in con.execute(
        "SELECT product, MAX(started_at) AS last FROM runs WHERE status IN ('done','partial') GROUP BY product")}
    pool = [p for p, v in st.items() if v["talk"] > 0]
    if config.VOICEOVER_ON:   # products out of talking clips can still go out as voice-over clips
        for r in con.execute("""
                SELECT s.product, SUM(MIN(g.end-g.start, ?)) AS secs FROM segments g JOIN sources s ON s.id=g.source_id
                WHERE s.kind='hand' AND s.missing=0 GROUP BY s.product""", (config.HAND_PIECE_MAX,)):
            has_voice = con.execute("SELECT 1 FROM sources WHERE product=? AND kind='talk' AND missing=0 LIMIT 1",
                                    (r["product"],)).fetchone()
            if r["product"] not in pool and (r["secs"] or 0) >= config.VOICE_MIN_SECONDS and has_voice:
                pool.append(r["product"])
    pool.sort(key=lambda p: (last_used.get(p) or "", -st.get(p, {}).get("talk", 0)))
    return pool


def reserve_talks(con, product, run_id):
    talks = free_talks(con, product)[: config.CLIPS_PER_RUN]
    for i, t in enumerate(talks, 1):
        con.execute("UPDATE sources SET status='reserved', run_id=?, clip_no=? WHERE id=?", (run_id, i, t["id"]))
    con.commit()
    return talks


# ----------------------------------------------------------------- inserts --

def plan_slots(duration: float, junctions: list[float], ratio=None, gap=None):
    """Where to lay inserts over the main clip (output timeline). Prefer the jump cuts."""
    start_min, end_max = 2.5, duration - 3.0
    budget = (ratio or config.BROLL_RATIO) * duration
    gap = gap or config.BROLL_GAP
    cands = sorted({round(j, 2) for j in junctions if start_min <= j <= end_max - config.BROLL_MIN})
    # add evenly spaced spots so long uncut stretches also get covered
    t = start_min
    while t <= end_max - config.BROLL_MIN:
        if all(abs(t - c) > 2.0 for c in cands):
            cands.append(round(t, 2))
        t += 3.5 if ratio else 5.0
    cands.sort()
    slots, last_end, used = [], -99.0, 0.0
    for c in cands:
        if c - last_end < gap:
            continue
        length = round(random.uniform(config.BROLL_MIN, config.BROLL_MAX), 2)
        length = min(length, end_max - c)
        if length < config.BROLL_MIN or used + length > budget:
            continue
        slots.append((c, round(c + length, 2)))
        last_end, used = c + length, used + length
    return slots


def fill_slots(con, product, run_id, clip_no, slots, used_images: set):
    """Give each slot a free insert piece (video) or a photo. Alternates when both exist."""
    pieces = con.execute("""
        SELECT g.id, g.source_id, g.start, g.end, s.path, s.width, s.height
        FROM segments g JOIN sources s ON s.id = g.source_id
        WHERE g.status='free' AND s.missing=0 AND s.product=? AND s.kind!='hand' ORDER BY RANDOM()""", (product,)).fetchall()
    pieces = [dict(p) for p in pieces]
    # inserts are small and short: when the unused ones run out, reuse used pieces (they are not split again)
    reused = [dict(p, reuse=True) for p in con.execute("""
        SELECT g.id, g.source_id, g.start, g.end, s.path, s.width, s.height
        FROM segments g JOIN sources s ON s.id = g.source_id
        WHERE g.status='used' AND s.missing=0 AND s.product=? AND s.kind!='hand' ORDER BY RANDOM()""", (product,)).fetchall()]
    imgs = [dict(r) for r in con.execute(
        "SELECT * FROM images WHERE product=? AND missing=0 AND expired=0 ORDER BY use_count, RANDOM()", (product,)).fetchall()
        if r["id"] not in used_images]
    plan, last_src = [], None
    for i, (s, e) in enumerate(slots):
        need = e - s
        want_image = bool(imgs) and (i % 2 == 1 or not pieces)
        piece = None
        if not want_image:
            piece = next((p for p in pieces if p["end"] - p["start"] >= need - 0.01 and p["source_id"] != last_src), None) \
                or next((p for p in pieces if p["end"] - p["start"] >= need - 0.01), None)
            if not piece and not imgs:
                piece = next((p for p in reused if p["end"] - p["start"] >= need - 0.01 and p["source_id"] != last_src), None)
                if piece:
                    reused.remove(piece)
                    plan.append({"kind": "video", "at": s, "end": e, "path": piece["path"], "source_id": piece["source_id"],
                                 "seg_id": None, "start": piece["start"], "width": piece["width"], "height": piece["height"]})
                    last_src = piece["source_id"]
                    continue
        if piece:
            pieces.remove(piece)
            cut = round(piece["start"] + need, 3)
            if piece["end"] - cut >= config.SEG_MIN:  # keep the rest for another day
                con.execute("INSERT INTO segments(source_id, start, end) VALUES (?,?,?)", (piece["source_id"], cut, piece["end"]))
            con.execute("UPDATE segments SET end=?, status='reserved', run_id=?, clip_no=? WHERE id=?",
                        (cut, run_id, clip_no, piece["id"]))
            plan.append({"kind": "video", "at": s, "end": e, "path": piece["path"], "source_id": piece["source_id"],
                         "seg_id": piece["id"],
                         "start": piece["start"], "width": piece["width"], "height": piece["height"]})
            last_src = piece["source_id"]
        elif imgs:
            img = imgs.pop(0)
            used_images.add(img["id"])
            con.execute("INSERT INTO image_uses(image_id, run_id, clip_no, at) VALUES (?,?,?,?)", (img["id"], run_id, clip_no, s))
            plan.append({"kind": "image", "at": s, "end": e, "path": img["path"], "image_id": img["id"],
                         "content_hash": img["content_hash"]})
    con.commit()
    return plan


def release_one(con, ins):
    """Give back one planned insert that could not be placed."""
    if ins.get("seg_id"):
        con.execute("UPDATE segments SET status='free', run_id=NULL, clip_no=NULL WHERE id=?", (ins["seg_id"],))
    if ins.get("image_id"):
        con.execute("DELETE FROM image_uses WHERE image_id=? AND at=?", (ins["image_id"], ins["at"]))
    con.commit()


def take_piece(con, product, run_id, clip_no, min_len):
    """Reserve one free footage piece (for the looping video in the header)."""
    row = con.execute("""
        SELECT g.id, g.source_id, g.start, g.end, s.path FROM segments g JOIN sources s ON s.id=g.source_id
        WHERE g.status='free' AND s.missing=0 AND s.product=? AND s.kind!='hand' AND g.end-g.start >= ?
        ORDER BY RANDOM() LIMIT 1""", (product, min_len)).fetchone()
    if not row:   # reuse a used piece (inserts may repeat)
        row = con.execute("""
            SELECT g.id, g.source_id, g.start, g.end, s.path FROM segments g JOIN sources s ON s.id=g.source_id
            WHERE g.status='used' AND s.missing=0 AND s.product=? AND s.kind!='hand' AND g.end-g.start >= ?
            ORDER BY RANDOM() LIMIT 1""", (product, min_len)).fetchone()
        return dict(row) if row else None
    con.execute("UPDATE segments SET status='reserved', run_id=?, clip_no=? WHERE id=?", (run_id, clip_no, row["id"]))
    con.commit()
    return dict(row)


# ------------------------------------------------------------------ commit --

def mark_used(con, run_id, clip_no):
    con.execute("UPDATE sources SET status='used' WHERE run_id=? AND clip_no=? AND status='reserved'", (run_id, clip_no))
    con.execute("UPDATE segments SET status='used' WHERE run_id=? AND clip_no=? AND status='reserved'", (run_id, clip_no))
    con.execute("""UPDATE images SET use_count = use_count + 1, last_run_id=?
                   WHERE id IN (SELECT image_id FROM image_uses WHERE run_id=? AND clip_no=?)""", (run_id, run_id, clip_no))
    con.commit()


def release(con, run_id, clip_no):
    con.execute("UPDATE sources SET status='free', run_id=NULL, clip_no=NULL WHERE run_id=? AND clip_no=? AND status='reserved'", (run_id, clip_no))
    con.execute("UPDATE segments SET status='free', run_id=NULL, clip_no=NULL WHERE run_id=? AND clip_no=? AND status='reserved'", (run_id, clip_no))
    con.execute("DELETE FROM image_uses WHERE run_id=? AND clip_no=?", (run_id, clip_no))
    con.commit()


# ------------------------------------------------------------- flag files --

def flag_lines(dbx, kfiles, product, file_name) -> list[str] | None:
    """Lines of <product>/ข้อมูลสินค้า/<file_name>, or None when the file is not there."""
    from pathlib import PurePosixPath
    from . import knowledge
    for path, chash in kfiles.get(product, []):
        if PurePosixPath(path).name == file_name:
            txt = knowledge._cached(dbx, path, chash).read_text(encoding="utf-8", errors="replace")
            return [ln.strip(" -•\t") for ln in txt.splitlines() if ln.strip(" -•\t")]
    return None


def paused_products(dbx, kfiles) -> set[str]:
    """Products with a สินค้าหมด.txt file: out of stock, no clips and no scripts for now."""
    return {p for p in kfiles if p and not p.startswith("__") and
            (flag_lines(dbx, kfiles, p, config.OUT_OF_STOCK_FILE) is not None
             or flag_lines(dbx, kfiles, p, config.HOLD_FILE) is not None)}


def held_products(dbx, kfiles) -> set[str]:
    """Pre-launch products (รอเปิดตัว.txt): footage is collected but nothing is posted yet."""
    return {p for p in kfiles if p and not p.startswith("__") and
            flag_lines(dbx, kfiles, p, config.HOLD_FILE) is not None}


def new_products(con, kfiles) -> list[str]:
    """Product folders that have never been posted (no run yet), even if clips are already in."""
    names = {p for p in kfiles if p and not p.startswith("_")}
    names |= {r["product"] for r in con.execute("SELECT DISTINCT product FROM images WHERE missing=0")}
    names |= {r["product"] for r in con.execute("SELECT DISTINCT product FROM sources WHERE missing=0")}
    names -= {config.BRAND_KEY, config.SFX_KEY, config.BRAND_MEDIA_KEY}
    old = {r["product"] for r in con.execute("SELECT DISTINCT product FROM runs WHERE status IN ('done','partial')")}
    return sorted(n for n in names if n and not n.startswith("_") and n not in old)

