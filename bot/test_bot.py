"""Run: python3 test_bot.py  (no network, no real token: Telegram calls are replaced)."""
import asyncio, hashlib, hmac, json, os, tempfile, time
from urllib.parse import urlencode

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
import chinjoy_bot as b
from aiohttp.test_utils import TestClient, TestServer

TOKEN = "123:TEST"; b.TOKEN = TOKEN
sent = []
async def fake_tg(method, **p):
    if method == "sendMessage": sent.append((p["chat_id"], p["text"]))
    return {"ok": True}
b.tg_call = fake_tg

def init_data(uid, name, age=0):
    d = {"user": json.dumps({"id": uid, "first_name": name}), "auth_date": str(int(time.time()) - age)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    d["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(d)

async def main():
    # signature checks
    assert b.verify_init_data(init_data(1, "A"))["id"] == 1
    assert b.verify_init_data(init_data(1, "A").replace("A", "B", 1)) is None, "tampered data must fail"
    assert b.verify_init_data(init_data(1, "A", age=2 * 86400)) is None, "stale data must fail"
    assert b.verify_init_data("garbage") is None

    # Aziz (id 2) opens the bot through Nodira's (id 1) referral link
    await b.on_message({"text": "/start ref_1", "from": {"id": 2, "first_name": "Aziz"}, "chat": {"id": 2}})
    assert b.referrer_of(2) == 1
    assert any(c == 1 and "Aziz" in t and "joined" in t for c, t in sent), sent
    await b.on_message({"text": "/start ref_2", "from": {"id": 2, "first_name": "Aziz"}, "chat": {"id": 2}})  # self-referral ignored
    await b.on_message({"text": "/start ref_3", "from": {"id": 2, "first_name": "Aziz"}, "chat": {"id": 2}})  # cannot change referrer
    assert b.referrer_of(2) == 1

    async with TestClient(TestServer(b.make_app(poll=False))) as c:
        h = lambda uid, n: {"X-Telegram-Init-Data": init_data(uid, n)}
        r = await c.post("/api/event", json={"type": "review", "event_id": "e1", "venue": "oromgohi"})
        assert r.status == 401, "no initData must be rejected"
        # Aziz completes a tour: Nodira gets 5% of 1 450 000 = 72 500 points
        r = await c.post("/api/event", json={"type": "tour_completed", "event_id": "t1", "venue": "oromgohi"}, headers=h(2, "Aziz"))
        assert r.status == 200
        assert b.balance(1) == 72500, b.balance(1)
        assert any(cid == 1 and "+72 500" in t for cid, t in sent)
        # retry of the same event pays nothing twice
        await c.post("/api/event", json={"type": "tour_completed", "event_id": "t1", "venue": "oromgohi"}, headers=h(2, "Aziz"))
        assert b.balance(1) == 72500
        # a user with no referrer earns the friend nothing; client cannot choose the price
        await c.post("/api/event", json={"type": "tour_completed", "event_id": "t2", "venue": "oromgohi", "price": 99999999}, headers=h(9, "Solo"))
        assert b.balance(1) == 72500 and b.balance(9) == 0
        # review with photo = 7 000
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
