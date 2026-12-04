"""The market board's idea, tested: trade the top of an OrderBlock-style strength board.

Strength = today's one-directional move from the open / the stock's average daily range (last 35 sessions),
counted only when one side of the open is more than twice the other (else 0). At a fixed time (9:45, 10:15
or 11:00) take the N stocks with the strongest score (buy the strongest up, short the strongest down),
enter at the next 5-minute open, stop k x the 14-day average daily range away, out at 3:15 or at 2R.
Groww charges, slippage, 5x, ₹10,000 a trade; compared with random stocks and sides.

    python -m engine.run boardtest
"""

import concurrent.futures
import datetime
import json
import os
import random
import time

from . import config, day as D, intraday as I, livetest as LT, market, sim
from .siptest import daily_atr

OUT = os.path.join(LT.ROOT, "data", "boardtest.json")
TIMES = (datetime.time(9, 45), datetime.time(10, 15), datetime.time(11, 0))
KS = (0.25, 0.35, 0.5)
TARGETS = (None, 2.0)
TOPS = (1, 2, 3)
AMOUNT = config.PER_TRADE


def log(m):
    print(m, flush=True)


def walk(bars, j, side, risk, target_r):
    L = side == "buy"
    e = bars[j]["o"]
    stop = e - risk if L else e + risk
    tgt = (e + target_r * risk if L else e - target_r * risk) if target_r else None
    for k in range(j, len(bars)):
        b = bars[k]
        if (L and b["l"] <= stop) or (not L and b["h"] >= stop):
            return e, stop, "stop"
        if tgt and ((L and b["h"] >= tgt) or (not L and b["l"] <= tgt)):
            return e, tgt, "target"
        if (I.clock(b["t"]) + datetime.timedelta(minutes=5)).time() >= datetime.time(15, 15):
            return e, b["c"], "3:15"
    return None


def money(side, e, x):
    m = sim.trade({"side": side, "entry": e, "outcome": {"exit": x}}, AMOUNT)
    return {"net": m["net"], "ch": m["charges"]["total"]} if m else None


def stock_rows(sym, text, rnd):
    sess = D.sessions_of(text, sym)[1]
    days = sorted(d for d in sess if len(sess[d]) >= 60)
    rows = []
    for n in range(35, len(days)):
        d = days[n]
        bars = sess[d]
        if I.clock(bars[0]["t"]).time() != datetime.time(9, 15) or bars[0]["c"] < config.MIN_PRICE:
            continue
        avg_rng = sum(max(b["h"] for b in sess[x]) - min(b["l"] for b in sess[x]) for x in days[n - 35:n]) / 35
        atr = daily_atr([sess[x] for x in days[n - 15:n]])
        o = bars[0]["o"]
        for T in TIMES:
            idx = next((i for i, b in enumerate(bars) if (I.clock(b["t"]) + datetime.timedelta(minutes=5)).time() >= T), None)
            if idx is None or idx + 1 >= len(bars):
                continue
            h, l, c = max(b["h"] for b in bars[:idx + 1]), min(b["l"] for b in bars[:idx + 1]), bars[idx]["c"]
            up, dn = h - o, o - l
            sc = (c - o) / avg_rng if (up > 2 * dn or dn > 2 * up) and avg_rng > 0 else 0.0
            res, rres = {}, {}
            rside = rnd.choice(["buy", "sell"])
            for k in KS:
                for tr in TARGETS:
                    if sc:
                        side = "buy" if sc > 0 else "sell"
                        w = walk(bars, idx + 1, side, k * atr, tr)
                        res[(k, tr)] = money(side, w[0], w[1]) if w else None
                    w = walk(bars, idx + 1, rside, k * atr, tr)
                    rres[(k, tr)] = money(rside, w[0], w[1]) if w else None
            rows.append({"d": d.isoformat(), "s": sym, "T": T.strftime("%H:%M"), "score": sc, "res": res, "rres": rres})
    return rows


