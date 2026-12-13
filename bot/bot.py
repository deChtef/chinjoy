"""
ChinJoy Telegram bot (python-telegram-bot) + small API for the mini app.

Keeps everything the old bot did:
- Replies to EVERY private message with a short info text and an "Open ChinJoy" Mini App button.
- Answers /start, /chinjoy and /help (private chats and groups).
- Sets the chat menu button to open ChinJoy.

New:
- /start ref_<telegram id>: records who invited whom and tells the inviter "X joined".
- Points ledger in SQLite (chinjoy.db next to this file).
- API for the web app (aiohttp, same process): verifies Telegram's signed initData, works out the
  points on the server and sends real Telegram messages (review points, referral points).

Telegram only allows Web App buttons in PRIVATE chats; in groups the button is a normal link.
"""
import html
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
from urllib.parse import parse_qsl

from aiohttp import web
from dotenv import load_dotenv
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Update,
    WebAppInfo,
)
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

load_dotenv()

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
URL = os.environ.get("CHINJOY_URL", "https://dechtef.github.io/chinjoy/").strip()
BUTTON_TEXT = os.environ.get("CHINJOY_BUTTON_TEXT", "Open ChinJoy")
INFO = os.environ.get(
    "CHINJOY_INFO",
    "ChinJoy - see the reality before you visit.\n"
    "Verified visits, today's status and honest photos for Charvak & Bostanliq.\n"
    "Earn bonus points for every verified review and every friend you invite.\n",
).replace("\\n", "\n")

API_HOST = os.environ.get("API_HOST", "127.0.0.1")  # a tunnel (Tailscale Funnel / Cloudflare) connects to this
API_PORT = int(os.environ.get("API_PORT", "8787"))
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "https://dechtef.github.io")
DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "chinjoy.db"))

# Same demo assumptions as the web app (index.html).
REVIEW_PTS, PHOTO_PTS, REF_RATE = 5000, 2000, 0.05
# UZS per night. Kept on the server so a client can never inflate a referral payout.
PRICES = {"oromgohi": 1450000, "avenue": 1800000, "pine": 950000, "lodge": 1200000}
INIT_MAX_AGE = 24 * 3600

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
log = logging.getLogger("chinjoy-bot")

_app = None  # the running telegram Application, set in main()


def fmt(n) -> str:
    return f"{int(n):,}".replace(",", " ")


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


