"""Write the ledger back to Dropbox as files a person can open.

  <root>/_บันทึกการใช้คลิป.csv   every piece of footage that went into a clip
  <root>/_ฟุตเทจคงเหลือ.txt      per product and per file: used / left
"""
import csv
import io
import logging
from datetime import datetime
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo

from . import config, dropbox_src

log = logging.getLogger("report")


def _channel_names():
    names = [n.strip() for n in config.BUFFER_CHANNEL_NAMES]
    return {cid: (names[i] if i < len(names) else cid) for i, cid in enumerate(config.BUFFER_CHANNEL_IDS)}


def usage_csv(con) -> str:
    chan = _channel_names()
    rows = con.execute("""
        SELECT r.run_date, s.product, s.path, g.start, g.end, g.clip_no, g.status, r.status AS run_status,
               (SELECT p.channel_id FROM posts p WHERE p.run_id = g.run_id AND p.clip_no = g.clip_no) AS channel
        FROM segments g JOIN sources s ON s.id = g.source_id JOIN runs r ON r.id = g.run_id
        WHERE g.status = 'used'
        ORDER BY r.id DESC, g.clip_no, g.id""").fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["วันที่", "สินค้า", "ไฟล์", "เริ่ม (วินาที)", "จบ (วินาที)", "ความยาว", "คลิปที่", "ช่อง TikTok"])
    for r in rows:
        w.writerow([r["run_date"], r["product"], PurePosixPath(r["path"]).name, f"{r['start']:.1f}", f"{r['end']:.1f}",
                    f"{r['end'] - r['start']:.1f}", r["clip_no"],
                    chan.get(r["channel"], r["channel"] or ("ทดลอง (ไม่ได้โพสต์)" if config.DRY_RUN else ""))])
    return "﻿" + buf.getvalue()  # BOM so Excel/Numbers read Thai correctly


def status_txt(con) -> str:
    need = config.CLIP_SECONDS * config.CLIPS_PER_RUN
    now = datetime.now(ZoneInfo(config.TIMEZONE)).strftime("%Y-%m-%d %H:%M")
    rows = con.execute("""
        SELECT s.product, s.path, s.duration, s.missing,
               COALESCE(SUM(CASE WHEN g.status='free' THEN g.end-g.start END), 0) AS free,
               COALESCE(SUM(CASE WHEN g.status='used' THEN g.end-g.start END), 0) AS used
        FROM sources s LEFT JOIN segments g ON g.source_id = s.id
        GROUP BY s.id ORDER BY s.product, s.path""").fetchall()
    last = {r["product"]: r["d"] for r in con.execute(
        "SELECT product, MAX(run_date) AS d FROM runs WHERE status IN ('done','partial') GROUP BY product")}
    out = [f"ฟุตเทจคงเหลือ  (อัปเดต {now})",
           f"ทำ 1 วัน ต้องใช้ฟุตเทจสินค้าเดียวกัน {need:.0f} วินาที ({config.CLIPS_PER_RUN} คลิป x {config.CLIP_SECONDS:.0f} วิ)", ""]
    products = {}
    for r in rows:
        if r["missing"]:
            continue
        products.setdefault(r["product"], []).append(r)
    for product, files in products.items():
        free = sum(f["free"] for f in files)
        used = sum(f["used"] for f in files)
        days = int(free // need)
        flag = "  ⚠️ ไม่พอทำคลิปแล้ว เติมคลิปได้เลย" if days == 0 else ""
        out.append(f"■ {product}: เหลือ {free:.0f} วิ (ทำได้อีก ~{days} วัน) ใช้ไปแล้ว {used:.0f} วิ"
                   f" | ใช้ล่าสุด {last.get(product, '-')}{flag}")
        for f in files:
            if f["used"] == 0:
                state = "ยังไม่ใช้"
            elif f["free"] < config.SEG_MIN:
                state = "ใช้หมดแล้ว"
            else:
                state = "ใช้ไปบางส่วน"
            out.append(f"    {PurePosixPath(f['path']).name:40s} ยาว {f['duration'] or 0:5.0f} วิ  ใช้ {f['used']:4.0f}  เหลือ {f['free']:4.0f}  {state}")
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
