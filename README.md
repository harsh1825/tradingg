# Tradingg

A paper-trading app for the Indian market. Every trading day at 3:40 PM IST, GitHub runs the
[day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) rules (NSE version) on all
Nifty 500 stocks, then publishes the results to an iPhone web app:

**https://harsh1825.github.io/tradingg/** (on the iPhone: open in Safari → Share → Add to Home Screen)

## What runs each day

1. **Universe:** the Nifty 500 list from NSE.
2. **Bars:** 5-minute bars for the day from Yahoo (free, unofficial).
3. **Entries (trader-entry):** opening range 9:15–9:30; BUY on the first 5-minute close above the range
   high, SHORT on the first close below the range low, between 9:45 AM and 3:15 PM.
4. **Exit plan (trader-exit):** stop at the range midpoint, target at 2R, out by 3:15 PM.
5. **What happened:** bar by bar; a bar that touches both stop and target counts as the stop.
6. **Time machine (trader-timemachine):** 10,000 replays of the rest of the day from the stock's own
   last 60 days, plus every past day the same setup fired. Uses only data from before the entry.
7. **Context:** Nifty and India VIX, gap, F&O expiry / RBI / Budget days, 20-day setups (trader-scanner),
   Yahoo headlines with results/earnings flags (trader-news).
8. **Simulator:** Rs 10k to 50k at 5x intraday leverage, 0.02% slippage a side, every Indian charge.
9. **Paper portfolio and track record:** one trade at a time, at most 3 a day, 3% daily loss stop, only
   setups with a positive time-machine edge, with the market, no results-day stocks. Go-live checklist.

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
