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
# v2 ledger (talking-clip format). The old agent.db from the first format is ignored.
DB_PATH = DATA_DIR / "agent_v2.db"
WORK_DIR = DATA_DIR / "work"

# --- Dropbox (footage source) ---------------------------------------------
DROPBOX_APP_KEY = env("DROPBOX_APP_KEY")
DROPBOX_APP_SECRET = env("DROPBOX_APP_SECRET")
DROPBOX_REFRESH_TOKEN = env("DROPBOX_REFRESH_TOKEN")
# Folder in the Dropbox account; each sub-folder = one product. New clips and
# new product folders are picked up automatically on every run.
# Folders whose name starts with "_" or "." are ignored (used for the agent's own files).
DROPBOX_ROOT = env("DROPBOX_ROOT", "/Pananchita666/Tiktok-agent-clip").rstrip("/")
DROPBOX_ROOTS = [DROPBOX_ROOT]
# Finished clips + captions for review (inside the root is fine because of the "_").
DROPBOX_OUTPUT_PATH = env("DROPBOX_OUTPUT_PATH", DROPBOX_ROOT + "/_ผลงาน")
# Readable ledger files written back to Dropbox after every run.
DROPBOX_LOG_PATH = env("DROPBOX_LOG_PATH", DROPBOX_ROOT)
# Knowledge for the Content Editor (any txt / md / pdf / docx / image):
#   <root>/<สินค้า>/ข้อมูลสินค้า/...      about one product
#   <root>/<สินค้า>/ข้อมูลสินค้า.txt      (single-file shortcut)
#   <root>/_ข้อมูลแบรนด์/...              brand voice, banned words, caption examples (all products)
# Videos inside these folders are never used as footage.
INFO_DIR_NAME = env("INFO_DIR_NAME", "ข้อมูลสินค้า")
BRAND_DIR_NAME = env("BRAND_DIR_NAME", "_ข้อมูลแบรนด์")
PRODUCT_INFO_NAMES = ("ข้อมูลสินค้า.txt", "info.txt")
# Promotions that have ended, one per line, e.g. "1 แถม 1" — photos showing them and
# talking clips that mention them are not used, and the text never mentions them.
EXPIRED_PROMO_FILE = env("EXPIRED_PROMO_FILE", "โปรหมดแล้ว.txt")
BRAND_KEY = "__brand__"
# Your own sound effects (wow.mp3, ding.wav, typing.*, whoosh.*) — replace the built-in ones
SFX_DIR_NAME = env("SFX_DIR_NAME", "_เสียงประกอบ")
SFX_KEY = "__sfx__"
ZOOM_FACTOR = float(env("ZOOM_FACTOR", "1.18"))
SFX_ON = env("SFX_ON", "1") == "1"
MAX_KNOWLEDGE_IMAGES = int(env("MAX_KNOWLEDGE_IMAGES", "12"))
MAX_KNOWLEDGE_TEXT_CHARS = int(env("MAX_KNOWLEDGE_TEXT_CHARS", "60000"))

