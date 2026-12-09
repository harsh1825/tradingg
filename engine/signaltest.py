"""Do the order-flow / strength signals add money to the tested methods? A year of 5-minute bars.

Methods (the two that passed their own year tests):
  board1 / board2 - at 9:45, the 1 (or 2) strongest stocks on the strength board; stop 0.35 x ATR, out at 3:15
  sip2            - Stocks in Play: the 2 stocks with the most unusual first-candle volume (>= 2.5x),
                    stop order at the first candle's high / low from 9:25; stop 0.35 x ATR, out at 3:15
Every filter in engine/signals.FILTERS is applied before choosing: "the strongest stock that ALSO passes X".
Honesty check: filters are picked on the FIRST half of the year only, then judged on the SECOND half they
never saw. Groww charges, slippage, 5x, Rs 10,000 a trade.

    python -m engine.run signaltest
"""

import concurrent.futures
import datetime
import itertools
import json
import os
import time

from . import config, day as D, intraday as I, livetest as LT, market, sim
from . import signals as G
from .boardtest import walk
from .siptest import daily_atr, play

OUT = os.path.join(LT.ROOT, "data", "signaltest.json")          # the 200 most-traded stocks (what the live picks use)
OUT_WIDE = os.path.join(LT.ROOT, "data", "signaltest_500.json")  # the wider list, the robustness check
AMOUNT = config.PER_TRADE
K = 0.35
T_BOARD = datetime.time(9, 45)


def log(m):
    print(m, flush=True)


def money(side, e, x):
    m = sim.trade({"side": side, "entry": e, "outcome": {"exit": x}}, AMOUNT)
    return {"net": m["net"], "ch": m["charges"]["total"]} if m else None


def sector_map():
    import csv
    out = {}
    try:
        with open(os.path.join(LT.ROOT, "data", "universe.csv")) as fh:
            for r in csv.DictReader(fh):
                out[r["Symbol"] + ".NS"] = r.get("Industry") or "Other"
    except OSError:
        pass
    return out


def stock_rows(sym, text, nifty):
    sess = D.sessions_of(text, sym)[1]
    days = sorted(d for d in sess if len(sess[d]) >= 60)
    rows = []
    dl = [G.daily_of(sess[x]) for x in days]
    for n in range(35, len(days)):
        d = days[n]
        bars = sess[d]
        if I.clock(bars[0]["t"]).time() != datetime.time(9, 15) or bars[0]["c"] < config.MIN_PRICE:
            continue
        prevs = [sess[x] for x in days[n - 15:n]]
        atr = daily_atr(prevs)
        if atr <= 0:
            continue
        avg_rng = sum(max(b["h"] for b in sess[x]) - min(b["l"] for b in sess[x]) for x in days[n - 35:n]) / 35
        pc = prevs[-1][-1]["c"]
        nb = nifty.get(d) or []
        npc = nifty.get(("pc", d))
        dly = dl[max(0, n - 80):n]
        ndl = nifty.get(("daily", d))
        row = {"d": d.isoformat(), "s": sym}
        if len(dly) >= 6:
            r5 = (pc / dly[-5]["c"] - 1) * 100
            if ndl and len(ndl) >= 6:
                r5 -= (ndl[-1]["c"] / ndl[-5]["c"] - 1) * 100
            row["rs5"] = round(r5, 2)                     # up to yesterday's close: for the sector's 5-day strength
        # --- the strength board at 9:45
        idx = next((i for i, b in enumerate(bars) if (I.clock(b["t"]) + datetime.timedelta(minutes=5)).time() >= T_BOARD), None)
        if idx is not None and idx + 1 < len(bars):
            o = bars[0]["o"]
            h, l, c = max(b["h"] for b in bars[:idx + 1]), min(b["l"] for b in bars[:idx + 1]), bars[idx]["c"]
            up, dn = h - o, o - l
            sc = (c - o) / avg_rng if (up > 2 * dn or dn > 2 * up) and avg_rng > 0 else 0.0
            row["p45"] = (round((c / o - 1) * 100, 3), round((c / pc - 1) * 100, 3))
            if sc:
                side = "buy" if sc > 0 else "sell"
                w = walk(bars, idx + 1, side, K * atr, None)
                if w:
                    nt = [b for b in nb if b["t"] <= bars[idx]["t"]]
                    row["board"] = {"score": round(sc, 3), "side": side, "res": money(side, w[0], w[1]),
                                    "x": G.snapshot(bars[:idx + 1], prevs, atr, side, nt or None, npc, None, dly, ndl)}
        # --- Stocks in Play, decided at 9:25 from the first two candles
        b0 = bars[0]
        row["p25"] = (round((bars[1]["c"] / b0["o"] - 1) * 100, 3), round((bars[1]["c"] / pc - 1) * 100, 3))
        prev14 = prevs[-14:]
        avg_v = sum(p[0]["v"] for p in prev14) / len(prev14)
        if avg_v > 0 and b0["c"] != b0["o"]:
            rv = b0["v"] / avg_v
            if rv >= 2.5:
                side = "buy" if b0["c"] > b0["o"] else "sell"
                trig = I.tick(b0["h"] + 0.05) if side == "buy" else I.tick(b0["l"] - 0.05)
                p = play(bars, side, trig, K * atr, None)
                if p:
                    nt = [b for b in nb if b["t"] <= bars[1]["t"]]
                    row["sip"] = {"rv": round(rv, 2), "side": side, "res": money(side, p[0], p[1]),
                                  "x": G.snapshot(bars[:2], prevs, atr, side, nt or None, npc, None, dly, ndl)}
        rows.append(row)
    return rows


