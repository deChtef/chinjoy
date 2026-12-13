# ChinJoy bot (lives in ~/Chinjoy on the Linux machine)

`bot.py` is the existing python-telegram-bot script (info reply + "Open ChinJoy" mini app button,
menu button, /start /chinjoy /help), extended with:

- `/start ref_<telegram id>`: records who invited whom, tells the inviter "X joined".
- A points ledger in SQLite (`chinjoy.db` next to the script).
- A small API on `127.0.0.1:8787` (same process). The web app sends events with Telegram's signed
  `initData`; the bot verifies it, works out the points itself and sends real Telegram messages.
  - review: +5 000 points (+2 000 with a photo), message to the user
  - tour completed: the inviter gets 5% of the stay price (prices are fixed server-side), message to the inviter
  - every event is paid once, self-referrals and changing referrer are ignored

The token stays in `.env` on the machine (never in git). `python3 test_bot.py` runs the logic tests with no network.

## Run
```bash
cd ~/Chinjoy && .venv/bin/pip install -r requirements.txt
.venv/bin/python test_bot.py          # optional check
.venv/bin/python bot.py               # or the systemd unit below
```
As a service (needs sudo):
```bash
sudo cp chinjoybot.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now chinjoybot
journalctl -u chinjoybot -f
```

## Make the API reachable over HTTPS
Mini apps only call HTTPS, so put a tunnel in front of port 8787, for example `cloudflared tunnel --url http://localhost:8787`
or `tailscale funnel 8787`. Then set `const API_URL = "https://your-tunnel-address";` in the web app's `index.html`.
While `API_URL` is empty the web app simulates the messages, so the demo still works.

Redeeming points at booking is still simulated in the web app; `GET /api/me` returns the server balance for when that is wired in.
