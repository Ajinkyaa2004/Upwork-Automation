"""HTTP endpoints: health check, one-time Upwork login, and the draft API
used by the Chrome extension."""
import hmac
import html
import json
import re
import secrets
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import dashboard_web, poller
from .config import config
from .db import Draft, SessionLocal
from .upwork_client import upwork

STARTED_AT = time.time()
_login_states = {}  # state -> expiry time
ROOM_RE = re.compile(r"^/api/rooms/([A-Za-z0-9_\-:.]{4,200})/draft$")
INSERTED_RE = re.compile(r"^/api/drafts/(\d+)/inserted$")


def _draft_json(d):
    return {
        "id": d.id,
        "room_id": d.room_id,
        "status": d.status,
        "client_message": d.client_message,
        "draft_text": d.draft_text,
        "created_at": d.created_at.isoformat() + "Z" if d.created_at else None,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "UpworkAgent"

    # ---------- helpers ----------
    def _send(self, status, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else (
            json.dumps(body) if content_type == "application/json" else body
        ).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _page(self, status, title, message):
        self._send(status, (
            "<!doctype html><meta name=viewport content='width=device-width'>"
            f"<title>{html.escape(title)}</title>"
            "<body style='font-family:system-ui;max-width:520px;margin:60px auto;padding:0 20px'>"
            f"<h2>{html.escape(title)}</h2><p>{html.escape(message)}</p></body>"
        ), "text/html")

    def _key_ok(self, query=None):
        if not config.AGENT_API_KEY:
            return False
        given = self.headers.get("X-Agent-Key") or ((query or {}).get("key") or [""])[0]
        return hmac.compare_digest(given.encode(), config.AGENT_API_KEY.encode())

    def log_message(self, format, *args):
        pass  # keeps tokens and codes in URLs out of the logs

    # ---------- routes ----------
    def do_GET(self):
        if dashboard_web.is_dashboard_request(self):
            return dashboard_web.handle_get(self)
        url = urlparse(self.path)
        query = parse_qs(url.query)
        try:
            if url.path in ("/", "/health"):
                stale_after = max(config.POLL_INTERVAL_SECONDS * 3, 300)
                age = time.time() - (poller.last_poll_at or STARTED_AT)
                if age < stale_after:
                    return self._send(200, b"OK", "text/plain")
                return self._send(503, f"poller stalled for {int(age)}s", "text/plain")

            if url.path == "/upwork/login":
                if not self._key_ok(query):
                    return self._page(403, "Not allowed", "This link needs the correct key.")
                if not config.PUBLIC_BASE_URL:
                    return self._page(500, "Not configured", "PUBLIC_BASE_URL is not set on the server.")
                now = time.time()
                for s, exp in list(_login_states.items()):
                    if exp < now:
                        _login_states.pop(s, None)
                state = secrets.token_urlsafe(24)
                _login_states[state] = now + 600
                auth_url = upwork.authorization_url(state)
                if not config.UPWORK_REDIRECT_URI:
                    self.send_response(302)
                    self.send_header("Location", auth_url)
                    self.end_headers()
                    return
                key = html.escape((query.get("key") or [""])[0])
                return self._send(200, (
                    "<!doctype html><meta name=viewport content='width=device-width'><title>Link Upwork</title>"
                    "<body style='font-family:system-ui;max-width:620px;margin:50px auto;padding:0 20px;line-height:1.5'>"
                    "<h2>Link your Upwork account</h2>"
                    f"<p><b>1.</b> <a href='{html.escape(auth_url)}' target='_blank' rel='noopener'>Open Upwork and click Allow</a> (opens a new tab).</p>"
                    "<p><b>2.</b> After Allow, Upwork sends that tab to another page (it may look blank or show an error, that's fine). "
                    "Copy the <b>full address</b> from that tab's address bar and paste it here:</p>"
                    "<form method=post action='/upwork/finish'>"
                    f"<input type=hidden name=key value='{key}'>"
                    "<textarea name=url rows=4 style='width:100%' placeholder='https://...?code=...&state=...'></textarea>"
                    "<p><button style='padding:8px 16px'>Connect</button></p></form>"
                    "<p style='color:#666;font-size:13px'>This link is valid for 10 minutes.</p></body>"
                ), "text/html")

            if url.path == "/upwork/callback":
                return self._finish_login(query)

            if url.path == "/api/ping":
                if not self._key_ok():
                    return self._send(401, {"error": "bad key"})
                return self._send(200, {"ok": True, "upwork_connected": upwork.is_user_connected()})

            m = ROOM_RE.match(url.path)
            if m:
                if not self._key_ok():
                    return self._send(401, {"error": "bad key"})
                db = SessionLocal()
                try:
                    d = (db.query(Draft).filter(Draft.room_id == m.group(1), Draft.status == "pending")
                         .order_by(Draft.id.desc()).first())
                    return self._send(200, _draft_json(d)) if d else self._send(404, {"error": "no draft"})
                finally:
                    db.close()

            return self._send(404, {"error": "not found"})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {"error": str(e)[:300]})

    def _finish_login(self, query):
        state = (query.get("state") or [""])[0]
        code = (query.get("code") or [""])[0]
        if _login_states.pop(state, 0) < time.time():
            return self._page(400, "Link expired", "Start again from the login link.")
        if not code:
            err = (query.get("error_description") or query.get("error") or ["no code returned"])[0]
            return self._page(400, "Upwork did not grant access", err)
        try:
            upwork.exchange_code(code)
        except Exception as e:
            return self._page(400, "Upwork refused the login", str(e)[:300])
        print("Upwork account connected through the login flow.")
        return self._page(200, "Upwork connected ✅",
                          "The agent can now read new client messages and prepare drafts. You can close this tab.")

    def do_POST(self):
        if dashboard_web.is_dashboard_request(self):
            return dashboard_web.handle_post(self)
        url = urlparse(self.path)
        if url.path == "/upwork/finish":
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 8192)
                form = parse_qs(self.rfile.read(length).decode(errors="replace"))
                if not self._key_ok(form):
                    return self._page(403, "Not allowed", "This link needs the correct key.")
                pasted = (form.get("url") or [""])[0].strip()
                return self._finish_login(parse_qs(urlparse(pasted).query))
            except Exception as e:
                traceback.print_exc()
                return self._page(500, "Something went wrong", str(e)[:300])
        try:
            if not self._key_ok():
                return self._send(401, {"error": "bad key"})

            # Draft for the latest message in a room: returns the prepared one,
            # or writes it now if the poller hasn't yet.
            m = ROOM_RE.match(url.path)
            if m:
                d = poller.draft_for_room(m.group(1), notify=False)
                if not d:
                    return self._send(404, {"error": "nothing to reply to"})
                return self._send(200, _draft_json(d))

            m = INSERTED_RE.match(url.path)
            if m:
                db = SessionLocal()
                try:
                    d = db.query(Draft).filter(Draft.id == int(m.group(1))).first()
                    if d and d.status == "pending":
                        d.status = "inserted"
                        db.commit()
                    return self._send(200, {"ok": True})
                finally:
                    db.close()

            return self._send(404, {"error": "not found"})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {"error": str(e)[:300]})


def run_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", config.HTTP_PORT), Handler)
    print(f"Web server listening on port {config.HTTP_PORT}")
    server.serve_forever()
