"""Read footage from Dropbox and (optionally) write results back."""
import logging
from pathlib import Path, PurePosixPath

import dropbox
import dropbox.common
import dropbox.exceptions
from dropbox.files import FileMetadata, WriteMode

from . import config

log = logging.getLogger("dropbox_src")


def client():
    if not (config.DROPBOX_APP_KEY and config.DROPBOX_APP_SECRET and config.DROPBOX_REFRESH_TOKEN):
        raise SystemExit("Set DROPBOX_APP_KEY, DROPBOX_APP_SECRET and DROPBOX_REFRESH_TOKEN")
    dbx = dropbox.Dropbox(
        app_key=config.DROPBOX_APP_KEY,
        app_secret=config.DROPBOX_APP_SECRET,
        oauth2_refresh_token=config.DROPBOX_REFRESH_TOKEN,
        timeout=600,
    )
    acct = dbx.users_get_current_account()
    log.info("Dropbox account: %s", acct.email)
    # Dropbox Business "team space": folders like /Pananchita666 live in the team
    # root, not in the member's home folder, so point the API at the team root.
    root_ns = getattr(acct.root_info, "root_namespace_id", None)
    if root_ns and root_ns != acct.root_info.home_namespace_id:
        log.info("team space detected, using team root namespace")
        dbx = dbx.with_path_root(dropbox.common.PathRoot.root(root_ns))
    return dbx


def _explain_not_found(dbx, root):
    try:
        top = [e.name for e in dbx.files_list_folder("").entries]
    except Exception as e:  # pragma: no cover
        top = [f"(list failed: {e})"]
    raise SystemExit(f"Dropbox folder not found: {root!r}. This account sees top-level: {top}")


def scan(dbx):
    """Walk the root folder(s).

    Returns (videos, knowledge, images):
      videos    = [(path_display, product, content_hash)]
      knowledge = {product | BRAND_KEY: [(path_display, content_hash)]}
      images    = [(path_display, product, content_hash)]   # photos to insert into clips
                  (directly in <product>/ or in <product>/รูป/)
    The product is the first folder under the root: <root>/<product>/.../clip.mov
    Ignored: files lying directly in the root, and anything inside a folder whose
    name starts with "_" or "." (except the brand knowledge folder).
    """
    videos, knowledge, images = [], {}, []
    for root in config.DROPBOX_ROOTS:
        try:
            res = dbx.files_list_folder(root, recursive=True)
        except dropbox.exceptions.ApiError as err:
            if "not_found" in str(err.error):
                _explain_not_found(dbx, root)
            raise
        while True:
            for e in res.entries:
                if not isinstance(e, FileMetadata) or e.name.startswith("."):
                    continue
                rel = PurePosixPath(e.path_display[len(root):].lstrip("/"))
                if len(rel.parts) < 2:
                    continue
                if rel.parts[0] == config.BRAND_MEDIA_DIR:
                    if e.name.lower().endswith(config.IMAGE_EXTS + config.VIDEO_EXTS):
                        knowledge.setdefault(config.BRAND_MEDIA_KEY, []).append((e.path_display, e.content_hash))
                    continue
                if rel.parts[0] == config.SFX_DIR_NAME:
                    knowledge.setdefault(config.SFX_KEY, []).append((e.path_display, e.content_hash))
                    continue
                if rel.parts[0] == config.BRAND_DIR_NAME:
                    knowledge.setdefault(config.BRAND_KEY, []).append((e.path_display, e.content_hash))
                    continue
                if any(part[:1] in "_." for part in rel.parts):
                    continue
                product = rel.parts[0]
                if len(rel.parts) >= 3 and rel.parts[1] == config.INFO_DIR_NAME:
                    knowledge.setdefault(product, []).append((e.path_display, e.content_hash))
                elif len(rel.parts) == 2 and e.name in config.PRODUCT_INFO_NAMES:
                    knowledge.setdefault(product, []).append((e.path_display, e.content_hash))
                elif e.name.lower().endswith(config.VIDEO_EXTS):
                    videos.append((e.path_display, product, e.content_hash))
                elif e.name.lower().endswith(config.IMAGE_EXTS) and (
                        len(rel.parts) == 2 or (len(rel.parts) == 3 and rel.parts[1] == config.IMAGE_DIR_NAME)):
                    images.append((e.path_display, product, e.content_hash))
            if not res.has_more:
                break
            res = dbx.files_list_folder_continue(res.cursor)
    return videos, knowledge, images


def read_text(dbx, path) -> str:
    _, resp = dbx.files_download(path)
    return resp.content.decode("utf-8", errors="replace").strip()


def upload_text(dbx, text: str, dropbox_path: str, attempts=3):
    import time
    for i in range(attempts):
        try:
            dbx.files_upload(text.encode("utf-8"), dropbox_path, mode=WriteMode.overwrite, mute=True)
            return
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(5 * (i + 1))


def download(dbx, path, dest: Path, attempts=4):
    """Download with retries: Dropbox sometimes drops the connection mid-transfer."""
    import time
    dest.parent.mkdir(parents=True, exist_ok=True)
    for i in range(attempts):
        try:
            dbx.files_download_to_file(str(dest), path)
            return dest
        except (dropbox.exceptions.ApiError, dropbox.exceptions.AuthError):
            raise  # not a network problem: retrying will not help
        except Exception as e:
            if i == attempts - 1:
                raise
            wait = 5 * (i + 1)
            log.warning("download of %s failed (%s), retry in %ds", path, type(e).__name__, wait)
            time.sleep(wait)


def upload(dbx, local: Path, dropbox_path: str, attempts=4):
    import time
    for i in range(attempts):
        try:
            _upload(dbx, local, dropbox_path)
            break
        except (dropbox.exceptions.ApiError, dropbox.exceptions.AuthError):
            raise
        except Exception as e:
            if i == attempts - 1:
                raise
            log.warning("upload of %s failed (%s), retry in %ds", dropbox_path, type(e).__name__, 5 * (i + 1))
            time.sleep(5 * (i + 1))
    size = local.stat().st_size
    got = dbx.files_get_metadata(dropbox_path).size
    log.info("uploaded %s (%.1f MB)", dropbox_path, got / 1e6)
    if got != size:
        raise RuntimeError(f"Dropbox upload incomplete for {dropbox_path}: {got} of {size} bytes")


def _upload(dbx, local: Path, dropbox_path: str):
    size = local.stat().st_size
    chunk = 8 * 1024 * 1024
    with open(local, "rb") as f:
        if size <= chunk:
            dbx.files_upload(f.read(), dropbox_path, mode=WriteMode.overwrite)
            return
        start = dbx.files_upload_session_start(f.read(chunk))
        cursor = dropbox.files.UploadSessionCursor(session_id=start.session_id, offset=f.tell())
        commit = dropbox.files.CommitInfo(path=dropbox_path, mode=WriteMode.overwrite)
        while f.tell() < size:
            if size - f.tell() <= chunk:
                dbx.files_upload_session_finish(f.read(chunk), cursor, commit)
            else:
                dbx.files_upload_session_append_v2(f.read(chunk), cursor)
                cursor.offset = f.tell()
