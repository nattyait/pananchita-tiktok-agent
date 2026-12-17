"""22:00 every day: what goes out tomorrow on each TikTok channel (Buffer Idea, signed น้องปัน).

Run: python -m agent.daily_summary   (a separate small Railway cron service, needs only Buffer settings)
"""
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import buffer_pub, config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("daily_summary")
TH_DAYS = ["จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส.", "อา."]


def main():
    tz = ZoneInfo(config.TIMEZONE)
    tomorrow = (datetime.now(tz) + timedelta(days=1)).date()
    names = dict(zip(config.BUFFER_CHANNEL_IDS, config.BUFFER_CHANNEL_NAMES))
    per = defaultdict(list)
    for p in buffer_pub.scheduled_posts():
        if p.get("status") != "scheduled" or not p.get("dueAt"):
            continue
        due = datetime.fromisoformat(p["dueAt"].replace("Z", "+00:00")).astimezone(tz)
        if due.date() == tomorrow:
            per[names.get(p["channelId"], p["channelId"])].append((due, (p.get("text") or "").split("\n")[0][:45]))
    total = sum(len(v) for v in per.values())
    day = f"{TH_DAYS[tomorrow.weekday()]} {tomorrow.day}/{tomorrow.month}"
    lines = []
    for ch in config.BUFFER_CHANNEL_NAMES:
        posts = sorted(per.get(ch, []))
        lines.append(f"{ch}: {len(posts)} คลิป" + ("" if posts else "  ⚠️ ไม่มีโพสต์"))
        lines += [f"   {d:%H:%M}  {t}" for d, t in posts]
    want = config.CLIPS_PER_RUN * (config.MAX_PRODUCTS_PER_DAY or 3)
    title = f"📅 พรุ่งนี้ {day}: {total} คลิป" + ("" if total >= want else f" (ขาด {want - total})")
    text = "\n".join(lines)
    log.info("%s\n%s", title, text)
    buffer_pub.create_idea(title, text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
