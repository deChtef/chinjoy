#!/usr/bin/env python3
"""ChinJoy bot + API. One small Python process for a Linux machine (systemd).

What it does
  * Telegram bot: /start, /start ref_<telegram id> (records who invited whom), opens the mini app.
  * API for the web app (static page on GitHub Pages): the page sends events, this process
    works out the points itself and sends the real Telegram messages from @ChinJoyBot.
  * Points ledger in SQLite (chinjoy.db), so nothing depends on the browser.

Security: the bot token lives only in .env on the machine. The API trusts nobody: every call
must carry Telegram's signed initData, which is verified here with the bot token.
"""
import asyncio, hashlib, hmac, json, logging, os, sqlite3, time
from urllib.parse import parse_qsl

import aiohttp
from aiohttp import web

TOKEN = os.environ.get("BOT_TOKEN", "")
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://dechtef.github.io/chinjoy/")
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "https://dechtef.github.io")
PORT = int(os.environ.get("PORT", "8080"))
DB_PATH = os.environ.get("DB_PATH", "chinjoy.db")

# Same demo assumptions as the web app.
REVIEW_PTS, PHOTO_PTS, REF_RATE = 5000, 2000, 0.05
PRICES = {"oromgohi": 1450000, "avenue": 1800000, "pine": 950000, "lodge": 1200000}  # UZS per night, server-side so clients cannot inflate payouts
INIT_MAX_AGE = 24 * 3600
log = logging.getLogger("chinjoy")


def fmt(n):  # 72500 -> "72 500"
    return f"{int(n):,}".replace(",", " ")


# ---------- database ----------
def db():
    con = sqlite3.connect(DB_PATH)
    con.executescript("""
      CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT);
      CREATE TABLE IF NOT EXISTS referrals(invitee INTEGER PRIMARY KEY, referrer INTEGER NOT NULL, at INTEGER);
      CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY AUTOINCREMENT, user INTEGER NOT NULL,
                                        delta INTEGER NOT NULL, reason TEXT, key TEXT UNIQUE, at INTEGER);""")
    return con


def credit(user, pts, reason, key):
    """Add points once per key. Returns True only if this call added them (retries add nothing)."""
    with db() as con:
        cur = con.execute("INSERT OR IGNORE INTO ledger(user,delta,reason,key,at) VALUES(?,?,?,?,?)",
                          (user, pts, reason, key, int(time.time())))
        return cur.rowcount == 1


def balance(user):
    with db() as con:
        return con.execute("SELECT COALESCE(SUM(delta),0) FROM ledger WHERE user=?", (user,)).fetchone()[0]


def referrer_of(user):
    with db() as con:
        row = con.execute("SELECT referrer FROM referrals WHERE invitee=?", (user,)).fetchone()
        return row[0] if row else None


# ---------- Telegram helpers ----------
def verify_init_data(init_data, token=None, now=None):
    """Check Telegram's signature on initData. Returns the user dict, or None if invalid or stale."""
    token = token or TOKEN
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        their_hash = pairs.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        ours = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(ours, their_hash):
            return None
        if (now or time.time()) - int(pairs.get("auth_date", "0")) > INIT_MAX_AGE:
            return None
        return json.loads(pairs["user"])
    except Exception:
        return None


async def tg_call(method, **params):
    async with aiohttp.ClientSession() as s:
        async with s.post(f"https://api.telegram.org/bot{TOKEN}/{method}", json=params, timeout=aiohttp.ClientTimeout(total=40)) as r:
            data = await r.json()
            if not data.get("ok"):
                log.warning("Telegram %s failed: %s", method, data)
            return data


async def send(chat_id, text, open_app=False):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if open_app:
        params["reply_markup"] = {"inline_keyboard": [[{"text": "Open ChinJoy", "web_app": {"url": WEBAPP_URL}}]]}
    try:
        return await tg_call("sendMessage", **params)
    except Exception as e:  # a failed message must never break the API call
        log.warning("send failed: %s", e)