# --- clip settings ---------------------------------------------------------
# Each clip = one talking video (main), kept whole with the pauses removed,
# plus short inserts of non-talking footage / product photos laid over it.
CLIPS_PER_RUN = int(env("CLIPS_PER_RUN", "3"))
PRODUCT_ONLY = env("PRODUCT_ONLY", "")             # force one product (e.g. Glownex)
MAX_CLIP_SECONDS = float(env("MAX_CLIP_SECONDS", "90"))
MIN_MAIN_SPEECH = float(env("MIN_MAIN_SPEECH", "12"))   # talking clips with less speech are not used as main
# speech detection
TALK_MIN_SPEECH_SECONDS = float(env("TALK_MIN_SPEECH_SECONDS", "4"))
TALK_MIN_SPEECH_RATIO = float(env("TALK_MIN_SPEECH_RATIO", "0.30"))
GAP_KEEP_SECONDS = float(env("GAP_KEEP_SECONDS", "0.25"))   # pauses shorter than this stay
SPEECH_PAD_SECONDS = float(env("SPEECH_PAD_SECONDS", "0.10"))
# inserts (B-roll)
BROLL_RATIO = float(env("BROLL_RATIO", "0.40"))      # max share of the clip with an insert box on screen
BROLL_MIN = float(env("BROLL_MIN_SECONDS", "2.5"))
BROLL_MAX = float(env("BROLL_MAX_SECONDS", "3.5"))
BROLL_GAP = float(env("BROLL_GAP_SECONDS", "3.0"))   # face time between inserts
IMAGE_DIR_NAME = env("IMAGE_DIR_NAME", "รูป")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")
SEG_MIN = float(env("SEG_MIN_SECONDS", "1.5"))
SEG_MAX = float(env("SEG_MAX_SECONDS", "5"))
SCENE_THRESHOLD = float(env("SCENE_THRESHOLD", "0.30"))
WIDTH, HEIGHT, FPS = 1080, 1920, 30
# transcript (helps Claude match on-screen text to what is said)
WHISPER_MODEL = env("WHISPER_MODEL", "small")
# text on the clip
FONTS_DIR = Path(env("FONTS_DIR", str(Path(__file__).resolve().parent.parent / "fonts")))
FONT_HEADLINE = env("FONT_HEADLINE", "Prompt-ExtraBold.ttf")
FONT_BODY = env("FONT_BODY", "Prompt-SemiBold.ttf")
# vertical positions (px from the top of a 1080x1920 frame). Hook stays at the top with
# no background; cards sit in the lower part so they do not cover the product at chest height.
HOOK_Y = int(env("HOOK_Y", "300"))
POINT_Y = int(env("POINT_Y", "1300"))
CTA_Y = int(env("CTA_Y", "1320"))
HEADER_TOP = int(env("HEADER_TOP", "22"))        # header block (pictures + 3 lines) starts here (0 = top edge)
HEADER_IMG_H = int(env("HEADER_IMG_H", "290"))   # height of the pictures in the header
HEADER_SIDE = int(env("HEADER_SIDE", "24"))      # left/right margin: 2 wide pictures fill the rest of the width
CAPTION_Y = int(env("CAPTION_Y", "1440"))        # baseline of the bottom caption
HEADLINE_SIZE = int(env("HEADLINE_SIZE", "82"))
SUBLINE_SIZE = int(env("SUBLINE_SIZE", "50"))
BENEFITS_SIZE = int(env("BENEFITS_SIZE", "40"))
CAPTION_SIZE = int(env("CAPTION_SIZE", "68"))
NOTE_SIZE = int(env("NOTE_SIZE", "34"))
PROMO_NOTE = env("PROMO_NOTE", "**ตรวจสอบโปรโมชั่นในตะกร้าก่อนกดสั่ง")
# inserts are shown as a small box (picture-in-picture) where they do not cover the face
PIP_SIZE = int(env("PIP_SIZE", "440"))
PIP_SIZE_SMALL = int(env("PIP_SIZE_SMALL", "340"))   # tried when the big box would cover the face
# brand media for the header (owner photos / brand videos), used for every product
BRAND_MEDIA_DIR = env("BRAND_MEDIA_DIR", "_รูปแบรนด์")
BRAND_MEDIA_KEY = "__brand_media__"
# keep the header off the speaker's face: hide it while a face reaches into it
FACE_STEP = float(env("FACE_STEP", "0.4"))
FACE_MARGIN = int(env("FACE_MARGIN", "30"))
FACE_MIN_SHOW = float(env("FACE_MIN_SHOW", "1.2"))
FACE_MIN_HIDE = float(env("FACE_MIN_HIDE", "0.8"))
# look: light + smooth skin + slightly slimmer figure (talking clips)
BEAUTY_ON = env("BEAUTY_ON", "1") == "1"
SLIM = float(env("SLIM", "0.05"))                # 0.05 = 5% taller/slimmer
SMOOTH = float(env("SMOOTH", "0.07"))            # skin smoothing strength (0 = off)
BRIGHTNESS = float(env("BRIGHTNESS", "0.055"))         # skin one step brighter (was 0.035)
GAMMA = float(env("GAMMA", "1.10"))                      # lifts mid-tones (faces) more than highlights
AUDIO_CLEAN = env("AUDIO_CLEAN", "1") == "1"             # denoise + enhance the voice
EDGE_TRIM_SECONDS = float(env("EDGE_TRIM_SECONDS", "2.0"))  # look for a hand at the phone in the first/last N s
EDGE_MOTION_FACTOR = float(env("EDGE_MOTION_FACTOR", "4.0"))
EDGE_MOTION_MIN = float(env("EDGE_MOTION_MIN", "12.0"))
ACCENT_COLOR = env("ACCENT_COLOR", "#FFE14D")      # *highlighted* words in the hook
CTA_COLOR = env("CTA_COLOR", "#FF3E7F")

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
# Names shown in the Dropbox log, same order as BUFFER_CHANNEL_IDS.
BUFFER_CHANNEL_NAMES = [c.strip() for c in env("BUFFER_CHANNEL_NAMES", "coachkae6666,patchaya963,coachkaepanan").split(",")]
# notification = phone reminder, you add the basket and post by hand.
BUFFER_SCHEDULING_TYPE = env("BUFFER_SCHEDULING_TYPE", "notification")
# Fixed posting time (local, HH:MM): clips made at any time are scheduled for the next
# occurrence of this time, so they can be reviewed first. Empty = post right after the run.
POST_AT = env("POST_AT", "07:00")
# Every product is made each day; product N is posted PRODUCT_GAP_HOURS after product N-1
# (07:00, 09:00, 11:00, ...). MAX_PRODUCTS_PER_DAY = 0 means all products.
PRODUCT_GAP_HOURS = float(env("PRODUCT_GAP_HOURS", "2"))
MAX_PRODUCTS_PER_DAY = int(env("MAX_PRODUCTS_PER_DAY", "0"))
# Minutes after the run for the first reminder (when POST_AT is empty), and gap between channels.
POST_DELAY_MINUTES = int(env("POST_DELAY_MINUTES", "10"))
POST_GAP_MINUTES = int(env("POST_GAP_MINUTES", "5"))

