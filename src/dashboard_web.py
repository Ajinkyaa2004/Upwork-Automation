"""Read-only team dashboard for the Upwork inboxes (served on DASHBOARD_HOST)."""
import base64
import hashlib
import hmac
import html
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from sqlalchemy import or_

from . import dashboard_sync
from .config import config
from .db import Message, Note, Room, SessionLocal
from .llm import CLIENT_STAGES, HIRING_STAGES

try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo("Asia/Kolkata")
except Exception:  # pragma: no cover
    LOCAL_TZ = timezone(timedelta(hours=5, minutes=30))

SESSION_COOKIE = "ifa_dash"
SESSION_DAYS = 14
_failed = {}  # ip -> [timestamps]


# ---------------------------------------------------------------- auth
def hash_password(password, iterations=200_000, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations)
    # "." separators: docker compose would treat "$" in .env as variables.
    return f"pbkdf2_sha256.{iterations}.{salt}.{dk.hex()}"


def _users():
    users = {}
    for part in config.DASHBOARD_USERS.split(","):
        if ":" in part:
            name, h = part.split(":", 1)
            users[name.strip().lower()] = h.strip()
    return users


def check_password(username, password):
    stored = _users().get((username or "").strip().lower())
    if not stored:
        hash_password(password or "x")  # same work either way
        return False
    try:
        _, iterations, salt, digest = stored.replace("$", ".").split(".")
        dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode(), salt.encode(), int(iterations))
        return hmac.compare_digest(dk.hex(), digest)
    except ValueError:
        return False


