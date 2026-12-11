"""Order-block strategy, fully automatic, on 1-, 2- and 5-minute candles over a year.

The way order-block traders use it:
  1. a strong push: the last 3 candles moved at least K x the usual candle range and closed beyond the
     highest high (lowest low) of the 10 candles before them - a break of structure;
  2. the order block: the last opposite candle (red before a push up, green before a push down) in the 5
     candles before the push; its high-low range is the zone;
  3. entry: a limit order at the zone's near edge, filled when price comes back into the zone within 30
     candles (never after 2:30 PM); not taken if the zone is so tight (under 0.1%) or wide (over 1.5%) that
     charges or risk swamp it;
  4. stop just beyond the zone (+0.1 x the usual candle range); target R x the risk, else out at 3:15.
  Optional check: only with VWAP (buys above the session VWAP, shorts below).
Like a person following it: one trade at a time per stock, the first 3 trades of the day across the 200
most-traded stocks. Rs 10,000 a trade, Groww charges and slippage. If the stop and the fill are in the same
candle, the stop is assumed hit (the cautious reading of a candle).

Versions are picked on the FIRST half of the year and judged on the SECOND half they never saw.

    python -m engine.run obtest
"""

import concurrent.futures
import datetime
import gzip
import itertools
import json
import os
import time

from . import config, day as D, intraday as I, livetest as LT, market
from .signaltest import money

OUT = os.path.join(LT.ROOT, "data", "obtest.json")
YEAR1 = os.path.join(LT.ROOT, ".cache", "year1m")
PER_DAYS = [3, 5, 10]          # trades a day: the year test shows which makes the most money
PUSH, LOOKBACK, OB_BACK, WAIT = 3, 10, 5, 30
LAST_ENTRY, FLAT = datetime.time(14, 30), datetime.time(15, 15)
GRID = {"tf": [1, 2, 5], "k": [1.5, 2.5], "r": [1.5, 2.0, 3.0], "vwap": [False, True]}


def log(m):
    print(m, flush=True)


# ---------------------------------------------------------------- data
def fetch_1m(sym, days):
    """A year of 1-minute candles (Upstox public candles, one month a request), cached for 5 days."""
    os.makedirs(YEAR1, exist_ok=True)
    path = os.path.join(YEAR1, sym + ".json.gz")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 5 * 86400:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    import urllib.parse
    key = market.INDEX_KEYS.get(sym) or ("NSE_EQ|" + market.ISIN[sym] if market.ISIN.get(sym) else None)
    if not key:
        return None
    k = urllib.parse.quote(key, safe="")
    today = (datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)).date()
    end, start, candles = today, today - datetime.timedelta(days=days + 4), []
    while end > start:
        s = max(start, end - datetime.timedelta(days=28))
        got, err = market._upstox_get("/%s/minutes/1/%s/%s" % (k, end, s))
        if got is None:
            return None
        candles += got
        end = s - datetime.timedelta(days=1)
    if not candles:
        return None
    text = market.to_chart(sym, candles, "1m")
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write(text)
    return text


def sessions_1m(text, sym):
    ch = D.entry.parse_chart(text, sym)
    out = {}
    for b in ch["bars"]:
        if b["t"] % 60:
            continue
        loc = D.ist(b["t"])
        if datetime.time(9, 15) <= loc.time() < datetime.time(15, 30):
            out.setdefault(loc.date(), {})[b["t"]] = b
    return {d: [v[t] for t in sorted(v)] for d, v in out.items()}


def group(bars, n):
    out = []
    for i in range(0, len(bars) - n + 1, n):
        g = bars[i:i + n]
        out.append({"t": g[0]["t"], "o": g[0]["o"], "h": max(b["h"] for b in g), "l": min(b["l"] for b in g),
                    "c": g[-1]["c"], "v": sum(b["v"] for b in g)})
    return out


