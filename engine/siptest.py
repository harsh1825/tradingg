"""Stocks in Play: the opening-range breakout on the day's most unusually active stocks, tested on the
same year of 5-minute bars as the live setups.

Each morning, the stocks whose first 5-minute candle (9:15-9:20) traded far more than their usual first
candle (relative volume against the last 14 sessions) are "in play". For the top N of them:
  green first candle -> buy above its high; red -> short below its low (a stop order, placed by 9:25,
  because the alert reaches you a minute or two after 9:20; skipped if the price already ran past the
  trigger by more than 0.3 of the risk);
  stop = k x the stock's 14-day average daily range; no target (out at 3:15) or a 2R / 3R target;
  one trade per stock, only N a day; Groww intraday charges, slippage, 5x, ₹10,000 a trade.
Compared with the same orders on random liquid stocks (no "in play" selection).

    python -m engine.run siptest
"""

import concurrent.futures
import datetime
import json
import os
import random
import time

from . import config, day as D, intraday as I, livetest as LT, market, sim

OUT = os.path.join(LT.ROOT, "data", "siptest.json")
KS = (0.1, 0.2, 0.35)
TARGETS = (None, 2.0, 3.0)
TOPS = (1, 2, 3, 5)
RV_MINS = (1.5, 2.5)
AMOUNT = config.PER_TRADE


def log(m):
    print(m, flush=True)


def daily_atr(prev_sessions):
    rngs, pc = [], None
    for bars in prev_sessions:
        h, l, c = max(b["h"] for b in bars), min(b["l"] for b in bars), bars[-1]["c"]
        rngs.append(max(h - l, abs(h - pc), abs(l - pc)) if pc else h - l)
        pc = c
    return sum(rngs[-14:]) / len(rngs[-14:])


def play(bars, side, trigger, risk, target_r):
    """Orders live from the 9:25 bar. Returns (entry, exit, R, why) or None if never filled / skipped."""
    L = side == "buy"
    if len(bars) < 4:
        return None
    o2 = bars[2]["o"]
    past = (o2 - trigger) if L else (trigger - o2)
    if past > 0.3 * risk:
        return None
    entry, k0 = None, None
    for k in range(2, len(bars)):
        b = bars[k]
        if I.clock(b["t"]).time() >= datetime.time(14, 30):
            return None                                  # not triggered by 2:30: cancelled
        if (L and b["h"] >= trigger) or (not L and b["l"] <= trigger):
            entry = max(trigger, b["o"]) if L else min(trigger, b["o"])
            k0 = k
            break
    if entry is None:
        return None
    stop = entry - risk if L else entry + risk
    tgt = (entry + target_r * risk if L else entry - target_r * risk) if target_r else None
    for k in range(k0, len(bars)):
        b = bars[k]
        if (L and b["l"] <= stop) or (not L and b["h"] >= stop):
            x, why = stop, "stop"
        elif tgt and ((L and b["h"] >= tgt) or (not L and b["l"] <= tgt)):
            x, why = tgt, "target"
        elif (I.clock(b["t"]) + datetime.timedelta(minutes=5)).time() >= datetime.time(15, 15):
            x, why = b["c"], "3:15"
        else:
            continue
        r = ((x - entry) if L else (entry - x)) / risk
        return entry, x, r, why, bars[k0]["t"], b["t"]
    return None


def stock_rows(sym, text):
    sess = D.sessions_of(text, sym)[1]
    days = sorted(d for d in sess if len(sess[d]) >= 60)
    rows = []
    for n in range(15, len(days)):
        d = days[n]
        bars = sess[d]
        prev = [sess[x] for x in days[n - 14:n]]
        b0 = bars[0]
        if I.clock(b0["t"]).time() != datetime.time(9, 15) or b0["c"] < config.MIN_PRICE:
            continue
        avg_v = sum(p[0]["v"] for p in prev) / 14
        if avg_v <= 0:
            continue
        rv = b0["v"] / avg_v
        atr = daily_atr([sess[x] for x in days[n - 15:n]])
        if b0["c"] > b0["o"]:
            side, trig = "buy", I.tick(b0["h"] + 0.05)
        elif b0["c"] < b0["o"]:
            side, trig = "sell", I.tick(b0["l"] - 0.05)
        else:
            continue
        res = {}
        for k in KS:
            risk = k * atr
            if risk <= 0:
                continue
            for tr in TARGETS:
                p = play(bars, side, trig, risk, tr)
                if not p:
                    res[(k, tr)] = None
                    continue
                e, x, r, why, et, xt = p
                m = sim.trade({"side": side, "entry": e, "outcome": {"exit": x}}, AMOUNT)
                res[(k, tr)] = None if not m else {"net": m["net"], "ch": m["charges"]["total"], "R": round(r, 2), "why": why,
                                                   "t": et, "x": xt}
        rows.append({"d": d.isoformat(), "s": sym, "rv": round(rv, 2), "side": side, "res": res})
    return rows


