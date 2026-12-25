"""Invest: stocks to hold for one to three months, from technical and fundamental analysis.

Technical (every Nifty 500 stock, daily candles): the trend (price above a rising 200-day average and
above the 50-day), relative strength against the rest of the Nifty 500 over 3, 6 and 12 months,
distance from the 52-week high, not stretched too far above the 50-day, liquidity, and the scanner
skill's daily setups (20-day breakout, bull flag, reclaimed 20-day average) for the timing.
Fundamental (Upstox Company Fundamentals API, needs UPSTOX_TOKEN): sales and profit growth (3 years
and the latest quarter against a year ago), profitable, ROE and ROCE against the sector, P/E against
the sector, promoters not selling, funds (FII + mutual funds) buying, and fresh news.

Each pick gets a plan: buy at the next open (up to +2%), a stop 6-12% below (2.5x the daily ATR, or
just under the 50-day average), a target 2.5x the risk above, and a review after 3 months. Delivery,
no leverage, Groww's delivery charges. The proof test replays the technical part on 5 years of daily
candles (fundamentals have no free point-in-time history) against the Nifty 50 and random stocks.

    python -m engine.run longterm         # evening: today's list + the dummy portfolio
    python -m engine.run longtest         # the 5-year test (~15 minutes)
"""

import concurrent.futures
import datetime
import gzip
import json
import math
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config, market
from .skills import scan

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
CACHE = os.path.join(ROOT, ".cache")
DAILY = os.path.join(CACHE, "daily.json.gz")
FUND = os.path.join(CACHE, "fund.json.gz")
OUT = os.path.join(DATA, "invest.json")
TEST = os.path.join(DATA, "investtest.json")
PORT = os.path.join(DATA, "invest_portfolio.json")
TOKEN = os.environ.get("UPSTOX_TOKEN", "").strip()

TOP = 5
SLOTS = 5                    # the dummy portfolio: your ₹20,000 in 5 slots of about ₹4,000
CAPITAL = config.BUDGET
HOLD_DAYS = 63               # about 3 months of sessions, then review / exit
TARGET_R = 2.5
STOP_MIN, STOP_MAX = 6.0, 12.0
MIN_TURNOVER_CR = 10
AMOUNTS = [5000, 10000, 20000]
MAX_PRICE = CAPITAL / SLOTS / 2     # ₹2,000: at least 2 shares fit in a ₹4,000 slot of your ₹20,000


def log(m):
    print(m, flush=True)


# ---------------------------------------------------------------- delivery charges (Groww)

def charges(buy_value, sell_value):
    def brk(v):
        return max(min(20.0, v * 0.001), min(5.0, v)) if v > 0 else 0.0
    b = brk(buy_value) + brk(sell_value)
    stt = 0.001 * (buy_value + sell_value)
    exch = 0.0000297 * (buy_value + sell_value)
    sebi = 0.000001 * (buy_value + sell_value) * 2          # SEBI + IPFT
    stamp = 0.00015 * buy_value
    dp = 20.0 if sell_value >= 100 else 0.0
    gst = 0.18 * (b + exch + sebi + dp)
    return round(b + stt + exch + sebi + stamp + dp + gst, 2)


# ---------------------------------------------------------------- data

def load_json_gz(p, default):
    try:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return default


def save_json_gz(p, doc):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        json.dump(doc, fh, separators=(",", ":"))