# --- behaviour -------------------------------------------------------------
DRY_RUN = env("DRY_RUN", "0") == "1"          # render only, no Buffer posts
FORCE = env("FORCE", "0") == "1"              # allow a 2nd run on the same day
TIMEZONE = env("TZ_NAME", "Asia/Bangkok")
VIDEO_EXTS = (".mov", ".mp4", ".m4v")

# Weekly footage summary (Buffer idea + Dropbox file). Weekday of the RUN: 0=Mon ... 4=Fri.
WEEKLY_REPORT_WEEKDAY = int(env("WEEKLY_REPORT_WEEKDAY", "4"))
WEEKLY_REPORT_NOW = env("WEEKLY_REPORT_NOW", "0") == "1"   # 1 = send it on the next run whatever the day

# How the agent signs its notes in Buffer and the Dropbox reports
AGENT_NAME = env("AGENT_NAME", "น้องปัน – Content Creator")
SCRIPTWRITER_NAME = env("SCRIPTWRITER_NAME", "น้องคำ – Scriptwriter")
SCRIPTS_DIR_NAME = env("SCRIPTS_DIR_NAME", "_บทพูด")          # <root>/_บทพูด/<product>.txt
OUT_OF_STOCK_FILE = env("OUT_OF_STOCK_FILE", "สินค้าหมด.txt")  # in <product>/ข้อมูลสินค้า/: pause the product
SCRIPT_ONLY = env("SCRIPT_ONLY", "")   # comma-separated products: write scripts only for these (re-runs)
HOLD_FILE = env("HOLD_FILE", "รอเปิดตัว.txt")   # in <product>/ข้อมูลสินค้า/: scripts yes, posting no (pre-launch)
# one-off script request, then the run stops (no clips made): "new=20" = new products, 20 scripts shared;
# or "สินค้า A=20,สินค้า B=10"
SCRIPT_REQUEST = env("SCRIPT_REQUEST", "")
BRIEF_FILE = env("BRIEF_FILE", "บรีฟบทพูด.txt")   # in <product>/ข้อมูลสินค้า/: owner's script brief, overrides style rules
SCRIPT_BRIEF = env("SCRIPT_BRIEF", "")          # one-off: text saved as BRIEF_FILE for the products in SCRIPT_REQUEST