# ---------------------------------------------------------------- the strategy on one day of one stock
def day_trades(bars, tf, k, r, use_vwap):
    """Trades for one session: [(entry_ts, side, entry, exit, reason)]."""
    n = len(bars)
    if n < 40:
        return []
    rng = [b["h"] - b["l"] for b in bars]
    cv = cvol = 0.0
    vw = []
    for b in bars:
        cv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        cvol += b["v"]
        vw.append(cv / cvol if cvol else b["c"])
    zones = []                       # [created_i, side, lo, hi, stop_unit]
    out, busy_until = [], -1
    for i in range(LOOKBACK + PUSH + 20, n):
        b = bars[i]
        tclose = I.clock(b["t"] + tf * 60).time()
        # 1) try to fill an open zone on this candle (only when no trade is running)
        if i > busy_until and tclose <= LAST_ENTRY and zones:
            for z in list(zones):
                ci, side, lo, hi, unit = z
                if i - ci > WAIT:
                    zones.remove(z)
                    continue
                if i == ci:
                    continue
                touch = b["l"] <= hi if side == "buy" else b["h"] >= lo
                if not touch:
                    continue
                zones.remove(z)
                if use_vwap and ((side == "buy" and b["o"] < vw[i - 1]) or (side == "sell" and b["o"] > vw[i - 1])):
                    continue
                e = min(b["o"], hi) if side == "buy" else max(b["o"], lo)
                stop = lo - 0.1 * unit if side == "buy" else hi + 0.1 * unit
                risk = (e - stop) if side == "buy" else (stop - e)
                if risk <= 0 or risk < 0.001 * e or risk > 0.015 * e:
                    continue
                tgt = e + r * risk if side == "buy" else e - r * risk
                x = why = None
                j = i
                while j < n:
                    bj = bars[j]
                    if (bj["l"] <= stop) if side == "buy" else (bj["h"] >= stop):
                        x, why = stop, "stop"
                        break
                    if j > i and ((bj["h"] >= tgt) if side == "buy" else (bj["l"] <= tgt)):
                        x, why = tgt, "target"
                        break
                    if I.clock(bj["t"] + tf * 60).time() >= FLAT or j == n - 1:
                        x, why = bj["c"], "3:15"
                        break
                    j += 1
                out.append((bars[i]["t"], side, e, x, why))
                busy_until = j
                zones.clear()
                break
        # 2) a new push ending on this candle?
        if tclose > LAST_ENTRY:
            continue
        unit = sum(rng[i - PUSH - 20:i - PUSH]) / 20
        if unit <= 0:
            continue
        start = i - PUSH + 1
        move = b["c"] - bars[start]["o"]
        if abs(move) < k * unit:
            continue
        prior = bars[start - LOOKBACK:start]
        if move > 0 and b["c"] > max(x["h"] for x in prior):
            side = "buy"
        elif move < 0 and b["c"] < min(x["l"] for x in prior):
            side = "sell"
        else:
            continue
        for q in range(start - 1, start - 1 - OB_BACK, -1):
            ob = bars[q]
            if (side == "buy" and ob["c"] < ob["o"]) or (side == "sell" and ob["c"] > ob["o"]):
                zones.append([i, side, ob["l"], ob["h"], unit])
                break
    return out


def stock_rows(sym, sess_1m, sess_5m):
    """{config key: {day: [trades]}} for one stock."""
    res = {}
    for tf in GRID["tf"]:
        src = sess_5m if tf == 5 else sess_1m
        if not src:
            continue
        for d, bars in src.items():
            if bars[0]["c"] < config.MIN_PRICE:
                continue
            tb = bars if tf in (1, 5) else group(bars, 2)
            for kk in GRID["k"]:
                for rr in GRID["r"]:
                    for vw in GRID["vwap"]:
                        tr = day_trades(tb, tf, kk, rr, vw)
                        if tr:
                            res.setdefault((tf, kk, rr, vw), {})[d.isoformat()] = [
                                dict(money(sd, e, x) or {"net": 0, "ch": 0}, t=t, s=sym, side=sd, why=w, d=d.isoformat()) for t, sd, e, x, w in tr]
    return res


def work(arg):
    sym, t1, t5 = arg
    s1 = sessions_1m(t1, sym) if t1 else {}
    s5 = D.sessions_of(t5, sym)[1] if t5 else {}
    return stock_rows(sym, s1, s5)


