"""Fixed hashtags per product, appended to every post caption.

Claude writes the caption text only; hashtags come from here so they are always exactly
what the brand wants. A product can override its list with a file
<product>/ข้อมูลสินค้า/แฮชแท็ก.txt (hashtags separated by spaces or new lines).
"""
import re

from . import config

ALWAYS = ["#pananchita"]

DEFAULTS = {
    "โลชั่นน้ำหอม": ["#โลชั่นน้ำหอม", "#โลชั่นผิวหอม", "#น้ำหอมปนันชิตา", "#lovestory"],
    "น้ำหอม": ["#น้ำหอม", "#lovestory", "#น้ำหอมปนันชิตา"],
    "fiber": ["#ไฟเบอร์", "#ไฟเบอร์ปนันชิตา", "#detox", "#ไฟเบอร์บุก"],
    "ไฟเบอร์": ["#ไฟเบอร์", "#ไฟเบอร์ปนันชิตา", "#detox", "#ไฟเบอร์บุก"],
    "glownex": ["#โกลว์เน็กโพรไบโอติกผิวกระจก", "#โกลว์เน็กหน้าเด็ก", "#โกลว์เน็กผิวฉ่ำเว่อร์"],
    "hair": ["#hairstory", "#แฮร์สตอรี่พรีเมียมมาส์ก"],
    "hairstory": ["#hairstory", "#แฮร์สตอรี่พรีเมียมมาส์ก"],
}

FILE_NAME = "แฮชแท็ก.txt"
_TAG = re.compile(r"#[^\s#]+")


def parse(text: str) -> list[str]:
    return _TAG.findall(text or "")


def for_product(product: str, override_text: str | None = None) -> list[str]:
    tags = parse(override_text) if override_text else []
    if not tags:
        key = re.sub(r"[\s_-]", "", product).lower()
        tags = DEFAULTS.get(key) or DEFAULTS.get(product, [])
    out = []
    for t in ALWAYS + tags:
        if t.lower() not in {o.lower() for o in out}:
            out.append(t)
    return out


def apply(caption: str, tags: list[str]) -> str:
    """Strip any hashtags Claude wrote and end the caption with the product's fixed set."""
    body = _TAG.sub("", caption or "")
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\s*\n\s*", "\n", body).strip()
    return f"{body}\n\n{' '.join(tags)}".strip() if tags else body
