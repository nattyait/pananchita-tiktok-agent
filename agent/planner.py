"""Index new footage, pick today's product and share unused segments across clips."""
import hashlib
import logging
import random

from . import config, dropbox_src, footage
from .db import now_iso

log = logging.getLogger("planner")


def sync_index(con, dbx):
    """Add new/changed videos from Dropbox to the ledger (downloads each new file once)."""
    videos, knowledge = dropbox_src.scan(dbx)
    for product in {v[1] for v in videos}:
        con.execute("INSERT OR IGNORE INTO products(name, first_seen) VALUES (?,?)", (product, now_iso()))
    con.commit()

    seen = set()
    for path, product, chash in videos:
        seen.add(path)
        row = con.execute("SELECT id, content_hash FROM sources WHERE path=?", (path,)).fetchone()
        if row and row["content_hash"] == chash:
            con.execute("UPDATE sources SET missing=0, product=? WHERE id=?", (product, row["id"]))
            continue
        if row:  # file was replaced: forget its unused segments, keep the used history
            con.execute("DELETE FROM segments WHERE source_id=? AND status='free'", (row["id"],))
        log.info("indexing %s", path)
        local = config.WORK_DIR / "index" / f"src_{hashlib.md5(path.encode()).hexdigest()}{path[path.rfind('.'):]}"
        try:
            dropbox_src.download(dbx, path, local)
            info = footage.probe(local)
            segs = footage.segments_for(info["duration"], footage.scene_cuts(local))
        finally:
            local.unlink(missing_ok=True)
        if row:
            sid = row["id"]
            con.execute("UPDATE sources SET product=?, content_hash=?, duration=?, width=?, height=?, has_audio=?, indexed_at=?, missing=0 WHERE id=?",
                        (product, chash, info["duration"], info["width"], info["height"], int(info["has_audio"]), now_iso(), sid))
        else:
            sid = con.execute("INSERT INTO sources(path, product, content_hash, duration, width, height, has_audio, indexed_at) VALUES (?,?,?,?,?,?,?,?)",
                              (path, product, chash, info["duration"], info["width"], info["height"], int(info["has_audio"]), now_iso())).lastrowid
        con.executemany("INSERT INTO segments(source_id, start, end) VALUES (?,?,?)", [(sid, s, e) for s, e in segs])
        con.commit()
        log.info("  %s: %.1fs, %d segments", product, info["duration"], len(segs))
    # Files that disappeared from Dropbox can no longer be used.
    for row in con.execute("SELECT id, path FROM sources WHERE missing=0").fetchall():
        if row["path"] not in seen:
            con.execute("UPDATE sources SET missing=1 WHERE id=?", (row["id"],))
    con.commit()
    return knowledge


def free_seconds_by_product(con):
    rows = con.execute("""
        SELECT s.product, SUM(g.end - g.start) AS secs, COUNT(*) AS n
        FROM segments g JOIN sources s ON s.id = g.source_id
        WHERE g.status='free' AND s.missing=0
        GROUP BY s.product""").fetchall()
    return {r["product"]: r["secs"] or 0 for r in rows}


def pick_product(con):
    need = config.CLIP_SECONDS * config.CLIPS_PER_RUN
    free = free_seconds_by_product(con)
    candidates = [p for p, secs in free.items() if secs >= need]
    if not candidates:
        return None, free
    last_used = {r["product"]: r["last"] for r in con.execute(
        "SELECT product, MAX(started_at) AS last FROM runs WHERE status IN ('done','partial') GROUP BY product")}
    # Least recently used product first; never-used ones before all others; then most footage left.
    candidates.sort(key=lambda p: (last_used.get(p) or "", -free[p]))
    return candidates[0], free


def allocate(con, product, run_id):
    """Reserve segments for each clip. Consecutive segments come from different takes where possible."""
    rows = con.execute("""
        SELECT g.id, g.source_id, g.start, g.end, s.path
        FROM segments g JOIN sources s ON s.id = g.source_id
        WHERE g.status='free' AND s.missing=0 AND s.product=?""", (product,)).fetchall()
    by_source = {}
    for r in rows:
        by_source.setdefault(r["source_id"], []).append(dict(r))
    for lst in by_source.values():
        random.shuffle(lst)
    order = list(by_source)
    random.shuffle(order)

    clips = [{"segments": [], "secs": 0.0, "last_src": None} for _ in range(config.CLIPS_PER_RUN)]
    turn = 0
    while any(c["secs"] < config.CLIP_SECONDS for c in clips):
        progressed = False
        for ci, clip in enumerate(clips):
            if clip["secs"] >= config.CLIP_SECONDS:
                continue
            # choose a source different from this clip's previous segment, rotating per clip
            srcs = [s for s in order if by_source[s]]
            if not srcs:
                break
            k = (turn + ci) % len(srcs)
            pick = next((s for s in srcs[k:] + srcs[:k] if s != clip["last_src"]), srcs[k])
            seg = by_source[pick].pop()
            remaining = config.CLIP_SECONDS - clip["secs"]
            length = seg["end"] - seg["start"]
            if length > remaining:
                cut = seg["start"] + remaining
                # keep the leftover piece available for future clips if long enough
                if seg["end"] - cut >= config.SEG_MIN:
                    con.execute("INSERT INTO segments(source_id, start, end) VALUES (?,?,?)", (seg["source_id"], round(cut, 3), seg["end"]))
                con.execute("UPDATE segments SET end=? WHERE id=?", (round(cut, 3), seg["id"]))
                seg["end"] = round(cut, 3)
            con.execute("UPDATE segments SET status='reserved', run_id=?, clip_no=? WHERE id=?", (run_id, ci + 1, seg["id"]))
            clip["segments"].append(seg)
            clip["secs"] += seg["end"] - seg["start"]
            clip["last_src"] = pick
            progressed = True
        turn += 1
        if not progressed:
            break
    con.commit()
    return clips


def mark(con, run_id, clip_no, status):
    con.execute("UPDATE segments SET status=? WHERE run_id=? AND clip_no=? AND status='reserved'", (status, run_id, clip_no))
    con.commit()


def release(con, run_id, clip_no):
    con.execute("UPDATE segments SET status='free', run_id=NULL, clip_no=NULL WHERE run_id=? AND clip_no=? AND status='reserved'", (run_id, clip_no))
    con.commit()