def run(a):
    t0 = time.time()
    rnd = random.Random(9)
    if a.offline:
        import gzip
        with gzip.open(a.offline, "rt", encoding="utf-8") as fh:
            off = json.load(fh)
        syms = [s for s in off if not s.startswith("^")]
        get = lambda s: off[s]  # noqa: E731
    else:
        market.universe(log)
        syms = LT.liquid(a.limit or 200)
        market.PACE["gap"] = 0.95
        span = "%dd" % int(config.RESEARCH_DAYS * 1.5 + 10)
        get = lambda s: LT.year_text(s, span)  # noqa: E731
    rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(get, s): s for s in syms}
        for n, fu in enumerate(concurrent.futures.as_completed(futs), 1):
            try:
                text = fu.result()
                if text:
                    rows += stock_rows(futs[fu], text, rnd)
            except Exception as e:  # noqa: BLE001
                log("  %s failed: %s" % (futs[fu], e))
            if n % 40 == 0:
                log("  %d/%d stocks, %.0f min" % (n, len(syms), (time.time() - t0) / 60))
    days = sorted({r["d"] for r in rows})[-config.RESEARCH_DAYS:]
    keep = set(days)
    by = {}
    for r in rows:
        if r["d"] in keep:
            by.setdefault((r["d"], r["T"]), []).append(r)
    grid = []
    for T in TIMES:
        Ts = T.strftime("%H:%M")
        for k in KS:
            for tr in TARGETS:
                for top in TOPS:
                    trades, rtr = [], []
                    for d in days:
                        rs = by.get((d, Ts), [])
                        pick = sorted([r for r in rs if r["score"]], key=lambda r: -abs(r["score"]))[:top]
                        for r in pick:
                            x = r["res"].get((k, tr))
                            if x:
                                trades.append(dict(x, d=d, s=r["s"]))
                        for r in rnd.sample(rs, min(len(pick), len(rs))):
                            x = r["rres"].get((k, tr))
                            if x:
                                rtr.append(dict(x, d=d, s=r["s"]))
                    st, rs_ = LT.stats(trades, days), LT.stats(rtr, days)
                    grid.append({"time": Ts, "k_atr": k, "target_r": tr, "top": top, "stats": {kk: v for kk, v in st.items() if kk != "curve"},
                                 "random": {kk: rs_[kk] for kk in ("net", "trades", "win_rate", "profit_factor")},
                                 "passed": bool(st["trades"]) and LT.passes(st, rs_["net"])})
    grid.sort(key=lambda g: -g["stats"]["net"])
    for g in grid[:12]:
        s = g["stats"]
        log("%s stop %.2f ATR, %s, top %d: net %+7d trades %4d win %s%% PF %s halves %+d/%+d charges %d | random %+d%s" % (
            g["time"], g["k_atr"], g["target_r"] or "3:15", g["top"], s["net"], s["trades"], s["win_rate"], s["profit_factor"],
            s["first_half"], s["second_half"], s["charges"], g["random"]["net"], "  PASSED" if g["passed"] else ""))
    passed = [g for g in grid if g["passed"] and g["top"] <= 2]
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "from": days[0] if days else None,
           "to": days[-1] if days else None, "days": len(days), "stocks": len(syms), "amount_per_trade": AMOUNT,
           "grid": grid, "best": grid[0] if grid else None, "chosen": passed[0] if passed else None,
           "positive": sum(1 for g in grid if g["stats"]["net"] > 0), "tried": len(grid),
           "note": ("Chosen from %d settings, so expect live results to be somewhat worse." % len(grid)) if passed else
                   "No setting with 1-2 trades a day made money in both halves of the year after charges and beat random entries."}
    with open(OUT, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("%d of %d settings made money. Chosen: %s. Saved in %.0f min" % (doc["positive"], len(grid), doc["chosen"] and {
        k: doc["chosen"][k] for k in ("time", "k_atr", "target_r", "top")}, (time.time() - t0) / 60))
    return 0