def contexts(rows, sectors, nifty, vix):
    """Market context per day at 9:25 and 9:45: breadth, sector averages and ranks, Nifty strength, VIX."""
    out = {}
    by = {}
    for r in rows:
        by.setdefault(r["d"], []).append(r)
    for d, rs in by.items():
        dd = datetime.date.fromisoformat(d)
        for key, tag in (("p45", "45"), ("p25", "25")):
            vals = [(sectors.get(r["s"], "Other"), r[key]) for r in rs if key in r]
            if not vals:
                continue
            breadth = sum(1 for _, p in vals if p[1] > 0) / len(vals)
            sec = {}
            for s_, p in vals:
                sec.setdefault(s_, []).append(p[0])
            avg = {s_: sum(v) / len(v) for s_, v in sec.items() if len(v) >= 2}
            up = sorted(avg, key=lambda s_: -avg[s_])
            r5 = {}
            for r in rs:
                if "rs5" in r:
                    r5.setdefault(sectors.get(r["s"], "Other"), []).append(r["rs5"])
            out[(d, tag)] = {"sector_rs5": {s_: sum(v) / len(v) for s_, v in r5.items()}, "breadth": breadth, "sector_avg": avg, "rank_buy": {s_: i + 1 for i, s_ in enumerate(up)},
                             "rank_sell": {s_: i + 1 for i, s_ in enumerate(reversed(up))},
                             "n_strength": nifty.get(("str" + tag, dd), 0.0), "vix": vix.get(dd)}
    return out


def ctx_for(r, kind, side, C, sectors):
    c = C.get((r["d"], "45" if kind == "board" else "25")) or {}
    sec = sectors.get(r["s"], "Other")
    return {"sector_rs5": (c.get("sector_rs5") or {}).get(sec, 0.0), "sector_pct": (c.get("sector_avg") or {}).get(sec, 0.0),
            "sector_rank": (c.get("rank_buy" if side == "buy" else "rank_sell") or {}).get(sec),
            "breadth": c.get("breadth", 0.5), "n_strength": c.get("n_strength", 0.0), "vix": c.get("vix")}


METHODS = {"board1": ("board", 1), "board2": ("board", 2), "board3": ("board", 3), "sip1": ("sip", 1), "sip2": ("sip", 2), "sip3": ("sip", 3)}
FAMILY = {"board2": "board1", "board3": "board1", "sip1": "sip2", "sip3": "sip2"}


def pick(rows_day, method, fset, C, sectors):
    kind, top = METHODS[method]
    cands = [r for r in rows_day if kind in r and r[kind]["res"]]
    keyf = (lambda r: -abs(r["board"]["score"])) if kind == "board" else (lambda r: -r["sip"]["rv"])
    out = []
    for r in sorted(cands, key=keyf):
        k = r[kind]
        cx = ctx_for(r, kind, k["side"], C, sectors)
        if all(G.FILTERS[f](k["x"], k["side"], cx) for f in fset):
            out.append(dict(k["res"], d=r["d"], s=r["s"], side=k["side"]))
            if len(out) >= top:
                break
    return out


