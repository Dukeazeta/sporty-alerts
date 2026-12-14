# sporty-alerts

Scans SportyBet every 15 minutes on GitHub Actions and sends Telegram alerts for:

- **Misprices**: prices at least 5% above Pinnacle's no-vig fair price (soccer, basketball, tennis; kickoff in the next 6 hours; no unders). Each alert includes a one-leg booking code.
- **Quirky markets**: any of ~105 rare market types (on <=20% of big games, see `rare_markets.json`: saves, throw-ins, goal kicks, posts, tackles, subs, headers, scorer combos, both teams carded...) when they open on a big game within 36 hours, one digest per run; plus any market type never seen before.

Settings live in env vars at the top of `alert.py` (`MIN_EDGE`, `HOURS_AHEAD`, `SPORTS`, ...).
Secret: `TELEGRAM_BOT_TOKEN`. Message the bot once; it locks onto that chat. Local test: `python alert.py --dry`.

Alerts are information, not betting advice.
