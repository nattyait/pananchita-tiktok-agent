"""น้องคำ – Scriptwriter: talking-clip scripts for the clips the plan is short of.

Runs right after the Friday footage summary. For every product that will run out
before the next Sunday it writes exactly as many scripts as clips are missing,
using the product knowledge, the brand files (including น้องวิว's "what works"
notes), the ended promotions, and what was already said in earlier clips so the
new scripts take fresh angles. One text file per product goes to
<root>/_บทพูด/<product>.txt (a folder the clip scanner ignores).
"""
import json
import logging
from datetime import date

import anthropic

from . import config, dropbox_src, knowledge

log = logging.getLogger("scriptwriter")

MAX_PER_CALL = 15

SYSTEM = """คุณคือ "{who}" คนเขียนบทพูดคลิป TikTok ของแบรนด์ {brand}
งาน: เขียนบทให้คนหน้ากล้องพูดถือสินค้า คลิปพูดตรงกล้อง แนวตั้ง ยาวพูด 30-45 วินาที (ประมาณ 90-140 คำ)
ภาษาพูดเป็นกันเอง เหมือนเพื่อนแนะนำของดี ไม่ใช่โฆษณาอ่านสคริปต์ ใช้คำลงท้าย "ค่ะ/นะคะ"

แต่ละบทมี:
- angle: มุมที่เล่า 2-6 คำ (เช่น "รีวิวหลังใช้ 1 เดือน", "แก้ปัญหาผมเสีย", "เทียบกับแบบเดิม")
- hook: ประโยคเปิด 3 วินาทีแรก ต้องหยุดนิ้วคนดูได้ (คำถาม ปัญหา ผลลัพธ์ หรือความแปลกใจ) ไม่เกิน 15 คำ
- body: เนื้อหาหลัก 2-3 จุดเด่นที่มีในข้อมูลสินค้าจริงเท่านั้น
- cta: ประโยคปิดชวนกดตะกร้าเหลือง
- show: ระหว่างพูดควรถือ/โชว์อะไร (เช่น "เปิดฝาให้เห็นเนื้อ", "ชูซองใกล้กล้องตอนพูดรส")

กฎ:
- ทุกบทต้องต่างกันจริง ไม่ซ้ำมุม ไม่ซ้ำ hook และไม่ซ้ำกับสิ่งที่เคยพูดในคลิปก่อนๆ (มีให้ดูด้านล่าง)
- ห้ามแต่งสรรพคุณ ตัวเลข หรือรีวิวที่ไม่มีในข้อมูล ห้ามอ้างว่ารักษาโรค
- ห้ามพูดถึงโปรโมชั่น ราคา หรือของแถม (โปรเปลี่ยนบ่อย ให้บอกแค่ "ดูโปรในตะกร้า") และห้ามพูดถึงโปรที่หมดแล้วเด็ดขาด
- ถ้ามีไฟล์ "สิ่งที่ได้ผล" ในข้อมูลแบรนด์ ให้ใช้แนวที่ได้ผลเป็นหลักแต่ยังหลากหลาย

ตอบเป็น JSON ล้วน: {{"scripts":[{{"angle":"...","hook":"...","body":"...","cta":"...","show":"..."}}]}}"""


def _said_before(con, product, limit=12) -> list[str]:
    rows = con.execute("""SELECT transcript_json FROM sources WHERE product=? AND kind='talk'
                          AND transcript_json IS NOT NULL ORDER BY id DESC LIMIT ?""", (product, limit)).fetchall()
    out = []
    for r in rows:
        try:
            said = " ".join(seg[2] for seg in json.loads(r["transcript_json"])).strip()
            if said:
                out.append(said[:400])
        except Exception:
            pass
    return out


PRELAUNCH = ("\nสินค้านี้ยังไม่วางขาย (คลิปถ่ายเก็บไว้ลงตอนเปิดตัว): เขียนแบบสินค้าใหม่/เพิ่งเปิดตัว "
             "เช่น 'กลิ่นใหม่ล่าสุด', 'ออกใหม่' ห้ามระบุวันที่วางขาย ห้ามพูดว่า 'เร็วๆ นี้' หรือ 'รอก่อน' "
             "เพราะคลิปจะลงตอนที่ของพร้อมขายแล้ว ปิดท้ายด้วยชวนกดตะกร้าตามปกติ "
             "ถ้ามีหลายกลิ่น/หลายแบบ ให้กระจายบทให้ครบทุกกลิ่นเท่าๆ กัน และบอกในมุม (angle) ว่าบทนี้ของกลิ่นไหน")