def evaluate(by_day, days, method, fset, C, sectors):
    trades = []
    for d in days:
        trades += pick(by_day.get(d, []), method, fset, C, sectors)
    st = LT.stats(trades, days)
    return {k: v for k, v in st.items() if k != "curve"}


def run(a):
    t0 = time.time()
    span = "%dd" % int(config.RESEARCH_DAYS * 1.5 + 10)
    if a.offline:
        import gzip
        with gzip.open(a.offline, "rt", encoding="utf-8") as fh:
            off = json.load(fh)
        syms = [s for s in off if not s.startswith("^")]
        get = lambda s: off.get(s)  # noqa: E731
        vix_text = off.get(config.VIX)
    else:
        market.universe(log)
        syms = LT.liquid(a.limit or 200)
        market.PACE["gap"] = 0.95
        get = lambda s: LT.year_text(s, span)  # noqa: E731
        vix_text = market.fetch_upstox(config.VIX, "%dd" % (int(config.RESEARCH_DAYS * 1.5) + 60), "1d")[0]
    # Nifty: 5-minute bars per day, yesterday's close, and its one-sided strength at 9:25 / 9:45
    nifty = {}
    ntext = get(config.NIFTY)
    if ntext:
        ns = D.sessions_of(ntext, config.NIFTY)[1]
        nd = sorted(ns)
        ndaily = [G.daily_of(ns[x]) for x in nd]
        for i, d in enumerate(nd):
            nifty[d] = ns[d]
            nifty[("daily", d)] = ndaily[max(0, i - 80):i]
            if i:
                nifty[("pc", d)] = ns[nd[i - 1]][-1]["c"]
            if i >= 35:
                ar = sum(max(b["h"] for b in ns[x]) - min(b["l"] for b in ns[x]) for x in nd[i - 35:i]) / 35
                o = ns[d][0]["o"]
                for tag, nb in (("str45", 6), ("str25", 2)):
                    part = ns[d][:nb]
                    if len(part) == nb and ar > 0:
                        h, l, c = max(b["h"] for b in part), min(b["l"] for b in part), part[-1]["c"]
                        nifty[(tag, d)] = (c - o) / ar if (h - o > 2 * (o - l) or o - l > 2 * (h - o)) else 0.0
    log("Nifty: %d days" % len([k for k in nifty if not isinstance(k, tuple)]))
    vix = {}
    if vix_text:
        from .run import daily_sessions
        vs = daily_sessions(vix_text)
        vd = sorted(vs)
        for i in range(1, len(vd)):
            vix[vd[i]] = vs[vd[i - 1]][0]["c"]            # yesterday's close: known before the open
    log("India VIX: %d days" % len(vix))
    sectors = sector_map()
    rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(get, s): s for s in syms}
        for n, fu in enumerate(concurrent.futures.as_completed(futs), 1):
            s = futs[fu]
            try:
                text = fu.result()
                if text:
                    rows += stock_rows(s, text, nifty)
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
    C = contexts([r for r in rows if r["d"] in keep], sectors, nifty, vix)
    half = len(days) // 2
    d1, d2 = days[:half], days[half:]
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "from": days[0] if days else None,
           "to": days[-1] if days else None, "days": len(days), "stocks": len(syms), "amount_per_trade": AMOUNT,
           "first_half": [d1[0], d1[-1]] if d1 else None, "second_half": [d2[0], d2[-1]] if d2 else None, "methods": {}}
    names = list(G.FILTERS)
    for m in METHODS:
        base = evaluate(by_day, days, m, [], C, sectors)
        b1, b2 = evaluate(by_day, d1, m, [], C, sectors), evaluate(by_day, d2, m, [], C, sectors)
        singles = []
        for f in names:
            full = evaluate(by_day, days, m, [f], C, sectors)
            h1, h2 = evaluate(by_day, d1, m, [f], C, sectors), evaluate(by_day, d2, m, [f], C, sectors)
            singles.append({"filters": [f], "full": full, "h1": h1, "h2": h2})
        # choose on the first half only: better net than the plain method, keeping at least 40% of its trades
        ok = [x for x in singles if x["h1"]["net"] > b1["net"] and x["h1"]["trades"] >= 0.4 * max(1, b1["trades"])]
        ok.sort(key=lambda x: -x["h1"]["net"])
        top = [x["filters"][0] for x in ok[:5]]
        combos = []
        for r_ in (2, 3):
            for fs in itertools.combinations(top, r_):
                h1 = evaluate(by_day, d1, m, list(fs), C, sectors)
                if h1["trades"] >= 0.4 * max(1, b1["trades"]):
                    combos.append({"filters": list(fs), "h1": h1})
        combos.sort(key=lambda x: -x["h1"]["net"])
        for x in combos[:6]:
            x["h2"] = evaluate(by_day, d2, m, x["filters"], C, sectors)
            x["full"] = evaluate(by_day, days, m, x["filters"], C, sectors)
        cands = ok[:3] + combos[:3]
        best = max(cands, key=lambda x: x["h1"]["net"]) if cands else None
        verdict = None
        if best:
            gain2 = best["h2"]["net"] - b2["net"]
            verdict = {"filters": best["filters"], "h1_gain": round(best["h1"]["net"] - b1["net"]), "h2_gain": round(gain2),
                       "kept": gain2 > 0 and best["h2"]["net"] > 0 and (best["full"]["profit_factor"] or 0) >= 1.1,
                       "full": best["full"], "h2": best["h2"]}
        doc["methods"][m] = {"base": base, "base_h1": b1, "base_h2": b2,
                             "singles": sorted(singles, key=lambda x: -x["full"]["net"]),
                             "combos": combos[:6], "chosen_on_first_half": verdict}
        log("\n== %s: plain %+d (%d trades, win %s%%, PF %s) | 1st half %+d, 2nd half %+d" % (
            m, base["net"], base["trades"], base["win_rate"], base["profit_factor"], b1["net"], b2["net"]))
        for x in doc["methods"][m]["singles"][:10]:
            log("  %-44s full %+7d (%3d tr, win %s%%, PF %s)  1st %+6d  2nd %+6d" % (
                x["filters"][0][:44], x["full"]["net"], x["full"]["trades"], x["full"]["win_rate"], x["full"]["profit_factor"],
                x["h1"]["net"], x["h2"]["net"]))
        if verdict:
            log("  chosen on 1st half: %s -> 1st half %+d vs plain, 2nd half (unseen) %+d vs plain: %s" % (
                " + ".join(verdict["filters"]), verdict["h1_gain"], verdict["h2_gain"], "KEPT" if verdict["kept"] else "not kept"))
    # the filters kept for the live methods (1 Board pick, 2 Stocks in Play), tried on 1-3 picks a day
    doc["same_filters"] = {}
    for m, fam in FAMILY.items():
        v = (doc["methods"].get(fam) or {}).get("chosen_on_first_half") or {}
        if v.get("filters"):
            full = evaluate(by_day, days, m, v["filters"], C, sectors)
            doc["same_filters"][m] = {"filters": v["filters"], "full": full, "h2": evaluate(by_day, d2, m, v["filters"], C, sectors)}
            log("%s with %s's filters: %+d (%d trades, PF %s, worst dip %d)" % (m, fam, full["net"], full["trades"], full["profit_factor"], full["max_drawdown"]))
    out_path = OUT if len(syms) <= 250 else OUT_WIDE
    if out_path == OUT_WIDE:
        # the robustness check: the filters the 200-stock test kept, tried on this wider list
        doc["cross"] = {}
        try:
            narrow = json.load(open(OUT))
            for m in ("board1", "sip2"):
                v = (narrow["methods"].get(m) or {}).get("chosen_on_first_half") or {}
                if v.get("filters"):
                    full = evaluate(by_day, days, m, v["filters"], C, sectors)
                    h2 = evaluate(by_day, d2, m, v["filters"], C, sectors)
                    base = doc["methods"][m]["base"]
                    b2 = doc["methods"][m]["base_h2"]
                    doc["cross"][m] = {"filters": v["filters"], "full": full, "h2": h2, "base": base["net"], "base_h2": b2["net"],
                                       "holds": full["net"] > base["net"] and h2["net"] > b2["net"] and full["net"] > 0}
                    log("CROSS-CHECK %s %s on the wide list: %+d vs plain %+d, 2nd half %+d vs %+d -> %s" % (
                        m, " + ".join(v["filters"]), full["net"], base["net"], h2["net"], b2["net"],
                        "holds" if doc["cross"][m]["holds"] else "does NOT hold"))
        except (OSError, ValueError, KeyError) as e:
            log("No 200-stock result to cross-check: %s" % e)
    with open(out_path, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Saved %s in %.0f min" % (out_path, (time.time() - t0) / 60))
    return 0
