"""Content Editor: Claude looks at the 3 cut clips and writes captions + on-screen text."""
import base64
import json
import logging

import anthropic

from . import config

log = logging.getLogger("content")

SYSTEM = """คุณคือ Content Editor ของแบรนด์ {brand} ทำคลิปขายของบน TikTok Shop
วันนี้มี {n} คลิปของสินค้าเดียวกัน แต่ละคลิปคือคนพูดรีวิว/แนะนำสินค้า (ตัดช่วงเงียบออกแล้ว) จะโพสต์คนละช่อง TikTok
คุณจะได้ภาพจากคลิป และคำพูดในคลิป (ถอดเสียงอัตโนมัติ อาจสะกดผิดบ้าง ให้เดาจากบริบท)
หน้าที่: คิดข้อความที่จะขึ้นบนคลิป และแคปชั่นโพสต์ ให้เข้ากับสิ่งที่คนในคลิปพูด

กติกา
- เขียนภาษาไทยแบบคนจริงพูด เป็นกันเอง ไม่แข็ง ไม่ใช้ภาษาโฆษณาเว่อร์
- 3 คลิปต้องมี hook และแคปชั่นไม่ซ้ำ/ไม่คล้ายกัน ดึงจุดเด่นที่แต่ละคลิปพูดถึงจริง
- ห้ามอ้างสรรพคุณทางการแพทย์ หรือคำเกินจริงที่ผิดหลัก อย. (เช่น รักษา หายขาด 100% ขาวทันที ปลอดภัยที่สุด) ห้ามแต่งราคา/โปรที่ไม่ได้ให้มา
- สรรพคุณ ส่วนผสม ราคา ใช้ได้เฉพาะที่อยู่ใน "ข้อมูลสินค้า" ที่แนบมา หรือที่คนในคลิปพูดเอง
- โปรโมชั่น (เช่น 1 แถม 1, ซื้อ 2 แถม 2, ราคา): ใช้ตามลำดับนี้ 1) โปรที่เขียนใน "ข้อมูลสินค้า" 2) โปรที่เห็นใน "รูปบนหัวคลิป" ของคลิปนั้น
  ห้ามใช้โปรที่คนในคลิปพูดถ้าขัดกับ 1) หรือ 2) (อาจเป็นโปรเก่า) ถ้าไม่มีทั้ง 1) และ 2) ห้ามระบุตัวเลขโปร ให้เขียนกลางๆ เช่น "ราคาพิเศษ"
- ถ้ามี "ข้อมูลแบรนด์" (โทนเสียง คำต้องห้าม ตัวอย่างแคปชั่น) ให้เขียนตามนั้นเป็นหลัก
รูปแบบคลิป (สไตล์ TikTok Shop): ด้านบนของคลิปมี "หัวคลิป" ค้างไว้ตลอดคลิป 3 บรรทัด ตัวขาวขอบดำ ไม่มีพื้น
- headline: บรรทัดใหญ่ดึงความสนใจ สั้น กระแทก เช่น "ครั้งแรกของโลก!!!" "ขอโอกาสให้แบรนด์!!!" "ส่งท้ายปีเก่า ต้อนรับปีใหม่!!!"
  ไม่เกิน 18 ตัวอักษร ใส่ *ดอกจัน* ครอบคำเด่นได้ 1 คำ (เป็นสีเหลือง)
- subline: ชื่อสินค้า + ข้อเสนอ/จุดขายหลัก 1 บรรทัด ไม่เกิน 30 ตัวอักษร เช่น "Glow Nex 1 แถม 1 ส่งฟรี!" (โปรใช้ได้เฉพาะที่มีในข้อมูลหรือที่พูดในคลิป)
- benefits: จุดเด่นสั้นๆ 3-4 คำวลี คั่นด้วยเว้นวรรค 1 บรรทัด ไม่เกิน 40 ตัวอักษร เช่น "ผิวฉ่ำ กระจ่างใส ไม่กลัวแดด"
- product_shots: 2 จังหวะที่เห็นสินค้าชัดที่สุด (time + x, y = ตำแหน่งสินค้า 0-1) ใช้ตัดรูปสินค้าไปแปะบนหัวคลิป
- points: คำบรรยายด้านล่างของคลิป 2-4 อัน สรุปสิ่งที่พูดช่วงนั้น บรรทัดเดียว ไม่เกิน 22 ตัวอักษร ใส่ start/end ตามเวลาคำพูด
  ต้องอยู่หลังวินาทีที่ 2 และจบก่อน cta (3.5 วินาทีสุดท้าย) ไม่ทับกัน แต่ละอันยาว 2.5-5 วินาที
- promo_warning: ดูโปรในรูปบนหัวคลิปและรูปแทรก (มีบอกช่วงเวลา) ถ้ารูปไหนแสดงโปรที่ไม่ตรงกับโปรอื่นในคลิป/ข้อความที่เขียน
  ให้ใส่ช่วงเวลาของรูปนั้นใน ranges ถ้ารูปบนหัวคลิป (โชว์ทั้งคลิป) ขัดกันเอง ให้ whole = true ถ้าตรงกันหมดหรือไม่มีโปร ให้ whole = false, ranges = []
- cta: บอกให้ทำอะไรต่อชัดๆ เช่น "กดตะกร้าเหลืองด้านล่างเลย!" "กดตะกร้า สั่งก่อนโปรหมด!" 1 บรรทัด ไม่เกิน 22 ตัวอักษร
  ทุกคลิปต้องมี แม้คนในคลิปไม่ได้พูดชวนซื้อ (ถ้าไม่ได้พูด ยิ่งต้องเขียนให้ชัด) และใส่คำชวนกดตะกร้าในแคปชั่นโพสต์ด้วย
- zooms: 1-3 ช่วงที่ "ซูมเข้าหาสินค้า" ตอนที่สินค้าอยู่ในภาพและกำลังพูดถึงสินค้า/จุดเด่น ยาวช่วงละ 1.5-3 วินาที ไม่ทับกัน
  ใส่ x, y = ตำแหน่งสินค้าในภาพ (0-1 จากซ้าย/บน) ดูจากภาพที่ใกล้เวลานั้นที่สุด ถ้าไม่เห็นสินค้าชัดในช่วงนั้นอย่าใส่
- sfx: 2-4 จุดที่พูดถึงสรรพคุณ/จุดเด่นดีๆ ใส่เสียงประกอบ type = "ding" (ติ๊งหน่อง) หรือ "wow"
  time = วินาทีที่พูดคำเด่นนั้น ห่างกันอย่างน้อย 4 วินาที ไม่ใส่ใน 3 วินาทีแรก
- caption: แคปชั่นโพสต์ 1-3 ประโยคสั้น ไม่ต้องใส่แฮชแท็ก (ระบบเติมแฮชแท็กของสินค้าให้เอง) ยาวไม่เกิน 220 ตัวอักษร

ส่งคำตอบโดยเรียก tool submit_clip_plans ครั้งเดียว (ถ้าเรียก tool ไม่ได้ ให้ตอบเป็น JSON ล้วน) โครงสร้าง:
{{"clips":[{{"clip":1,"angle":"...","headline":"...","subline":"...","benefits":"...",
  "product_shots":[{{"time":12,"x":0.3,"y":0.45}}],"points":[{{"text":"...","start":4,"end":8}}],"cta":"...","caption":"...",
  "zooms":[{{"start":9,"end":11.5,"x":0.3,"y":0.5}}],"sfx":[{{"time":10,"type":"ding"}}],
  "promo_warning":{{"whole":false,"ranges":[{{"start":12,"end":15}}]}}}}]}}"""


