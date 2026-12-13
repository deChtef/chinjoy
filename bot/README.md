# ChinJoy bot + API (runs on your Linux machine)

The web app stays on GitHub Pages. This small Python service makes the Telegram part real:
`/start ref_<id>` referrals, real messages from @ChinJoyBot, and a points ledger in SQLite.
The web app sends events (review done, tour completed) with Telegram's signed `initData`; the
service verifies it, works out the points itself and sends the message. Clients cannot choose prices or amounts.

## 1. Bot token
In Telegram, open @BotFather: `/newbot` (or `/mybots` > your bot > API Token). The token goes only in `.env` on the machine, never in git.

## 2. Install
```bash
cd ~/chinjoy/bot            # or wherever you cloned the repo
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
cp .env.example .env && nano .env      # paste BOT_TOKEN
python3 test_bot.py                     # logic tests, no network needed
```

## 3. Run as a service (same way as your other bots)
```bash
sed -i "s/YOURUSER/$USER/g" chinjoybot.service
sudo cp chinjoybot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now chinjoybot
journalctl -u chinjoybot -f             # live log
```

## 4. Make the API reachable over HTTPS
Telegram mini apps only call HTTPS. The service listens on 127.0.0.1:8080. Quickest: a Cloudflare tunnel.
```bash
cloudflared tunnel --url http://localhost:8080     # prints https://something.trycloudflare.com
curl https://something.trycloudflare.com/healthz   # {"ok": true}
```
(For a stable address use a named tunnel or Caddy/nginx with your own domain.)

## 5. Point the web app at it
In `index.html` set `const API_URL = "https://something.trycloudflare.com";`, commit and push. A quick tunnel URL changes
each time it restarts, so for the event use a named tunnel.

## 6. Bot menu button (opens the app inside Telegram)
@BotFather > `/mybots` > your bot > Bot Settings > Menu Button > set URL `https://dechtef.github.io/chinjoy/`.
The /start message also has an "Open ChinJoy" button.

## What works
- `https://t.me/ChinJoyBot?start=ref_<telegram id>`: records who invited whom, tells the inviter "X joined".
- Review: +5 000 points (+2 000 with photo), message to the user.
- Tour completed: the inviter gets 5% of the stay price (prices are fixed server-side), message to the inviter.
- Each event is paid once (retries add nothing). Self-referrals and changing referrer are ignored.

## Not done yet
- Redeeming points at booking is still simulated in the web app (balance is local to the demo). The ledger here is the source of truth to wire in later (`GET /api/me`).
- Points amounts are the same demo assumptions as the app.
