"""Run: python3 test_bot.py  (no network, no real token: Telegram sending is replaced)."""
import asyncio, hashlib, hmac, json, os, tempfile, time
from urllib.parse import urlencode

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
import bot as b
from aiohttp.test_utils import TestClient, TestServer

TOKEN = "123:TEST"; b.TOKEN = TOKEN
sent = []
async def fake_send(chat_id, text): sent.append((chat_id, text))
b.send = fake_send

def init_data(uid, name, age=0):
    d = {"user": json.dumps({"id": uid, "first_name": name}), "auth_date": str(int(time.time()) - age)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    d["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(d)

async def main():
    # the existing bot behaviour is still wired up
    app = b.build_app(TOKEN)
    assert len(app.handlers[0]) == 3
    assert b.keyboard("private").inline_keyboard[0][0].web_app.url == b.URL
    assert b.keyboard("group").inline_keyboard[0][0].url == b.URL

    # signature checks
    assert b.verify_init_data(init_data(1, "A"))["id"] == 1
    assert b.verify_init_data(init_data(1, "A").replace("A", "B", 1)) is None, "tampered data must fail"
    assert b.verify_init_data(init_data(1, "A", age=2 * 86400)) is None, "stale data must fail"
    assert b.verify_init_data("garbage") is None

    # Aziz (2) opens the bot with Nodira's (1) referral link
    note = await b.register_referral(2, "Aziz <b>", "ref_1")
    assert "invited by a friend" in note and b.referrer_of(2) == 1
    assert any(c == 1 and "joined" in t and "&lt;b&gt;" in t for c, t in sent), "name must be HTML-escaped"
    assert await b.register_referral(2, "Aziz", "ref_1") == ""          # second time: nothing new
    assert await b.register_referral(2, "Aziz", "ref_3") == "" and b.referrer_of(2) == 1   # cannot change referrer
    assert await b.register_referral(5, "Self", "ref_5") == ""           # self-referral ignored
    assert await b.register_referral(6, "X", "ref_abc") == "" and await b.register_referral(6, "X", "hello") == ""

    async with TestClient(TestServer(b.make_api())) as c:
        h = lambda uid, n: {"X-Telegram-Init-Data": init_data(uid, n)}
        r = await c.post("/api/event", json={"type": "review", "event_id": "e1", "venue": "oromgohi"})
        assert r.status == 401, "no initData must be rejected"
        r = await c.post("/api/event", json={"type": "tour_completed", "event_id": "t1", "venue": "oromgohi"}, headers=h(2, "Aziz"))
        assert r.status == 200 and b.balance(1) == 72500, b.balance(1)
        assert any(cid == 1 and "+72 500" in t for cid, t in sent)
        await c.post("/api/event", json={"type": "tour_completed", "event_id": "t1", "venue": "oromgohi"}, headers=h(2, "Aziz"))
        assert b.balance(1) == 72500, "a retry must not pay twice"
        await c.post("/api/event", json={"type": "tour_completed", "event_id": "t2", "venue": "oromgohi", "price": 99999999}, headers=h(9, "Solo"))
        assert b.balance(1) == 72500 and b.balance(9) == 0, "no referrer = nothing paid; client price ignored"
        r = await c.post("/api/event", json={"type": "review", "event_id": "r1", "venue": "pine", "photo": True}, headers=h(2, "Aziz"))
        assert (await r.json())["balance"] == 7000
        r = await c.post("/api/event", json={"type": "review", "event_id": "r2", "venue": "pine"}, headers=h(2, "Aziz"))
        assert (await r.json())["balance"] == 12000
        r = await c.post("/api/event", json={"type": "review", "event_id": "r3", "venue": "nope"}, headers=h(2, "Aziz"))
        assert r.status == 400
        r = await c.get("/api/me", headers=h(1, "Nodira")); assert (await r.json())["balance"] == 72500
        r = await c.options("/api/event"); assert r.headers["Access-Control-Allow-Origin"] == b.ALLOWED_ORIGIN
    print("ALL BOT TESTS PASSED")
asyncio.run(main())