TOOL = {
    "name": "submit_clip_plans",
    "description": "ส่งข้อความบนคลิปและแคปชั่นของทุกคลิป",
    "input_schema": {
        "type": "object",
        "properties": {
            "clips": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "clip": {"type": "integer", "description": "ลำดับคลิป เริ่มที่ 1"},
                        "angle": {"type": "string"},
                        "headline": {"type": "string"},
                        "subline": {"type": "string"},
                        "benefits": {"type": "string"},
                        "product_shots": {"type": "array", "items": {
                            "type": "object",
                            "properties": {"time": {"type": "number"}, "x": {"type": "number"}, "y": {"type": "number"}},
                            "required": ["time", "x", "y"]}},
                        "points": {"type": "array", "items": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}, "start": {"type": "number"}, "end": {"type": "number"}},
                            "required": ["text", "start", "end"]}},
                        "cta": {"type": "string"},
                        "caption": {"type": "string"},
                        "zooms": {"type": "array", "items": {
                            "type": "object",
                            "properties": {"start": {"type": "number"}, "end": {"type": "number"},
                                           "x": {"type": "number"}, "y": {"type": "number"}},
                            "required": ["start", "end", "x", "y"]}},
                        "promo_warning": {"type": "object", "properties": {
                            "whole": {"type": "boolean"},
                            "ranges": {"type": "array", "items": {"type": "object", "properties": {
                                "start": {"type": "number"}, "end": {"type": "number"}}, "required": ["start", "end"]}}}},
                        "sfx": {"type": "array", "items": {
                            "type": "object",
                            "properties": {"time": {"type": "number"}, "type": {"type": "string", "enum": ["ding", "wow"]}},
                            "required": ["time", "type"]}},
                    },
                    "required": ["clip", "headline", "subline", "benefits", "points", "cta", "caption"],
                },
            }
        },
        "required": ["clips"],
    },
}


