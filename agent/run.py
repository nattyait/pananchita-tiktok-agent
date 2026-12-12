"""Daily run: Video Editor -> Content Editor -> Video Editor -> Publisher.

python -m agent.run            # full run (what the Railway cron calls)
python -m agent.run --status   # show footage left per product
"""
import json
import logging
import shutil
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import buffer_pub, config, content_editor, dropbox_src, knowledge, planner, render, report
from .db import connect, now_iso

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("run")


def main():
    con = connect()
    if "--status" in sys.argv:
        print(report.status_txt(con))
        return 0

    tz = ZoneInfo(config.TIMEZONE)
    today = datetime.now(tz).strftime("%Y-%m-%d")
    if not config.FORCE and con.execute("SELECT 1 FROM runs WHERE run_date=? AND status IN ('done','partial')", (today,)).fetchone():
        log.info("already ran today (%s); set FORCE=1 to run again", today)
        return 0
    if not config.DRY_RUN and len(config.BUFFER_CHANNEL_IDS) < config.CLIPS_PER_RUN:
        raise SystemExit(f"BUFFER_CHANNEL_IDS needs {config.CLIPS_PER_RUN} channel ids")

    dbx = dropbox_src.client()
    kfiles = planner.sync_index(con, dbx)

    product, free = planner.pick_product(con)
    if not product:
        msg = "ฟุตเทจไม่พอทำคลิปวันนี้ (ต้องมีอย่างน้อย %.0f วินาทีต่อสินค้า) คงเหลือ: %s" % (
            config.CLIP_SECONDS * config.CLIPS_PER_RUN, ", ".join(f"{p} {s:.0f}s" for p, s in free.items()) or "ไม่มี")
        log.warning(msg)
        con.execute("INSERT INTO runs(run_date, started_at, status, note) VALUES (?,?,?,?)", (today, now_iso(), "exhausted", msg))
        con.commit()
        report.publish(con, dbx)
        if not config.DRY_RUN:
            buffer_pub.create_idea("⚠️ ฟุตเทจหมด – เติมคลิปใน Dropbox", msg)
        return 1

    run_id = con.execute("INSERT INTO runs(run_date, started_at, product, status) VALUES (?,?,?,?)",
                         (today, now_iso(), product, "running")).lastrowid
    con.commit()
    log.info("run %s: product=%s", run_id, product)
    work = config.WORK_DIR / f"run{run_id}"
    work.mkdir(parents=True, exist_ok=True)

    try:
        clips = planner.allocate(con, product, run_id)

        # ---- Video Editor: download only the takes we need, cut, join
        src_cache = {}
        for ci, clip in enumerate(clips, 1):
            parts = []
            for si, seg in enumerate(clip["segments"]):
                if seg["source_id"] not in src_cache:
                    srow = con.execute("SELECT * FROM sources WHERE id=?", (seg["source_id"],)).fetchone()
                    local = work / "src" / f"{seg['source_id']}{Path(srow['path']).suffix}"
                    dropbox_src.download(dbx, srow["path"], local)
                    src_cache[seg["source_id"]] = (local, srow)
                local, srow = src_cache[seg["source_id"]]
                part = work / f"c{ci}_{si:02d}.mp4"
                render.cut_segment(local, seg["start"], seg["end"], srow["width"], srow["height"], bool(srow["has_audio"]), part)
                parts.append(part)
            clip["raw"] = work / f"clip{ci}_raw.mp4"
            render.concat(parts, clip["raw"])
            clip["duration"] = clip["secs"]
            clip["frames"] = render.extract_frames(clip["raw"], 6, work / f"frames{ci}", clip["secs"])
        shutil.rmtree(work / "src", ignore_errors=True)

        # ---- Content Editor
        duration = min(c["duration"] for c in clips)
        kb = (knowledge.blocks(dbx, kfiles.get(config.BRAND_KEY, []), "ข้อมูลแบรนด์ (ใช้กับทุกสินค้า)")
              + knowledge.blocks(dbx, kfiles.get(product, []), f"ข้อมูลสินค้า: {product}"))
        plans = content_editor.write_content(product, clips, duration, kb)

        # ---- Video Editor: put the text on
        for ci, (clip, plan) in enumerate(zip(clips, plans), 1):
            ass = work / f"clip{ci}.ass"
            render.build_ass(plan, clip["duration"], ass)
            clip["final"] = work / f"{today}_{product}_{ci}.mp4"
            render.burn_text(clip["raw"], ass, clip["final"])
            clip["plan"] = plan

        # ---- keep a copy for review
        if config.DROPBOX_OUTPUT_PATH:
            folder = f"{config.DROPBOX_OUTPUT_PATH.rstrip('/')}/{today}_{product}"
            notes = []
            for ci, clip in enumerate(clips, 1):
                dropbox_src.upload(dbx, clip["final"], f"{folder}/{clip['final'].name}")
                notes.append(f"คลิป {ci} ({clip['plan'].get('angle', '')})\n{clip['plan'].get('caption', '')}\n")
            (work / "captions.txt").write_text("\n".join(notes), encoding="utf-8")
            dropbox_src.upload(dbx, work / "captions.txt", f"{folder}/captions.txt")

        # ---- Publisher
        ok = 0
        for ci, clip in enumerate(clips, 1):
            channel = config.BUFFER_CHANNEL_IDS[ci - 1] if config.BUFFER_CHANNEL_IDS else None
            if config.DRY_RUN:
                planner.mark(con, run_id, ci, "used")
                ok += 1
                continue
            try:
                asset_id = buffer_pub.upload_video(clip["final"])
                post_id = buffer_pub.create_post(channel, clip["plan"].get("caption", ""), asset_id, buffer_pub.due_time(ci - 1))
                planner.mark(con, run_id, ci, "used")
                con.execute("INSERT INTO posts(run_id, clip_no, channel_id, asset_id, buffer_post_id, caption, overlay_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
                            (run_id, ci, channel, asset_id, post_id, clip["plan"].get("caption", ""), json.dumps(clip["plan"], ensure_ascii=False), now_iso()))
                con.commit()
                ok += 1
                log.info("clip %d -> channel %s, post %s", ci, channel, post_id)
            except Exception:
                log.exception("publishing clip %d failed; its footage stays unused", ci)
                planner.release(con, run_id, ci)

        state = "done" if ok == len(clips) else ("partial" if ok else "failed")
        con.execute("UPDATE runs SET status=?, note=? WHERE id=?", (state, f"{ok}/{len(clips)} clips posted", run_id))
        con.commit()

        # ---- warn early when a product is about to run out
        need = config.CLIP_SECONDS * config.CLIPS_PER_RUN
        low = {p: s for p, s in planner.free_seconds_by_product(con).items() if s < need}
        if low and not config.DRY_RUN:
            left = [p for p, s in planner.free_seconds_by_product(con).items() if s >= need]
            buffer_pub.create_idea("⚠️ ฟุตเทจใกล้หมด",
                                   "สินค้าที่ทำคลิปไม่ได้แล้ว: " + ", ".join(low) +
                                   "\nสินค้าที่ยังทำได้: " + (", ".join(left) or "ไม่มี — เติมคลิปด่วน"))
        report.publish(con, dbx)
        if state == "done":
            shutil.rmtree(work, ignore_errors=True)
        return 0 if ok else 1
    except Exception as e:
        log.exception("run failed")
        for ci in range(1, config.CLIPS_PER_RUN + 1):
            planner.release(con, run_id, ci)
        con.execute("UPDATE runs SET status='failed', note=? WHERE id=?", (str(e)[:500], run_id))
        con.commit()
        report.publish(con, dbx)
        return 1


if __name__ == "__main__":
    sys.exit(main())