def _photos(con, dbx, product, limit=6) -> list[dict]:
    """A few product photos so the scripts match what the product looks like."""
    import base64
    out = []
    rows = con.execute("SELECT path, content_hash FROM images WHERE product=? AND missing=0 ORDER BY id LIMIT ?",
                       (product, limit)).fetchall()
    for r in rows:
        try:
            raw = knowledge._cached(dbx, r["path"], r["content_hash"] or r["path"].replace("/", "_"))
            out.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.standard_b64encode(knowledge._image_jpeg(raw)).decode()}})
        except Exception as e:
            log.info("photo skipped %s: %s", r["path"], e)
    if out:
        out.insert(0, {"type": "text", "text": f"รูปสินค้า {product}:"})
    return out


BRIEF = ("\n\nบรีฟจากเจ้าของแบรนด์สำหรับสินค้านี้ (สำคัญที่สุด ทำตามบรีฟนี้ก่อนกฎทั่วไป "
         "รวมถึงเรื่องราคา/ความเร่งด่วนที่บรีฟให้พูดได้ ทุกบทต้องมีองค์ประกอบในบรีฟครบ แต่เรียงคำและเปิดเรื่องต่างกัน "
         "ความยาวพูดยืดได้ถึง 60 วินาทีถ้าจำเป็น):\n")


def _ask(api, who, product, n, kb, said, expired, already, prelaunch=False, brief=None) -> list[dict]:
    content = list(kb)
    content.append({"type": "text", "text":
                    f"สินค้า: {product}\nเขียนบทพูด {n} บท ไม่ซ้ำกัน" + (PRELAUNCH if prelaunch else "")
                    + (BRIEF + brief if brief else "")
                    + (f"\nโปรที่หมดแล้ว ห้ามพูดถึง: {', '.join(expired)}" if expired else "")
                    + ("\n\nคำพูดในคลิปที่เคยถ่ายไปแล้ว (ห้ามซ้ำมุม/ประโยคเปิด):\n- " + "\n- ".join(said) if said else "")
                    + ("\n\nประโยคเปิดที่เขียนไปแล้วในรอบนี้ (ห้ามซ้ำ):\n- " + "\n- ".join(already) if already else "")})
    last = None
    for _ in range(2):
        msg = api.messages.create(model=config.CLAUDE_MODEL, max_tokens=16000,
                                  system=SYSTEM.format(who=who, brand=config.BRAND_NAME),
                                  messages=[{"role": "user", "content": content}])
        text = "".join(getattr(b, "text", "") or "" for b in msg.content if b.type == "text")
        try:
            got = json.loads(text[text.index("{"): text.rindex("}") + 1])["scripts"]
            got = [s for s in got if isinstance(s, dict) and s.get("hook")]
            if got:
                return got[:n]
            last = f"empty; stop={msg.stop_reason}; reply={text[:600]!r}"
        except (ValueError, KeyError, TypeError) as e:
            last = f"{type(e).__name__}: {text[:200]!r}"
        log.warning("scriptwriter reply not usable for %s (%s), retrying", product, last)
    raise RuntimeError(f"scriptwriter failed for {product}: {last}")