def _load_products():
    try:
        return json.loads(config.PRODUCTS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _jpeg(path, size=768):
    import io
    from PIL import Image, ImageOps
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    im.thumbnail((size, size))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _b64(path):
    return base64.standard_b64encode(path.read_bytes()).decode()


def write_content(product: str, clips: list[dict], knowledge: list[dict] | None = None, expired=()) -> list[dict]:
    """clips: [{"frames": [(t, Path)], "duration": s, "transcript": [(s, e, text)]}]. One plan per clip.

    knowledge: content blocks from knowledge.blocks() (brand + product files in Dropbox).
    """
    if not config.ANTHROPIC_API_KEY:
        raise SystemExit("Set ANTHROPIC_API_KEY")
    info = _load_products().get(product, {})
    content = list(knowledge or [])
    if expired:
        content.append({"type": "text", "text": "โปรที่หมดแล้ว ห้ามเขียนถึงเด็ดขาด (แม้คนในคลิปจะพูด): " + ", ".join(expired)})
    extra = f"\nข้อมูลเพิ่ม: {info['notes']}" if info.get("notes") else ""
    if not knowledge and not extra:
        extra = "\n(ไม่มีข้อมูลสินค้าแนบมา ให้ดูจากภาพในคลิป)"
    content.append({"type": "text", "text":
                    f"===== คลิปที่ต้องเขียนวันนี้ =====\nสินค้า: {info.get('name', product)} (โฟลเดอร์: {product}){extra}\n"
                    "ใช้เสียงต้นฉบับ (คนพูด)"})
    for i, c in enumerate(clips, 1):
        said = "\n".join(f"[{s:.1f}-{e:.1f}] {t}" for s, e, t in c.get("transcript") or []) or "(ถอดเสียงไม่ได้ ดูจากภาพ)"
        content.append({"type": "text", "text": f"--- คลิป {i} ยาว {c['duration']:.1f} วินาที (cta เริ่มวินาทีที่ {max(1, c['duration'] - min(4, c['duration'] * 0.45)):.1f}) ---\nคำพูด:\n{said}"})
        for pic in c.get("pictures") or []:
            try:
                content.append({"type": "text", "text": "รูปบนหัวคลิปนี้:"})
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                            "data": base64.standard_b64encode(_jpeg(pic)).decode()}})
            except Exception as e:
                log.warning("could not attach header picture: %s", e)
        for at, end, pic in c.get("insert_photos") or []:
            try:
                content.append({"type": "text", "text": f"รูปแทรกในคลิปนี้ วินาทีที่ {at:.1f}-{end:.1f}:"})
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                            "data": base64.standard_b64encode(_jpeg(pic, 512)).decode()}})
            except Exception as e:
                log.warning("could not attach insert picture: %s", e)
        for t, f in c["frames"]:
            content.append({"type": "text", "text": f"วินาทีที่ {t}"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _b64(f)}})

    api = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    system = SYSTEM.format(brand=config.BRAND_NAME, n=len(clips))
    last_err = None
    for attempt in range(2):
        msg = api.messages.create(model=config.CLAUDE_MODEL, max_tokens=16000, system=system,
                                  tools=[TOOL], tool_choice={"type": "auto"},
                                  messages=[{"role": "user", "content": content}])
        text = "".join(getattr(b, "text", "") or "" for b in msg.content if b.type == "text")
        try:
            data = next((b.input for b in msg.content if b.type == "tool_use"), None)
            if data is None:  # answered in plain text: take the JSON out of it
                data = json.loads(text[text.index("{"): text.rindex("}") + 1])
            plans = sorted(data["clips"], key=lambda c: c.get("clip", 0))
            if len(plans) >= len(clips):
                return plans[: len(clips)]
            last_err = f"got {len(plans)} plans"
        except (ValueError, KeyError, TypeError) as e:
            last_err = (f"{type(e).__name__}; stop_reason={msg.stop_reason}; "
                        f"blocks={[b.type for b in msg.content]}; reply={text[:400]!r}")
        log.warning("content editor reply not usable (%s), retrying", last_err)
    raise RuntimeError(f"Content Editor failed: {last_err}")