def run(a):
    t0 = time.time()
    if a.offline:
        import gzip
        with gzip.open(a.offline, "rt", encoding="utf-8") as fh:
            off = json.load(fh)
        syms = [s for s in off if not s.startswith("^")]
        get = lambda s: off[s]  # noqa: E731
    else:
        market.universe(log)
        syms = LT.liquid(a.limit or config.LIVE_STOCKS)
        market.PACE["gap"] = 0.95
        span = "%dd" % int(config.RESEARCH_DAYS * 1.5 + 10)
        get = lambda s: LT.year_text(s, span)  # noqa: E731
    rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(get, s): s for s in syms}
        for n, fu in enumerate(concurrent.futures.as_completed(futs), 1):
            s = futs[fu]
            try:
                text = fu.result()
                if text:
                    rows += stock_rows(s, text)
            except Exception as e:  # noqa: BLE001
                log("  %s failed: %s" % (s, e))
            if n % 40 == 0:
                log("  %d/%d stocks, %.0f min" % (n, len(syms), (time.time() - t0) / 60))
    days = sorted({r["d"] for r in rows})[-config.RESEARCH_DAYS:]
    keep = set(days)
    by_day = {}
    for r in rows:
        if r["d"] in keep:
            by_day.setdefault(r["d"], []).append(r)
    rnd = random.Random(5)
    grid = []
    for k in KS:
        for tr in TARGETS:
            for top in TOPS:
                for rvm in RV_MINS:
                    trades, rtr = [], []
                    for d, rs in by_day.items():
                        inplay = sorted([r for r in rs if r["rv"] >= rvm], key=lambda r: -r["rv"])[:top]
                        for r in inplay:
                            x = r["res"].get((k, tr))
                            if x:
                                trades.append(dict(x, d=d, s=r["s"]))
                        for r in rnd.sample(rs, min(len(inplay), len(rs))):          # same count, random stocks
                            x = r["res"].get((k, tr))
                            if x:
                                rtr.append(dict(x, d=d, s=r["s"]))
                    st, rs_ = LT.stats(trades, days), LT.stats(rtr, days)
                    ok = LT.passes(st, rs_["net"]) if st["trades"] else False
                    grid.append({"k_atr": k, "target_r": tr, "top": top, "rv_min": rvm, "stats": st,
                                 "random": {kk: rs_[kk] for kk in ("net", "trades", "win_rate", "profit_factor")}, "passed": ok})
    grid.sort(key=lambda g: -g["stats"]["net"])
    for g in grid[:12]:
        s = g["stats"]
        log("stop %.2f ATR, target %s, top %d, RV>=%.1f: net %+7d  trades %4d  win %s%%  PF %s  halves %+d/%+d  charges %d | random %+d%s" % (
            g["k_atr"], g["target_r"] or "3:15", g["top"], g["rv_min"], s["net"], s["trades"], s["win_rate"], s["profit_factor"],
            s["first_half"], s["second_half"], s["charges"], g["random"]["net"], "  PASSED" if g["passed"] else ""))
    passed = [g for g in grid if g["passed"] and g["top"] <= 2]
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "from": days[0] if days else None,
           "to": days[-1] if days else None, "days": len(days), "stocks": len(syms), "amount_per_trade": AMOUNT,
           "grid": [dict(g, stats={kk: v for kk, v in g["stats"].items() if kk != "curve"}) for g in grid],
           "best": grid[0] if grid else None, "chosen": passed[0] if passed else None,
           "note": ("Chosen from %d settings, so expect live results to be somewhat worse." % len(grid)) if passed else
                   "No setting with 1-2 trades a day made money in both halves of the year after charges and beat random stocks."}
    with open(OUT, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Chosen: %s. Saved %s in %.0f min" % (doc["chosen"] and {k: doc["chosen"][k] for k in ("k_atr", "target_r", "top", "rv_min")},
                                              OUT, (time.time() - t0) / 60))
    return 0