def bars_of(text):
    """Chart text -> [[date iso, o, h, l, c, v]] oldest first."""
    doc = json.loads(text)
    r = doc["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    out = {}
    for i, t in enumerate(r["timestamp"]):
        c = q["close"][i]
        if c is None:
            continue
        d = (datetime.datetime.utcfromtimestamp(t) + datetime.timedelta(hours=5, minutes=30)).date().isoformat()
        out[d] = [d, q["open"][i], q["high"][i], q["low"][i], c, q["volume"][i] or 0]
    return [out[d] for d in sorted(out)]


def update_daily(syms, years=5.2, log=log):
    """{sym: bars}: 5 years the first time, then the last 15 days merged in."""
    have = load_json_gz(DAILY, {})
    today = datetime.date.today().isoformat()
    need_full = [s for s in syms if s not in have or len(have[s]) < 200]
    need_upd = [s for s in syms if s not in need_full and have[s][-1][0] < today]
    log("Daily candles: %d stocks need 5 years, %d need an update" % (len(need_full), len(need_upd)))
    market.PACE["gap"] = 0.5

    def one(job):
        s, rng = job
        text, err = market.fetch_upstox(s, rng, "1d")
        return s, (bars_of(text) if text else None)

    jobs = [(s, "%dd" % int(years * 365)) for s in need_full] + [(s, "15d") for s in need_upd]
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for n, (s, bars) in enumerate(ex.map(one, jobs), 1):
            if bars:
                old = {b[0]: b for b in have.get(s, [])}
                old.update({b[0]: b for b in bars})
                have[s] = [old[d] for d in sorted(old)][-int(years * 260):]
            if n % 100 == 0:
                log("  %d/%d daily charts, %.0fs" % (n, len(jobs), time.time() - t0))
    save_json_gz(DAILY, have)
    return have


LIMITED = {"n": 0}


def upstox_api(path):
    req = urllib.request.Request("https://api.upstox.com" + path, headers={
        "Accept": "application/json", "Authorization": "Bearer " + TOKEN, "User-Agent": "tradingg"})
    for attempt in range(3):
        market._pace()
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                doc = json.loads(r.read().decode())
            LIMITED["n"] = 0
            return doc.get("data") if doc.get("status") == "success" else None
        except urllib.error.HTTPError as e:
            if e.code == 429:
                LIMITED["n"] += 1
                time.sleep(30 * (attempt + 1))
                continue
            if e.code in (401, 403):
                raise
            return None
        except Exception:  # noqa: BLE001
            time.sleep(2)
    return None


PARTS = {"ratios": "key-ratios", "yearly": "income-statement?type=consolidated&time_period=yearly",
         "quarterly": "income-statement?type=consolidated&time_period=quarterly", "holders": "share-holdings"}


def update_fund(syms, isin, log=log, budget_min=25):
    """Upstox Company Fundamentals, a part at a time and gently (Upstox limits how fast they can be read):
    missing parts are fetched first, complete stocks are refreshed once a week. Stops after budget_min
    minutes or if Upstox keeps saying "too many requests"; the rest is fetched on the next run."""
    have = load_json_gz(FUND, {})
    if not TOKEN:
        log("Fundamentals: no UPSTOX_TOKEN yet; technical analysis only")
        return have, "no token"
    week_ago = time.time() - 6 * 86400
    jobs = []
    for s in syms:
        if not isin.get(s):
            continue
        d = have.get(s, {})
        stale = d.get("at", 0) < week_ago
        for part in PARTS:
            if d.get(part) is None or stale:
                jobs.append((s, part))
    jobs.sort(key=lambda j: (have.get(j[0], {}).get(j[1]) is not None, j[1] != "ratios"))
    log("Fundamentals: %d parts to fetch" % len(jobs))
    market.PACE["gap"] = 1.1
    t0, got, status = time.time(), 0, "ok"
    try:
        for n, (s, part) in enumerate(jobs, 1):
            if time.time() - t0 > budget_min * 60 or LIMITED["n"] >= 6:
                status = "partly loaded (%d of %d parts this run; the rest next time)" % (got, len(jobs))
                break
            data = upstox_api("/v2/fundamentals/%s/%s" % (isin[s], PARTS[part]))
            if data is not None:
                d = have.setdefault(s, {})
                d[part] = data
                got += 1
                if all(d.get(p) is not None for p in PARTS):
                    d["at"] = time.time()
            if n % 200 == 0:
                log("  %d/%d parts, %d loaded" % (n, len(jobs), got))
                save_json_gz(FUND, have)
    except urllib.error.HTTPError as e:
        status = "token refused (HTTP %d)" % e.code
        log("Fundamentals: " + status)
    save_json_gz(FUND, have)
    log("Fundamentals: %d parts loaded, %s" % (got, status))
    return have, status


# ---------------------------------------------------------------- technical

def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def atr(bars, n=14):
    if len(bars) < n + 1:
        return None
    trs = [max(bars[i][2] - bars[i][3], abs(bars[i][2] - bars[i - 1][4]), abs(bars[i][3] - bars[i - 1][4]))
           for i in range(len(bars) - n, len(bars))]
    return sum(trs) / n


def tech(bars):
    """Numbers and checks for one stock from its daily bars up to and including the last one."""
    if len(bars) < 260:
        return None
    c = [b[4] for b in bars]
    last = c[-1]
    m50, m200, m200_then = sma(c, 50), sma(c, 200), sum(c[-221:-21]) / 200
    hi52, lo52 = max(b[2] for b in bars[-252:]), min(b[3] for b in bars[-252:])
    turn = sum(b[4] * b[5] for b in bars[-20:]) / 20 / 1e7
    r3, r6, r12 = last / c[-64] - 1, last / c[-127] - 1, c[-22] / c[-253] - 1
    a = atr(bars)
    tags, _ = scan.find_setups(c[-60:])
    checks = {
        "trend": last > m200 and m200 > m200_then,
        "above_50": last > m50 and m50 > m200,
        "near_high": last >= 0.85 * hi52,
        "off_low": last >= 1.3 * lo52,
        "not_stretched": last <= 1.15 * m50,
        "liquid": turn >= MIN_TURNOVER_CR and last >= config.MIN_PRICE,
        "affordable": last <= MAX_PRICE,
    }
    return {"close": last, "date": bars[-1][0], "sma50": m50, "sma200": m200, "hi52": hi52, "lo52": lo52,
            "turnover_cr": round(turn, 1), "r3": r3, "r6": r6, "r12": r12, "atr": a, "atr_pct": 100 * a / last if a else None,
            "setups": [t for t in tags if t in ("breakout_20d", "bull_flag", "reclaim_ma20")], "checks": checks}


def rank_tech(rows):
    """Relative strength: percentile of a 3/6/12-month blend across the stocks given."""
    xs = sorted(rows, key=lambda r: 0.2 * r["t"]["r3"] + 0.4 * r["t"]["r6"] + 0.4 * r["t"]["r12"])
    n = len(xs)
    for i, r in enumerate(xs):
        r["rs"] = round(100 * i / max(1, n - 1))
    for r in rows:
        t = r["t"]
        ok = sum(t["checks"].values())
        r["tech_score"] = round(0.6 * r["rs"] + 5 * ok + 4 * len(t["setups"]) + 10 * (t["close"] / t["hi52"] - 0.85), 1)
    return rows


def plan(t):
    e = t["close"]
    stop_pct = 2.5 * t["atr_pct"] if t["atr_pct"] else 8.0
    under50 = 100 * (1 - 0.98 * t["sma50"] / e)
    if STOP_MIN <= under50 <= STOP_MAX:
        stop_pct = max(stop_pct, under50)
    stop_pct = min(STOP_MAX, max(STOP_MIN, stop_pct))
    stop = round(e * (1 - stop_pct / 100) / 0.05) * 0.05
    risk = e - stop
    return {"buy_up_to": round(e * 1.02, 2), "stop": round(stop, 2), "stop_pct": round(stop_pct, 1),
            "target": round(e + TARGET_R * risk, 2), "target_pct": round(100 * TARGET_R * risk / e, 1)}


# ---------------------------------------------------------------- fundamental

def num(x):
    try:
        return float(str(x).replace("%", "").replace(",", ""))
    except (TypeError, ValueError):
        return None


def fund(doc):
    """Checks and numbers from one stock's Upstox fundamentals; None when there is nothing."""
    if not doc:
        return None
    out, checks = {}, {}
    rat = {r.get("name"): r for r in (doc.get("ratios") or []) if isinstance(r, dict)}
    pe, pe_s = num((rat.get("P/E") or {}).get("company_value")), num((rat.get("P/E") or {}).get("sector_value"))
    roe, roe_s = num((rat.get("ROE") or {}).get("company_value")), num((rat.get("ROE") or {}).get("sector_value"))
    roce, roce_s = num((rat.get("ROCE") or {}).get("company_value")), num((rat.get("ROCE") or {}).get("sector_value"))
    out.update(pe=pe, pe_sector=pe_s, roe=roe, roe_sector=roe_s, roce=roce, roce_sector=roce_s)
    if pe is not None and pe_s:
        checks["valuation"] = 0 < pe <= 2.0 * pe_s
    if roe is not None:
        checks["roe"] = roe >= 12 or (roe_s is not None and roe >= roe_s)
    if roce is not None:
        checks["roce"] = roce >= 12 or (roce_s is not None and roce >= roce_s)

    def series(stmt, cat):
        for x in ((stmt or {}).get("income_statement") or []):
            if x.get("category") == cat:
                return [(h.get("period"), num(h.get("value"))) for h in (x.get("history") or [])]   # newest first
        return []
    rev_y, np_y = series(doc.get("yearly"), "revenue"), series(doc.get("yearly"), "net_profit")
    rev_q, np_q = series(doc.get("quarterly"), "revenue"), series(doc.get("quarterly"), "net_profit")
    if len(rev_y) >= 4 and rev_y[3][1] and rev_y[0][1] and rev_y[3][1] > 0 and rev_y[0][1] > 0:
        out["sales_cagr3"] = round(100 * ((rev_y[0][1] / rev_y[3][1]) ** (1 / 3) - 1), 1)
        checks["sales_growth"] = out["sales_cagr3"] >= 10
    if np_y:
        out["profit_last_year"] = np_y[0][1]
        checks["profitable"] = (np_y[0][1] or 0) > 0
    if len(np_y) >= 4 and np_y[3][1] and np_y[0][1] and np_y[3][1] > 0 and np_y[0][1] > 0:
        out["profit_cagr3"] = round(100 * ((np_y[0][1] / np_y[3][1]) ** (1 / 3) - 1), 1)
        checks["profit_growth"] = out["profit_cagr3"] >= 10
    if len(np_q) >= 5 and np_q[4][1] and np_q[0][1] is not None and np_q[4][1] > 0:
        out["profit_q_yoy"] = round(100 * (np_q[0][1] / np_q[4][1] - 1), 1)
        out["quarter"] = np_q[0][0]
        checks["latest_quarter"] = out["profit_q_yoy"] > 0
    if len(rev_q) >= 5 and rev_q[4][1] and rev_q[0][1] and rev_q[4][1] > 0:
        out["sales_q_yoy"] = round(100 * (rev_q[0][1] / rev_q[4][1] - 1), 1)
    hold = {h.get("category"): [num(x.get("value")) for x in (h.get("history") or [])]
            for h in (doc.get("holders") or []) if isinstance(h, dict)}
    pr = hold.get("promoters") or []
    if len(pr) >= 5 and pr[0] is not None and pr[4] is not None:
        out["promoter"], out["promoter_change_1y"] = pr[0], round(pr[0] - pr[4], 2)
        checks["promoters_holding"] = pr[0] - pr[4] >= -2
    inst = [a + b for a, b in zip(hold.get("fii") or [], hold.get("mutual_funds") or []) if a is not None and b is not None]
    if len(inst) >= 5:
        out["funds"], out["funds_change_1y"] = round(inst[0], 2), round(inst[0] - inst[4], 2)
        checks["funds_buying"] = inst[0] - inst[4] > 0
    out["checks"] = checks
    out["score"] = round(100 * sum(checks.values()) / len(checks)) if checks else None
    return out


# ---------------------------------------------------------------- today's list

LABELS = {"trend": "Above a rising 200-day average (long-term uptrend)", "above_50": "Above its 50-day average, which is above the 200-day",
          "near_high": "Within 15% of its 52-week high", "off_low": "At least 30% above its 52-week low",
          "not_stretched": "Not more than 15% above its 50-day average (not chasing)", "liquid": "Trades at least ₹10 crore a day",
          "affordable": "Share price up to ₹2,000 (fits your ₹20,000 in 5 slots)",
          "valuation": "P/E not more than double its sector's", "roe": "Return on equity 12%+ or above its sector",
          "roce": "Return on capital 12%+ or above its sector", "sales_growth": "Sales grew 10%+ a year over 3 years",
          "profitable": "Made a profit last year", "profit_growth": "Profit grew 10%+ a year over 3 years",
          "latest_quarter": "Latest quarter's profit above the same quarter last year",
          "promoters_holding": "Promoters not selling (stake down less than 2 points in a year)",
          "funds_buying": "FIIs + mutual funds raised their stake over the year"}
SETUP_NAMES = {"breakout_20d": "20-day breakout", "bull_flag": "Bull flag", "reclaim_ma20": "Back above its 20-day average"}


def choose(daily, fdocs, info, news_get=None):
    rows = []
    for s, bars in daily.items():
        t = tech(bars)
        if t and t["checks"]["liquid"]:
            rows.append({"symbol": s, "t": t})
    rank_tech(rows)
    cands = [r for r in rows if r["t"]["checks"]["affordable"] and r["t"]["checks"]["trend"] and r["t"]["checks"]["above_50"] and r["t"]["checks"]["not_stretched"]]
    for r in cands:
        r["f"] = fund(fdocs.get(r["symbol"]))
        fs = r["f"]["score"] if r["f"] and r["f"]["score"] is not None else None
        r["score"] = round(0.55 * r["tech_score"] + (0.45 * fs if fs is not None else 0.45 * 50), 1)
        r["fund_ok"] = fs is None or fs >= 60
    cands = [r for r in cands if r["fund_ok"]]
    cands.sort(key=lambda r: -r["score"])
    picks = []
    for r in cands[:TOP * 3]:
        s, t = r["symbol"], r["t"]
        items, results, sent = (news_get(s, info.get(s, {}).get("name", s)) if news_get else ([], False, 0))
        if sent <= -2:
            continue
        p = plan(t)
        picks.append({"symbol": s, "name": info.get(s, {}).get("name", s[:-3]), "industry": info.get(s, {}).get("industry", ""),
                      "score": r["score"], "tech_score": r["tech_score"], "rs": r["rs"],
                      "fund_score": r["f"]["score"] if r["f"] else None, "close": round(t["close"], 2), "as_of": t["date"],
                      "sma50": round(t["sma50"], 2), "sma200": round(t["sma200"], 2), "hi52": round(t["hi52"], 2), "lo52": round(t["lo52"], 2),
                      "r3": round(100 * t["r3"], 1), "r6": round(100 * t["r6"], 1), "r12": round(100 * t["r12"], 1),
                      "turnover_cr": t["turnover_cr"], "atr_pct": round(t["atr_pct"], 2) if t["atr_pct"] else None,
                      "setups": [SETUP_NAMES[x] for x in t["setups"]],
                      "checks": [[LABELS[k], v] for k, v in t["checks"].items()] + ([[LABELS[k], v] for k, v in r["f"]["checks"].items()] if r["f"] else []),
                      "fund": {k: v for k, v in (r["f"] or {}).items() if k != "checks"}, "plan": p,
                      "qty": {str(a): int(a // t["close"]) for a in AMOUNTS},
                      "news": items[:5], "news_score": sent, "results_due": bool(results),
                      "closes": [[b[0], round(b[4], 2)] for b in daily[s][-250:]][::2]})
        if len(picks) >= TOP:
            break
    return picks, len(rows), len(cands)


# ---------------------------------------------------------------- the dummy portfolio (from today on)

def portfolio_update(picks, daily, today, run_day=None):
    port = json.load(open(PORT)) if os.path.exists(PORT) else {"capital": CAPITAL, "cash": CAPITAL, "open": [], "closed": [], "since": today}
    for pos in list(port["open"]):
        if pos.get("pending"):
            nb = [b for b in daily.get(pos["symbol"], []) if b[0] > pos["signal_date"]]
            if not nb:
                continue
            b = nb[0]
            if b[1] > pos["buy_up_to"]:
                port["open"].remove(pos)
                port["cash"] += pos["alloc"]
                port.setdefault("skipped", []).append(dict(pos, why="opened above the buy-up-to price"))
                continue
            qty = int(pos["alloc"] // b[1])
            if qty < 1:
                port["open"].remove(pos)
                port["cash"] += pos["alloc"]
                continue
            cost = qty * b[1]
            ch = charges(cost, 0)
            port["cash"] += pos["alloc"] - cost - ch
            pos.update(pending=False, entry=round(b[1], 2), entry_date=b[0], qty=qty, buy_charges=round(ch, 2))
        held = [x for x in daily.get(pos["symbol"], []) if x[0] >= pos["entry_date"]]
        exit_px, why = None, None
        for i, x in enumerate(held):
            if x[3] <= pos["stop"]:
                exit_px, why, d = min(x[1], pos["stop"]), "stop", x[0]
                break
            if x[2] >= pos["target"]:
                exit_px, why, d = max(x[1], pos["target"]), "target", x[0]
                break
            if i >= HOLD_DAYS:
                exit_px, why, d = x[4], "3 months up", x[0]
                break
        last = held[-1][4] if held else pos["entry"]
        pos["now"] = round(last, 2)
        pos["pnl"] = round(pos["qty"] * (last - pos["entry"]), 2)
        if exit_px is not None:
            sell = pos["qty"] * exit_px
            ch = charges(0, sell) + 20.0 * 0
            port["cash"] += sell - ch
            net = sell - ch - pos["qty"] * pos["entry"] - pos["buy_charges"]
            port["open"].remove(pos)
            port["closed"].append(dict(pos, exit=round(exit_px, 2), exit_date=d, reason=why, net=round(net, 2)))
    held_syms = {p["symbol"] for p in port["open"]}
    free = SLOTS - len(port["open"])
    for p in picks:
        if free <= 0:
            break
        if p["symbol"] in held_syms:
            continue
        alloc = min(port["cash"], port["capital"] / SLOTS + sum(c["net"] for c in port["closed"]) / SLOTS)
        if alloc < p["close"]:
            continue
        port["cash"] -= alloc
        sig = max(p["as_of"], run_day or p["as_of"])           # bought at the first open AFTER the list was made
        port["open"].append({"symbol": p["symbol"], "name": p["name"], "signal_date": sig, "entry_date": sig,
                             "pending": True, "alloc": round(alloc, 2), "buy_up_to": p["plan"]["buy_up_to"],
                             "stop": p["plan"]["stop"], "target": p["plan"]["target"], "qty": 0, "entry": p["close"]})
        free -= 1
    value = port["cash"] + sum((p["qty"] * p.get("now", p["entry"]) if not p.get("pending") else p["alloc"]) for p in port["open"])
    port["value"] = round(value, 2)
    port["return_pct"] = round(100 * (value / port["capital"] - 1), 2)
    port["updated"] = today
    with open(PORT, "w") as fh:
        json.dump(port, fh, separators=(",", ":"))
    return port


def run(a, news_get=None):
    rows, _ = market.universe(log)
    info = {r["symbol"]: r for r in rows}
    syms = [r["symbol"] for r in rows if r["symbol"] in market.ISIN]
    if a.limit:
        syms = syms[:a.limit]
    daily = update_daily(syms)
    fdocs, fstatus = update_fund(syms, market.ISIN)
    picks, n_rows, n_cands = choose({s: daily[s] for s in syms if s in daily}, fdocs, info, news_get)
    today = max((b[-1][0] for b in daily.values() if b), default=datetime.date.today().isoformat())
    run_day = (datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)).date().isoformat()
    port = portfolio_update(picks, daily, today, run_day)
    skills = None
    try:                                                   # Invest + skills: checks on each pick and its own paper portfolio
        from . import investskills
        skills = investskills.live(picks, daily, today, run_day)
    except Exception as e:  # noqa: BLE001
        log("Invest + skills failed: %s" % e)
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "as_of": today, "stocks": n_rows,
           "passed_trend": n_cands, "fundamentals": "Upstox Company Fundamentals" if fstatus == "ok" or fstatus.startswith("partly") else fstatus,
           "fundamentals_status": fstatus,
           "with_fundamentals": sum(1 for p in picks if p["fund_score"] is not None), "picks": picks, "skills": skills,
           "rules": {"hold": "1-3 months", "stop": "%g-%g%% below, from the daily ATR or the 50-day average" % (STOP_MIN, STOP_MAX),
                     "target": "%.1fx the risk" % TARGET_R, "review_after_sessions": HOLD_DAYS, "slots": SLOTS, "capital": CAPITAL}}
    with open(OUT, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Invest: %d picks (%s); dummy portfolio %+.2f%%" % (len(picks), ", ".join(p["symbol"][:-3] for p in picks), port["return_pct"]))
    return 0


def morning(news_get):
    """Before 9:15: re-check each Invest pick with the overnight news and results dates. A pick with results or a
    board meeting due, or with clearly bad news overnight, is marked "skip today" (the levels never change)."""
    if not news_get:
        return 0
    try:
        doc = json.load(open(OUT))
    except (OSError, ValueError):
        log("No Invest list yet")
        return 0
    n = 0
    for p in doc.get("picks", []):
        items, results, sent = news_get(p["symbol"], p.get("name", p["symbol"]))
        p["news"], p["news_score"], p["results_due"] = items[:5], sent, bool(results)
        p["skip_today"] = ("Results or a board meeting is due: wait until after it" if results else
                           "Clearly bad news overnight: wait a day and check again" if sent <= -2 else None)
        n += bool(p["skip_today"])
    doc["morning_checked_at"] = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(OUT, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Invest: morning check done, %d of %d picks to skip today" % (n, len(doc.get("picks", []))))
    return 0


# ---------------------------------------------------------------- the 5-year test (technical part)

def test(a):
    t0 = time.time()
    rows, _ = market.universe(log)
    syms = [r["symbol"] for r in rows if r["symbol"] in market.ISIN]
    if a.limit:
        syms = syms[:a.limit]
    daily = update_daily(syms)
    ntxt, _ = market.fetch_upstox(config.NIFTY, "%dd" % int(5.2 * 365), "1d")
    nifty = bars_of(ntxt) if ntxt else []
    days = sorted({b[0] for s in daily.values() for b in s})
    idx = {s: {b[0]: i for i, b in enumerate(bars)} for s, bars in daily.items()}
    start = 260
    months = []
    for i in range(start, len(days)):
        if days[i][:7] != days[i - 1][:7]:
            months.append(i)
    rnd = random.Random(11)

    def ranked_on(di, k):
        """Top k by the rules, using only bars before days[di] (the month's first session)."""
        rows_ = []
        for s, bars in daily.items():
            j = idx[s].get(days[di - 1])
            if j is None or j < 259:
                continue
            t = tech(bars[:j + 1])
            if t and t["checks"]["liquid"]:
                rows_.append({"symbol": s, "t": t})
        if not rows_:
            return [], []
        rank_tech(rows_)
        ok = [r for r in rows_ if r["t"]["checks"]["affordable"] and r["t"]["checks"]["trend"] and r["t"]["checks"]["above_50"] and r["t"]["checks"]["not_stretched"]]
        ok.sort(key=lambda r: -r["tech_score"])
        return ok[:k], rows_

    def simulate(pick_fn, label):
        cash, open_, closed, curve = float(CAPITAL), [], [], []
        mset = set(months)
        for di in range(months[0], len(days)):
            d = days[di]
            for pos in list(open_):
                j = idx[pos["s"]].get(d)
                if j is None:
                    continue
                b = daily[pos["s"]][j]
                pos["last"] = b[4]
                px = None
                if b[3] <= pos["stop"]:
                    px, why = min(b[1], pos["stop"]), "stop"
                elif b[2] >= pos["target"]:
                    px, why = max(b[1], pos["target"]), "target"
                elif di - pos["di"] >= HOLD_DAYS:
                    px, why = b[4], "time"
                if px is not None:
                    sell = pos["q"] * px
                    cash += sell - charges(0, sell)
                    closed.append({"s": pos["s"], "net": sell - charges(0, sell) - pos["cost"], "why": why, "days": di - pos["di"]})
                    open_.remove(pos)
            if di in mset:
                held = {p["s"] for p in open_}
                free = SLOTS - len(open_)
                if free > 0:
                    eq = cash + sum(p["q"] * p.get("last", p["e"]) for p in open_)
                    for r in pick_fn(di, free + len(held)):
                        if free <= 0:
                            break
                        s = r["symbol"]
                        if s in held:
                            continue
                        j = idx[s].get(d)
                        if j is None:
                            continue
                        o = daily[s][j][1]
                        if o > r["t"]["close"] * 1.02:
                            continue
                        alloc = min(cash, eq / SLOTS)
                        q = int(alloc // o)
                        if q < 1:
                            continue
                        pl = plan(r["t"])
                        cost = q * o + charges(q * o, 0)
                        if cost > cash:
                            continue
                        cash -= cost
                        risk = r["t"]["close"] - pl["stop"]
                        open_.append({"s": s, "q": q, "e": o, "cost": cost, "di": di, "stop": pl["stop"],
                                      "target": o + TARGET_R * (o - pl["stop"]) if o > pl["stop"] else pl["target"]})
                        held.add(s)
                        free -= 1
            eq = cash + sum(p["q"] * p.get("last", p["e"]) for p in open_)
            curve.append([d, round(eq)])
        yrs = (len(curve)) / 248
        final = curve[-1][1]
        peak, dd = 0, 0
        for _, v in curve:
            peak = max(peak, v)
            dd = max(dd, 1 - v / peak)
        wins = [c for c in closed if c["net"] > 0]
        by_year = {}
        for d, v in curve:
            by_year.setdefault(d[:4], [v, v])
            by_year[d[:4]][1] = v
        return {"label": label, "final": final, "cagr": round(100 * ((final / CAPITAL) ** (1 / yrs) - 1), 1) if yrs > 0 else None,
                "total_pct": round(100 * (final / CAPITAL - 1), 1), "max_drawdown_pct": round(100 * dd, 1), "trades": len(closed),
                "win_rate": round(100 * len(wins) / len(closed), 1) if closed else None,
                "avg_days": round(sum(c["days"] for c in closed) / len(closed)) if closed else None,
                "exits": {w: sum(1 for c in closed if c["why"] == w) for w in ("target", "stop", "time")},
                "years": {y: round(100 * (v[1] / v[0] - 1), 1) for y, v in by_year.items()},
                "curve": curve[::5]}

    log("5-year test: %d stocks, %d months" % (len(daily), len(months)))
    rules = simulate(lambda di, k: ranked_on(di, k)[0], "Invest rules (technical part)")

    pools = {}

    def pool_on(di):
        if di not in pools:
            pool = []
            for s, bars in daily.items():
                j = idx[s].get(days[di - 1])
                if j is not None and j >= 259:
                    t = tech(bars[:j + 1])
                    if t and t["checks"]["liquid"] and t["checks"]["affordable"]:
                        pool.append({"symbol": s, "t": t})
            pools[di] = pool
        return pools[di]

    draws = []
    for seed in range(1, 21):                    # 20 random portfolios: luck has a wide range
        rr = random.Random(seed)
        draws.append(simulate(lambda di, k, rr=rr: rr.sample(pool_on(di), min(k, len(pool_on(di)))),
                              "Random liquid Nifty 500 stocks, same stops and targets (median of 20)"))
    draws.sort(key=lambda x: x["total_pct"])
    randoms = dict(draws[len(draws) // 2])
    randoms["spread"] = {"worst_total_pct": draws[0]["total_pct"], "best_total_pct": draws[-1]["total_pct"],
                         "p10_total_pct": draws[2]["total_pct"], "p90_total_pct": draws[-3]["total_pct"],
                         "rules_beat": sum(1 for x in draws if rules["total_pct"] > x["total_pct"]), "draws": len(draws)}
    nb = {b[0]: b[4] for b in nifty}
    nd = [d for d in days[months[0]:] if d in nb]
    nifty_s = None
    if nd:
        n0, n1 = nb[nd[0]], nb[nd[-1]]
        yrs = len(nd) / 248
        peak, dd = 0, 0
        by_year = {}
        for d in nd:
            peak = max(peak, nb[d])
            dd = max(dd, 1 - nb[d] / peak)
            by_year.setdefault(d[:4], [nb[d], nb[d]])
            by_year[d[:4]][1] = nb[d]
        nifty_s = {"label": "Nifty 50 (buy and hold)", "cagr": round(100 * ((n1 / n0) ** (1 / yrs) - 1), 1), "total_pct": round(100 * (n1 / n0 - 1), 1),
                   "max_drawdown_pct": round(100 * dd, 1), "years": {y: round(100 * (v[1] / v[0] - 1), 1) for y, v in by_year.items()},
                   "curve": [[d, round(CAPITAL * nb[d] / n0)] for d in nd][::5]}
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "from": days[months[0]], "to": days[-1],
           "stocks": len(daily), "capital": CAPITAL, "slots": SLOTS, "rules": rules, "random": randoms, "nifty": nifty_s,
           "note": "Technical part only (fundamentals have no free point-in-time history). Today's Nifty 500 list, so "
                   "stocks that later dropped out are missing: real results would likely be somewhat worse."}
    with open(TEST, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    for k in ("rules", "random", "nifty"):
        x = doc[k]
        if x:
            log("%-55s CAGR %s%%  total %s%%  max drawdown %s%%  trades %s  win %s%%" % (
                x["label"], x["cagr"], x["total_pct"], x["max_drawdown_pct"], x.get("trades"), x.get("win_rate")))
    log("Saved %s in %.0f min" % (TEST, (time.time() - t0) / 60))
    return 0


# ---------------------------------------------------------------- the lab: which changes make the Invest list better?

LAB = os.path.join(DATA, "investlab.json")


def lab(a):
    """Try improvements to the Invest rules on the same daily candles, one idea at a time, then the best ones
    together. Chosen on the FIRST half of the period, judged on the SECOND half (never seen when choosing)."""
    t0 = time.time()
    rows, _ = market.universe(log)
    ind = {r["symbol"]: r.get("industry") or "Other" for r in rows}
    syms = [r["symbol"] for r in rows if r["symbol"] in market.ISIN]
    if a.limit:
        syms = syms[:a.limit]
    daily = update_daily(syms)
    ntxt, _ = market.fetch_upstox(config.NIFTY, "%dd" % int(5.2 * 365), "1d")
    nifty = bars_of(ntxt) if ntxt else []
    days = sorted({b[0] for s in daily.values() for b in s})
    idx = {s: {b[0]: i for i, b in enumerate(bars)} for s, bars in daily.items()}
    nclose = {b[0]: b[4] for b in nifty}
    ndays = [b[0] for b in nifty]
    nma = {}
    for i in range(len(nifty)):
        c = [b[4] for b in nifty[max(0, i - 199):i + 1]]
        nma[ndays[i]] = (sum(c) / len(c), sum(c[-100:]) / len(c[-100:]), sum(c[-50:]) / len(c[-50:]))
    starts = {"monthly": [], "fortnightly": [], "weekly": []}
    for i in range(260, len(days)):
        if days[i][:7] != days[i - 1][:7]:
            starts["monthly"].append(i)
        d0 = datetime.date.fromisoformat(days[i])
        d1 = datetime.date.fromisoformat(days[i - 1])
        if d0.isocalendar()[1] != d1.isocalendar()[1]:
            starts["weekly"].append(i)
            if d0.isocalendar()[1] % 2 == 0:
                starts["fortnightly"].append(i)
    first = starts["monthly"][0]
    half = first + (len(days) - first) // 2
    TC = {}

    def techs(di):
        """tech() for every liquid stock with bars up to the session before days[di] (cached)."""
        if di not in TC:
            out = []
            for s, bars in daily.items():
                j = idx[s].get(days[di - 1])
                if j is None or j < 259:
                    continue
                t = tech(bars[:j + 1])
                if t and t["checks"]["liquid"] and t["checks"]["affordable"]:
                    c = [b[4] for b in bars[j - 252:j + 1]]
                    rets = [c[k] / c[k - 1] - 1 for k in range(1, len(c))]
                    m = sum(rets) / len(rets)
                    t["vol"] = (sum((x - m) ** 2 for x in rets) / len(rets)) ** 0.5 * (252 ** 0.5)
                    out.append({"symbol": s, "t": t})
            rank_tech(out)
            TC[di] = out
        return TC[di]

    RANKS = {
        "current blend (3/6/12 months + checks)": lambda r: r["tech_score"],
        "12-month strength, skipping the last month": lambda r: r["t"]["r12"],
        "6-month strength": lambda r: r["t"]["r6"],
        "strength per unit of risk (blend / volatility)": lambda r: (0.2 * r["t"]["r3"] + 0.4 * r["t"]["r6"] + 0.4 * r["t"]["r12"]) / max(0.1, r["t"]["vol"]),
        "closest to the 52-week high": lambda r: r["t"]["close"] / r["t"]["hi52"],
    }
    MARKET = {
        "always": lambda d: True,
        "only when Nifty is above its 200-day average": lambda d: d in nma and nclose.get(d, 0) > nma[d][0],
        "only when Nifty's 50-day is above its 200-day": lambda d: d in nma and nma[d][2] > nma[d][0],
    }

    def simulate(o, lo, hi):
        """o: rank, market, exit ('target' | 'trail' | 'rotate'), cadence, sector_cap. Days lo..hi-1."""
        cash, open_, closed, curve = float(CAPITAL), [], [], []
        when = set(starts[o["cadence"]])
        rank = RANKS[o["rank"]]
        for di in range(lo, hi):
            d = days[di]
            # exits on today's bar
            for pos in list(open_):
                j = idx[pos["s"]].get(d)
                if j is None:
                    continue
                b = daily[pos["s"]][j]
                pos["last"] = b[4]
                px = None
                if b[3] <= pos["stop"]:
                    px, why = min(b[1], pos["stop"]), "stop"
                elif o["exit"] == "target" and b[2] >= pos["target"]:
                    px, why = max(b[1], pos["target"]), "target"
                elif di - pos["di"] >= (HOLD_DAYS if o["exit"] == "target" else 126):
                    px, why = b[4], "time"
                if px is not None:
                    sell = pos["q"] * px
                    cash += sell - charges(0, sell)
                    closed.append({"net": sell - charges(0, sell) - pos["cost"], "why": why, "days": di - pos["di"]})
                    open_.remove(pos)
                elif o["exit"] == "trail":
                    pos["stop"] = max(pos["stop"], b[4] - 3 * pos["atr"])
            if di in when:
                ranked = [r for r in techs(di) if r["t"]["checks"]["trend"] and r["t"]["checks"]["above_50"] and r["t"]["checks"]["not_stretched"]]
                ranked.sort(key=lambda r: -rank(r))
                if o["exit"] == "rotate":             # sell what is no longer among the 20 strongest, at today's open
                    keep = {r["symbol"] for r in ranked[:20]}
                    for pos in list(open_):
                        if pos["s"] not in keep:
                            j = idx[pos["s"]].get(d)
                            if j is None:
                                continue
                            sell = pos["q"] * daily[pos["s"]][j][1]
                            cash += sell - charges(0, sell)
                            closed.append({"net": sell - charges(0, sell) - pos["cost"], "why": "rotated", "days": di - pos["di"]})
                            open_.remove(pos)
                if MARKET[o["market"]](days[di - 1]):
                    held = {p["s"] for p in open_}
                    secs = {}
                    for p in open_:
                        secs[ind.get(p["s"], "Other")] = secs.get(ind.get(p["s"], "Other"), 0) + 1
                    free = SLOTS - len(open_)
                    eq = cash + sum(p["q"] * p.get("last", p["e"]) for p in open_)
                    for r in ranked:
                        if free <= 0:
                            break
                        s = r["symbol"]
                        if s in held or (o["sector_cap"] and secs.get(ind.get(s, "Other"), 0) >= o["sector_cap"]):
                            continue
                        j = idx[s].get(d)
                        if j is None:
                            continue
                        op = daily[s][j][1]
                        if op > r["t"]["close"] * 1.02:
                            continue
                        q = int(min(cash, eq / SLOTS) // op)
                        if q < 1:
                            continue
                        pl = plan(r["t"])
                        cost = q * op + charges(q * op, 0)
                        if cost > cash:
                            continue
                        cash -= cost
                        open_.append({"s": s, "q": q, "e": op, "cost": cost, "di": di, "stop": pl["stop"], "atr": r["t"]["atr"] or op * 0.02,
                                      "target": op + TARGET_R * (op - pl["stop"]) if op > pl["stop"] else pl["target"]})
                        held.add(s)
                        secs[ind.get(s, "Other")] = secs.get(ind.get(s, "Other"), 0) + 1
                        free -= 1
            curve.append([d, cash + sum(p["q"] * p.get("last", p["e"]) for p in open_)])
        final = curve[-1][1]
        yrs = len(curve) / 248
        peak = dd = 0
        by_year = {}
        for d, v in curve:
            peak = max(peak, v)
            dd = max(dd, 1 - v / peak)
            by_year.setdefault(d[:4], [v, v])
            by_year[d[:4]][1] = v
        return {"cagr": round(100 * ((final / CAPITAL) ** (1 / yrs) - 1), 1), "total_pct": round(100 * (final / CAPITAL - 1), 1),
                "max_drawdown_pct": round(100 * dd, 1), "trades": len(closed),
                "win_rate": round(100 * sum(1 for c in closed if c["net"] > 0) / len(closed), 1) if closed else None,
                "years": {y: round(100 * (v[1] / v[0] - 1), 1) for y, v in by_year.items()}}

    def nifty_on(lo, hi):
        ds = [d for d in days[lo:hi] if d in nclose]
        n0, n1 = nclose[ds[0]], nclose[ds[-1]]
        return round(100 * ((n1 / n0) ** (248 / len(ds)) - 1), 1)

    base = {"rank": "current blend (3/6/12 months + checks)", "market": "always", "exit": "target", "cadence": "monthly", "sector_cap": 0}
    tried = []

    def run_one(o, label):
        h1, h2, full = simulate(o, first, half), simulate(o, half, len(days)), simulate(o, first, len(days))
        tried.append({"label": label, "opts": dict(o), "h1": h1, "h2": h2, "full": full})
        log("  %-62s 1st half CAGR %5s%% | 2nd half %5s%% | full %5s%%, worst dip %s%%, %s trades" % (
            label[:62], h1["cagr"], h2["cagr"], full["cagr"], full["max_drawdown_pct"], full["trades"]))
        return tried[-1]

    log("Invest lab: %d stocks, %s to %s; halves split at %s. Nifty: 1st half %s%%/yr, 2nd half %s%%/yr" % (
        len(daily), days[first], days[-1], days[half], nifty_on(first, half), nifty_on(half, len(days))))
    b = run_one(base, "today's rules")
    for k, vals in (("rank", list(RANKS)), ("market", list(MARKET)), ("exit", ["trail", "rotate"]),
                    ("cadence", ["fortnightly", "weekly"]), ("sector_cap", [2])):
        for v in vals:
            if v == base[k]:
                continue
            o = dict(base)
            o[k] = v
            run_one(o, "%s: %s" % (k, {"trail": "no target, trailing stop 3x ATR, up to 6 months",
                                       "rotate": "no target, sell when it drops out of the 20 strongest"}.get(v, v)))
    # the best change per idea on the FIRST half only, then all of them together
    best = dict(base)
    for k in ("rank", "market", "exit", "cadence", "sector_cap"):
        cands = [x for x in tried if all(x["opts"][kk] == base[kk] for kk in base if kk != k)]
        top = max(cands, key=lambda x: x["h1"]["cagr"])
        if top["h1"]["cagr"] > b["h1"]["cagr"]:
            best[k] = top["opts"][k]
    comb = run_one(best, "best of each idea on the 1st half, together")
    verdict = {"opts": best, "h2_cagr": comb["h2"]["cagr"], "base_h2_cagr": b["h2"]["cagr"], "nifty_h2_cagr": nifty_on(half, len(days)),
               "better": comb["h2"]["cagr"] > b["h2"]["cagr"] and comb["full"]["max_drawdown_pct"] <= b["full"]["max_drawdown_pct"] + 3}
    log("Chosen on the 1st half: %s -> 2nd half %s%%/yr vs today's rules %s%%/yr and Nifty %s%%/yr: %s" % (
        best, comb["h2"]["cagr"], b["h2"]["cagr"], verdict["nifty_h2_cagr"], "BETTER" if verdict["better"] else "not better"))
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "from": days[first], "to": days[-1],
           "split": days[half], "stocks": len(daily), "nifty_h1": nifty_on(first, half), "nifty_h2": nifty_on(half, len(days)),
           "nifty_full": nifty_on(first, len(days)), "tried": tried, "verdict": verdict}
    with open(LAB, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Saved %s in %.0f min" % (LAB, (time.time() - t0) / 60))
    return 0
