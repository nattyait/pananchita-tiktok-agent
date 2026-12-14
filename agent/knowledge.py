"""Turn the files in ข้อมูลสินค้า/ and _ข้อมูลแบรนด์/ into Claude input blocks.

Supported: .txt .md .csv (text) · .pdf (document) · .docx (text) ·
           .jpg .jpeg .png .webp .heic (image, resized)
Downloads are cached on the volume by content hash, so unchanged files are not
fetched again.
"""
import base64
import io
import logging
from pathlib import Path, PurePosixPath

from . import config, dropbox_src

log = logging.getLogger("knowledge")

TEXT = (".txt", ".md", ".csv")
IMAGES = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")
MAX_PDF_BYTES = 20 * 1024 * 1024


def _cached(dbx, path, chash) -> Path:
    cache = config.DATA_DIR / "knowledge" / f"{chash}{PurePosixPath(path).suffix.lower()}"
    if not cache.exists():
        dropbox_src.download(dbx, path, cache)
    return cache


def _image_jpeg(raw: Path) -> bytes:
    from PIL import Image
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    im = Image.open(raw)
    im = im.convert("RGB")
    im.thumbnail((1568, 1568))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


def _big_pdf_blocks(raw: Path, name: str, max_pages: int = 12) -> list[dict]:
    """A PDF too big for the API (brochures full of photos): send its text, and the
    pages as small JPEGs when the text is thin (designed brochures are mostly images)."""
    import pymupdf as fitz
    from PIL import Image
    doc = fitz.open(str(raw))
    text = "\n".join(page.get_text().strip() for page in doc).strip()
    blocks = [{"type": "text", "text": f"[ไฟล์: {name} ({doc.page_count} หน้า)]" + (f"\n{text[:30000]}" if text else "")}]
    if len(text) < 300 * max(1, min(doc.page_count, max_pages)):
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            zoom = 1400 / max(page.rect.width, page.rect.height)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
            im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=80)
            blocks.append({"type": "text", "text": f"[{name} หน้า {i + 1}]"})
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                       "data": base64.standard_b64encode(buf.getvalue()).decode()}})
    return blocks


def _docx_text(raw: Path) -> str:
    import docx
    d = docx.Document(str(raw))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def blocks(dbx, files, title: str) -> list[dict]:
    """files = [(dropbox_path, content_hash)] -> list of Claude content blocks."""
    if not files:
        return []
    out = [{"type": "text", "text": f"===== {title} ====="}]
    n_img, n_chars = 0, 0
    control = {config.OUT_OF_STOCK_FILE, config.HOLD_FILE, config.EXPIRED_PROMO_FILE}
    for path, chash in sorted(files):
        name = PurePosixPath(path).name
        if name in control:   # switches for the team (stock, launch, promos), not product information
            continue
        ext = PurePosixPath(path).suffix.lower()
        try:
            if ext in TEXT or ext == ".docx":
                raw = _cached(dbx, path, chash)
                text = _docx_text(raw) if ext == ".docx" else raw.read_text(encoding="utf-8", errors="replace")
                text = text.strip()[: max(0, config.MAX_KNOWLEDGE_TEXT_CHARS - n_chars)]
                if text:
                    n_chars += len(text)
                    out.append({"type": "text", "text": f"[ไฟล์: {name}]\n{text}"})
            elif ext == ".pdf":
                raw = _cached(dbx, path, chash)
                if raw.stat().st_size > MAX_PDF_BYTES:
                    log.info("%s is larger than 20 MB: sending its text / page images instead", name)
                    out += _big_pdf_blocks(raw, name)
                    continue
                out.append({"type": "text", "text": f"[ไฟล์: {name}]"})
                out.append({"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                           "data": base64.standard_b64encode(raw.read_bytes()).decode()}})
            elif ext in IMAGES:
                if n_img >= config.MAX_KNOWLEDGE_IMAGES:
                    continue
                raw = _cached(dbx, path, chash)
                out.append({"type": "text", "text": f"[รูป: {name}]"})
                out.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                        "data": base64.standard_b64encode(_image_jpeg(raw)).decode()}})
                n_img += 1
            else:
                log.info("skip %s: file type not supported", name)
        except Exception as e:  # one bad file must not stop the run
            log.warning("could not read %s: %s", name, e)
    return out if len(out) > 1 else []
