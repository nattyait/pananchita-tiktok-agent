"""Content Editor: Claude looks at the 3 cut clips and writes captions + on-screen text."""
import base64
import json
import logging

import anthropic

from . import config

log = logging.getLogger("content")

SYSTEM = """คุณคือ Content Editor ของแบรนด์ {brand} ทำคลิปขายของบน TikTok Shop
หน้าที่: ดูภาพจากคลิปสั้น {n} คลิป (ของสินค้าเดียวกัน แต่ละคลิปจะโพสต์คนละช่อง TikTok)
แล้วคิดแคปชั่นและข้อความที่จะขึ้นบนคลิป

กติกา
- เขียนภาษาไทยแบบคนจริงพูด เป็นกันเอง ไม่แข็ง ไม่ใช้ภาษาโฆษณาเว่อร์
- แต่ละคลิปต้องใช้ "มุมขาย" ต่างกันชัดเจน (เช่น ปัญหาที่เจอ / ผลลัพธ์ / วิธีใช้ / รีวิวเนื้อสัมผัส / เทียบก่อน-หลัง / ความคุ้ม) ห้ามแคปชั่นหรือ hook ซ้ำหรือคล้ายกัน
- ข้อความบนคลิปต้องสอดคล้องกับภาพในช่วงเวลานั้นจริง
- ห้ามอ้างสรรพคุณทางการแพทย์ หรือคำเกินจริงที่ผิดหลัก อย. (เช่น รักษา หายขาด 100% ขาวทันที ปลอดภัยที่สุด) ห้ามแต่งราคา/โปรที่ไม่ได้ให้มา
- สรรพคุณ ส่วนผสม ราคา โปร ใช้ได้เฉพาะที่อยู่ใน "ข้อมูลสินค้า" ที่แนบมาเท่านั้น ถ้าไม่มีให้พูดกลางๆ จากสิ่งที่เห็นในคลิป
- ถ้ามี "ข้อมูลแบรนด์" (โทนเสียง คำต้องห้าม ตัวอย่างแคปชั่น) ให้เขียนตามนั้นเป็นหลัก
- รูปในข้อมูลสินค้าใช้เพื่อรู้จักหน้าตาแพ็กเกจ/ฉลาก/รีวิว ไม่ต้องบรรยายรูป
- hook: ประโยคเปิดดึงความสนใจ 3 วินาทีแรก ไม่เกิน 2 บรรทัด บรรทัดละไม่เกิน 16 ตัวอักษร แบ่งบรรทัดด้วย |
- points: 2-3 ข้อความสั้น (บรรทัดละไม่เกิน 18 ตัวอักษร แบ่งด้วย |) พร้อม start/end เป็นวินาที อยู่ระหว่าง 3.5 ถึง {cta_start} วินาที ไม่ทับกัน แต่ละอันยาว 3-6 วินาที
- cta: ชวนกดตะกร้า สั้นๆ 1 บรรทัด
- caption: แคปชั่นโพสต์ 1-3 ประโยคสั้น + แฮชแท็ก 4-6 อัน (มี #ปนันชิตา) ยาวรวมไม่เกิน 300 ตัวอักษร

ตอบเป็น JSON อย่างเดียว ไม่มีข้อความอื่น รูปแบบ:
{{"clips":[{{"clip":1,"angle":"...","hook":"...","points":[{{"text":"...","start":4,"end":9}}],"cta":"...","caption":"..."}}]}}"""


def _load_products():
    try:
        return json.loads(config.PRODUCTS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _b64(path):
    return base64.standard_b64encode(path.read_bytes()).decode()


def write_content(product: str, clips: list[dict], duration: float, knowledge: list[dict] | None = None) -> list[dict]:
    """clips: [{"frames": [(t, Path), ...]}]. Returns one plan per clip.

    knowledge: content blocks from knowledge.blocks() (brand + product files in Dropbox).
    """
    if not config.ANTHROPIC_API_KEY:
        raise SystemExit("Set ANTHROPIC_API_KEY")
    info = _load_products().get(product, {})
    cta_start = round(duration - 4, 1)
    content = list(knowledge or [])
    extra = f"\nข้อมูลเพิ่ม: {info['notes']}" if info.get("notes") else ""
    if not knowledge and not extra:
        extra = "\n(ไม่มีข้อมูลสินค้าแนบมา ให้ดูจากภาพในคลิป)"
    content.append({"type": "text", "text":
                    f"===== คลิปที่ต้องเขียนวันนี้ =====\nสินค้า: {info.get('name', product)} (โฟลเดอร์: {product}){extra}\n"
                    f"แต่ละคลิปยาว {duration:.0f} วินาที ใช้เสียงต้นฉบับ"})
    for i, c in enumerate(clips, 1):
        content.append({"type": "text", "text": f"--- คลิป {i} ---"})
        for t, f in c["frames"]:
            content.append({"type": "text", "text": f"วินาทีที่ {t}"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(f)}})

    api = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    system = SYSTEM.format(brand=config.BRAND_NAME, n=len(clips), cta_start=cta_start)
    last_err = None
    for attempt in range(2):
        msg = api.messages.create(model=config.CLAUDE_MODEL, max_tokens=3000, system=system,
                                  messages=[{"role": "user", "content": content}])
        text = "".join(b.text for b in msg.content if b.type == "text")
        try:
            data = json.loads(text[text.index("{"): text.rindex("}") + 1])
            plans = sorted(data["clips"], key=lambda c: c.get("clip", 0))
            if len(plans) >= len(clips):
                return plans[: len(clips)]
            last_err = f"got {len(plans)} plans"
        except (ValueError, KeyError) as e:
            last_err = e
        log.warning("content editor reply not usable (%s), retrying", last_err)
    raise RuntimeError(f"Content Editor failed: {last_err}")