# Voice-over clips (fill channels when talking clips run short)
VOICEOVER_ON = env("VOICEOVER_ON", "1") == "1"
HANDS_DIR_NAME = env("HANDS_DIR_NAME", "งานมือ")            # <product>/งานมือ/: hands-on footage for voice-over clips
HAND_SEG_MIN = float(env("HAND_SEG_MIN", "3.0"))
HAND_SEG_MAX = float(env("HAND_SEG_MAX", "8.0"))
HAND_PIECE_MAX = float(env("HAND_PIECE_MAX", "8.0"))         # longest hands-on shot in a clip
VOICE_MIN_SECONDS = float(env("VOICE_MIN_SECONDS", "26"))
VOICE_MAX_SECONDS = float(env("VOICE_MAX_SECONDS", "38"))
VOICE_SNIP_MIN = float(env("VOICE_SNIP_MIN", "3.0"))
VOICE_SNIP_MAX = float(env("VOICE_SNIP_MAX", "10.0"))
VOICE_COOLDOWN_DAYS = int(env("VOICE_COOLDOWN_DAYS", "14"))  # a voice line is not reused on the same channel within N days
VOICE_TRANSCRIBE_PER_RUN = int(env("VOICE_TRANSCRIBE_PER_RUN", "6"))
MUSIC_VOLUME = float(env("MUSIC_VOLUME", "0.12"))           # music bed under the voice (_เสียงประกอบ/เพลง/)
PRODUCT_ONLY_TALK = False
BRAND_MEDIA_NO_PRODUCT_DIR = env("BRAND_MEDIA_NO_PRODUCT_DIR", "ไม่ถือสินค้า")  # _รูปแบรนด์/<สินค้า>/ or /ไม่ถือสินค้า/ overrides the AI tag
PREVIEW_VO = env("PREVIEW_VO", "")   # "สินค้า,สินค้า": make one voice-over try-out clip each to _ผลงาน/_ทดลอง/, no posting
BROLL_RATIO_HIGH = float(env("BROLL_RATIO_HIGH", "0.60"))  # clips where the face is high (header pictures hidden)
BROLL_GAP_HIGH = float(env("BROLL_GAP_HIGH", "2.0"))
REDO_POST = env("REDO_POST", "")   # Buffer post id(s): re-make that clip with current rules and swap the video
CUTAWAY_MAX = float(env("CUTAWAY_MAX", "2.2"))   # full-screen product shot when the face leaves no room for a box
AUTO_WB = env("AUTO_WB", "1") == "1"                  # neutralise yellow/blue light (gray world)
WB_STRENGTH = float(env("WB_STRENGTH", "0.35"))
SATURATION = float(env("SATURATION", "1.05"))          # was 1.08 (made warm light look yellow)
LUMA_DIM = float(env("LUMA_DIM", "105"))       # average brightness at/below which the full brightening applies
LUMA_BRIGHT = float(env("LUMA_BRIGHT", "150"))  # at/above this no brightening at all (already bright scene)
DARKEN_MAX = float(env("DARKEN_MAX", "0.04"))   # most a very bright scene is darkened
CONTRAST = float(env("CONTRAST", "1.10"))   # a little more depth so the picture does not look washed out
SKIN_LIFT = float(env("SKIN_LIFT", "0.045"))   # skin only, one shade lighter (0 = off)
SKIN_CB = (77, 127)
SKIN_CR = (135, 175)
POST_TIMES = env("POST_TIMES", "")   # e.g. "12:00,19:00,21:00": one product per time, every channel
MOVE_POSTS = env("MOVE_POSTS", "")   # one-off: move scheduled posts "id=YYYY-MM-DDTHH:MM,..."
LAUNCH = env("LAUNCH", "")   # one-off: products now on sale (removes รอเปิดตัว.txt)
POST_DATE = env("POST_DATE", "")   # one-off: "YYYY-MM-DD" make clips for that posting day
CUT_PHRASES = env("CUT_PHRASES", "")   # one-off: spoken lines containing these are cut out (use with REDO_POST)
LIST_POSTS = env("LIST_POSTS", "") == "1"   # one-off: log the scheduled Buffer posts
SLOT_TIME = env("SLOT_TIME", "")   # one-off: "21:00" post this run's clips at that time
DIAG = env("DIAG", "") == "1"
IDEAS_ENABLED = env("IDEAS_ENABLED", "0") == "1"   # notes go to the Claude scheduled check-ins, not Buffer Ideas
# AI voice (ElevenLabs clone of the brand owner's own voice, used with her consent)
ELEVENLABS_API_KEY = env("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = env("ELEVENLABS_VOICE_ID", "")      # set when a Professional clone was made in ElevenLabs
ELEVENLABS_VOICE_NAME = env("ELEVENLABS_VOICE_NAME", "Pananchita - Kae (own voice)")
ELEVENLABS_MODEL = env("ELEVENLABS_MODEL", "eleven_v4")
TTS_STABILITY = float(env("TTS_STABILITY", "0.5"))
TTS_SIMILARITY = float(env("TTS_SIMILARITY", "0.85"))
CLONE_SECONDS = float(env("CLONE_SECONDS", "150"))
PREVIEW_AI = env("PREVIEW_AI", "")              # "สินค้า": AI-voice try-out clips to _ผลงาน/_ทดลอง/, no posting
PREVIEW_AI_COUNT = int(env("PREVIEW_AI_COUNT", "3"))
TTS_FORMAT = env("TTS_FORMAT", "mp3_44100_128")   # 192 kbps needs the Creator tier
TTS_TEMPO = float(env("TTS_TEMPO", "1.08"))   # a little quicker, TikTok pace
COMPOSE_TIMEOUT = int(env("COMPOSE_TIMEOUT", "900"))   # seconds for one clip's final render
AI_VOICE_ON = env("AI_VOICE_ON", "1") == "1"   # hands-on (voice-over) clips use the AI voice + น้องคำ's scripts
AI_VOICE_NOTE = env("AI_VOICE_NOTE", "🔊 เสียงพากย์ในคลิปนี้สร้างด้วย AI จากเสียงเจ้าของแบรนด์")
