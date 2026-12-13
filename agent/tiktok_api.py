"""TikTok Login Kit + Display API for น้องวิว (Content Analyst).

Tokens for each connected TikTok account are kept on น้องวิว's own volume
(VIEW_DATA_DIR/tiktok_tokens.json), keyed by open_id. Access tokens are refreshed
automatically with the refresh token.
"""
import json
import logging
import os
import secrets
import time
import urllib.parse
from pathlib import Path

import requests

log = logging.getLogger("tiktok")

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
API = "https://open.tiktokapis.com/v2"
SCOPES = "user.info.basic,video.list"
VIDEO_FIELDS = "id,create_time,title,video_description,duration,share_url,view_count,like_count,comment_count,share_count"

DATA_DIR = Path(os.environ.get("VIEW_DATA_DIR", "/data"))
TOKENS = DATA_DIR / "tiktok_tokens.json"


def client_key():
    return os.environ["TIKTOK_CLIENT_KEY"].strip().strip('"\'')


def client_secret():
    return os.environ["TIKTOK_CLIENT_SECRET"].strip().strip('"\'')


def redirect_uri():
    return os.environ.get("TIKTOK_REDIRECT_URI", "https://nong-view-production.up.railway.app/tiktok/callback")


# ------------------------------------------------------------------ storage --

def load() -> dict:
    try:
        return json.loads(TOKENS.read_text())
    except FileNotFoundError:
        return {}


def save(data: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = TOKENS.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(TOKENS)


# -------------------------------------------------------------------- oauth --

def authorize_url(state: str) -> str:
    q = {"client_key": client_key(), "scope": SCOPES, "response_type": "code",
         "redirect_uri": redirect_uri(), "state": state}
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def new_state() -> str:
    return secrets.token_urlsafe(24)


def _token_request(data: dict) -> dict:
    data = {"client_key": client_key(), "client_secret": client_secret(), **data}
    r = requests.post(TOKEN_URL, data=data, timeout=30,
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    j = r.json()
    if r.status_code != 200 or "access_token" not in j:
        raise RuntimeError(f"TikTok token error: {j.get('error')} {j.get('error_description')}")
    return j


def _store(tok: dict, info: dict | None = None) -> dict:
    data = load()
    oid = tok["open_id"]
    acc = data.get(oid, {})
    acc.update({
        "open_id": oid,
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
        "expires_at": time.time() + int(tok.get("expires_in", 86400)) - 120,
        "refresh_expires_at": time.time() + int(tok.get("refresh_expires_in", 31536000)),
        "scope": tok.get("scope", ""),
    })
    if info:
        acc.update(info)
    data[oid] = acc
    save(data)
    return acc


def exchange_code(code: str) -> dict:
    tok = _token_request({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_uri()})
    acc = _store(tok)
    info = user_info(acc)
    return _store(tok, info)


def access_token(acc: dict) -> str:
    if time.time() < acc.get("expires_at", 0):
        return acc["access_token"]
    tok = _token_request({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]})
    acc.update(_store(tok))
    return acc["access_token"]


# ---------------------------------------------------------------------- api --

def _get(acc, path, params=None):
    r = requests.get(f"{API}{path}", params=params, timeout=30,
                     headers={"Authorization": f"Bearer {access_token(acc)}"})
    j = r.json()
    if j.get("error", {}).get("code") not in (None, "ok"):
        raise RuntimeError(f"TikTok API {path}: {j['error']}")
    return j.get("data", {})


def _post(acc, path, params, body):
    r = requests.post(f"{API}{path}", params=params, json=body, timeout=30,
                      headers={"Authorization": f"Bearer {access_token(acc)}", "Content-Type": "application/json"})
    j = r.json()
    if j.get("error", {}).get("code") not in (None, "ok"):
        raise RuntimeError(f"TikTok API {path}: {j['error']}")
    return j.get("data", {})


def user_info(acc: dict) -> dict:
    u = _get(acc, "/user/info/", {"fields": "open_id,display_name,avatar_url"}).get("user", {})
    return {"display_name": u.get("display_name", ""), "avatar_url": u.get("avatar_url", "")}


def videos(acc: dict, since_ts: float = 0, limit: int = 200) -> list[dict]:
    """Recent public videos with their counts, newest first, back to `since_ts`."""
    out, cursor = [], None
    while len(out) < limit:
        body = {"max_count": 20}
        if cursor:
            body["cursor"] = cursor
        d = _post(acc, "/video/list/", {"fields": VIDEO_FIELDS}, body)
        batch = d.get("videos", [])
        out += batch
        if not d.get("has_more") or not batch or (since_ts and batch[-1].get("create_time", 0) < since_ts):
            break
        cursor = d.get("cursor")
    return [v for v in out if not since_ts or v.get("create_time", 0) >= since_ts]


def accounts() -> list[dict]:
    return list(load().values())
