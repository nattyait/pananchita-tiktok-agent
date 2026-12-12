"""All settings come from environment variables (set them in Railway)."""
import os
from pathlib import Path


def env(key, default=None, required=False):
    val = os.environ.get(key, default)
    if required and not val:
        raise SystemExit(f"Missing required environment variable: {key}")
    return val


# --- storage ---------------------------------------------------------------
DATA_DIR = Path(env("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "agent.db"
WORK_DIR = DATA_DIR / "work"

# --- Dropbox (footage source) ---------------------------------------------
DROPBOX_APP_KEY = env("DROPBOX_APP_KEY")
DROPBOX_APP_SECRET = env("DROPBOX_APP_SECRET")
DROPBOX_REFRESH_TOKEN = env("DROPBOX_REFRESH_TOKEN")
# Folder in the Dropbox account; each sub-folder = one product.
# Several roots can be given, separated by ";" (old and new folders).
DROPBOX_ROOTS = [p.strip() for p in env("DROPBOX_ROOT", "/Pananchita666/Clip 7-12-26").split(";") if p.strip()]
# Optional: where to drop the finished clips + captions for review.
DROPBOX_OUTPUT_PATH = env("DROPBOX_OUTPUT_PATH", "")

# --- clip settings ---------------------------------------------------------
CLIP_SECONDS = float(env("CLIP_SECONDS", "30"))
CLIPS_PER_RUN = int(env("CLIPS_PER_RUN", "3"))
SEG_MIN = float(env("SEG_MIN_SECONDS", "1.5"))
SEG_MAX = float(env("SEG_MAX_SECONDS", "5"))
SCENE_THRESHOLD = float(env("SCENE_THRESHOLD", "0.30"))
WIDTH, HEIGHT, FPS = 1080, 1920, 30
FONTS_DIR = Path(env("FONTS_DIR", str(Path(__file__).resolve().parent.parent / "fonts")))
FONT_NAME = env("FONT_NAME", "Kanit")

# --- Claude (Content Editor) ----------------------------------------------
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY")
CLAUDE_MODEL = env("CLAUDE_MODEL", "claude-sonnet-5-5")
BRAND_NAME = env("BRAND_NAME", "ปนันชิตา (Pananchita)")
PRODUCTS_FILE = Path(env("PRODUCTS_FILE", str(Path(__file__).resolve().parent.parent / "products.json")))

# --- Buffer (publishing) ---------------------------------------------------
BUFFER_API_KEY = env("BUFFER_API_KEY")
BUFFER_ORG_ID = env("BUFFER_ORG_ID")
# One channel per clip, in order. Clip 1 -> first id, etc.
BUFFER_CHANNEL_IDS = [c.strip() for c in env("BUFFER_CHANNEL_IDS", "").split(",") if c.strip()]
# notification = phone reminder, you add the basket and post by hand.
BUFFER_SCHEDULING_TYPE = env("BUFFER_SCHEDULING_TYPE", "notification")
# Minutes after the run for the first reminder, and gap between channels.
POST_DELAY_MINUTES = int(env("POST_DELAY_MINUTES", "10"))
POST_GAP_MINUTES = int(env("POST_GAP_MINUTES", "5"))

# --- behaviour -------------------------------------------------------------
DRY_RUN = env("DRY_RUN", "0") == "1"          # render only, no Buffer posts
FORCE = env("FORCE", "0") == "1"              # allow a 2nd run on the same day
TIMEZONE = env("TZ_NAME", "Asia/Bangkok")
VIDEO_EXTS = (".mov", ".mp4", ".m4v")