def _format(product, scripts, info, who, today) -> str:
    out = [f"บทพูด {product}  ·  {len(scripts)} บท  ·  เขียนเมื่อ {today:%d/%m/%Y}",
           ("สินค้ายังไม่เปิดตัว: ถ่ายเก็บไว้ น้องปันจะยังไม่โพสต์จนกว่าจะลบไฟล์ รอเปิดตัว.txt"
            if info.get("prelaunch") else
            f"คลิปพูดเหลือ {info['free']} · ต้องถ่ายเพิ่ม {info['short']}"
            + (f" · คลิปไม่พอตั้งแต่ {info['runs_out_th']}" if info.get("runs_out_th") else "")),
           "",
           "วิธีถ่าย: แนวตั้ง · หน้าตรงกล้อง · ถือสินค้าให้เห็นชัด · พูด 30-45 วินาที",
           f"ไม่ต้องพูดตรงตามบทเป๊ะ ใช้คำของตัวเองได้ · 1 บท = 1 คลิป · ถ่ายเสร็จใส่ในโฟลเดอร์ {product} ได้เลย",
           "=" * 40, ""]
    for i, s in enumerate(scripts, 1):
        out += [f"บทที่ {i}  ·  {s.get('angle', '').strip()}",
                f"🎬 เปิด (3 วิแรก): {s.get('hook', '').strip()}",
                f"💬 พูดต่อ: {s.get('body', '').strip()}",
                f"🛒 ปิด: {s.get('cta', '').strip()}",
                f"📦 ระหว่างพูด: {s.get('show', '').strip()}",
                "", "-" * 40, ""]
    out.append(f"— {who}")
    return "\n".join(out)


def write_all(con, dbx, kfiles, plan: dict, expired_by_product: dict, publish_idea):
    """plan = {product: {"short": n, "free": n, "runs_out": date|None, "runs_out_th": str}}"""
    who = config.SCRIPTWRITER_NAME
    only = {x.strip() for x in config.SCRIPT_ONLY.split(",") if x.strip()}
    todo = sorted(((p, v) for p, v in plan.items() if v["short"] > 0 and (not only or p in only)),
                  key=lambda pv: (pv[1].get("runs_out") or date.max, -pv[1]["short"]))
    if not todo:
        log.info("%s: no scripts needed this week", who)
        return
    if not config.ANTHROPIC_API_KEY:
        log.warning("%s: no ANTHROPIC_API_KEY", who)
        return
    api = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    brand_kb = knowledge.blocks(dbx, kfiles.get(config.BRAND_KEY, []), "ข้อมูลแบรนด์ (ใช้กับทุกสินค้า)")
    root = config.DROPBOX_LOG_PATH.rstrip("/")
    today = date.today()
    done, failed = [], []
    for product, info in todo:
        try:
            kb = brand_kb + knowledge.blocks(dbx, kfiles.get(product, []), f"ข้อมูลสินค้า: {product}")
            if info.get("prelaunch") or not kfiles.get(product):
                kb = kb + _photos(con, dbx, product)
            said = _said_before(con, product)
            from . import planner
            brief_lines = planner.flag_lines(dbx, kfiles, product, config.BRIEF_FILE)
            brief = info.get("brief") or ("\n".join(brief_lines) if brief_lines else None)
            expired = expired_by_product.get(product, [])
            scripts = []
            while len(scripts) < info["short"]:
                n = min(MAX_PER_CALL, info["short"] - len(scripts))
                scripts += _ask(api, who, product, n, kb, said, expired, [s["hook"] for s in scripts],
                                info.get("prelaunch", False), brief)
            text = _format(product, scripts, info, who, today)
            dropbox_src.upload_text(dbx, text, f"{root}/{config.SCRIPTS_DIR_NAME}/{product}.txt")
            done.append((product, len(scripts), info.get("runs_out_th")))
            log.info("%s: %d scripts for %s", who, len(scripts), product)
        except Exception as e:
            failed.append(product)
            log.warning("%s: could not write scripts for %s: %s", who, product, e)
    if done:
        lines = [f"• {p}: {n} บท" + (f" (คลิปไม่พอตั้งแต่ {d})" if d else "") for p, n, d in done]
        msg = ("บทพูดสำหรับคลิปที่ต้องถ่ายเพิ่ม เรียงจากสินค้าที่ต้องรีบถ่ายก่อน:\n" + "\n".join(lines)
               + f"\n\nเปิดอ่านได้ใน Dropbox: {config.SCRIPTS_DIR_NAME}/<ชื่อสินค้า>.txt"
               + (f"\nเขียนไม่สำเร็จ: {', '.join(failed)}" if failed else ""))
        publish_idea(f"✍️ บทพูดพร้อมถ่าย {sum(n for _, n, _ in done)} บท", msg, who=who)
