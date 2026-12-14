# sporty-alerts

Scans SportyBet every 15 minutes on GitHub Actions and sends Telegram alerts for:

- **Misprices**: prices at least 5% above Pinnacle's no-vig fair price (soccer, basketball, tennis; kickoff in the next 6 hours; no unders). Each alert includes a one-leg booking code.
- **Quirky markets**: watched specials (Both Teams to Receive a Card, Booking Points 1X2, 1st-half team exact corners) when they open on big games, and any market type never seen before.

Settings live in env vars at the top of `alert.py` (`MIN_EDGE`, `HOURS_AHEAD`, `SPORTS`, ...).
Secret: `TELEGRAM_BOT_TOKEN`. Message the bot once; it locks onto that chat. Local test: `python alert.py --dry`.

Alerts are information, not betting advice.