def read_promos(paths) -> list[str]:
    """Read the promotion printed on each photo ("" if none). One Claude call per 12 photos."""
    if not config.ANTHROPIC_API_KEY or not paths:
        return [""] * len(paths)
    api = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    out = []
    for i in range(0, len(paths), 12):
        batch = paths[i:i + 12]
        content = [{"type": "text", "text":
                    "แต่ละรูปต่อไปนี้มีโปรโมชั่น/ราคาเขียนอยู่ไหม ถ้ามีให้คัดลอกข้อความโปรสั้นๆ ตามที่เห็น (เช่น \"ซื้อ 1 แถม 1 590\") "
                    "ถ้าไม่มีให้ตอบ \"\" ตอบเป็น JSON ล้วน: {\"promos\": [\"...\", ...]} เรียงตามลำดับรูป จำนวนเท่ากับรูป"}]
        for k, p in enumerate(batch, 1):
            content.append({"type": "text", "text": f"รูป {k}:"})
            try:
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                            "data": base64.standard_b64encode(_jpeg(p, 640)).decode()}})
            except Exception:
                content.append({"type": "text", "text": "(เปิดรูปไม่ได้)"})
        promos = [""] * len(batch)
        try:
            msg = api.messages.create(model=config.CLAUDE_MODEL, max_tokens=8000,
                                      messages=[{"role": "user", "content": content}])
            text = "".join(b.text for b in msg.content if b.type == "text")
            got = json.loads(text[text.index("{"): text.rindex("}") + 1]).get("promos", [])
            promos = [str(x or "") for x in got][:len(batch)] + [""] * max(0, len(batch) - len(got))
        except Exception as e:
            log.warning("could not read promotions on photos: %s", e)
        out += promos
    return out


def brand_media_products(paths, products) -> list[str]:
    """For each brand photo/video frame: which product the owner holds or shows.
    Returns a product name from `products`, "none" (no product in view) or "other"."""
    if not config.ANTHROPIC_API_KEY or not paths:
        return ["other"] * len(paths)
    api = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    names = ", ".join(products)
    out = []
    for i in range(0, len(paths), 10):
        batch = paths[i:i + 10]
        content = [{"type": "text", "text":
                    f"รูปเจ้าของแบรนด์ต่อไปนี้ แต่ละรูปถือหรือโชว์สินค้าตัวไหน เลือกจากรายการ: {names}\n"
                    "ถ้าไม่ได้ถือ/โชว์สินค้าใดๆ ตอบ \"none\" ถ้าถือสินค้าที่ไม่อยู่ในรายการหรือดูไม่ออก ตอบ \"other\"\n"
                    "ตอบ JSON ล้วน: {\"products\": [\"...\", ...]} เรียงตามลำดับรูป จำนวนเท่ากับรูป"}]
        for k, p in enumerate(batch, 1):
            content.append({"type": "text", "text": f"รูป {k}:"})
            try:
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                            "data": base64.standard_b64encode(_jpeg(p, 640)).decode()}})
            except Exception:
                content.append({"type": "text", "text": "(เปิดรูปไม่ได้)"})
        got_list = ["other"] * len(batch)
        try:
            msg = api.messages.create(model=config.CLAUDE_MODEL, max_tokens=8000,
                                      messages=[{"role": "user", "content": content}])
            text = "".join(b.text for b in msg.content if b.type == "text")
            got = json.loads(text[text.index("{"): text.rindex("}") + 1]).get("products", [])
            got_list = [str(x or "other") for x in got][:len(batch)] + ["other"] * max(0, len(batch) - len(got))
        except Exception as e:
            log.warning("could not read brand photos: %s", e)
        out += got_list
    return out

