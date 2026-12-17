"""Publisher: upload finished clips to Buffer and create TikTok notification posts."""
import base64
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import config

log = logging.getLogger("buffer")
API = "https://api.buffer.com"
UPLOADS = "https://uploads.buffer.com/uploads"


def _headers():
    if not config.BUFFER_API_KEY:
        raise SystemExit("Set BUFFER_API_KEY")
    return {"Authorization": f"Bearer {config.BUFFER_API_KEY}"}


def gql(query, variables=None):
    r = requests.post(API, json={"query": query, "variables": variables or {}},
                      headers={**_headers(), "Content-Type": "application/json"}, timeout=60)
    r.raise_for_status()
    data = r.json()
    if data.get("errors"):
        raise RuntimeError(f"Buffer API error: {data['errors']}")
    return data["data"]


def upload_video(path: Path) -> str:
    b64 = lambda s: base64.b64encode(s.encode()).decode()
    size = path.stat().st_size
    headers = {**_headers(),
               "Tus-Resumable": "1.0.0",
               "Content-Type": "application/offset+octet-stream",
               "Upload-Length": str(size),
               "Upload-Metadata": f"filename {b64(path.name)},organizationId {b64(config.BUFFER_ORG_ID)}"}
    with open(path, "rb") as f:
        r = requests.post(UPLOADS, data=f, headers=headers, timeout=600)
    if r.status_code >= 300:
        raise RuntimeError(f"Buffer upload failed {r.status_code}: {r.text[:300]}")
    asset = r.json()
    asset_id, status = asset["id"], asset.get("status")
    wait = 5
    while status == "processing":
        time.sleep(wait)
        wait = min(wait * 2, 60)
        d = gql("query($i: AssetsInput!){ assets(input:$i){ edges { node { id status } } } }",
                {"i": {"organizationId": config.BUFFER_ORG_ID, "ids": [asset_id]}})
        status = d["assets"]["edges"][0]["node"]["status"]
    if status != "ready":
        raise RuntimeError(f"Buffer asset {asset_id} status {status}")
    return asset_id


def create_post(channel_id: str, text: str, asset_id: str, due_at: datetime, cover_ms: int | None = None) -> str:
    q = """mutation($input: CreatePostInput!){ createPost(input:$input){
             __typename
             ... on PostActionSuccess { post { id dueAt } }
             ... on MutationError { message } } }"""
    inp = {"channelId": channel_id, "text": text, "schedulingType": config.BUFFER_SCHEDULING_TYPE,
           "mode": "customScheduled", "dueAt": due_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
           "assets": [{"video": {"id": asset_id, **({"metadata": {"thumbnailOffset": int(cover_ms)}} if cover_ms else {})}}],
           "needsApproval": False, "source": "pananchita-tiktok-agent"}
    res = gql(q, {"input": inp})["createPost"]
    if "post" not in res:
        raise RuntimeError(f"createPost failed: {res.get('message', res)}")
    return res["post"]["id"]


def replace_post_video(post_id: str, text: str, asset_id: str, cover_ms: int | None = None):
    """Swap the video (and caption, cover) of a scheduled post; its time and channel stay."""
    q = """mutation($input: EditPostInput!){ editPost(input:$input){
             __typename
             ... on PostActionSuccess { post { id dueAt } }
             ... on MutationError { message } } }"""
    inp = {"id": post_id, "text": text,
           "assets": [{"video": {"id": asset_id, **({"metadata": {"thumbnailOffset": int(cover_ms)}} if cover_ms else {})}}]}
    res = gql(q, {"input": inp})["editPost"]
    if "post" not in res:
        raise RuntimeError(f"editPost failed: {res.get('message', res)}")
    return res["post"]


def move_post(post_id: str, due_at: datetime):
    q = """mutation($input: EditPostInput!){ editPost(input:$input){
             __typename
             ... on PostActionSuccess { post { id dueAt } }
             ... on MutationError { message } } }"""
    res = gql(q, {"input": {"id": post_id, "dueAt": due_at.isoformat(), "mode": "customScheduled"}})["editPost"]
    if "post" not in res:
        raise RuntimeError(f"editPost failed: {res.get('message', res)}")
    return res["post"]


def scheduled_posts(all_status=False):
    """Scheduled posts (soonest first), or the 40 latest posts of any status."""
    filt = "" if all_status else "filter:{status:[scheduled]},"
    order = "desc" if all_status else "asc"
    q = ("query($o:OrganizationId!){posts(first:%d,input:{organizationId:$o,%s"
         "sort:[{field:dueAt,direction:%s}]}){edges{node{id dueAt channelId schedulingType status error{message} text}}}}"
         % (40 if all_status else 100, filt, order))
    return [e["node"] for e in gql(q, {"o": config.BUFFER_ORG_ID})["posts"]["edges"]]


def first_slot() -> datetime:
    """When the first clip of this run is posted (aware datetime)."""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(config.TIMEZONE)
    now = datetime.now(tz)
    post_at = (config.POST_TIMES.split(",")[0].strip() if config.POST_TIMES else "") or config.POST_AT
    if post_at:
        hh, mm = (int(x) for x in post_at.split(":"))
        target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if config.POST_DATE:                           # one-off: make the clips for this day
            y, m, d = (int(x) for x in config.POST_DATE.split("-"))
            return target.replace(year=y, month=m, day=d)
        if target <= now + timedelta(minutes=20):      # too close or past: next day
            target += timedelta(days=1)
        return target
    return now + timedelta(minutes=config.POST_DELAY_MINUTES)


def product_slot(first: datetime, n: int) -> datetime:
    """Posting time of the n-th product of a day: POST_TIMES (e.g. 12:00,19:00,21:00) when set,
    otherwise every PRODUCT_GAP_HOURS from the first slot."""
    times = [t.strip() for t in config.POST_TIMES.split(",") if t.strip()]
    if times:
        hh, mm = (int(x) for x in times[n % len(times)].split(":"))
        return (first + timedelta(days=n // len(times))).replace(hour=hh, minute=mm, second=0, microsecond=0)
    return first + timedelta(hours=config.PRODUCT_GAP_HOURS * n)


def due_time(index: int) -> datetime:
    return first_slot() + timedelta(minutes=index * config.POST_GAP_MINUTES)


def create_idea(title: str, text: str, who: str | None = None):
    """A note for the team. Always logged as one 'NOTIFY|' line (read by the scheduled Claude check-ins);
    also left as a Buffer Idea only when IDEAS_ENABLED=1."""
    name = who or config.AGENT_NAME
    log.info("NOTIFY| %s | %s | %s", name, title, " ⏎ ".join(text.splitlines()))
    if not config.IDEAS_ENABLED:
        return
    try:
        gql("""mutation($input: CreateIdeaInput!){ createIdea(input:$input){ __typename } }""",
            {"input": {"organizationId": config.BUFFER_ORG_ID,
                       "content": {"title": f"[{who or config.AGENT_NAME}] {title}", "text": f"{text}\n\n— {who or config.AGENT_NAME}"}}})
        log.info("Buffer idea created: %s", title)
    except Exception as e:  # a warning must never break the run
        log.warning("could not create Buffer idea: %s", e)
