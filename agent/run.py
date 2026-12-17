"""Daily run: Video Editor -> Content Editor -> Video Editor -> Publisher.

Each clip = one talking video kept whole (pauses removed) + inserts of
non-talking footage / product photos laid over it + text on top.

python -m agent.run            # full run (what the Railway cron calls)
python -m agent.run --status   # footage left per product
"""
import json
import logging
import shutil
import subprocess
import sys

from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import (buffer_pub, config, content_editor, dropbox_src, faces, hashtags, knowledge, overlay, planner, render, voiceover,
               report, sfx, transcribe)
from .db import connect, now_iso
from .footage import keep_ranges, trim_edges

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("dropbox").setLevel(logging.WARNING)
for noisy in ("httpx", "httpx2", "huggingface_hub", "faster_whisper"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("run")


def effects(plan: dict, duration: float, layers: list, lib: dict):
    """Zooms + sound effects from Claude's plan, plus typing clicks when a caption appears."""
    zooms, last = [], -9.0
    for z in sorted(plan.get("zooms") or [], key=lambda z: z.get("start", 0)):
        s, e = float(z.get("start", 0)), float(z.get("end", 0))
        e = min(e, s + 3.0, duration - 0.5)
        if s >= last + 0.5 and e - s >= 1.0:
            zooms.append({"start": s, "end": e, "x": float(z.get("x", 0.5)), "y": float(z.get("y", 0.5))})
            last = e
    sounds = []
    if config.SFX_ON:
        for ly in layers:
            if ly.get("kind") in ("point", "cta"):
                sounds.append({"file": lib.get("typing"), "at": ly["at"], "volume": sfx.VOLUME["typing"]})
        for z in zooms:
            sounds.append({"file": lib.get("whoosh"), "at": max(0, z["start"] - 0.1), "volume": sfx.VOLUME["whoosh"]})
        prev = -9.0
        for fx in sorted(plan.get("sfx") or [], key=lambda f: f.get("time", 0)):
            t, kind = float(fx.get("time", 0)), fx.get("type", "ding")
            if kind in ("ding", "wow") and 2.5 <= t <= duration - 1 and t - prev >= 3.5:
                sounds.append({"file": lib.get(kind), "at": t, "volume": sfx.VOLUME[kind]})
                prev = t
    return zooms, sounds


def pick_photos(con, product, dbx, used: set, n=2):
    """Product photos from Dropbox for one clip's header (not reused within the same run)."""
    rows = con.execute("SELECT * FROM images WHERE product=? AND missing=0 AND expired=0 ORDER BY use_count, RANDOM()",
                       (product,)).fetchall()
    # prefer photos not yet used in this run; reuse others when there are too few
    rows = [r for r in rows if r["id"] not in used] + [r for r in rows if r["id"] in used]
    pics, ids = [], []
    for r in rows:
        if r["id"] in ids:
            continue
        try:
            pics.append(knowledge._cached(dbx, r["path"], r["content_hash"]))
            ids.append(r["id"])
            used.add(r["id"])
        except Exception as e:
            log.warning("header photo %s: %s", r["path"], e)
        if len(pics) == n:
            break
    return pics


def add_crops(clip, plan, work: Path):
    """Fill the header up to 2 pictures with the product cut out of the clip."""
    pics = list(clip.get("pictures") or [])
    shots = list(plan.get("product_shots") or []) + [{"time": z["start"] + 0.6, "x": z["x"], "y": z["y"]}
                                                     for z in plan.get("zooms") or []]
    taken = []
    for k, sh in enumerate(shots):
        if len(pics) >= 2:
            break
        t = min(max(0.5, float(sh.get("time", 0))), clip["duration"] - 0.5)
        if any(abs(t - u) < 2 for u in taken):
            continue
        try:
            pics.append(render.product_crop(clip["main"], t, float(sh.get("x", 0.5)), float(sh.get("y", 0.45)),
                                            work / f"c{clip['no']}_shot{k}.jpg"))
            taken.append(t)
        except Exception as e:
            log.warning("product crop failed: %s", e)
    return pics


def cut_phrases(ranges, segs, ci):
    """Drop the spoken lines that contain a banned phrase (e.g. "กดไม่ออก") from the kept ranges."""
    bad = [p.strip() for p in config.CUT_PHRASES.split(",") if p.strip()]
    if not bad or not segs:
        return ranges
    cuts = [(s - 0.05, e + 0.05, txt) for s, e, txt in segs
            if any(b.replace(" ", "") in (txt or "").replace(" ", "") for b in bad)]
    out = [list(r) for r in ranges]
    for cs, ce, txt in cuts:
        nxt = []
        for a, b in out:
            if ce <= a or cs >= b:
                nxt.append([a, b])
                continue
            if cs - a > 0.3:
                nxt.append([a, cs])
            if b - ce > 0.3:
                nxt.append([ce, b])
        out = nxt
        log.info("clip %d: cut out %.1f-%.1fs %r", ci, cs, ce, txt)
    return [tuple(r) for r in out]


def matching_brand_media(con, dbx, kfiles, product, work):
    """Brand-owner pictures for this product: ones showing this product first; else ones where she
    holds no product. Never a picture of her holding a different product."""
    from pathlib import PurePosixPath
    media = sorted(kfiles.get(config.BRAND_MEDIA_KEY, []))
    if not media:
        return []
    products = sorted({r["product"] for r in con.execute("SELECT DISTINCT product FROM sources WHERE missing=0")}
                      | {p for p in kfiles if p and not p.startswith("_")})
    tags, todo = {}, []
    for path, chash in media:
        rel = PurePosixPath(path).parts
        folder = rel[-2] if len(rel) >= 2 else ""
        if folder == config.BRAND_MEDIA_NO_PRODUCT_DIR:
            tags[chash] = "none"
            continue
        if folder in products:
            tags[chash] = folder
            continue
        row = con.execute("SELECT product FROM brand_media_tags WHERE content_hash=?", (chash,)).fetchone()
        if row:
            tags[chash] = row["product"]
        else:
            todo.append((path, chash))
    if todo:
        looks = []
        for path, chash in todo:
            local = knowledge._cached(dbx, path, chash)
            if path.lower().endswith(config.VIDEO_EXTS):
                frame = work / f"bm_{chash[:12]}.jpg"
                try:
                    dur = render.duration_of(local)
                    render.ff(["-ss", f"{dur / 2:.2f}", "-i", str(local), "-frames:v", "1", str(frame)])
                    local = frame
                except Exception:
                    pass
            looks.append(local)
        for (path, chash), got in zip(todo, content_editor.brand_media_products(looks, products)):
            got = got if got in products or got == "none" else "other"
            tags[chash] = got
            con.execute("INSERT OR REPLACE INTO brand_media_tags(content_hash, product) VALUES (?,?)", (chash, got))
            log.info("brand picture %s: %s", PurePosixPath(path).name, got)
        con.commit()
    same = [(p, h) for p, h in media if tags.get(h) == product]
    plain = [(p, h) for p, h in media if tags.get(h) == "none"]
    log.info("%s: brand pictures with this product %d, without a product %d", product, len(same), len(plain))
    return same or plain


def cover_time_ms(layers, duration: float) -> int:
    """Cover frame for TikTok: a moment where the headline header is on screen (never an
    empty frame), a little after it appears; else the first caption; else 1.5 s in."""
    heads = sorted((l for l in layers if l.get("kind") == "header"), key=lambda l: l["end"] - l["at"], reverse=True) \
        or sorted((l for l in layers if l.get("kind") == "header_text"), key=lambda l: l["end"] - l["at"], reverse=True)
    pick = heads[0] if heads else next((l for l in layers if l.get("kind") == "point"), None)
    if pick:
        t = pick["at"] + min(1.5, (pick["end"] - pick["at"]) / 2)
    else:
        t = 1.5
    return int(max(0.3, min(t, duration - 0.3)) * 1000)


def text_layers(plan: dict, clip: dict, work: Path, name: str, items=()):
    """Header (whenever it does not cover the face) + bottom captions + CTA + promo note.
    Returns (PNG layers, header video tiles)."""
    duration = clip["duration"]
    layers, tiles = [], []
    headline = plan.get("headline") or plan.get("hook")
    p, bottom, slots = overlay.header(headline, plan.get("subline"), plan.get("benefits"), list(items),
                                      work / f"{name}_header.png")
    wins = [(0.0, duration)]
    if p:
        tops = [(t, b[1]) for t, b in clip.get("boxes") or []]
        wins = faces.header_windows(tops, bottom, duration)
        hidden = duration - sum(b - a for a, b in wins)
        if hidden > 0.5:
            log.info("%s: header hidden %.1fs to keep the face clear", name, hidden)
        for a, b in wins:
            layers.append({"png": p, "at": a, "end": b, "kind": "header"})
        # where the pictures must go, keep the words at the top (no empty top part)
        tp, tbottom, _ = overlay.header(headline, plan.get("subline"), plan.get("benefits"), [],
                                        work / f"{name}_header_text.png", top=True)
        if tp and clip.get("boxes"):
            twins = faces.text_only_windows(clip["boxes"], tbottom, duration, wins)
            for a, b in twins:
                layers.append({"png": tp, "at": a, "end": b, "kind": "header_text"})
            if twins:
                log.info("%s: text-only header %.1fs", name, sum(b - a for a, b in twins))
        for k, (x, y, w, h, item) in enumerate(slots):
            tile = work / f"{name}_tile{k}.mp4"
            try:
                if item.get("video_src"):
                    render.box_video(item["video_src"], item["start"], min(4.0, item["len"]), w, h, tile)
                else:
                    render.box_video(item["video"], 0.0, 5.0, w, h, tile)
                tiles.append({"file": tile, "x": x, "y": y, "duration": duration, "windows": wins,
                              "mask": render.round_mask(w, h, work / f"{name}_tmask{k}.png", radius=22)})
            except Exception as e:
                log.warning("header video failed: %s", e)
    cta_start = max(1.0, duration - min(4.0, duration * 0.45))
    last = 1.5
    for i, pt in enumerate(plan.get("points") or []):
        s = max(last + 0.3, float(pt.get("start", last)))
        e = min(cta_start - 0.2, float(pt.get("end", s + 4)), s + 5.0)
        if e - s >= 1.5 and (png := overlay.caption(pt.get("text"), work / f"{name}_p{i}.png")):
            layers.append({"png": png, "at": round(s, 2), "end": round(e, 2), "kind": "point"})
            last = e
    cta_text = plan.get("cta") or "กดตะกร้าด้านล่างได้เลย!"
    if (p := overlay.caption(cta_text, work / f"{name}_cta.png", accent=True)):
        layers.append({"png": p, "at": round(cta_start, 2), "end": round(duration, 2), "kind": "cta"})
    # promo pictures that do not agree with each other / the text
    pw = plan.get("promo_warning") or {}
    ranges = [(0.0, duration)] if pw.get("whole") else [
        (max(0.0, float(r.get("start", 0))), min(duration, float(r.get("end", 0)))) for r in pw.get("ranges") or []]
    ranges = [(a, b) for a, b in ranges if b - a >= 1.0]
    if ranges:
        note = overlay.note(config.PROMO_NOTE, work / f"{name}_note.png")
        for a, b in ranges:
            layers.append({"png": note, "at": round(a, 2), "end": round(b, 2), "kind": "note"})
    return layers, tiles


def make_product(con, dbx, kfiles, product, today, slot, preview=False, redo=None):
    """Make and schedule the clips of one product. slot = time of its first post. Returns True if any clip went out."""
    log.info("=== %s: posts from %s ===", product, slot.strftime("%Y-%m-%d %H:%M"))
    run_id = con.execute("INSERT INTO runs(run_date, started_at, product, status) VALUES (?,?,?,?)",
                         (today, now_iso(), product, "preview" if preview else "running")).lastrowid
    con.commit()
    work = config.WORK_DIR / f"run{run_id}"
    work.mkdir(parents=True, exist_ok=True)

    try:
        clips, used_images, src_cache = [], set(), {}

        def fetch(path, suffix_key):
            if path not in src_cache:
                local = work / "src" / f"{suffix_key}{Path(path).suffix.lower()}"
                dropbox_src.download(dbx, path, local)
                src_cache[path] = local
            return src_cache[path]

        # ---- ended promotions: never show / mention them
        expired = []
        tag_text = None
        for path, chash in kfiles.get(product, []):
            if Path(path).name == hashtags.FILE_NAME:
                tag_text = knowledge._cached(dbx, path, chash).read_text(encoding="utf-8", errors="replace")
            if Path(path).name == config.EXPIRED_PROMO_FILE:
                txt = knowledge._cached(dbx, path, chash).read_text(encoding="utf-8", errors="replace")
                expired = [ln.strip(" -•\t") for ln in txt.splitlines() if ln.strip(" -•\t")]
        if expired:
            log.info("ended promotions for %s: %s", product, ", ".join(expired))
            unchecked = con.execute("SELECT * FROM images WHERE product=? AND missing=0 AND promo_checked=0",
                                    (product,)).fetchall()
            if unchecked:
                log.info("reading promotions on %d new photo(s)", len(unchecked))
                local = [knowledge._cached(dbx, r["path"], r["content_hash"]) for r in unchecked]
                for r, promo in zip(unchecked, content_editor.read_promos(local)):
                    con.execute("UPDATE images SET promo=?, promo_checked=1 WHERE id=?", (promo, r["id"]))
                con.commit()
        planner.apply_expired(con, product, expired)
        n_exp = con.execute("SELECT COUNT(*) FROM images WHERE product=? AND expired=1", (product,)).fetchone()[0]
        if n_exp:
            log.info("%d photo(s) of %s show an ended promotion: not used", n_exp, product)

        def transcribe_source(row):
            return transcribe.transcribe(fetch(row["path"], f"talk{row['id']}"))

        if redo:
            picked = [(redo["talk"], redo["segs"])]
        else:
            picked = [] if preview else planner.choose_talks(con, product, run_id, expired, transcribe_source)
        talks = [t for t, _ in picked]
        source_transcripts = {t["id"]: segs for t, segs in picked}
        log.info("run %s: product=%s, %d talking clip(s)", run_id, product, len(talks))
        if len(talks) < config.CLIPS_PER_RUN:
            log.warning("only %d talking clip(s) left for %s", len(talks), product)

        # ---- Video Editor: main clip without pauses, then plan inserts (small boxes off the face)
        pip_sizes = sorted({config.PIP_SIZE // 2 * 2, config.PIP_SIZE_SMALL // 2 * 2}, reverse=True)
        masks = {sz: render.round_mask(sz, sz, work / f"mask_pip{sz}.png") for sz in pip_sizes}

        def pip_spots(sz):
            low = config.CAPTION_Y - 90 - sz          # just above the bottom caption
            side = 24
            return [(config.WIDTH - sz - side, low), (side, low), (side, 640), (config.WIDTH - sz - side, 640),
                    (side, 900), (config.WIDTH - sz - side, 900)]
        for ci, t in enumerate(talks, 1):
            name = f"c{ci}"
            src = fetch(t["path"], f"talk{t['id']}")
            ranges = keep_ranges(json.loads(t["speech_json"]), t["duration"])
            try:
                ranges = trim_edges(src, ranges)
            except Exception as e:
                log.warning("clip %d: edge trim skipped (%s)", ci, e)
            ranges = cut_phrases(ranges, source_transcripts.get(t["id"]) or [], ci)
            main_file, dur, junctions = render.build_main(src, ranges, t["width"], t["height"], work, name)
            log.info("clip %d: %s  %.1fs -> %.1fs (%d cuts)", ci, Path(t["path"]).name, t["duration"], dur, len(junctions))
            boxes = faces.face_boxes(main_file, dur)
            full_header_bottom = config.HEADER_TOP + config.HEADER_IMG_H + 22 + 190 + config.FACE_MARGIN
            high = faces.high_face_share(boxes, full_header_bottom)
            busy = high > 0.4   # header pictures hidden most of the time: fill the frame with more inserts
            slots = planner.plan_slots(dur, junctions, config.BROLL_RATIO_HIGH if busy else None,
                                       config.BROLL_GAP_HIGH if busy else None)
            if busy:
                log.info("clip %d: face high %.0f%% of the time -> more inserts (%d slots)", ci, high * 100, len(slots))
            plan = planner.fill_slots(con, product, run_id, ci, slots, used_images)
            if len(plan) < len(slots):
                log.info("clip %d: %d of %d insert slots filled (not enough unused footage/photos)", ci, len(plan), len(slots))
            inserts = []
            for k, ins in enumerate(plan):
                spot = next(((x, y, sz) for sz in pip_sizes for x, y in pip_spots(sz)
                             if faces.clear_of_face(boxes, (x, y, x + sz, y + sz), ins["at"], ins["end"])), None)
                cut = False
                if spot is None:   # big face, no room for a box: cut away full screen for a moment
                    ins["end"] = round(min(ins["end"], ins["at"] + config.CUTAWAY_MAX), 2)
                    spot, cut = (0, 0, None), True
                if spot is None:   # every spot would cover the face: skip, give the footage back
                    log.info("clip %d: insert at %.1fs skipped (every spot covers the face)", ci, ins["at"])
                    planner.release_one(con, ins)
                    continue
                x, y, sz = spot
                bw, bh = (render.W, render.H) if cut else (sz, sz)
                piece = work / f"{name}_ins{k}.mp4"
                if ins["kind"] == "video":
                    bsrc = fetch(ins["path"], f"broll{ins['source_id']}")
                    render.box_video(bsrc, ins["start"], ins["end"] - ins["at"], bw, bh, piece)
                else:
                    img = knowledge._cached(dbx, ins["path"], ins["content_hash"])
                    render.box_photo(img, ins["end"] - ins["at"], bw, bh, piece)
                inserts.append({"file": piece, "at": ins["at"], "end": ins["end"], "kind": ins["kind"], "path": ins["path"],
                                "x": x, "y": y, "mask": None if cut else masks[sz],
                                "frame": None if cut else render.box_frame(x, y, sz, sz, work / f"{name}_frame{k}.png"),
                                "cutaway": cut,
                                "content_hash": ins.get("content_hash")})
            log.info("clip %d: %d insert boxes (%s)", ci, len(inserts), ", ".join(f"{i['kind']}@{i['at']:.1f}" for i in inserts))
            clips.append({"no": ci, "talk": t, "main": main_file, "duration": dur, "inserts": inserts, "boxes": boxes,
                          "frames": render.extract_frames(main_file, 8, work / f"frames{ci}", dur),
                          "transcript": transcribe.remap(source_transcripts.get(t["id"]) or [], ranges)})

        # ---- voice-over clips fill the channels the talking clips cannot
        if (config.VOICEOVER_ON or preview) and not redo and len(clips) < config.CLIPS_PER_RUN and not config.PRODUCT_ONLY_TALK:
            try:
                voiceover.ensure_snips(con, product, transcribe_source)
                lines = planner.flag_lines(dbx, kfiles, product, config.BRIEF_FILE)
                reserved = set()
                ai_preview = bool(config.PREVIEW_AI) and preview
                ai = ai_preview or (config.AI_VOICE_ON and not preview and bool(config.ELEVENLABS_API_KEY))
                last = (config.PREVIEW_AI_COUNT if ai_preview else 1) if preview else config.CLIPS_PER_RUN
                ai_scripts = []
                if ai:
                    from . import ai_voice
                    ai_scripts = ai_voice.next_scripts(con, dbx, product, last - len(clips), expired,
                                                       from_end=not ai_preview)
                    log.info("AI voice %s: %d script(s) available", product, len(ai_scripts))
                for ci in range(len(clips) + 1, last + 1):
                    sc = None
                    if ai_preview and not ai_scripts:
                        break
                    if ai and ai_scripts:   # hands-on clips are voiced by the AI voice; no script left → real lines
                        sc = ai_scripts.pop(0)
                    vo = voiceover.build(con, dbx, fetch, product, ci, "preview" if preview else config.BUFFER_CHANNEL_IDS[ci - 1],
                                         work, expired, "\n".join(lines) if lines else None, kfiles.get(config.SFX_KEY, []),
                                         reserved, allow_broll=preview, ai_script=sc)
                    if not vo and sc and not preview:   # e.g. not enough hands-on footage for the longer AI script
                        vo = voiceover.build(con, dbx, fetch, product, ci, config.BUFFER_CHANNEL_IDS[ci - 1], work, expired,
                                             "\n".join(lines) if lines else None, kfiles.get(config.SFX_KEY, []), reserved)
                    if not vo:
                        break
                    clips.append(vo)
            except Exception:
                log.exception("voice-over clips for %s failed; posting the talking clips only", product)
        if not clips:
            msg = f"{product}: ไม่มีคลิปพูดที่ใช้ได้ และทำคลิปเสียงพากย์ไม่ได้ (ขาดประโยคเสียงหรือฟุตเทจงานมือ)"
            log.warning(msg)
            con.execute("UPDATE runs SET status='exhausted', note=? WHERE id=?", (msg, run_id))
            con.commit()
            return False

        # ---- header pictures: brand media (owner) + product footage loop / product photos
        header_used = set()
        brand_media = matching_brand_media(con, dbx, kfiles, product, work)
        for clip in clips:
            items = []
            if brand_media:
                path, chash = brand_media[(clip["no"] - 1) % len(brand_media)]
                local = knowledge._cached(dbx, path, chash)
                items.append({"video": local, "brand": True} if path.lower().endswith(config.VIDEO_EXTS) else local)
            piece = planner.take_piece(con, product, run_id, clip["no"], 3.0)
            if piece:
                bsrc = fetch(piece["path"], f"broll{piece['source_id']}")
                items.append({"video_src": bsrc, "start": piece["start"], "len": piece["end"] - piece["start"]})
            for photo in pick_photos(con, product, dbx, header_used, n=2):
                if len(items) >= 2:
                    break
                items.append(photo)
            clip["header_items"] = items[:2]
            clip["pictures"] = [i for i in clip["header_items"] if not isinstance(i, dict)]
            clip["insert_photos"] = [(i["at"], i["end"], knowledge._cached(dbx, i["path"], i["content_hash"]))
                                     for i in clip["inserts"] if i["kind"] == "image"]

        # ---- Content Editor
        kb = (knowledge.blocks(dbx, kfiles.get(config.BRAND_KEY, []), "ข้อมูลแบรนด์ (ใช้กับทุกสินค้า)")
              + knowledge.blocks(dbx, kfiles.get(product, []), f"ข้อมูลสินค้า: {product}"))
        plans = content_editor.write_content(product, clips, kb, expired)

        # ---- Video Editor: zoom + inserts + header (with video tiles) + text + sound effects in one pass
        lib = sfx.library(dbx, kfiles.get(config.SFX_KEY, []))
        for clip, plan in zip(clips, plans):
            name = f"c{clip['no']}"
            items = list(clip["header_items"])
            if len(items) < 2:
                items += add_crops({**clip, "pictures": []}, plan, work)[: 2 - len(items)]
            layers, tiles = text_layers(plan, clip, work, name, items)
            clip["cover_ms"] = cover_time_ms(layers, clip["duration"])
            zooms, sounds = effects(plan, clip["duration"], layers, lib)
            if clip.get("music"):
                sounds.append({"file": clip["music"], "at": 0.0, "volume": config.MUSIC_VOLUME})
            log.info("clip %d: %d text layers, %d header videos, %d zooms, %d sounds",
                     clip["no"], len(layers), len(tiles), len(zooms), len(sounds))
            clip["final"] = work / f"{today}_{product}_{clip['no']}.mp4"
            try:
                render.compose(clip["main"], clip["inserts"], layers, clip["final"], zooms=zooms, sounds=sounds, tiles=tiles)
            except Exception as e:
                if not tiles:
                    raise
                # header videos have stalled the final render a few times: try again with still header pictures
                log.warning("clip %d: render failed (%s); retrying without header videos", clip["no"], e)
                render.compose(clip["main"], clip["inserts"], layers, clip["final"], zooms=zooms, sounds=sounds, tiles=None)
            clip["plan"] = plan
            plan["caption"] = hashtags.apply(plan.get("caption", ""), hashtags.for_product(product, tag_text))
            if clip.get("ai_voice"):   # TikTok requires realistic AI audio to be disclosed
                plan["caption"] = plan["caption"].rstrip() + "\n\n" + config.AI_VOICE_NOTE
        shutil.rmtree(work / "src", ignore_errors=True)

        # ---- keep a copy for review (a failure here must not stop the posting)
        if config.DROPBOX_OUTPUT_PATH:
            try:
                folder = (f"{config.DROPBOX_OUTPUT_PATH.rstrip('/')}/_ทดลอง/{today}_{product}_{'เสียงAI' if config.PREVIEW_AI else 'เสียงพากย์'}" if preview
                          else f"{config.DROPBOX_OUTPUT_PATH.rstrip('/')}/{today}_{product}")
                notes = []
                for clip in clips:
                    dropbox_src.upload(dbx, clip["final"], f"{folder}/{clip['final'].name}")
                    said = " ".join(t for _, _, t in clip["transcript"])
                    notes.append(f"คลิป {clip['no']}  ({Path(clip['talk']['path']).name}, {clip['duration']:.0f} วิ)\n"
                                 f"แคปชั่น:\n{clip['plan'].get('caption', '')}\n\nคำพูด (ถอดเสียง): {said}\n")
                (work / "captions.txt").write_text("\n-----\n".join(notes), encoding="utf-8")
                dropbox_src.upload(dbx, work / "captions.txt", f"{folder}/captions.txt")
            except Exception as e:
                log.warning("could not copy the clips to Dropbox for review (%s); posting anyway", e)

        if preview:   # try-out only: nothing is posted and no footage or voice line counts as used
            for clip in clips:
                planner.release(con, run_id, clip["no"])
            con.execute("UPDATE runs SET status='preview', note=? WHERE id=?", (f"{len(clips)} preview clip(s)", run_id))
            con.commit()
            log.info("preview ready: %s", ", ".join(c["final"].name for c in clips))
            return True

        if redo:   # re-made clip replaces the video of an already scheduled post
            clip = clips[0]
            asset_id = buffer_pub.upload_video(clip["final"])
            buffer_pub.replace_post_video(redo["post_id"], clip["plan"].get("caption", ""), asset_id, clip.get("cover_ms"))
            planner.mark_used(con, run_id, clip["no"])
            con.execute("UPDATE posts SET asset_id=?, caption=?, overlay_json=? WHERE buffer_post_id=?",
                        (asset_id, clip["plan"].get("caption", ""), json.dumps(clip["plan"], ensure_ascii=False), redo["post_id"]))
            con.execute("UPDATE runs SET status='redo', note=? WHERE id=?", (f"replaced video of post {redo['post_id']}", run_id))
            con.commit()
            log.info("post %s: video replaced", redo["post_id"])
            shutil.rmtree(work, ignore_errors=True)
            return True

        # ---- Publisher
        ok = 0
        for clip in clips:
            ci = clip["no"]
            if config.DRY_RUN:  # preview only: footage stays unused
                planner.release(con, run_id, ci)
                ok += 1
                continue
            channel = config.BUFFER_CHANNEL_IDS[ci - 1]
            try:
                asset_id = buffer_pub.upload_video(clip["final"])
                post_id = buffer_pub.create_post(channel, clip["plan"].get("caption", ""), asset_id, slot + timedelta(minutes=(ci - 1) * config.POST_GAP_MINUTES), clip.get("cover_ms"))
                planner.mark_used(con, run_id, ci)
                if clip.get("vo"):
                    voiceover.commit(con, clip, run_id, channel)
                    if clip.get("ai_script"):
                        from . import ai_voice
                        ai_voice.mark_used(con, product, clip["ai_script"], now_iso())
                con.execute("INSERT INTO posts(run_id, clip_no, channel_id, asset_id, buffer_post_id, caption, overlay_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
                            (run_id, ci, channel, asset_id, post_id, clip["plan"].get("caption", ""),
                             json.dumps(clip["plan"], ensure_ascii=False), now_iso()))
                con.commit()
                ok += 1
                log.info("clip %d -> channel %s, post %s", ci, channel, post_id)
            except Exception:
                log.exception("publishing clip %d failed; its footage stays unused", ci)
                planner.release(con, run_id, ci)

        state = "done" if ok == len(clips) else ("partial" if ok else "failed")
        if config.DRY_RUN:
            state = "dryrun"
        con.execute("UPDATE runs SET status=?, note=? WHERE id=?", (state, f"{ok}/{len(clips)} clips", run_id))
        con.commit()

        if state in ("done", "dryrun"):
            shutil.rmtree(work, ignore_errors=True)
        return bool(ok)
    except Exception as e:
        log.exception("run failed")
        for ci in range(1, config.CLIPS_PER_RUN + 1):
            planner.release(con, run_id, ci)
        con.execute("UPDATE runs SET status='failed', note=? WHERE id=?", (str(e)[:500], run_id))
        con.commit()
        return False



def script_request(con, dbx, kfiles):
    """One-off: น้องคำ writes scripts on request (e.g. for a product before launch); no clips are made."""
    from . import scriptwriter
    held = planner.held_products(dbx, kfiles)
    want = {}
    for part in config.SCRIPT_REQUEST.split(","):
        if "=" in part:
            k, v = part.rsplit("=", 1)
            want[k.strip()] = int(v)
    targets = {}
    if "new" in want:
        total = want.pop("new")
        new = planner.new_products(con, kfiles)
        log.info("new products: %s", ", ".join(new) or "-")
        if new:
            each = -(-total // len(new))
            for p in new:
                targets[p] = each
                if p not in held:   # nothing goes on TikTok before launch
                    dropbox_src.upload_text(
                        dbx, "สินค้ายังไม่เปิดตัว: น้องปันเก็บคลิปไว้ ยังไม่โพสต์\nลบไฟล์นี้เมื่อพร้อมขาย แล้วน้องปันจะเริ่มลงคลิป\n",
                        f"{config.DROPBOX_ROOT.rstrip('/')}/{p}/{config.INFO_DIR_NAME}/{config.HOLD_FILE}")
                    held.add(p)
                    log.info("%s: marked pre-launch (%s)", p, config.HOLD_FILE)
    targets.update(want)
    if config.SCRIPT_BRIEF:
        for p in targets:
            dropbox_src.upload_text(dbx, config.SCRIPT_BRIEF.replace("\\n", "\n") + "\n",
                                    f"{config.DROPBOX_ROOT.rstrip('/')}/{p}/{config.INFO_DIR_NAME}/{config.BRIEF_FILE}")
            log.info("%s: brief saved (%s)", p, config.BRIEF_FILE)
    plan = {p: {"short": n, "free": 0, "need": n, "runs_out": None, "runs_out_th": "",
                "prelaunch": p in held, "brief": config.SCRIPT_BRIEF.replace("\\n", "\n") or None}
            for p, n in targets.items() if n > 0}
    if not plan:
        log.warning("script request: nothing to write (%s)", config.SCRIPT_REQUEST)
        return 1
    expired = {p: planner.flag_lines(dbx, kfiles, p, config.EXPIRED_PROMO_FILE) or [] for p in plan}
    scriptwriter.write_all(con, dbx, kfiles, plan, expired, buffer_pub.create_idea)
    return 0


def main():
    from PIL import features
    if not features.check("raqm"):
        log.warning("Pillow has no raqm: Thai text may render incorrectly")
    con = connect()
    if "--status" in sys.argv:
        print(report.status_txt(con))
        return 0

    tz = ZoneInfo(config.TIMEZONE)
    first = buffer_pub.first_slot()
    # the run belongs to the day its clips are posted (e.g. made at 19:00, posted from 07:00 next day)
    today = first.astimezone(tz).strftime("%Y-%m-%d")
    if not config.DRY_RUN and len(config.BUFFER_CHANNEL_IDS) < config.CLIPS_PER_RUN:
        raise SystemExit(f"BUFFER_CHANNEL_IDS needs {config.CLIPS_PER_RUN} channel ids")

    if config.DIAG:   # one-off: describe the files a failed run left behind
        for f in sorted(config.WORK_DIR.glob("run*/*")):
            if f.suffix.lower() in (".mp4", ".png", ".mov", ".wav"):
                r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                    "stream=codec_type,width,height,pix_fmt,duration,nb_frames", "-of", "csv=p=0", str(f)],
                                   capture_output=True, text=True)
                log.info("diag %s/%s %s %s", f.parent.name, f.name, r.stdout.strip().replace("\n", " | "), r.stderr.strip()[:200])
        return 0
    # leftovers of earlier runs (failed runs keep their work folder for debugging) fill the volume
    for old in list(config.WORK_DIR.glob("run*")) + [config.WORK_DIR / "index"]:
        shutil.rmtree(old, ignore_errors=True)

    dbx = dropbox_src.client()
    kfiles = planner.sync_index(con, dbx)

    done = [r["product"] for r in con.execute(
        "SELECT product FROM runs WHERE run_date=? AND status IN ('done','partial') ORDER BY id", (today,))]
    if config.LIST_POSTS:   # one-off: print what is scheduled in Buffer
        names = dict(zip(config.BUFFER_CHANNEL_IDS, config.BUFFER_CHANNEL_NAMES or config.BUFFER_CHANNEL_IDS))
        for p in buffer_pub.scheduled_posts(all_status=True):
            log.info("post %s %s %s %s %s %s | %s", (p.get("dueAt") or "")[:16], names.get(p["channelId"], p["channelId"]),
                     p.get("status"), p["schedulingType"], p["id"], (p.get("error") or {}).get("message", ""),
                     (p["text"] or "")[:40].replace("\n", " "))
        return 0
    if config.LAUNCH:   # one-off: product(s) go on sale -> remove the pre-launch hold file
        for p in [x.strip() for x in config.LAUNCH.split(",") if x.strip()]:
            path = f"{config.DROPBOX_ROOT.rstrip('/')}/{p}/{config.INFO_DIR_NAME}/{config.HOLD_FILE}"
            try:
                dbx.files_delete_v2(path)
                log.info("%s launched: %s removed", p, config.HOLD_FILE)
            except Exception as e:
                log.warning("%s: could not remove %s (%s)", p, config.HOLD_FILE, e)
        return 0
    if config.MOVE_POSTS:   # one-off: "postid=2026-12-16T12:00,..." (local time)
        tz = ZoneInfo(config.TIMEZONE)
        for part in [x.strip() for x in config.MOVE_POSTS.split(",") if x.strip()]:
            pid, when = part.split("=", 1)
            due = datetime.fromisoformat(when).replace(tzinfo=tz)
            try:
                got = buffer_pub.move_post(pid.strip(), due)
                log.info("post %s moved to %s", pid, got.get("dueAt"))
            except Exception as e:
                log.warning("post %s not moved: %s", pid, e)
        con.commit()
        return 0
    if config.REDO_POST:
        for post_id in [x.strip() for x in config.REDO_POST.split(",") if x.strip()]:
            row = con.execute("""SELECT p.run_id, p.clip_no, r.product FROM posts p JOIN runs r ON r.id=p.run_id
                                 WHERE p.buffer_post_id=?""", (post_id,)).fetchone()
            talk = row and con.execute("SELECT * FROM sources WHERE run_id=? AND clip_no=? AND kind='talk'",
                                       (row["run_id"], row["clip_no"])).fetchone()
            if not talk:
                log.warning("redo %s: post or its talking clip not found", post_id)
                continue
            make_product(con, dbx, kfiles, row["product"], today, first, redo={
                "post_id": post_id, "talk": talk, "segs": json.loads(talk["transcript_json"] or "[]")})
        return 0
    if config.PREVIEW_VO or config.PREVIEW_AI:
        for product in [x.strip() for x in (config.PREVIEW_AI or config.PREVIEW_VO).split(",") if x.strip()]:
            make_product(con, dbx, kfiles, product, today, first, preview=True)
        return 0
    if config.SCRIPT_REQUEST:
        return script_request(con, dbx, kfiles)
    paused = planner.paused_products(dbx, kfiles)
    if paused:
        log.info("paused (สินค้าหมด): %s", ", ".join(sorted(paused)))
    products = [config.PRODUCT_ONLY] if config.PRODUCT_ONLY else [p for p in planner.rotation(con) if p not in paused]
    todo = [p for p in products if config.FORCE or p not in done]
    if config.MAX_PRODUCTS_PER_DAY:
        todo = todo[: max(0, config.MAX_PRODUCTS_PER_DAY - (0 if config.FORCE else len(done)))]
    log.info("clips for %s: already done %s, to make %s", today, done or "-", todo or "-")

    if not todo:
        if not products:
            st = planner.stock(con)
            msg = "ไม่มีคลิปพูดที่ยังไม่ได้ใช้ (" + (", ".join(f"{p}: {v['talk']}" for p, v in st.items()) or "ไม่มีคลิป") + ")"
            log.warning(msg)
            con.execute("INSERT INTO runs(run_date, started_at, status, note) VALUES (?,?,?,?)", (today, now_iso(), "exhausted", msg))
            con.commit()
            if not config.DRY_RUN:
                buffer_pub.create_idea("⚠️ คลิปพูดหมด – เติมคลิปใน Dropbox", msg)
        report.publish(con, dbx)
        report.weekly(con, dbx, today, buffer_pub.create_idea, kfiles)
        return 0 if products else 1

    # one product every PRODUCT_GAP_HOURS: 07:00, 09:00, 11:00, ... (after the ones already scheduled)
    slot_no = 0 if config.FORCE else len(done)
    any_ok, failed = False, []
    for product in todo:
        slot = buffer_pub.product_slot(first, slot_no)
        if config.SLOT_TIME:   # one-off: post this run's clips at a given time of the posting day
            hh, mm = (int(x) for x in config.SLOT_TIME.split(":"))
            slot = slot.replace(hour=hh, minute=mm)
        if make_product(con, dbx, kfiles, product, today, slot):
            any_ok = True
            slot_no += 1
        else:
            failed.append(product)

    st = planner.stock(con)
    low = [p for p, v in st.items() if v["talk"] < config.CLIPS_PER_RUN and p not in paused]
    if low and not config.DRY_RUN:
        buffer_pub.create_idea("⚠️ คลิปพูดใกล้หมด",
                               "สินค้าที่เหลือคลิปพูดไม่ถึง 3: " + ", ".join(f"{p} ({st[p]['talk']})" for p in low))
    try:
        voiceover.retire_used_hands(con, dbx)
    except Exception as e:
        log.warning("moving used hands-on files failed: %s", e)
    report.publish(con, dbx)
    report.weekly(con, dbx, today, buffer_pub.create_idea, kfiles)
    if failed:
        log.warning("not made: %s", ", ".join(failed))
    alert_problems(con, today, failed)
    return 0 if any_ok else 1


def alert_problems(con, today, failed):
    """Tell the team in Buffer when a product's clips were not (all) made, with the reason."""
    rows = con.execute("""SELECT product, status, note FROM runs WHERE run_date=? AND status IN ('failed','partial','exhausted')
                          AND started_at >= ? ORDER BY id""", (today, RUN_STARTED)).fetchall()
    if not rows or config.DRY_RUN:
        return
    lines = []
    for r in rows:
        what = "ทำไม่สำเร็จ" if r["status"] != "partial" else "ทำได้ไม่ครบทุกช่อง"
        lines.append(f"• {r['product'] or '-'}: {what} ({(r['note'] or '')[:160]})")
    try:
        buffer_pub.create_idea(f"❌ คลิปลง {today} มีปัญหา {len(rows)} รายการ",
                               "\n".join(lines) + "\n\nช่วงเวลานั้นจะว่าง ถ้าต้องการให้ทำใหม่ แจ้งได้เลย")
    except Exception as e:
        log.warning("could not send the problem alert: %s", e)


RUN_STARTED = now_iso()


def _main_with_alert():
    try:
        return main()
    except Exception as e:   # the whole run crashed: say so, do not stay silent
        log.exception("run crashed")
        if not config.DRY_RUN:
            try:
                buffer_pub.create_idea("❌ รอบตัดคลิปล้มทั้งรอบ", f"{type(e).__name__}: {str(e)[:300]}\n\nคืนนี้ไม่มีคลิปใหม่ แจ้งผู้ดูแลระบบ")
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    sys.exit(_main_with_alert())
