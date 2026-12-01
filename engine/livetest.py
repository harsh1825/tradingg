"""The year test for live trades: every setup in engine/intraday.py, on about a year of 5-minute bars
of the most traded Nifty 500 stocks, with the same late entry (next bar's open), stops, targets, time
exits, slippage and Groww charges as the live app. Tries a few exit settings, compares with random
entries, and picks the version the live app should run (only if it made money in both halves of the
year and beat random). Writes data/livetest.json.

    python -m engine.run livetest            # ~1 hour on GitHub
"""

import concurrent.futures
import datetime
import gzip
import json
import os
import random
import time

from . import config, day as D, intraday as I, market

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
YEAR = os.path.join(ROOT, ".cache", "year")
OUT = os.path.join(ROOT, "data", "livetest.json")
AMOUNT = 10000
GRID = [(tr, hb, sp) for sp in (0.35, 0.8, 1.2) for tr in (1.0, 1.5, 2.0) for hb in (12, 24, 60)]   # target R, bars held, smallest stop %
SETUPS = list(I.NAMES)


def log(m):
    print(m, flush=True)


def liquid(n, log=log):
    """Top n Nifty 500 stocks by average daily turnover, from the cached 90 days of bars."""
    cache = market.load_cache()
    turn = []
    for sym, text in cache.items():
        if sym.startswith("^"):
            continue
        try:
            sess = D.sessions_of(text, sym)[1]
        except Exception:  # noqa: BLE001
            continue
        days = sorted(sess)[-20:]
        if len(days) < 10:
            continue
        t = sum(sum(b["c"] * b["v"] for b in sess[d]) for d in days) / len(days)
        if sess[days[-1]][-1]["c"] >= config.MIN_PRICE:
            turn.append((t, sym))
    turn.sort(reverse=True)
    log("Liquid list: %d stocks with cached bars, keeping the top %d by turnover" % (len(turn), n))
    return [s for _, s in turn[:n]]


def year_text(sym, span):
    os.makedirs(YEAR, exist_ok=True)
    path = os.path.join(YEAR, sym + ".json.gz")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 20 * 3600:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    text, err = market.fetch_upstox(sym, span, "5m")
    if text:
        with gzip.open(path, "wt", encoding="utf-8") as fh:
            fh.write(text)
    return text


def stock_trades(sym, text, rnd):
    """All trades on one stock for every grid setting (per stock: one trade at a time + cooldown),
    and one random entry per day for the baseline."""
    sess = D.sessions_of(text, sym)[1]
    days = sorted(d for d in sess if len(sess[d]) >= 60)
    out = {g: [] for g in GRID}
    rand = []
    prev = None
    for d in days:
        bars = sess[d]
        f = I.features(prev, bars)
        sigs = [(i, s) for i in range(len(bars)) for s in I.signals_at(i, bars, f, SETUPS)]
        for g in GRID:
            prm = dict(I.P, target_r=g[0], hold_bars=g[1], stop_min_pct=g[2], stop_max_pct=max(I.P["stop_max_pct"], g[2] * 1.5))
            free_at = -1
            for i, (setup, side, strength) in sigs:
                if i < free_at:
                    continue
                p = I.plan(setup, side, bars[i], f[i], prm)
                r = I.walk(p, bars, i + 1, prm)
                if not r:
                    continue
                if r["status"] == "skipped":
                    continue
                if r["status"] != "closed":
                    continue
                m = I.money(p, r, AMOUNT)
                if not m:
                    continue
                k_exit = next((k for k in range(i + 1, len(bars)) if bars[k]["t"] >= r["exit_time"] - I.STEP), len(bars) - 1)
                free_at = k_exit + 1 + prm["cooldown_bars"]
                out[g].append({"d": d.isoformat(), "s": sym, "t": bars[i]["t"], "x": r["exit_time"], "setup": setup,
                               "side": side, "str": round(strength, 2), "R": r["R"], "why": r["reason"], "net": m["net"],
                               "ch": m["charges"]["total"]})
        win = [i for i in range(len(bars)) if I.FIRST_SIGNAL <= I.clock(bars[i]["t"]).time() <= I.LAST_SIGNAL]
        if win:
            i = rnd.choice(win)
            side = rnd.choice(["buy", "sell"])
            p = I.plan("random", side, bars[i], f[i])
            r = I.walk(p, bars, i + 1)
            if r and r["status"] == "closed":
                m = I.money(p, r, AMOUNT)
                if m:
                    rand.append({"d": d.isoformat(), "s": sym, "t": bars[i]["t"], "x": r["exit_time"], "net": m["net"], "R": r["R"]})
        prev = bars
    return out, rand, len(days)


