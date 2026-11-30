# Tradingg

A paper-trading app for the Indian market. Every trading day at 3:40 PM IST, GitHub runs the
[day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) rules (NSE version) on all
Nifty 500 stocks, then publishes the results to an iPhone web app:

**https://harsh1825.github.io/tradingg/** (on the iPhone: open in Safari → Share → Add to Home Screen)

## What runs each day

- **3:40 PM IST (retry 5:10 PM):** the report card for today's picks (right / wrong / not triggered, rupee
  profit or loss for Rs 10k-50k after Groww charges), the skill's opening-range scan with 10,000
  time-machine replays per setup (Scanner tab), and **tomorrow's top 10 picks**.
- **8:15 AM IST:** overnight headlines re-checked for today's picks (prices never change).

### How a pick is made (only from what is known before 9:15)

- BUY above yesterday's high / SHORT below yesterday's low, as a Groww SL order (trigger + limit).
- Stop: half the average daily range (kept between 0.5% and 2%). Target: 2x the risk. Out by 3:15 PM.
  Skipped if the stock opens past the limit; cancelled if not filled by 2:30 PM.
- Ranked by how this exact rule did on the stock over its last ~40 sessions (after costs), plus trend
  (20-day average, 20-day highs/lows, bull flags from trader-scanner), yesterday's close, Nifty, and news
  (results/earnings headlines are skipped). Rs 20 crore+ daily turnover.
- Money: the amount is split equally across the 10 picks at 5x intraday leverage.

Data: Upstox's public NSE candle API (no login). News (engine/newsfeed.py): NSE's official RSS feeds (announcements, board meetings, financial results, corporate actions, insider trading), Economic Times, Moneycontrol, Mint, Business Standard, BusinessLine, CNBC-TV18, CNBC and Google News per stock. Stocks with results or a board meeting due are skipped; two or more stories against the side skip a pick; stories backing it rank it higher. The app's News tab shows it all (data/news.json).

Settings live in `engine/config.py`.

## Running it by hand

Actions → Tradingg → Run workflow:
- `daily` (optionally with a date) re-runs one day
- `backfill` fills in every past session Yahoo still has 5-minute bars for
- `rebuild` recomputes the track record

Locally: `python -m engine.run daily --date 2026-12-01` (Python 3.10+, no packages needed).

## Phone notification (optional)

Install the free **ntfy** app, subscribe to a hard-to-guess topic name, and add it as a repository
secret named `NTFY_TOPIC` (Settings → Secrets and variables → Actions). The daily run then sends a summary.

## Fine print

Paper results only. Nothing here places orders. SEBI found 7 in 10 individual intraday traders in the
equity cash segment lost money in FY23. Not investment advice. The `skills/` folder is
day-trader-skill by Jake Schincariol (MIT, see `skills/LICENSE`), adapted to the NSE.
