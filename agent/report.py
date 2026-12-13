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
    out = [f"ฟุตเทจคงเหลือ  (อัปเดต {now} โดย {config.AGENT_NAME})",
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


# ------------------------------------------------------------ weekly plan --

WEEKDAYS_TH = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]


def weekly_plan(con, post_date: str, paused=frozenset()):
    """How many talking clips each product needs so posting can run until the next Sunday.

    Called from the Friday-evening run (whose clips post on Saturday). Clips already made in
    this run are not counted again; the days still to cover are the day after `post_date`
    up to and including the following Sunday. Products take turns least-recently-posted
    first, `MAX_PRODUCTS_PER_DAY` a day, `CLIPS_PER_RUN` talking clips per turn.
    """
    from datetime import date, timedelta
    from . import planner

    d0 = date.fromisoformat(post_date)
    end = d0 + timedelta(days=(6 - d0.weekday()) or 7)        # next Sunday after the posting day
    if (end - d0).days < 7:
        end += timedelta(days=7)
    days = [d0 + timedelta(days=i) for i in range(1, (end - d0).days + 1)]

    st = planner.stock(con)
    products = [r["product"] for r in con.execute(
        "SELECT DISTINCT product FROM sources WHERE kind='talk' AND missing=0 ORDER BY product")
        if r["product"] not in paused]
    free = {p: st.get(p, {}).get("talk", 0) for p in products}
    last = {r["product"]: r["last"] for r in con.execute(
        "SELECT product, MAX(started_at) last FROM runs WHERE status IN ('done','partial') GROUP BY product")}
    order = sorted(products, key=lambda p: (last.get(p) or "", -free[p]))
    per_day = config.MAX_PRODUCTS_PER_DAY or len(products)
    clips = config.CLIPS_PER_RUN

    need = {p: 0 for p in products}
    left = dict(free)
    runs_out = {}
    schedule = []
    i = 0
    for d in days:
        today = []
        for _ in range(min(per_day, len(order))):
            p = order[i % len(order)]
            i += 1
            today.append(p)
            need[p] += clips
            if left[p] < clips and p not in runs_out:
                runs_out[p] = d
            left[p] -= clips
        schedule.append((d, today))

    def th(d):
        return f"{WEEKDAYS_TH[d.weekday()]} {d.day}/{d.month}"

    total_short = sum(max(0, need[p] - free[p]) for p in products)
    lines = [f"สรุปคลิปพูด สำหรับลง {th(days[0])} – {th(days[-1])} ({len(days)} วัน)",
             f"วันละ {per_day} สินค้า × {clips} ช่อง = {per_day * clips} คลิปพูดต่อวัน", ""]
    for p in sorted(products, key=lambda p: -(need[p] - free[p])):
        short = max(0, need[p] - free[p])
        mark = f"ต้องถ่ายเพิ่ม {short} คลิป" if short else "พอแล้ว ✅"
        out = f" (คลิปไม่พอตั้งแต่ {th(runs_out[p])})" if p in runs_out else ""
        lines.append(f"• {p}: เหลือ {free[p]} | ต้องใช้ {need[p]} | {mark}{out}")
    lines += ["", f"รวมต้องถ่ายเพิ่ม {total_short} คลิป" if total_short else "คลิปพอถึงวันอาทิตย์หน้าแล้ว ✅",
              "", "ลำดับที่คาดว่าจะลง:"]
    lines += [f"  {th(d)}: {', '.join(ps)}" for d, ps in schedule]
    if paused:
        lines += ["", "พักไว้ (สินค้าขาด ไม่ลงคลิป ไม่ต้องถ่ายเพิ่ม): " + ", ".join(sorted(paused))]
    lines += ["", f"นับเฉพาะคลิปพูดที่ใช้ได้ (พูดอย่างน้อย {config.MIN_MAIN_SPEECH:.0f} วิ ไม่พูดถึงโปรที่หมดแล้ว)",
              "เพิ่มคลิปในโฟลเดอร์สินค้าเดิมได้เลย น้องจะใช้ในรอบ 19:00 ถัดไป", "", f"— {config.AGENT_NAME}"]
    title = (f"📋 สรุปคลิปรายสัปดาห์: ต้องถ่ายเพิ่ม {total_short} คลิป" if total_short
             else "📋 สรุปคลิปรายสัปดาห์: คลิปพอแล้ว")
    data = {p: {"free": free[p], "need": need[p], "short": max(0, need[p] - free[p]),
                "runs_out": runs_out.get(p), "runs_out_th": th(runs_out[p]) if p in runs_out else ""}
            for p in products}
    return title, "\n".join(lines), data


def weekly(con, dbx, post_date: str, publish_idea, kfiles=None):
    """Run the weekly summary when due. Never breaks the run."""
    from datetime import date
    try:
        due = date.fromisoformat(post_date).weekday() == (config.WEEKLY_REPORT_WEEKDAY + 1) % 7
        if not (due or config.WEEKLY_REPORT_NOW):
            return
        from . import planner, scriptwriter
        kfiles = kfiles or {}
        paused = planner.paused_products(dbx, kfiles)
        title, text, data = weekly_plan(con, post_date, paused)
        log.info("%s\n%s", title, text)
        try:
            dropbox_src.upload_text(dbx, text, f"{config.DROPBOX_LOG_PATH.rstrip('/')}/_สรุปคลิปรายสัปดาห์.txt")
        except Exception as e:
            log.warning("could not write weekly summary to Dropbox: %s", e)
        if not config.DRY_RUN or config.WEEKLY_REPORT_NOW:
            if not config.SCRIPT_ONLY:
                publish_idea(title, text)
            expired = {p: planner.flag_lines(dbx, kfiles, p, config.EXPIRED_PROMO_FILE) or [] for p in data}
            try:
                scriptwriter.write_all(con, dbx, kfiles, data, expired, publish_idea)
            except Exception as e:
                log.warning("scriptwriter failed: %s", e)
    except Exception as e:
        log.warning("weekly summary failed: %s", e)