def portfolio(trades, setups, prm):
    """Your plan on top: at most max_open at once and max_per_day a day, earliest signal first, the
    stronger one first when two fire on the same bar, and no new trades once the day's closed trades
    are down daily_stop."""
    by_day = {}
    for t in trades:
        if t["setup"] in setups:
            by_day.setdefault(t["d"], []).append(t)
    taken = []
    for d, ts in by_day.items():
        ts.sort(key=lambda x: (x["t"], -x["str"]))
        live, n, mine, per_bar = [], 0, [], {}
        for t in ts:
            live = [x for x in live if x["x"] > t["t"] + I.STEP]
            if len(live) >= prm["max_open"] or n >= prm["max_per_day"] or per_bar.get(t["t"], 0) >= prm.get("new_per_check", 99):
                continue
            if prm.get("enforce_daily_stop") and sum(x["net"] for x in mine if x["x"] <= t["t"] + I.STEP) <= -prm["daily_stop"]:
                continue
            per_bar[t["t"]] = per_bar.get(t["t"], 0) + 1
            mine.append(t)
            live.append(t)
            taken.append(t)
            n += 1
    return taken


def stats(trades, days):
    by_day = {}
    for t in trades:
        by_day[t["d"]] = by_day.get(t["d"], 0) + t["net"]
    nets = [t["net"] for t in trades]
    wins = [x for x in nets if x > 0]
    loss = [x for x in nets if x <= 0]
    half = days[len(days) // 2] if days else ""
    months = {}
    for d, v in by_day.items():
        months[d[:7]] = round(months.get(d[:7], 0) + v)
    cur, peak, dd, curve = 0.0, 0.0, 0.0, []
    for d in days:
        cur += by_day.get(d, 0)
        peak = max(peak, cur)
        dd = max(dd, peak - cur)
        curve.append([d, round(cur)])
    return {"net": round(sum(nets)), "trades": len(nets), "win_rate": round(100 * len(wins) / len(nets), 1) if nets else None,
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) < 0 else None,
            "avg_trade": round(sum(nets) / len(nets), 1) if nets else None,
            "charges": round(sum(t.get("ch", 0) for t in trades)),
            "trades_per_day": round(len(nets) / len(days), 1) if days else None,
            "green_days": sum(1 for v in by_day.values() if v > 0), "red_days": sum(1 for v in by_day.values() if v <= 0),
            "first_half": round(sum(v for d, v in by_day.items() if d < half)),
            "second_half": round(sum(v for d, v in by_day.items() if d >= half)),
            "max_drawdown": round(dd), "best_day": round(max(by_day.values())) if by_day else None,
            "worst_day": round(min(by_day.values())) if by_day else None, "months": dict(sorted(months.items())),
            "curve": curve[::max(1, len(curve) // 120)]}


def passes(s, rnd_net):
    return (s["trades"] >= 100 and s["net"] > 0 and s["first_half"] > 0 and s["second_half"] > 0
            and (s["profit_factor"] or 0) >= 1.1 and s["net"] > rnd_net)


def run(a):
    t0 = time.time()
    rnd = random.Random(7)
    span = "%dd" % int(config.RESEARCH_DAYS * 1.5 + 10)
    if a.offline:
        with gzip.open(a.offline, "rt", encoding="utf-8") as fh:
            offline = json.load(fh)
        syms = [s for s in offline if not s.startswith("^")]
        get = lambda s: offline[s]  # noqa: E731
    else:
        market.universe(log)
        syms = liquid(a.limit or config.LIVE_STOCKS)
        market.PACE["gap"] = 0.95
        get = lambda s: year_text(s, span)  # noqa: E731
    log("Year test: %d stocks, %s of 5-minute bars each, %d exit settings" % (len(syms), span, len(GRID)))
    allt = {g: [] for g in GRID}
    rand, alldays, failed = [], set(), []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(get, s): s for s in syms}
        for n, fu in enumerate(concurrent.futures.as_completed(futs), 1):
            s = futs[fu]
            text = fu.result()
            if not text:
                failed.append(s)
                continue
            try:
                out, r, _ = stock_trades(s, text, rnd)
            except Exception as e:  # noqa: BLE001
                log("  %s failed: %s" % (s, e))
                failed.append(s)
                continue
            for g in GRID:
                allt[g] += out[g]
            rand += r
            alldays.update(x["d"] for x in r)
            if n % 20 == 0 or n == len(syms):
                log("  %d/%d stocks, %d failed, %.0f min" % (n, len(syms), len(failed), (time.time() - t0) / 60))
    days = sorted(alldays)
    if len(days) > config.RESEARCH_DAYS:
        days = days[-config.RESEARCH_DAYS:]
    keep = set(days)
    grid, best = [], None
    for g in GRID:
        prm = dict(I.P, target_r=g[0], hold_bars=g[1], stop_min_pct=g[2])
        ts = [t for t in allt[g] if t["d"] in keep]
        per = {}
        for su in SETUPS:
            st = stats(portfolio(ts, [su], prm), days)
            per[su] = {k: st[k] for k in ("net", "trades", "win_rate", "profit_factor", "first_half", "second_half")}
        allset = stats(portfolio(ts, SETUPS, prm), days)
        good = [su for su in SETUPS if per[su]["net"] > 0 and per[su]["first_half"] > 0 and per[su]["second_half"] > 0]
        chosen = stats(portfolio(ts, good, prm), days) if good else None
        grid.append({"target_r": g[0], "hold_bars": g[1], "stop_min_pct": g[2], "setups": per, "all": allset, "good_setups": good, "good": chosen})
        log("stop %.2f%%+, target %.1fR, hold %3d min: all setups %+8d (%d trades, PF %s, charges %d) | good setups %s %s" % (
            g[2], g[0], g[1] * 5, allset["net"], allset["trades"], allset["profit_factor"], allset["charges"], good, chosen["net"] if chosen else "-"))
    # random baseline at the live defaults: the same number of trades each day as all setups took
    dg = (I.P["target_r"], I.P["hold_bars"], I.P["stop_min_pct"])
    base = next(x for x in grid if (x["target_r"], x["hold_bars"], x["stop_min_pct"]) == dg)
    want = {}
    for t in portfolio([t for t in allt[dg] if t["d"] in keep], SETUPS, I.P):
        want[t["d"]] = want.get(t["d"], 0) + 1
    rpick = []
    rby = {}
    for t in rand:
        if t["d"] in keep:
            rby.setdefault(t["d"], []).append(t)
    for d, n in want.items():
        pool = rby.get(d, [])
        rpick += rnd.sample(pool, min(n, len(pool)))
    random_stats = stats(rpick, days)
    for x in grid:
        cand = x["good"]
        if cand and passes(cand, random_stats["net"]) and (best is None or cand["net"] > best["good"]["net"]):
            best = x
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "amount_per_trade": AMOUNT,
           "from": days[0] if days else None, "to": days[-1] if days else None, "days": len(days), "stocks": len(syms) - len(failed),
           "failed": len(failed), "defaults": {k: I.P[k] for k in ("target_r", "hold_bars", "stop_min_pct", "stop_max_pct", "stop_atr",
                                                                        "chase_r", "max_open", "max_per_day")},
           "names": I.NAMES, "grid": grid, "default_all": base["all"], "random": random_stats,
           "plan": {"budget": config.BUDGET, "per_trade": config.PER_TRADE, "new_per_check": I.P["new_per_check"],
                    "max_per_day": I.P["max_per_day"]},
           "chosen": ({"target_r": best["target_r"], "hold_bars": best["hold_bars"], "stop_min_pct": best["stop_min_pct"], "setups": best["good_setups"],
                       "stats": best["good"]} if best else None),
           "note": ("Chosen from %d settings, so expect live results to be somewhat worse than this test." % len(GRID)) if best else
                   "No setting made money in both halves of the year after charges and beat random entries."}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Random entries: %+d (%d trades). Chosen: %s" % (random_stats["net"], random_stats["trades"],
                                                         doc["chosen"] and {k: doc["chosen"][k] for k in ("target_r", "hold_bars", "stop_min_pct", "setups")}))
    log("Saved %s in %.0f min" % (OUT, (time.time() - t0) / 60))
    return 0