def _sign(value):
    mac = hmac.new(config.SESSION_SECRET.encode(), value.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


def make_session(username):
    expiry = int(time.time()) + SESSION_DAYS * 86400
    value = f"{username}|{expiry}"
    return f"{value}|{_sign(value)}"


def read_session(cookie_header):
    if not config.SESSION_SECRET:
        return None
    for part in (cookie_header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == SESSION_COOKIE and v.count("|") == 2:
            user, expiry, sig = v.split("|")
            if hmac.compare_digest(sig, _sign(f"{user}|{expiry}")) and int(expiry) > time.time() \
                    and user in _users():
                return user
    return None


def _rate_limited(ip):
    now = time.time()
    recent = [t for t in _failed.get(ip, []) if now - t < 900]
    _failed[ip] = recent
    return len(recent) >= 10


# ---------------------------------------------------------------- static assets
ASSET_DIR = Path(__file__).parent / "assets"
ASSETS = {}
for _name, _file in (("/favicon.ico", "favicon.png"), ("/favicon.png", "favicon.png"),
                     ("/apple-touch-icon.png", "apple-touch-icon.png"), ("/logo.png", "logo.png")):
    try:
        ASSETS[_name] = (ASSET_DIR / _file).read_bytes()
    except OSError:
        pass


# ---------------------------------------------------------------- formatting
def _dt(iso):
    if not iso:
        return None
    try:
        if iso.isdigit():
            return datetime.fromtimestamp(int(iso) / (1000 if len(iso) > 11 else 1), timezone.utc)
        d = datetime.fromisoformat(iso.replace("Z", "+00:00").replace("+0000", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _now():
    return datetime.now(timezone.utc)


def _age_seconds(iso):
    d = _dt(iso)
    return (_now() - d).total_seconds() if d else None


def duration(seconds):
    s = max(0, int(seconds or 0))
    if s < 3600:
        return f"{max(1, s // 60)}m"
    if s < 86400:
        return f"{s // 3600}h {s % 3600 // 60}m" if s < 36000 and s % 3600 >= 60 else f"{s // 3600}h"
    d, h = s // 86400, s % 86400 // 3600
    return f"{d}d {h}h" if d < 7 and h else f"{d}d"


def ago(iso):
    s = _age_seconds(iso)
    if s is None:
        return ""
    if s < 60:
        return "just now"
    if s < 86400 * 30:
        return duration(s).split(" ")[0] + " ago"
    return _dt(iso).astimezone(LOCAL_TZ).strftime("%d %b %Y")


def when(iso):
    d = _dt(iso)
    return d.astimezone(LOCAL_TZ).strftime("%d %b %Y, %I:%M %p") if d else ""


def day_label(iso):
    d = _dt(iso)
    if not d:
        return ""
    local, today = d.astimezone(LOCAL_TZ).date(), _now().astimezone(LOCAL_TZ).date()
    if local == today:
        return "Today"
    if (today - local).days == 1:
        return "Yesterday"
    return local.strftime("%a, %d %b %Y")


def e(x):
    return html.escape(str(x or ""))


def initials(name):
    parts = [p for p in (name or "?").replace("-", " ").split() if p[:1].isalpha()]
    return ((parts[0][0] + (parts[1][0] if len(parts) > 1 else "")) if parts else "?").upper()


AVATAR_COLORS = ["#6a4ff0", "#0ea5e9", "#f97316", "#10b981", "#ec4899", "#8b5cf6", "#14b8a6", "#eab308"]


def avatar(name, size=""):
    c = AVATAR_COLORS[int(hashlib.md5((name or "").encode()).hexdigest(), 16) % len(AVATAR_COLORS)]
    return f'<span class="av {size}" style="background:{c}1f;color:{c}">{e(initials(name))}</span>'


STAGE_COLORS = {
    "new lead": "#2563eb", "new applicant": "#2563eb", "in discussion": "#7c3aed",
    "proposal / negotiation": "#d97706", "interview scheduled": "#d97706", "trial / test task": "#0891b2",
    "active work": "#059669", "hired": "#059669", "waiting on them": "#64748b", "waiting on us": "#dc2626",
    "closed / no action": "#94a3b8", "not moving forward": "#94a3b8",
}
CLOSED = {"closed / no action", "not moving forward"}
INBOX_LABELS = {"clients": "Clients", "hiring": "Hiring"}
INBOX_NOUN = {"clients": "client", "hiring": "candidate"}
NEEDS_REPLY_DAYS = 30


def stages_for(inbox):
    return HIRING_STAGES if inbox == "hiring" else CLIENT_STAGES


def stage_badge(stage):
    if not stage:
        return '<span class="badge muted">AI summary pending</span>'
    c = STAGE_COLORS.get(stage.lower(), "#475569")
    return f'<span class="badge" style="background:{c}14;color:{c};border-color:{c}33">{e(stage)}</span>'


def is_closed(r):
    return (r.stage or "").lower() in CLOSED


def needs_reply(r):
    age = _age_seconds(r.last_message_at)
    return (not r.last_from_us and not is_closed(r) and age is not None
            and age < NEEDS_REPLY_DAYS * 86400)


def follow_up(r):
    age = _age_seconds(r.last_message_at)
    return (r.last_from_us and not is_closed(r) and age is not None
            and 3 * 86400 <= age < NEEDS_REPLY_DAYS * 86400)


def wait_pill(r):
    if not needs_reply(r):
        return ""
    s = _age_seconds(r.last_message_at)
    level = "ok" if s < 4 * 3600 else ("warn" if s < 86400 else "late")
    return f'<span class="pill {level}" title="Time since their last message">⏱ waiting {duration(s)}</span>'


def inbox_names():
    """Tab names in configured order, once each (several accounts can feed one tab)."""
    seen = []
    for n, _ in config.DASHBOARD_INBOXES:
        if n not in seen:
            seen.append(n)
    return seen


def upwork_link(room_id):
    return f"https://www.upwork.com/ab/messages/rooms/{quote(room_id)}"


def csrf_token(user):
    return _sign(f"csrf|{user}")


# ---------------------------------------------------------------- page shell
CSS = """
:root{--brand:#6a4ff0;--brand2:#4f35c9;--brand-soft:#f1edff;--bg:#f6f6fa;--card:#fff;--ink:#16162a;--mut:#6b7085;
--line:#e9e9f1;--ok:#059669;--warn:#d97706;--late:#dc2626;--r:14px;--sh:0 1px 2px rgba(20,20,43,.04),0 4px 14px rgba(20,20,43,.04)}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;font:14px/1.55 Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:var(--bg);color:var(--ink);-webkit-font-smoothing:antialiased}
a{color:inherit;text-decoration:none}
.app{display:flex;min-height:100vh}
.side{width:236px;flex:none;background:#fff;border-right:1px solid var(--line);padding:20px 14px;position:sticky;top:0;height:100vh;display:flex;flex-direction:column}
.logo{display:flex;align-items:center;gap:10px;padding:4px 10px 22px}.logo img{height:26px}
.logo span{font-weight:700;font-size:13px;color:var(--mut);border-left:1px solid var(--line);padding-left:10px}
.nav a{display:flex;align-items:center;gap:10px;padding:9px 12px;border-radius:10px;color:#454a63;font-weight:600;margin-bottom:2px;transition:background .15s,color .15s}
.nav a:hover{background:#f4f3fa}.nav a.on{background:var(--brand-soft);color:var(--brand2)}
.nav .ic{width:18px;text-align:center;opacity:.85}.nav .cnt{margin-left:auto;background:var(--late);color:#fff;font-size:11px;font-weight:700;border-radius:999px;padding:1px 7px}
.side .foot{margin-top:auto;font-size:12px;color:var(--mut);padding:10px 12px;border-top:1px solid var(--line)}
.side .foot b{color:var(--ink);font-weight:650}.side .foot a{color:var(--brand2);font-weight:600}
.sync{display:flex;align-items:center;gap:6px;margin-bottom:8px}.sync i{width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 3px #05966922}
.main{flex:1;min-width:0}.kpis>*,.cols>*,.det>*{min-width:0}
.head{display:flex;align-items:center;gap:16px;padding:22px 32px 6px;flex-wrap:wrap}
.head h1{margin:0;font-size:22px;letter-spacing:-.01em}.head .sub2{color:var(--mut);font-size:13px}
.gsearch{margin-left:auto}.gsearch input{width:300px;padding:9px 14px 9px 34px;border:1px solid var(--line);border-radius:11px;font:inherit;background:#fff url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16' fill='none' stroke='%236b7085' stroke-width='2'%3E%3Ccircle cx='7' cy='7' r='5'/%3E%3Cpath d='m11 11 3.5 3.5'/%3E%3C/svg%3E") no-repeat 11px center;transition:border-color .15s,box-shadow .15s}
.gsearch input:focus{outline:0;border-color:var(--brand);box-shadow:0 0 0 4px #6a4ff01a}
.body{padding:14px 32px 40px;animation:fade .25s ease}
@keyframes fade{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:14px;margin-bottom:20px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:16px 18px;box-shadow:var(--sh);transition:transform .15s,box-shadow .15s;display:block}
a.kpi:hover{transform:translateY(-2px);box-shadow:0 8px 24px rgba(20,20,43,.08)}
.kpi b{display:block;font-size:26px;line-height:1.15;letter-spacing:-.02em}.kpi span{color:var(--mut);font-size:12.5px;font-weight:500}
.kpi small{display:block;color:var(--mut);font-size:12px;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi.alert b{color:var(--late)}
.cols{display:grid;grid-template-columns:1.45fr 1fr;gap:18px;align-items:start}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--sh);margin-bottom:18px}
.card>h2{margin:0;padding:15px 18px 12px;font-size:14.5px;display:flex;align-items:center;gap:8px;border-bottom:1px solid var(--line)}
.card>h2 .more{margin-left:auto;font-size:12.5px;color:var(--brand2);font-weight:600}
.card>h2 .n{background:#f1f1f7;color:var(--mut);font-size:11.5px;border-radius:999px;padding:1px 8px}
.pad{padding:16px 18px}
.item{display:flex;gap:12px;padding:12px 18px;border-bottom:1px solid #f2f2f7;align-items:flex-start;transition:background .12s}
.item:last-child{border-bottom:0}a.item:hover{background:#faf9ff}
.item .t{flex:1;min-width:0}.item .nm{font-weight:650;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.item .ds{color:var(--mut);font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.item .nx{font-size:12.5px;color:#3f4460;margin-top:2px}.item .r{text-align:right;flex:none;font-size:12px;color:var(--mut)}
.av{flex:none;width:36px;height:36px;border-radius:11px;display:inline-flex;align-items:center;justify-content:center;font-weight:700;font-size:13px}
.av.sm{width:28px;height:28px;border-radius:9px;font-size:11px}.av.lg{width:52px;height:52px;border-radius:15px;font-size:18px}
.badge{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11.5px;font-weight:650;border:1px solid transparent;white-space:nowrap}
.badge.muted{background:#f3f4f8;color:#9aa0b4}
.tag{display:inline-block;padding:1px 7px;border-radius:6px;font-size:11px;font-weight:650;background:#f1f1f7;color:#5b6078}
.tag.hiring{background:#e0f2fe;color:#0369a1}.tag.clients{background:var(--brand-soft);color:var(--brand2)}
.pill{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:650;white-space:nowrap}
.pill.ok{background:#ecfdf5;color:var(--ok)}.pill.warn{background:#fffbeb;color:var(--warn)}.pill.late{background:#fef2f2;color:var(--late)}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--late)}
.pipe a{display:grid;grid-template-columns:150px 1fr 34px;gap:10px;align-items:center;padding:7px 18px;font-size:13px;transition:background .12s}
.pipe a:hover{background:#faf9ff}.pipe .tr{height:8px;border-radius:99px;background:#f1f1f7;overflow:hidden}
.pipe .tr i{display:block;height:100%;border-radius:99px}.pipe b{text-align:right}
.empty{padding:28px 18px;text-align:center;color:var(--mut)}.empty b{display:block;color:var(--ink);font-size:15px;margin-bottom:2px}
.bar{display:flex;gap:8px;align-items:center;margin-bottom:14px;flex-wrap:wrap}
.chip{padding:6px 12px;border-radius:999px;border:1px solid var(--line);background:#fff;color:#3f4460;font-weight:600;font-size:13px;transition:all .15s}
.chip:hover{border-color:#cfc6ff}.chip.on{background:var(--ink);color:#fff;border-color:var(--ink)}
.chip em{font-style:normal;opacity:.6;margin-left:4px}
.seg{margin-left:auto;display:inline-flex;background:#ececf4;border-radius:10px;padding:3px}
.seg a{padding:5px 12px;border-radius:8px;font-weight:600;font-size:13px;color:#555b75}.seg a.on{background:#fff;color:var(--ink);box-shadow:0 1px 3px rgba(0,0,0,.08)}
.rows .item{padding:13px 18px}.rows .mid{flex:1.6;min-width:0}.rows .st{width:190px;flex:none;display:flex;flex-direction:column;gap:4px;align-items:flex-start}
.rows .snip{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#30344d}
.board{display:flex;gap:14px;overflow-x:auto;padding-bottom:10px;align-items:flex-start}
.colm{flex:0 0 232px;background:#efeff6;border-radius:var(--r);padding:10px}
.colm h3{margin:2px 4px 10px;font-size:13px;display:flex;align-items:center;gap:8px}.colm h3 i{width:9px;height:9px;border-radius:50%}
.colm h3 span{margin-left:auto;color:var(--mut);font-weight:600}
.bc{display:block;background:#fff;border:1px solid var(--line);border-radius:12px;padding:11px 12px;margin-bottom:8px;box-shadow:var(--sh);transition:transform .12s,box-shadow .12s}
.bc:hover{transform:translateY(-2px);box-shadow:0 8px 20px rgba(20,20,43,.08)}
.bc .nm{font-weight:650;font-size:13.5px;display:flex;gap:7px;align-items:center}.bc .ds{color:var(--mut);font-size:12px;margin:2px 0 7px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.bc .ft{display:flex;gap:6px;flex-wrap:wrap;align-items:center;font-size:11.5px;color:var(--mut)}
.hero{display:flex;gap:16px;align-items:center;margin-bottom:18px;flex-wrap:wrap}
.hero h1{margin:0;font-size:22px}.hero .ds{color:var(--mut)}.hero .acts{margin-left:auto;display:flex;gap:8px}
.btn{display:inline-flex;align-items:center;gap:6px;padding:9px 15px;border-radius:10px;font-weight:650;border:1px solid var(--line);background:#fff;transition:all .15s;cursor:pointer;font:inherit;font-weight:650}
.btn:hover{border-color:#cfc6ff}.btn.up{background:#14a800;border-color:#14a800;color:#fff}.btn.up:hover{background:#108a00}
.btn.pri{background:var(--brand);border-color:var(--brand);color:#fff}.btn.pri:hover{background:var(--brand2)}
.back{color:var(--brand2);font-weight:600;display:inline-block;margin-bottom:14px;font-size:13px}
.brief p{margin:0 0 12px}.lbl{font-size:11.5px;font-weight:700;color:var(--mut);text-transform:uppercase;letter-spacing:.05em;margin-bottom:4px}
.nextb{background:var(--brand-soft);border-radius:11px;padding:11px 13px;color:#2c2463;margin-bottom:4px}
.facts div{display:flex;justify-content:space-between;gap:10px;padding:8px 0;border-bottom:1px dashed #ececf3;font-size:13px}
.facts div:last-child{border:0}.facts .skills{justify-content:flex-start;padding:0;border:0}.facts .skw{display:block}.facts span{color:var(--mut)}.facts b{text-align:right;font-weight:600}
.skills{display:flex;flex-wrap:wrap;gap:6px}.skills span{background:#f4f4f9;border:1px solid var(--line);border-radius:7px;padding:2px 8px;font-size:12px}
.todo{list-style:none;margin:0;padding:0}.todo li{display:flex;gap:9px;padding:6px 0;font-size:13px}
.todo li:before{content:"";flex:none;width:14px;height:14px;border:2px solid #c9c2f5;border-radius:4px;margin-top:2px}
.note{background:#fffdf3;border:1px solid #f4e7b3;border-radius:11px;padding:10px 12px;margin-bottom:8px;font-size:13px;white-space:pre-wrap;word-wrap:break-word}
.note .by{font-size:11.5px;color:#8a7a3d;font-weight:650;margin-bottom:3px;display:flex;gap:8px}.note form{margin-left:auto}
.note button{background:none;border:0;color:#a8996a;cursor:pointer;font:inherit;font-size:11.5px;padding:0}
textarea{width:100%;min-height:74px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;font:inherit;resize:vertical}
textarea:focus{outline:0;border-color:var(--brand);box-shadow:0 0 0 4px #6a4ff01a}
.chat{display:flex;flex-direction:column;gap:10px;padding:16px 18px}
.day{align-self:center;font-size:11.5px;font-weight:650;color:var(--mut);background:#f1f1f7;border-radius:999px;padding:2px 10px;margin:6px 0}
.msg{max-width:80%;display:flex;gap:9px}.msg .bb{padding:10px 13px;border-radius:14px;white-space:pre-wrap;word-wrap:break-word;line-height:1.5}
.msg.them{align-self:flex-start}.msg.them .bb{background:#fff;border:1px solid var(--line);border-top-left-radius:4px}
.msg.us{align-self:flex-end;flex-direction:row-reverse}.msg.us .bb{background:var(--brand);color:#fff;border-top-right-radius:4px}
.msg .mt{font-size:11px;color:var(--mut);margin-bottom:3px;font-weight:600}.msg.us .mt{text-align:right}
.hint{color:#9aa0b4;font-size:12px}
.login{max-width:380px;margin:12vh auto;background:#fff;border:1px solid var(--line);border-radius:18px;padding:32px;box-shadow:0 20px 50px rgba(20,20,43,.08)}
.login img{height:34px;margin-bottom:6px}.login h1{font-size:18px;margin:6px 0 20px}
.login label{font-size:13px;font-weight:600;color:#3f4460}
.login input{width:100%;padding:11px 13px;margin:6px 0 14px;border:1px solid var(--line);border-radius:11px;font:inherit}
.login input:focus{outline:0;border-color:var(--brand);box-shadow:0 0 0 4px #6a4ff01a}
.login button{width:100%;padding:11px;border:0;border-radius:11px;background:var(--brand);color:#fff;font:inherit;font-weight:700;cursor:pointer;transition:background .15s}
.login button:hover{background:var(--brand2)}.err{color:var(--late);font-size:13px;margin-bottom:12px;background:#fef2f2;padding:8px 11px;border-radius:9px}
.main>.head,.main>.body{max-width:1640px}
.det{display:grid;grid-template-columns:360px minmax(0,1fr);gap:18px;align-items:start;
grid-template-areas:"brief chat" "facts chat" "notes chat" ". chat";grid-template-rows:auto auto auto 1fr}
.det>.card{margin:0;min-width:0}.a-brief{grid-area:brief}.a-facts{grid-area:facts}.a-notes{grid-area:notes}.a-chat{grid-area:chat}
.mout{display:none}
.rows .tm{width:70px}
@media(hover:none){a.kpi:hover,.bc:hover{transform:none}}
/* laptops and tablets */
@media(max-width:1180px){
 .kpis{grid-template-columns:repeat(6,1fr)}.kpis>*{grid-column:span 2}.kpis>:nth-child(-n+2){grid-column:span 3}
 .cols{grid-template-columns:1fr}
 .det{grid-template-columns:minmax(0,1fr);grid-template-areas:"brief" "chat" "facts" "notes";grid-template-rows:none}
}
@media(max-width:1024px){.side{width:200px}.head,.body{padding-left:22px;padding-right:22px}
 .rows .mid{flex:1.2}.rows .st{width:160px}}
/* tablets portrait and phones: top bar instead of sidebar */
@media(max-width:860px){
 .app{display:block}
 .side{position:sticky;top:0;z-index:20;width:auto;height:auto;flex-direction:row;align-items:center;gap:4px;
  padding:8px 10px;padding-top:max(8px,env(safe-area-inset-top));overflow-x:auto;border-right:0;border-bottom:1px solid var(--line);
  scrollbar-width:none;background:rgba(255,255,255,.94);backdrop-filter:saturate(1.6) blur(10px)}
 .side::-webkit-scrollbar{display:none}
 .logo{padding:0 6px 0 2px;flex:none}.logo img{height:22px}.logo span,.side .foot,.nav .ic{display:none}
 .nav{display:flex;gap:2px;flex:none}.nav a{margin:0;white-space:nowrap;padding:7px 10px;font-size:13.5px}
 .mout{display:flex;margin-left:auto;flex:none;padding:7px 6px;color:var(--mut)}
 .head{padding:18px 16px 4px}.head h1{font-size:20px}.body{padding:12px 16px 32px}
 .gsearch{margin:0;width:100%}.gsearch input{width:100%;font-size:16px}
 .rows .item{display:grid;grid-template-columns:36px minmax(0,1fr) auto;grid-template-areas:"av t tm" "av st st" "av mid mid";column-gap:12px;row-gap:6px}
 .rows .item>.av{grid-area:av}.rows .item>.t{grid-area:t;min-width:0}.rows .item>.tm{grid-area:tm;width:auto}
 .rows .item>.st{grid-area:st;width:auto;flex-direction:row;flex-wrap:wrap}.rows .item>.mid{grid-area:mid;min-width:0}
 .board{scroll-snap-type:x mandatory;margin:0 -16px;padding:0 16px 10px;scroll-padding:16px}
 .colm{flex:0 0 min(300px,82vw);scroll-snap-align:start}
 .hero .acts{margin-left:0;width:100%}.hero .acts .btn{flex:1;justify-content:center}
 .msg{max-width:94%}.seg{margin-left:0}
 textarea{font-size:16px}
}
/* phones */
@media(max-width:600px){
 .kpis{grid-template-columns:1fr 1fr;gap:10px}.kpis>*,.kpis>:nth-child(-n+2){grid-column:span 1}.kpis>:first-child{grid-column:span 2}
 .kpi{padding:13px 14px}.kpi b{font-size:22px}
 .card>h2{flex-wrap:wrap;padding:13px 14px 11px}.card>h2 .hint{display:none}
 .item{padding:12px 14px;flex-wrap:wrap}.item .r{flex-basis:100%;text-align:left;padding-left:48px;margin-top:-4px}
 .rows .item .r{padding:0;margin:0;flex-basis:auto}
 .pipe a{grid-template-columns:minmax(0,1fr) 70px 24px;padding:7px 14px}
 .pad{padding:14px}.chat{padding:14px 12px}.msg .bb{padding:9px 11px}
 .hero{gap:12px}.hero h1{font-size:20px}.av.lg{width:44px;height:44px;font-size:16px}
 .bar{gap:6px}.chip{padding:5px 10px;font-size:12.5px}
 .login{margin:8vh 16px;padding:24px}
}
@media(max-width:360px){.side{gap:0;padding-left:8px;padding-right:6px}.nav a{padding:6px 6px;font-size:12.5px;gap:5px}.logo{padding:0 4px 0 0}.logo img{height:18px}.nav .cnt{padding:0 5px;font-size:10.5px}.mout{padding:6px 2px}}
"""

ICONS = {"overview": "◎", "clients": "◆", "hiring": "✦"}


def _counts():
    db = SessionLocal()
    try:
        rooms = db.query(Room).filter(Room.message_count > 0).all()
    finally:
        db.close()
    out = {}
    for r in rooms:
        if needs_reply(r):
            out[r.inbox] = out.get(r.inbox, 0) + 1
    return out


def page(title, body, user=None, active=None, refresh=False):
    shell = body
    if user:
        counts = _counts()
        links = [("overview", "/", "Overview")] + [(n, f"/{n}", INBOX_LABELS.get(n, n.title())) for n in inbox_names()]
        nav = "".join(
            f'<a class="{"on" if key == active else ""}" href="{href}"><span class="ic">{ICONS.get(key, "•")}</span>{label}'
            f'{f"<span class=cnt title=Needs&#32;IFA&#39;s&#32;reply>{counts[key]}</span>" if counts.get(key) else ""}</a>'
            for key, href, label in links)
        synced = (ago(datetime.fromtimestamp(dashboard_sync.last_sync_at, timezone.utc).isoformat())
                  if dashboard_sync.last_sync_at else "starting…")
        shell = (f'<div class="app"><aside class="side"><a class="logo" href="/"><img src="/logo.png" alt="IFA">'
                 f'<span>Upwork</span></a><nav class="nav">{nav}</nav>'
                 f'<a class="mout" href="/logout" title="Log out" aria-label="Log out"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/></svg></a><div class="foot"><div class="sync"><i></i>Synced {e(synced)}</div>'
                 f'Signed in as <b>{e(user.title())}</b> · <a href="/logout">Log out</a></div></aside>'
                 f'<main class="main">{body}</main></div>')
    meta_refresh = '<meta http-equiv="refresh" content="60">' if refresh else ""
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'><meta name=theme-color content='#ffffff'>{meta_refresh}"
            f"<meta name=robots content=noindex><title>{e(title)}</title>"
            f"<link rel=icon type=image/png href=/favicon.png><link rel=apple-touch-icon href=/apple-touch-icon.png>"
            f"<style>{CSS}</style></head><body>{shell}</body></html>")


def header(title, sub="", q=""):
    return (f'<div class="head"><div><h1>{e(title)}</h1><div class="sub2">{sub}</div></div>'
            f'<form class="gsearch" method="get" action="/search">'
            f'<input name="q" value="{e(q)}" placeholder="Search people, jobs, messages…"></form></div>')


def login_page(error=""):
    err = f'<div class="err">{e(error)}</div>' if error else ""
    return page("Sign in · IFA Upwork", f"""
<form class="login" method="post" action="/login">
  <img src="/logo.png" alt="IFA"><h1>Upwork dashboard</h1>
  {err}<label>Username<input name="username" autocomplete="username" required autofocus></label>
  <label>Password<input name="password" type="password" autocomplete="current-password" required></label>
  <button>Sign in</button></form>""")


# ---------------------------------------------------------------- data helpers
def _rooms(inbox=None):
    db = SessionLocal()
    try:
        q = db.query(Room).filter(Room.message_count > 0)
        if inbox:
            q = q.filter(Room.inbox == inbox)
        return q.order_by(Room.last_message_at.desc()).all()
    finally:
        db.close()


def _new_this_week(r):
    s = _age_seconds(r.first_message_at)
    return s is not None and s < 7 * 86400


def _room_item(r, right="", show_tag=False, extra=""):
    unread = '<span class="dot" title="Unread on Upwork"></span>' if r.unread else ""
    tag = f'<span class="tag {e(r.inbox)}">{e(INBOX_LABELS.get(r.inbox, r.inbox))}</span>' if show_tag else ""
    return (f'<a class="item" href="/c/{quote(r.room_id)}">{avatar(r.contact or r.name)}'
            f'<div class="t"><div class="nm">{e(r.contact or r.name or "Unknown")}{unread}{tag}</div>'
            f'<div class="ds">{e(r.topic or "No job title")}</div>{extra}</div>'
            f'<div class="r">{right}</div></a>')


# ---------------------------------------------------------------- overview
def _greeting():
    h = _now().astimezone(LOCAL_TZ).hour
    return "Good morning" if h < 12 else ("Good afternoon" if h < 17 else "Good evening")


def overview_page(user):
    rooms = _rooms()
    clients = [r for r in rooms if r.inbox == "clients"]
    hiring = [r for r in rooms if r.inbox == "hiring"]
    reply = sorted([r for r in rooms if needs_reply(r)], key=lambda r: r.last_message_at or "")
    follow = sorted([r for r in rooms if follow_up(r)], key=lambda r: r.last_message_at or "")
    new_leads = [r for r in clients if _new_this_week(r)]
    active = [r for r in clients if (r.stage or "").lower() == "active work"]
    hiring_open = [r for r in hiring if not is_closed(r) and (r.stage or "").lower() != "hired"
                   and (_age_seconds(r.last_message_at) or 1e12) < NEEDS_REPLY_DAYS * 86400]
    longest = reply[0] if reply else None

    kpis = f"""<div class="kpis">
 <a class="kpi {'alert' if reply else ''}" href="#reply"><b>{len(reply)}</b><span>Need IFA's reply</span>
   <small>{f"Longest: {e(longest.contact or longest.name)} · {duration(_age_seconds(longest.last_message_at))}" if longest else "All caught up"}</small></a>
 <a class="kpi" href="/clients?f=new"><b>{len(new_leads)}</b><span>New client chats this week</span><small>First message in the last 7 days</small></a>
 <a class="kpi" href="/clients?stage={quote('Active work')}"><b>{len(active)}</b><span>Active client projects</span><small>AI stage: Active work</small></a>
 <a class="kpi" href="/hiring"><b>{len(hiring_open)}</b><span>Hiring in progress</span><small>Open candidates, last 30 days</small></a>
 <a class="kpi" href="#follow"><b>{len(follow)}</b><span>Follow-ups due</span><small>No reply from them in 3+ days</small></a>
</div>"""

    reply_items = "".join(_room_item(
        r, wait_pill(r), True,
        f'<div class="nx">→ {e(r.next_step)}</div>' if r.next_step else
        f'<div class="nx">“{e((r.last_message or "")[:140])}”</div>') for r in reply[:12]) \
        or '<div class="empty"><b>Nothing waiting 🎉</b>Every recent conversation has a reply from IFA.</div>'
    follow_items = "".join(_room_item(
        r, f"quiet {duration(_age_seconds(r.last_message_at))}", True,
        f'<div class="nx">→ {e(r.next_step)}</div>' if r.next_step else "") for r in follow[:8]) \
        or '<div class="empty">No follow-ups due.</div>'

    # pipeline
    counts = {}
    for r in clients:
        if (_age_seconds(r.last_message_at) or 0) < 90 * 86400:
            counts[r.stage or "AI summary pending"] = counts.get(r.stage or "AI summary pending", 0) + 1
    top = max(counts.values() or [1])
    pipe = "".join(
        f'<a href="/clients?stage={quote(s)}"><span>{stage_badge(s if s != "AI summary pending" else None)}</span>'
        f'<span class="tr"><i style="width:{max(4, int(100 * counts[s] / top))}%;background:{STAGE_COLORS.get(s.lower(), "#c3c7d6")}"></i></span><b>{counts[s]}</b></a>'
        for s in CLIENT_STAGES + ["AI summary pending"] if counts.get(s)) \
        or '<div class="empty">No client conversations yet.</div>'

    db = SessionLocal()
    try:
        recent = (db.query(Message, Room).join(Room, Room.room_id == Message.room_id)
                  .order_by(Message.created_at.desc()).limit(8).all())
    finally:
        db.close()
    feed = "".join(
        f'<a class="item" href="/c/{quote(r.room_id)}">{avatar(m.sender or r.contact, "sm")}<div class="t">'
        f'<div class="nm" style="font-size:13px">{e("IFA (" + (m.sender or "") + ")" if m.is_own else (m.sender or "Them"))}'
        f'<span class="hint">· {e(r.contact or r.name) if m.is_own else e(r.topic or "")}</span></div>'
        f'<div class="ds">{e((m.text or "")[:160])}</div></div><div class="r">{e(ago(m.created_at))}</div></a>'
        for m, r in recent) or '<div class="empty">No messages yet.</div>'

    today = _now().astimezone(LOCAL_TZ).strftime("%A, %d %B")
    body = header(f"{_greeting()}, {user.title()}", f"{today} · here's what needs attention on Anmol's Upwork") + f"""
<div class="body">{kpis}
<div class="cols">
 <div>
  <div class="card" id="reply"><h2>⏱ Needs IFA's reply <span class="n">{len(reply)}</span>
    <span class="hint" style="font-weight:500">longest waiting first</span></h2>{reply_items}</div>
  <div class="card" id="follow"><h2>↻ Follow up <span class="n">{len(follow)}</span>
    <span class="hint" style="font-weight:500">IFA replied last, no answer for 3+ days</span></h2>{follow_items}</div>
 </div>
 <div>
  <div class="card"><h2>Client pipeline <a class="more" href="/clients?view=board">Open board →</a></h2>
    <div class="pipe" style="padding:8px 0">{pipe}</div></div>
  <div class="card"><h2>Latest activity</h2>{feed}</div>
 </div>
</div>
<div class="hint">Stages, next steps and key facts are written by AI from the chat. Check the conversation before acting on them.</div>
</div>"""
    return page("Overview · IFA Upwork", body, user, "overview", refresh=True)


# ---------------------------------------------------------------- inbox list / board
def _filter(rooms, flt, stage):
    if flt == "needs":
        rooms = [r for r in rooms if needs_reply(r)]
    elif flt == "new":
        rooms = [r for r in rooms if _new_this_week(r)]
    elif flt == "unread":
        rooms = [r for r in rooms if r.unread]
    elif flt == "follow":
        rooms = [r for r in rooms if follow_up(r)]
    if stage:
        rooms = [r for r in rooms if (r.stage or "AI summary pending").lower() == stage.lower()]
    return rooms


def _search_ids(q):
    db = SessionLocal()
    try:
        like = f"%{q}%"
        ids = {r for (r,) in db.query(Message.room_id).filter(Message.text.ilike(like)).distinct()}
        ids |= {r for (r,) in db.query(Room.room_id).filter(or_(
            Room.name.ilike(like), Room.topic.ilike(like), Room.contact.ilike(like), Room.summary.ilike(like),
            Room.skills.ilike(like), Room.budget.ilike(like)))}
        return ids
    finally:
        db.close()


def _list_rows(rooms, show_tag=False):
    out = []
    for r in rooms:
        who = "IFA" if r.last_from_us else (r.last_sender or "Them").split()[0]
        meta = " · ".join(x for x in (e(r.budget), e(r.timeline)) if x)
        out.append(f"""<a class="item" href="/c/{quote(r.room_id)}">{avatar(r.contact or r.name)}
 <div class="t"><div class="nm">{e(r.contact or r.name or "Unknown")}{'<span class="dot" title="Unread on Upwork"></span>' if r.unread else ""}
   {f'<span class="tag {e(r.inbox)}">{e(INBOX_LABELS.get(r.inbox, r.inbox))}</span>' if show_tag else ""}</div>
   <div class="ds">{e(r.topic or "No job title")}</div>{f'<div class="ds">{meta}</div>' if meta else ""}</div>
 <div class="mid"><div class="snip"><b>{e(who)}:</b> {e(r.last_message)}</div><div class="ds">{e(r.summary or "")}</div></div>
 <div class="st">{stage_badge(r.stage)}{wait_pill(r)}</div>
 <div class="r tm">{e(ago(r.last_message_at))}</div></a>""")
    return "".join(out)


def _board(rooms, inbox):
    cols = stages_for(inbox) + (["AI summary pending"] if any(not r.stage for r in rooms) else [])
    known = {s.lower() for s in cols}
    other = [r for r in rooms if r.stage and r.stage.lower() not in known]
    html_cols = []
    for s in cols + (["Other"] if other else []):
        if s == "Other":
            items = other
        else:
            items = [r for r in rooms if (r.stage or "AI summary pending").lower() == s.lower()]
        color = STAGE_COLORS.get(s.lower(), "#c3c7d6")
        cards = "".join(
            f'<a class="bc" href="/c/{quote(r.room_id)}"><div class="nm">{avatar(r.contact or r.name, "sm")}'
            f'{e(r.contact or r.name)}{" <span class=dot></span>" if r.unread else ""}</div>'
            f'<div class="ds">{e(r.topic or r.summary or "")}</div><div class="ft">{wait_pill(r) or e(ago(r.last_message_at))}'
            f'{f"<span class=tag>{e(r.budget)}</span>" if r.budget else ""}</div></a>' for r in items) \
            or '<div class="hint" style="padding:6px">Nothing here</div>'
        html_cols.append(f'<div class="colm"><h3><i style="background:{color}"></i>{e(s)}<span>{len(items)}</span></h3>{cards}</div>')
    return f'<div class="board">{"".join(html_cols)}</div>'


def inbox_page(user, inbox, query):
    flt = (query.get("f") or ["all"])[0]
    stage = (query.get("stage") or [""])[0]
    view = (query.get("view") or ["list"])[0]
    q = (query.get("q") or [""])[0].strip()
    rooms = _rooms(inbox)
    if q:
        ids = _search_ids(q)
        rooms = [r for r in rooms if r.room_id in ids]
    shown = _filter(rooms, flt, stage)
    noun = INBOX_NOUN.get(inbox, "contact")

    def link(**kw):
        params = {"f": flt, "stage": stage, "view": view, "q": q}
        params.update(kw)
        qs = "&".join(f"{k}={quote(v)}" for k, v in params.items() if v and not (k == "f" and v == "all")
                      and not (k == "view" and v == "list"))
        return f"/{inbox}" + (f"?{qs}" if qs else "")

    def chip(key, label):
        n = len(_filter(rooms, key, ""))
        return f'<a class="chip {"on" if flt == key else ""}" href="{link(f=key)}">{label}<em>{n}</em></a>'

    stage_chip = (f'<a class="chip on" href="{link(stage="")}" title="Clear stage filter">Stage: {e(stage)} ✕</a>'
                  if stage else "")
    search_chip = (f'<a class="chip on" href="{link(q="")}" title="Clear search">“{e(q)}” ✕</a>' if q else "")
    bar = (f'<div class="bar">{chip("all", "All")}{chip("needs", "Needs reply")}{chip("follow", "Follow up")}'
           f'{chip("new", "New this week")}{chip("unread", "Unread")}{stage_chip}{search_chip}'
           f'<span class="seg"><a class="{"on" if view != "board" else ""}" href="{link(view="list")}">☰ List</a>'
           f'<a class="{"on" if view == "board" else ""}" href="{link(view="board")}">▦ Board</a></span></div>')
    if view == "board":
        content = _board(shown, inbox)
    else:
        content = (f'<div class="card rows">{_list_rows(shown)}</div>' if shown else
                   f'<div class="card"><div class="empty"><b>No {noun}s match</b>Try another filter or clear the search.</div></div>')
    label = INBOX_LABELS.get(inbox, inbox.title())
    sub = (f"{len(rooms)} {noun} conversations · {sum(1 for r in rooms if needs_reply(r))} need IFA's reply")
    body = header(label, sub, q) + f'<div class="body">{bar}{content}</div>'
    return page(f"{label} · IFA Upwork", body, user, inbox, refresh=True)


def search_page(user, query):
    q = (query.get("q") or [""])[0].strip()
    rooms = _rooms()
    if q:
        ids = _search_ids(q)
        rooms = [r for r in rooms if r.room_id in ids]
    content = (f'<div class="card rows">{_list_rows(rooms, show_tag=True)}</div>' if rooms and q else
               f'<div class="card"><div class="empty"><b>{"No results" if q else "Type something to search"}</b>'
               f'Searches names, job titles, AI summaries, skills and every message.</div></div>')
    body = header("Search", f'{len(rooms) if q else 0} results for “{e(q)}”' if q else "", q) + \
        f'<div class="body">{content}</div>'
    return page("Search · IFA Upwork", body, user, None)


# ---------------------------------------------------------------- conversation
def room_page(user, room_id):
    db = SessionLocal()
    try:
        r = db.get(Room, room_id)
        if not r:
            return None
        msgs = (db.query(Message).filter(Message.room_id == room_id)
                .order_by(Message.created_at.asc()).all())
        notes = (db.query(Note).filter(Note.room_id == room_id).order_by(Note.created_at.desc()).all())
    finally:
        db.close()

    parts, last_day = [], None
    for m in msgs:
        d = day_label(m.created_at)
        if d != last_day:
            parts.append(f'<div class="day">{e(d)}</div>')
            last_day = d
        who = ("IFA · " + (m.sender or config.OWN_NAME)) if m.is_own else (m.sender or "Them")
        t = _dt(m.created_at)
        clock = t.astimezone(LOCAL_TZ).strftime("%I:%M %p") if t else ""
        parts.append(f'<div class="msg {"us" if m.is_own else "them"}">'
                     f'{"" if m.is_own else avatar(m.sender, "sm")}<div><div class="mt">{e(who)} · {e(clock)}</div>'
                     f'<div class="bb">{e(m.text)}</div></div></div>')
    chat = "".join(parts) or '<div class="empty">No messages yet.</div>'

    skills = "".join(f"<span>{e(s.strip())}</span>" for s in (r.skills or "").split(",") if s.strip())
    todos = "".join(f"<li>{e(t)}</li>" for t in (r.action_items or "").splitlines() if t.strip())
    token = csrf_token(user)
    note_html = "".join(
        f'<div class="note"><div class="by">{e((n.author or "").title())} · '
        f'{e(when(n.created_at.replace(tzinfo=timezone.utc).isoformat()) if n.created_at else "")}'
        + (f'<form method="post" action="/c/{quote(room_id)}/notes/{n.id}/delete"><input type="hidden" name="csrf" value="{token}">'
           f'<button title="Delete note">Delete</button></form>' if n.author == user else "")
        + f'</div>{e(n.text)}</div>' for n in notes)
    noun = INBOX_NOUN.get(r.inbox, "contact")
    waiting = wait_pill(r)

    body = f"""<div class="body" style="padding-top:22px">
<a class="back" href="/{e(r.inbox)}">← {e(INBOX_LABELS.get(r.inbox, r.inbox))}</a>
<div class="hero">{avatar(r.contact or r.name, "lg")}
 <div><h1>{e(r.contact or r.name or "Unknown")}</h1><div class="ds">{e(r.topic or "No job title")}</div>
   <div style="display:flex;gap:6px;margin-top:6px;flex-wrap:wrap">{stage_badge(r.stage)}{waiting}
   <span class="tag {e(r.inbox)}">{e(INBOX_LABELS.get(r.inbox, r.inbox))}</span></div></div>
 <div class="acts"><a class="btn" href="#end">↓ Latest message</a>
   <a class="btn up" href="{upwork_link(r.room_id)}" target="_blank" rel="noopener">Open in Upwork ↗</a></div>
</div>
<div class="det">
  <div class="card a-brief"><h2>✦ AI brief</h2><div class="pad brief">
   <div class="lbl">Summary</div><p>{e(r.summary or "The AI summary is being prepared. Check back in a few minutes.")}</p>
   <div class="lbl">Next step</div><div class="nextb">{e(r.next_step or "–")}</div>
   {f'<div class="lbl" style="margin-top:12px">Open to-dos</div><ul class="todo">{todos}</ul>' if todos else ""}
  </div></div>
  <div class="card a-facts"><h2>Key facts</h2><div class="pad facts">
   <div><span>Budget / rate</span><b>{e(r.budget or "Not mentioned")}</b></div>
   <div><span>Timeline</span><b>{e(r.timeline or "Not mentioned")}</b></div>
   <div><span>First contact</span><b>{e(when(r.first_message_at))}</b></div>
   <div><span>Last activity</span><b>{e(ago(r.last_message_at))}</b></div>
   <div><span>Messages</span><b>{r.message_count or 0}</b></div>
   <div><span>Last reply from</span><b>{"IFA" if r.last_from_us else e(r.last_sender or "Them")}</b></div>
   {f'<div class="skw"><span>Skills</span><div class="skills" style="margin-top:6px">{skills}</div></div>' if skills else ""}
  </div></div>
  <div class="card a-notes" id="notes"><h2>📝 Team notes <span class="n">{len(notes)}</span>
    <span class="hint" style="font-weight:500">internal, never sent to Upwork</span></h2><div class="pad">
   <form method="post" action="/c/{quote(room_id)}/notes"><input type="hidden" name="csrf" value="{token}">
    <textarea name="text" maxlength="4000" required placeholder="Add a note for the team about this {noun}…"></textarea>
    <div style="text-align:right;margin:8px 0 12px"><button class="btn pri">Save note</button></div></form>
   {note_html}</div></div>
 <div class="card a-chat"><h2>Conversation <span class="n">{len(msgs)} messages</span>
   <span class="hint" style="margin-left:auto;font-weight:500">read-only · reply from Upwork</span></h2>
   <div class="chat">{chat}<div id="end"></div></div></div>
</div></div>"""
    return page(f"{r.contact or r.name} · IFA Upwork", body, user, r.inbox)


# ---------------------------------------------------------------- request handling
def is_dashboard_request(handler):
    host = (handler.headers.get("Host") or "").split(":")[0].lower()
    return bool(config.DASHBOARD_HOST) and host == config.DASHBOARD_HOST


def _headers(handler, status, ctype, length, extra=()):
    handler.send_response(status)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(length))
    handler.send_header("X-Frame-Options", "DENY")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Content-Security-Policy",
                        "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
                        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    for k, v in extra:
        handler.send_header(k, v)
    handler.end_headers()


def _send(handler, status, body, extra_headers=()):
    data = body.encode()
    _headers(handler, status, "text/html; charset=utf-8", len(data),
             (("Cache-Control", "no-store"),) + tuple(extra_headers))
    handler.wfile.write(data)


def _send_asset(handler, path):
    data = ASSETS[path]
    _headers(handler, 200, "image/png", len(data), (("Cache-Control", "public, max-age=86400"),))
    handler.wfile.write(data)


def _redirect(handler, location, cookie=None):
    handler.send_response(303)
    handler.send_header("Location", location)
    if cookie is not None:
        handler.send_header("Set-Cookie", cookie)
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()


def _cookie(value, max_age):
    return f"{SESSION_COOKIE}={value}; Path=/; Max-Age={max_age}; HttpOnly; Secure; SameSite=Lax"


def _not_found(handler, user=None):
    return _send(handler, 404, page("Not found", header("Not found") +
                                    '<div class="body"><div class="card"><div class="empty"><b>Page not found</b>'
                                    '<a href="/" style="color:var(--brand2)">Back to overview</a></div></div></div>',
                                    user))


def handle_get(handler):
    url = urlparse(handler.path)
    if url.path == "/health":
        return _send(handler, 200, "OK")
    if url.path in ASSETS:
        return _send_asset(handler, url.path)
    if not (config.SESSION_SECRET and _users()):
        return _send(handler, 503, page("Not configured", '<div class="login">Dashboard users are not set up yet.</div>'))
    if url.path == "/login":
        return _send(handler, 200, login_page())
    if url.path == "/logout":
        return _redirect(handler, "/login", _cookie("", 0))
    user = read_session(handler.headers.get("Cookie"))
    if not user:
        return _redirect(handler, "/login")
    query = parse_qs(url.query)
    if url.path == "/":
        if query.get("inbox"):  # old links
            return _redirect(handler, "/" + quote(query["inbox"][0]))
        return _send(handler, 200, overview_page(user))
    if url.path == "/search":
        return _send(handler, 200, search_page(user, query))
    name = url.path.strip("/")
    if name in inbox_names():
        return _send(handler, 200, inbox_page(user, name, query))
    if url.path.startswith("/c/") and url.path.count("/") == 2:
        body = room_page(user, url.path[3:])
        return _send(handler, 200, body) if body else _not_found(handler, user)
    return _not_found(handler, user)


def _form(handler, limit=16384):
    length = min(int(handler.headers.get("Content-Length") or 0), limit)
    return parse_qs(handler.rfile.read(length).decode(errors="replace"))


def _same_origin(handler):
    origin = handler.headers.get("Origin")
    return not origin or urlparse(origin).hostname == config.DASHBOARD_HOST


def handle_post(handler):
    url = urlparse(handler.path)
    if url.path == "/login":
        ip = (handler.headers.get("X-Forwarded-For") or handler.client_address[0]).split(",")[0].strip()
        if _rate_limited(ip):
            return _send(handler, 429, login_page("Too many attempts. Try again in 15 minutes."))
        form = _form(handler, 4096)
        username = (form.get("username") or [""])[0].strip().lower()
        password = (form.get("password") or [""])[0]
        if config.SESSION_SECRET and check_password(username, password):
            return _redirect(handler, "/", _cookie(make_session(username), SESSION_DAYS * 86400))
        _failed.setdefault(ip, []).append(time.time())
        return _send(handler, 401, login_page("Wrong username or password."))

    user = read_session(handler.headers.get("Cookie"))
    parts = url.path.strip("/").split("/")   # c/<room>/notes[/<id>/delete]
    if not user:
        return _redirect(handler, "/login")
    if len(parts) not in (3, 5) or parts[0] != "c" or parts[2] != "notes":
        return _not_found(handler, user)
    form = _form(handler)
    if not _same_origin(handler) or not hmac.compare_digest((form.get("csrf") or [""])[0], csrf_token(user)):
        return _send(handler, 403, page("Expired", header("Please try again") +
                                        '<div class="body">The form expired. Go back, reload and try again.</div>', user))
    room_id = parts[1]
    db = SessionLocal()
    try:
        if not db.get(Room, room_id):
            return _not_found(handler, user)
        if len(parts) == 3:
            text = (form.get("text") or [""])[0].strip()[:4000]
            if text:
                db.add(Note(room_id=room_id, author=user, text=text))
        elif parts[4] == "delete" and parts[3].isdigit():
            note = db.get(Note, int(parts[3]))
            if note and note.room_id == room_id and note.author == user:
                db.delete(note)
        db.commit()
    finally:
        db.close()
    return _redirect(handler, f"/c/{quote(room_id)}#notes")