# ---------------------------------------------------------------- database
def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE IF NOT EXISTS referrals(invitee INTEGER PRIMARY KEY, referrer INTEGER NOT NULL, at INTEGER);
        CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY AUTOINCREMENT, user INTEGER NOT NULL,
                                          delta INTEGER NOT NULL, reason TEXT, key TEXT UNIQUE, at INTEGER);
        """
    )
    return con


def credit(user: int, pts: int, reason: str, key: str) -> bool:
    """Add points once per key. True only if this call added them, so retries pay nothing twice."""
    with db() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO ledger(user,delta,reason,key,at) VALUES(?,?,?,?,?)",
            (user, pts, reason, key, int(time.time())),
        )
        return cur.rowcount == 1


def balance(user: int) -> int:
    with db() as con:
        return con.execute("SELECT COALESCE(SUM(delta),0) FROM ledger WHERE user=?", (user,)).fetchone()[0]


def referrer_of(user: int):
    with db() as con:
        row = con.execute("SELECT referrer FROM referrals WHERE invitee=?", (user,)).fetchone()
        return row[0] if row else None


# ---------------------------------------------------------------- telegram helpers
def verify_init_data(init_data: str, token: str = None, now: float = None):
    """Check Telegram's signature on the mini app's initData. Returns the user dict or None."""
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


async def send(chat_id: int, text: str) -> None:
    """Real Telegram message from the bot. Never raises: a failed message must not break the caller."""
    try:
        await _app.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML)
    except Exception as e:
        log.warning("send to %s failed: %s", chat_id, e)


async def register_referral(user_id: int, first_name: str, payload: str) -> str:
    """Handle /start ref_<id>. Returns a short note for the welcome message ('' if nothing new)."""
    if not (payload.startswith("ref_") and payload[4:].isdigit()):
        return ""
    referrer = int(payload[4:])
    with db() as con:
        con.execute("INSERT OR REPLACE INTO users(id,name) VALUES(?,?)", (user_id, first_name))
        if referrer == user_id:
            return ""
        new = con.execute(
            "INSERT OR IGNORE INTO referrals(invitee,referrer,at) VALUES(?,?,?)",
            (user_id, referrer, int(time.time())),
        ).rowcount == 1
    if not new:
        return ""
    await send(
        referrer,
        f"👋 <b>{esc(first_name or 'A friend')}</b> joined ChinJoy through your link. "
        f"You get {int(REF_RATE * 100)}% of their tour back in points once they check in.",
    )
    return "\nYou were invited by a friend. When you complete your first tour, they earn bonus points."


# ---------------------------------------------------------------- bot handlers
def keyboard(chat_type: str) -> InlineKeyboardMarkup:
    """Mini App button in private chats, plain link button elsewhere."""
    if chat_type == "private":
        button = InlineKeyboardButton(BUTTON_TEXT, web_app=WebAppInfo(url=URL))
    else:
        button = InlineKeyboardButton(BUTTON_TEXT, url=URL)
    return InlineKeyboardMarkup([[button]])


async def send_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat = update.effective_message, update.effective_chat
    if message is None or chat is None:
        return
    await message.reply_text(INFO, reply_markup=keyboard(chat.type), disable_web_page_preview=True)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if message is None or chat is None:
        return
    note = ""
    if chat.type == "private" and user is not None and context.args:
        note = await register_referral(user.id, user.first_name or "", context.args[0])
    await message.reply_text(INFO + note, reply_markup=keyboard(chat.type), disable_web_page_preview=True)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Update caused error", exc_info=context.error)


# ---------------------------------------------------------------- API for the web app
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
    uid, name = user["id"], user.get("first_name", "")
    with db() as con:
        con.execute("INSERT OR IGNORE INTO users(id,name) VALUES(?,?)", (uid, name))
    if kind == "review":
        pts = REVIEW_PTS + (PHOTO_PTS if body.get("photo") is True else 0)
        if credit(uid, pts, "review", f"review:{uid}:{eid}"):
            await send(uid, f"✅ Your verified review is live. <b>+{fmt(pts)} bonus points</b> added. Balance: {fmt(balance(uid))}.")
    elif kind == "tour_completed":
        ref = referrer_of(uid)
        if ref:
            pts = round(PRICES[venue] * REF_RATE)
            if credit(ref, pts, "referral", f"ref:{uid}:{eid}"):
                await send(ref, f"🎉 <b>{esc(name or 'Your friend')}</b> completed a tour. "
                                f"You earned <b>+{fmt(pts)} points</b>. Balance: {fmt(balance(ref))}.")
    else:
        return web.json_response({"error": "unknown type"}, status=400)
    return web.json_response({"ok": True, "balance": balance(uid)})


async def api_me(request):
    user = who(request)
    if not user:
        return web.json_response({"error": "bad initData"}, status=401)
    return web.json_response({"balance": balance(user["id"])})


def make_api() -> web.Application:
    api = web.Application(middlewares=[cors])
    api.add_routes([
        web.post("/api/event", api_event),
        web.get("/api/me", api_me),
        web.get("/healthz", lambda r: web.json_response({"ok": True})),
        web.options("/{tail:.*}", lambda r: web.Response()),
    ])
    return api


# ---------------------------------------------------------------- startup
async def post_init(app: Application) -> None:
    await app.bot.set_my_commands(
        [
            BotCommand("start", "Open ChinJoy"),
            BotCommand("chinjoy", "Open ChinJoy"),
            BotCommand("help", "What is ChinJoy?"),
        ]
    )
    # Persistent button next to the message box in private chats.
    await app.bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="ChinJoy", web_app=WebAppInfo(url=URL)))
    runner = web.AppRunner(make_api())
    await runner.setup()
    await web.TCPSite(runner, API_HOST, API_PORT).start()
    app.bot_data["api_runner"] = runner
    me = await app.bot.get_me()
    log.info("Bot @%s started, opening %s, API on %s:%s", me.username, URL, API_HOST, API_PORT)


async def post_shutdown(app: Application) -> None:
    runner = app.bot_data.get("api_runner")
    if runner:
        await runner.cleanup()


def build_app(token: str) -> Application:
    app = Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler(["chinjoy", "help"], send_info))
    # Everything else sent in a private chat (not a command) gets the same reply.
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, send_info))
    app.add_error_handler(on_error)
    return app


def main() -> None:
    global _app
    if not TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Put it in ~/Chinjoy/.env")
    if not URL.startswith("https://"):
        raise SystemExit("CHINJOY_URL must be an https:// address (Telegram requirement)")
    _app = build_app(TOKEN)
    _app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