# ---------- bot: /start and referrals ----------
async def on_message(m):
    text, u = (m.get("text") or "").strip(), m["from"]
    if not text.startswith("/start"):
        return await send(m["chat"]["id"], "Tap <b>Open ChinJoy</b> to see the reality before you visit.", open_app=True)
    with db() as con:
        con.execute("INSERT OR REPLACE INTO users(id,name) VALUES(?,?)", (u["id"], u.get("first_name", "")))
    payload = text.partition(" ")[2].strip()
    note = ""
    if payload.startswith("ref_") and payload[4:].isdigit():
        ref = int(payload[4:])
        if ref != u["id"]:
            with db() as con:
                new = con.execute("INSERT OR IGNORE INTO referrals(invitee,referrer,at) VALUES(?,?,?)",
                                  (u["id"], ref, int(time.time()))).rowcount == 1
            if new:
                note = "\n\nYou were invited by a friend. When you complete your first tour, they earn bonus points."
                await send(ref, f"👋 <b>{u.get('first_name', 'A friend')}</b> joined ChinJoy through your link. "
                                f"You get {int(REF_RATE * 100)}% of their tour back in points once they check in.")
    await send(m["chat"]["id"], "Welcome to <b>ChinJoy</b>: see the reality before you visit.\n"
                                f"Earn {fmt(REVIEW_PTS)} bonus points for every verified review.{note}", open_app=True)


async def poll_loop():
    offset = 0
    while True:
        try:
            data = await tg_call("getUpdates", offset=offset, timeout=30, allowed_updates=["message"])
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                if "message" in upd:
                    await on_message(upd["message"])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("poll error: %s", e)
            await asyncio.sleep(3)


# ---------- API for the web app ----------
@web.middleware
async def cors(request, handler):
    resp = web.Response() if request.method == "OPTIONS" else await handler(request)
    resp.headers["Access-Control-Allow-Origin"] = ALLOWED_ORIGIN
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Telegram-Init-Data"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


def who(request):
    return verify_init_data(request.headers.get("X-Telegram-Init-Data", ""))


async def api_event(request):
    user = who(request)
    if not user:
        return web.json_response({"error": "bad initData"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "bad json"}, status=400)
    kind, eid, venue = body.get("type"), str(body.get("event_id", ""))[:64], body.get("venue")
    if not eid or venue not in PRICES:
        return web.json_response({"error": "bad event"}, status=400)
    uid = user["id"]
    with db() as con:
        con.execute("INSERT OR IGNORE INTO users(id,name) VALUES(?,?)", (uid, user.get("first_name", "")))
    if kind == "review":
        pts = REVIEW_PTS + (PHOTO_PTS if body.get("photo") is True else 0)
        if credit(uid, pts, "review", f"review:{uid}:{eid}"):
            await send(uid, f"✅ Your verified review is live. <b>+{fmt(pts)} bonus points</b> added. Balance: {fmt(balance(uid))}.")
    elif kind == "tour_completed":
        ref = referrer_of(uid)
        if ref:
            pts = round(PRICES[venue] * REF_RATE)
            if credit(ref, pts, "referral", f"ref:{uid}:{eid}"):
                await send(ref, f"🎉 <b>{user.get('first_name', 'Your friend')}</b> completed a tour. "
                                f"You earned <b>+{fmt(pts)} points</b>. Balance: {fmt(balance(ref))}.")
    else:
        return web.json_response({"error": "unknown type"}, status=400)
    return web.json_response({"ok": True, "balance": balance(uid)})


async def api_me(request):
    user = who(request)
    if not user:
        return web.json_response({"error": "bad initData"}, status=401)
    return web.json_response({"balance": balance(user["id"])})


async def start_poll(app):
    app["poll"] = asyncio.create_task(poll_loop())


async def stop_poll(app):
    app["poll"].cancel()


def make_app(poll=True):
    app = web.Application(middlewares=[cors])
    app.add_routes([web.post("/api/event", api_event), web.get("/api/me", api_me),
                    web.get("/healthz", lambda r: web.json_response({"ok": True})),
                    web.options("/{tail:.*}", lambda r: web.Response())])
    if poll:
        app.on_startup.append(start_poll)
        app.on_cleanup.append(stop_poll)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not TOKEN:
        raise SystemExit("Set BOT_TOKEN in bot/.env (token from @BotFather).")
    web.run_app(make_app(), host="127.0.0.1", port=PORT)
