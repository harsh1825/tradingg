"""Tradingg settings. Everything the daily run decides is set here."""

# ---------------------------------------------------------------- simulator
AMOUNTS = [10000, 20000, 30000, 40000, 50000]   # rupees of your own money
LEVERAGE = 5            # intraday (MIS) margin: Rs 10,000 controls up to Rs 50,000 of stock
SLIPPAGE_PCT = 0.02     # % of price lost on each fill (worse entry, worse exit)

# Groww intraday equity charges (groww.in/pricing, checked 2026-11-30)
BROKERAGE_FLAT = 20.0       # Rs per executed order ...
BROKERAGE_PCT = 0.1         # ... or 0.1% of the order, whichever is lower
BROKERAGE_MIN = 5.0         # but at least Rs 5 (or 2.5% of a tiny order)
STT_SELL_PCT = 0.025        # securities transaction tax, sell side only
EXCHANGE_PCT = 0.00297      # NSE transaction charge, both sides
SEBI_PCT = 0.0001           # Rs 10 per crore, both sides
IPFT_PCT = 0.0001           # NSE investor protection fund, both sides
STAMP_BUY_PCT = 0.003       # stamp duty, buy side only
GST_PCT = 18.0              # on brokerage + exchange + SEBI + IPFT

# ---------------------------------------------------------------- the rules (from day-trader-skill)
OR_MINUTES = 15             # opening range 9:15 to 9:30
STOP_RULE = "or_mid"        # stop at the opening-range midpoint
TARGET_R = 2                # target at 2R
FLAT_BY = "15:15"           # every day trade is out by 3:15 PM
REPLAYS = 10000             # time-machine replays per signal
HISTORY = "90d"             # 5-minute history for the time machine (Upstox has it back to 2022)
MIN_PRICE = 50.0            # skip stocks under Rs 50
MIN_TURNOVER_CR = 20.0      # morning picks: at least Rs 20 crore traded a day (easy fills)
MIN_HISTORY_FILLS = 6       # morning picks: the rule must have traded at least 6 times on the stock
PICKS_PER_DAY = 2            # your plan: ₹20,000 wallet, ₹10,000 a trade -> the best 2 morning picks
MOOD_FILTER = "soft"        # "soft": the market's trend is one factor in the score; True: uptrend buys only / downtrend shorts only; False: ignored
MOOD_WITH = 0.03            # soft mood: score bonus for a pick that goes with Nifty's trend
MOOD_AGAINST = 0.05         # soft mood: score penalty for a pick against it (it needs a stronger setup to make the list)
NEWS_STEP = 0.03            # score per net news story backing (+) or against (-) the pick's side
NEWS_CAP = 0.09             # most news can move a score either way
PICK_REPLAYS = 2000         # time-machine replays per candidate pick
TM_WEIGHT = 0.5             # score += TM_WEIGHT x the time machine's average R (capped at TM_CAP)
TM_CAP = 0.05
VIX_HIGH = 20.0             # India VIX at or above this ...
PICKS_WHEN_VIX_HIGH = 5     # ... means only the top 5 picks
RESEARCH_DAYS = 250         # the proof test: about a year of trading days

# ---------------------------------------------------------------- the paper portfolio (what "you" would have taken)
MAX_TRADES_PER_DAY = 3
DAILY_LOSS_STOP_PCT = 3.0   # stop for the day after losing 3% of the amount
NEED_TM_EDGE = True         # only take a signal whose time-machine average R is above 0
WITH_MARKET = True          # buys only while Nifty is above yesterday's close, shorts only below
SKIP_RESULTS_NEWS = True    # skip a stock with results/earnings in today's headlines

# ---------------------------------------------------------------- go-live checklist
CHECKLIST = {"min_days": 40, "min_trades": 60, "min_profit_factor": 1.3,
             "max_drawdown_pct": 10.0, "max_losing_streak": 6}

# ---------------------------------------------------------------- calendar
RBI_POLICY_DAYS = {"2026-04-08", "2026-06-05", "2026-08-05", "2026-10-07", "2026-12-04", "2027-02-05"}
BUDGET_DAYS = {"2026-02-01", "2027-02-01"}

NIFTY = "^NSEI"
VIX = "^INDIAVIX"
UNIVERSE_URLS = ["https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
                 "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
                 "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"]

# live trades during the day (engine/live.py, engine/livetest.py)
TESTED_STOCKS = 200          # the Board pick and Stocks in Play choose only from the 200 most-traded stocks: the list their year tests used
LIVE_STOCKS = 500           # the whole Nifty 500 (those with enough history), live prices every 5 seconds

# your plan (Live tab and the dummy record follow it)
BUDGET = 20000              # money in your Groww wallet
PER_TRADE = 10000           # your own money on each trade (x5 intraday = ~₹50,000 of stock)
LIVE_NEW_PER_CHECK = 2      # at most 2 new trades each 5-minute check (the strongest), all day from 9:30 to 2:30
LIVE_MAX_PER_DAY = 40       # a safety cap only
LIVE_FRESH_MIN = 10         # a trade counts as "enter now" for 10 minutes after its alert
MY_MAX_OPEN = 2             # your own rule: at most 2 open at once on Groww (2 x ₹10,000 = the whole wallet)
DAILY_STOP = 600            # your own rule: stop for the day once you're down this much (~3% of the wallet)