def run(a):
    t0 = time.time()
    span = int(config.RESEARCH_DAYS * 1.5 + 10)
    market.universe(log)
    syms = LT.liquid(a.limit or 200)
    market.PACE["gap"] = 0.95
    texts = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        f1 = {ex.submit(fetch_1m, s, span): s for s in syms}
        for n, fu in enumerate(concurrent.futures.as_completed(f1), 1):
            texts.setdefault(f1[fu], [None, None])[0] = fu.result()
            if n % 25 == 0:
                log("  1-minute candles: %d/%d stocks, %.0f min" % (n, len(syms), (time.time() - t0) / 60))
    for s in syms:
        texts.setdefault(s, [None, None])[1] = LT.year_text(s, "%dd" % span)
    log("Candles ready in %.0f min; running %d versions" % ((time.time() - t0) / 60, len(list(itertools.product(*GRID.values())))))
    allres = {}
    import multiprocessing
    with multiprocessing.Pool(2) as pool:
        for n, res in enumerate(pool.imap_unordered(work, [(s, texts[s][0], texts[s][1]) for s in syms]), 1):
            for key, byd in res.items():
                tgt = allres.setdefault(key, {})
                for d, tr in byd.items():
                    tgt.setdefault(d, []).extend(tr)
            if n % 25 == 0:
                log("  %d/%d stocks done, %.0f min" % (n, len(syms), (time.time() - t0) / 60))
    days = sorted({d for byd in allres.values() for d in byd})[-config.RESEARCH_DAYS:]
    half = len(days) // 2
    d1, d2 = days[:half], days[half:]

    def stats(key, ds, per_day):
        tr = []
        for d in ds:
            tr += sorted(allres.get(key, {}).get(d, []), key=lambda x: x["t"])[:per_day]
        st = LT.stats(tr, ds)
        st.pop("curve", None)
        return st

    rows = []
    for key in itertools.product(*GRID.values()):
        for pd in PER_DAYS:
            rows.append({"tf": key[0], "k": key[1], "r": key[2], "vwap": key[3], "per_day": pd,
                         "full": stats(key, days, pd), "h1": stats(key, d1, pd), "h2": stats(key, d2, pd)})
    rows.sort(key=lambda x: -x["h1"]["net"])
    best = rows[0]
    verdict = {"chosen_on_first_half": {k: best[k] for k in ("tf", "k", "r", "vwap", "per_day")}, "h1": best["h1"]["net"], "h2": best["h2"]["net"],
               "full": best["full"]["net"], "passes": best["h2"]["net"] > 0 and best["full"]["net"] > 0 and (best["full"]["profit_factor"] or 0) >= 1.1}
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "from": days[0] if days else None,
           "to": days[-1] if days else None, "days": len(days), "stocks": len(syms), "per_days": PER_DAYS,
           "first_half": [d1[0], d1[-1]] if d1 else None, "second_half": [d2[0], d2[-1]] if d2 else None,
           "versions": rows, "verdict": verdict}
    log("\nOrder blocks, Rs %d a trade, after charges (%s to %s):" % (config.PER_TRADE, doc["from"], doc["to"]))
    for x in sorted(rows, key=lambda x: -x["full"]["net"]):
        log("  %dm push %.1fx target %.1fR %-5s %2d/day full %+8d (%4d trades, win %s%%, PF %s, worst dip %s) | 1st %+7d 2nd %+7d" % (
            x["tf"], x["k"], x["r"], "VWAP" if x["vwap"] else "", x["per_day"], x["full"]["net"], x["full"]["trades"], x["full"]["win_rate"],
            x["full"]["profit_factor"], x["full"]["max_drawdown"], x["h1"]["net"], x["h2"]["net"]))
    log("Chosen on the 1st half: %s -> 2nd half (unseen) %+d: %s" % (verdict["chosen_on_first_half"], verdict["h2"],
                                                                   "PASSES" if verdict["passes"] else "FAILS"))
    with open(OUT, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Saved %s in %.0f min" % (OUT, (time.time() - t0) / 60))
    return 0
