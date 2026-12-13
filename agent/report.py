"""Write the ledger back to Dropbox as files a person can open.

  <root>/_บันทึกการใช้คลิป.csv   every file / piece / photo that went into a clip
  <root>/_ฟุตเทจคงเหลือ.txt      per product and per file: used or still free
"""
import csv
import io
import logging
from datetime import datetime
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo

from . import config, dropbox_src

log = logging.getLogger("report")


def _channel(con, run_id, clip_no):
    row = con.execute("SELECT channel_id FROM posts WHERE run_id=? AND clip_no=?", (run_id, clip_no)).fetchone()
    if not row:
        return "ทดลอง (ไม่ได้โพสต์)" if config.DRY_RUN else ""
    names = dict(zip(config.BUFFER_CHANNEL_IDS, config.BUFFER_CHANNEL_NAMES))
    return names.get(row["channel_id"], row["channel_id"])


def usage_csv(con) -> str:
    rows = []
    for r in con.execute("""SELECT r.run_date, r.id run_id, s.clip_no, s.product, s.path, s.duration
                            FROM sources s JOIN runs r ON r.id=s.run_id WHERE s.kind='talk' AND s.status='used'"""):
        rows.append((r["run_date"], r["run_id"], r["clip_no"], r["product"], "คลิปพูด (คลิปหลัก)",
                     PurePosixPath(r["path"]).name, "ทั้งไฟล์", r))
    for r in con.execute("""SELECT r.run_date, r.id run_id, g.clip_no, s.product, s.path, g.start, g.end
                            FROM segments g JOIN sources s ON s.id=g.source_id JOIN runs r ON r.id=g.run_id
                            WHERE g.status='used'"""):
        rows.append((r["run_date"], r["run_id"], r["clip_no"], r["product"], "ฟุตเทจแทรก",
                     PurePosixPath(r["path"]).name, f"{r['start']:.1f}-{r['end']:.1f} วิ", r))
    for r in con.execute("""SELECT r.run_date, r.id run_id, u.clip_no, i.product, i.path
                            FROM image_uses u JOIN images i ON i.id=u.image_id JOIN runs r ON r.id=u.run_id
                            WHERE r.status IN ('done','partial')"""):
        rows.append((r["run_date"], r["run_id"], r["clip_no"], r["product"], "รูปแทรก",
                     PurePosixPath(r["path"]).name, "", r))
    rows.sort(key=lambda x: (-x[1], x[2], x[4]))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["วันที่", "สินค้า", "คลิปที่", "ช่อง TikTok", "ประเภท", "ไฟล์", "ช่วงที่ใช้"])
    for date, run_id, clip_no, product, kind, name, span, _ in rows:
        w.writerow([date, product, clip_no, _channel(con, run_id, clip_no), kind, name, span])
    return "﻿" + buf.getvalue()


def status_txt(con) -> str:
    now = datetime.now(ZoneInfo(config.TIMEZONE)).strftime("%Y-%m-%d %H:%M")
    out = [f"ฟุตเทจคงเหลือ  (อัปเดต {now})",
           f"1 วันใช้คลิปพูด {config.CLIPS_PER_RUN} คลิปของสินค้าเดียวกัน (คลิปละ 1 ช่อง) + ฟุตเทจ/รูปแทรก", ""]
    last = {r["product"]: r["d"] for r in con.execute(
        "SELECT product, MAX(run_date) d FROM runs WHERE status IN ('done','partial') GROUP BY product")}
    srcs = con.execute("""
        SELECT s.*, COALESCE(SUM(CASE WHEN g.status='free' THEN g.end-g.start END),0) free_b,
               COALESCE(SUM(CASE WHEN g.status='used' THEN g.end-g.start END),0) used_b
        FROM sources s LEFT JOIN segments g ON g.source_id=s.id
        WHERE s.missing=0 GROUP BY s.id ORDER BY s.product, s.kind DESC, s.path""").fetchall()
    imgs = con.execute("SELECT product, SUM(expired=0) n, SUM(expired) x, SUM(use_count) u FROM images WHERE missing=0 GROUP BY product").fetchall()
    img_by = {r["product"]: r for r in imgs}
    products = {}
    for r in srcs:
        products.setdefault(r["product"], []).append(r)
    for p in img_by:
        products.setdefault(p, [])
    for product, files in products.items():
        talks = [f for f in files if f["kind"] == "talk"]
        free_t = sum(1 for f in talks if f["status"] == "free")
        free_b = sum(f["free_b"] for f in files if f["kind"] == "broll")
        ir = img_by.get(product)
        days = free_t // config.CLIPS_PER_RUN
        flag = "  ⚠️ คลิปพูดไม่พอสำหรับ 3 ช่อง เติมได้เลย" if free_t < config.CLIPS_PER_RUN else ""
        out.append(f"■ {product}: คลิปพูดเหลือ {free_t}/{len(talks)} (พอ ~{days} วัน) | ฟุตเทจแทรกเหลือ {free_b:.0f} วิ"
                   f" | รูป {ir['n'] if ir else 0} รูป" + (f" (ตัดรูปโปรหมดแล้ว {ir['x']})" if ir and ir["x"] else "")
                   + f" | ใช้ล่าสุด {last.get(product, '-')}{flag}")
        for f in files:
            name = PurePosixPath(f["path"]).name
            if f["kind"] == "talk":
                state = {"free": "ยังไม่ใช้", "used": "ใช้แล้ว", "reserved": "กำลังใช้",
                         "promo_expired": "ไม่ใช้ (พูดถึงโปรที่หมดแล้ว)"}.get(f["status"], f["status"])
                out.append(f"    [คลิปพูด]   {name:36s} {f['duration'] or 0:5.0f} วิ (พูด {f['speech_secs'] or 0:.0f} วิ)  {state}")
            else:
                state = "ยังไม่ใช้" if f["used_b"] == 0 else ("ใช้หมดแล้ว" if f["free_b"] < config.SEG_MIN else "ใช้ไปบางส่วน")
                out.append(f"    [ฟุตเทจแทรก] {name:36s} {f['duration'] or 0:5.0f} วิ  ใช้ {f['used_b']:3.0f}  เหลือ {f['free_b']:3.0f}  {state}")
        out.append("")
    return "\n".join(out)


def publish(con, dbx):
    """Never let reporting break the run."""
    try:
        root = config.DROPBOX_LOG_PATH.rstrip("/")
        dropbox_src.upload_text(dbx, usage_csv(con), f"{root}/_บันทึกการใช้คลิป.csv")
        dropbox_src.upload_text(dbx, status_txt(con), f"{root}/_ฟุตเทจคงเหลือ.txt")
    except Exception as e:
        log.warning("could not write ledger files to Dropbox: %s", e)
