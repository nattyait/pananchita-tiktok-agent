"""Read footage from Dropbox and (optionally) write results back."""
from pathlib import Path, PurePosixPath

import dropbox
from dropbox.files import FileMetadata, WriteMode

from . import config


def client():
    if not (config.DROPBOX_APP_KEY and config.DROPBOX_APP_SECRET and config.DROPBOX_REFRESH_TOKEN):
        raise SystemExit("Set DROPBOX_APP_KEY, DROPBOX_APP_SECRET and DROPBOX_REFRESH_TOKEN")
    return dropbox.Dropbox(
        app_key=config.DROPBOX_APP_KEY,
        app_secret=config.DROPBOX_APP_SECRET,
        oauth2_refresh_token=config.DROPBOX_REFRESH_TOKEN,
        timeout=600,
    )


def list_videos(dbx):
    """Yield (path_display, product, content_hash) for every video under the roots.

    The product is the first folder under the root: <root>/<product>/.../clip.mov
    Files directly in the root get the product "_misc".
    """
    for root in config.DROPBOX_ROOTS:
        root_p = PurePosixPath(root)
        res = dbx.files_list_folder(root, recursive=True)
        while True:
            for e in res.entries:
                if not isinstance(e, FileMetadata):
                    continue
                if not e.name.lower().endswith(config.VIDEO_EXTS):
                    continue
                rel = PurePosixPath(e.path_display).relative_to(root_p) if e.path_display.lower().startswith(root.lower()) else PurePosixPath(e.name)
                product = rel.parts[0] if len(rel.parts) > 1 else "_misc"
                yield e.path_display, product, e.content_hash
            if not res.has_more:
                break
            res = dbx.files_list_folder_continue(res.cursor)


def download(dbx, path, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dbx.files_download_to_file(str(dest), path)
    return dest


def upload(dbx, local: Path, dropbox_path: str):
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
