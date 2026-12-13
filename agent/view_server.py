"""น้องวิว's small web page: connect TikTok accounts (Login Kit callback) and show status.

  /                 status: which accounts are connected
  /tiktok/connect   start authorising one TikTok account (only while CONNECT_OPEN=1)
  /tiktok/callback  TikTok redirects here with ?code=...
  /health           for Railway

Run: python -m agent.view_server   (PORT from env, default 8080)
"""
import html
import logging
import os
import time
import urllib.parse
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import tiktok_api

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("view_server")

AGENT = os.environ.get("AGENT_NAME", "น้องวิว – Content Analyst")
STATES: dict[str, float] = {}
BKK = timezone(timedelta(hours=7))


def connect_open() -> bool:
    return os.environ.get("CONNECT_OPEN", "0") == "1"


def page(title: str, body: str) -> bytes:
    return f"""<!doctype html><html lang="th"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>body{{font-family:system-ui,-apple-system,sans-serif;max-width:640px;margin:40px auto;padding:0 20px;
line-height:1.6;color:#222}}h1{{font-size:1.4em}}.card{{border:1px solid #ddd;border-radius:12px;padding:14px 18px;
margin:12px 0}}.btn{{display:inline-block;background:#fe2c55;color:#fff;padding:12px 22px;border-radius:10px;
text-decoration:none;font-weight:600}}.ok{{color:#0a7d33}}.err{{color:#c0172b}}small{{color:#777}}</style>
</head><body><h1>{html.escape(title)}</h1>{body}<p><small>{html.escape(AGENT)} · Pananchita</small></p></body></html>""".encode()


def status_body(note: str = "") -> str:
    accs = tiktok_api.accounts()
    rows = "".join(
        f'<div class="card"><b>{html.escape(a.get("display_name") or "(ไม่มีชื่อ)")}</b> '
        f'<span class="ok">✓ เชื่อมแล้ว</span><br><small>ต่ออายุสิทธิ์ถึง '
        f'{datetime.fromtimestamp(a.get("refresh_expires_at", 0), BKK):%d/%m/%Y}</small></div>'
        for a in accs) or "<p>ยังไม่มีช่องที่เชื่อม</p>"
    btn = ('<p><a class="btn" href="/tiktok/connect">เชื่อมช่อง TikTok</a></p>'
           '<p><small>ถ้าเชื่อมช่องต่อไป: ออกจากระบบ TikTok ในเบราว์เซอร์ก่อน แล้วล็อกอินช่องถัดไป '
           'หรือใช้หน้าต่างไม่ระบุตัวตน (incognito) ช่องละหน้าต่าง</small></p>'
           if connect_open() else "<p><small>ปิดการเชื่อมช่องใหม่อยู่</small></p>")
    return f"{note}<p>เชื่อมแล้ว {len(accs)} ช่อง</p>{rows}{btn}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # keep codes / tokens out of the logs
        log.info("%s %s", self.command, self.path.split("?")[0])

    def send(self, code: int, body: bytes, ctype="text/html; charset=utf-8", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/health":
            return self.send(200, b"ok", "text/plain")
        if url.path == "/":
            return self.send(200, page("เชื่อมช่อง TikTok ให้น้องวิว", status_body()))
        if url.path == "/tiktok/connect":
            if not connect_open():
                return self.send(403, page("ปิดการเชื่อมช่องอยู่", status_body()))
            now = time.time()
            for s, t in list(STATES.items()):
                if now - t > 900:
                    STATES.pop(s, None)
            state = tiktok_api.new_state()
            STATES[state] = now
            return self.send(302, b"", headers={"Location": tiktok_api.authorize_url(state)})
        if url.path == "/tiktok/callback":
            if q.get("error"):
                note = f'<p class="err">TikTok แจ้งว่า: {html.escape(q.get("error_description") or q["error"])}</p>'
                return self.send(400, page("เชื่อมไม่สำเร็จ", status_body(note)))
            if not connect_open() or q.get("state") not in STATES:
                return self.send(400, page("ลิงก์หมดอายุ", status_body('<p class="err">ลองกดปุ่มเชื่อมช่องใหม่อีกครั้ง</p>')))
            STATES.pop(q["state"], None)
            try:
                acc = tiktok_api.exchange_code(q.get("code", ""))
                n = len(tiktok_api.videos(acc, limit=20))
                note = (f'<p class="ok">เชื่อม <b>{html.escape(acc.get("display_name", ""))}</b> สำเร็จ '
                        f'(เห็นคลิปล่าสุด {n} คลิป)</p>')
                log.info("connected account %s, %d recent videos", acc.get("display_name"), n)
                return self.send(200, page("เชื่อมสำเร็จ", status_body(note)))
            except Exception as e:
                log.warning("connect failed: %s", e)
                return self.send(500, page("เชื่อมไม่สำเร็จ", status_body(f'<p class="err">{html.escape(str(e))}</p>')))
        return self.send(404, page("ไม่พบหน้านี้", ""))


def main():
    port = int(os.environ.get("PORT", "8080"))
    log.info("%s listening on %d (connect %s)", AGENT, port, "open" if connect_open() else "closed")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
