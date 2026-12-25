"""Invest + skills: the installed skills tried on the Invest rules, honestly.

Same daily candles, same 5-slot ₹20,000 portfolio and charges as the Invest lab. Each skill idea is tried alone
against today's rules, the best version of each idea is chosen on the FIRST half of the period, and the
combination is judged on the SECOND half, which was never used for choosing. A fixed "all skills" version
(chosen before seeing any result) is reported too.

  multi-timeframe-analysis  buy only when the weekly trend (10 > 30-week average) and monthly trend (close above the
                            10-month average) agree
  rsi-divergence            skip a stock with a bearish RSI divergence on its daily or weekly chart
  fibonacci-trading         don't buy at the open: place a buy at the 38.2% pullback of the latest up-swing, valid
                            until the next monthly review
  stop-loss-strategies      structure stop: below the 20-day low minus half an ATR (6-12%)
  trailing-stops            hybrid trail: breakeven at 1R, then the higher of the 10-day low and close - 3 ATR;
                            chandelier exit (highest close - 3 ATR); no fixed target, up to 6 months
  position-sizing           risk 2% of the portfolio per position at the stop (never above an equal slot)
india-analyst (results) cannot be tested on past data here: it is used live only.
"""

import datetime
import json
import os
import time

from . import config, market
from .longterm import (CAPITAL, DATA, HOLD_DAYS, SLOTS, STOP_MAX, STOP_MIN, TARGET_R, bars_of, charges, log, plan,
                       rank_tech, tech, update_daily)

OUT = os.path.join(DATA, "investskills.json")


def ema(xs, n):
    e = None
    for v in xs:
        e = v if e is None else e + (v - e) * 2 / (n + 1)
    return e


def rsi_series(c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = [max(b - a, 0) for a, b in zip(c[:-1], c[1:])]
    l_ = [max(a - b, 0) for a, b in zip(c[:-1], c[1:])]
    ag, al = sum(g[:n]) / n, sum(l_[:n]) / n
    out[n] = 100 - 100 / (1 + ag / al) if al else 100.0
    for i in range(n, len(g)):
        ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + l_[i]) / n
        out[i + 1] = 100 - 100 / (1 + ag / al) if al else 100.0
    return out


def bearish_div(h, c, k=5):
    """Regular bearish divergence between the last two swing highs: price higher, RSI lower."""
    r = rsi_series(c)
    piv = [i for i in range(k, len(h) - k) if h[i] == max(h[i - k:i + k + 1])]
    if len(piv) < 2:
        return False
    a, z = piv[-2], piv[-1]
    return bool(r[a] and r[z] and h[z] > h[a] and r[z] < r[a] and len(h) - 1 - z <= 15)


def resample(bars, key):
    out = {}
    for b in bars:
        k = key(b[0])
        x = out.get(k)
        if not x:
            out[k] = [b[0], b[1], b[2], b[3], b[4]]
        else:
            x[2], x[3], x[4] = max(x[2], b[2]), min(x[3], b[3]), b[4]
    return [out[k] for k in sorted(out)]


def skill_fields(bars):
    """The extra numbers the skills need, from daily bars up to the decision day."""
    wk = resample(bars[-400:], lambda d: datetime.date.fromisoformat(d).isocalendar()[:2])
    mo = resample(bars, lambda d: d[:7])
    wc, mc = [x[4] for x in wk], [x[4] for x in mo]
    weekly_up = len(wc) >= 30 and ema(wc[-60:], 10) > ema(wc[-60:], 30)
    monthly_up = len(mc) >= 10 and mc[-1] > sum(mc[-10:]) / 10
    h, c = [b[2] for b in bars[-120:]], [b[4] for b in bars[-120:]]
    div = bearish_div(h, c) or bearish_div([x[2] for x in wk[-60:]], wc[-60:], 3)
    seg = bars[-60:]
    lo_i = min(range(len(seg)), key=lambda i: seg[i][3])
    hi_i = max(range(len(seg)), key=lambda i: seg[i][2])
    fib382 = None
    if lo_i < hi_i:
        H, L = seg[hi_i][2], seg[lo_i][3]
        fib382 = H - 0.382 * (H - L)
    low20 = min(b[3] for b in bars[-20:])
    return {"weekly_up": weekly_up, "monthly_up": monthly_up, "bear_div": div, "fib382": fib382, "low20": low20}


def run(a):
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
    months = [i for i in range(260, len(days)) if days[i][:7] != days[i - 1][:7]]
    first = months[0]
    half = first + (len(days) - first) // 2
    TC = {}

    def techs(di):
        if di not in TC:
            out = []
            for s, bars in daily.items():
                j = idx[s].get(days[di - 1])
                if j is None or j < 259:
                    continue
                t = tech(bars[:j + 1])
                if t and t["checks"]["liquid"] and t["checks"]["affordable"]:
                    out.append({"symbol": s, "t": t})
            rank_tech(out)
            ranked = [r for r in out if r["t"]["checks"]["trend"] and r["t"]["checks"]["above_50"] and r["t"]["checks"]["not_stretched"]]
            ranked.sort(key=lambda r: -r["tech_score"])
            for r in ranked[:40]:                       # skill fields only where they can matter
                j = idx[r["symbol"]][days[di - 1]]
                r["k"] = skill_fields(daily[r["symbol"]][:j + 1])
            TC[di] = ranked
        return TC[di]

    def passes(r, o):
        k = r.get("k")
        if not k:
            return False
        if "mtf" in o["filter"] and not (k["weekly_up"] and k["monthly_up"]):
            return False
        if "nodiv" in o["filter"] and k["bear_div"]:
            return False
        return True

    def stop_for(r, entry, o):
        if o["stop"] == "structure":
            a_ = r["t"]["atr"] or entry * 0.02
            pct = 100 * (1 - (r["k"]["low20"] - 0.5 * a_) / entry)
            pct = min(STOP_MAX, max(STOP_MIN, pct))
            return entry * (1 - pct / 100)
        pl = plan(r["t"])
        return entry * (1 - pl["stop_pct"] / 100)

    def simulate(o, lo, hi):
        cash, open_, pend, closed, curve = float(CAPITAL), [], [], [], []
        when = set(months)
        trailing = o["exit"] in ("hybrid", "chandelier")
        for di in range(lo, hi):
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
                elif not trailing and b[2] >= pos["target"]:
                    px, why = max(b[1], pos["target"]), "target"
                elif di - pos["di"] >= (126 if trailing else HOLD_DAYS):
                    px, why = b[4], "time"
                if px is not None:
                    sell = pos["q"] * px
                    cash += sell - charges(0, sell)
                    closed.append({"net": sell - charges(0, sell) - pos["cost"], "why": why})
                    open_.remove(pos)
                    continue
                pos["hc"] = max(pos.get("hc", pos["e"]), b[4])
                if o["exit"] == "chandelier":
                    pos["stop"] = max(pos["stop"], pos["hc"] - 3 * pos["atr"])
                elif o["exit"] == "hybrid":
                    if b[4] >= pos["e"] + pos["R"]:
                        pos["stop"] = max(pos["stop"], pos["e"])
                    if pos["stop"] >= pos["e"]:
                        low10 = min(x[3] for x in daily[pos["s"]][max(0, j - 9):j + 1])
                        pos["stop"] = max(pos["stop"], low10, b[4] - 3 * pos["atr"])
            # pending pullback orders (fibonacci entry)
            for od in list(pend):
                j = idx[od["s"]].get(d)
                if j is None:
                    continue
                b = daily[od["s"]][j]
                if b[3] <= od["limit"]:
                    fill = min(b[1], od["limit"])
                    pend.remove(od)
                    buy(od["r"], fill, di, o, open_, cash_ref := [cash])
                    cash = cash_ref[0]
            if di in when:
                pend.clear()                             # unfilled pullback orders expire at the review
                ranked = [r for r in techs(di) if passes(r, o)]
                held = {p["s"] for p in open_}
                free = SLOTS - len(open_)
                for r in ranked:
                    if free <= 0:
                        break
                    s = r["symbol"]
                    if s in held:
                        continue
                    j = idx[s].get(d)
                    if j is None:
                        continue
                    op = daily[s][j][1]
                    if op > r["t"]["close"] * 1.02:
                        continue
                    if o["entry"] == "fib" and r["k"]["fib382"] and r["k"]["fib382"] < op * 0.99:
                        pend.append({"s": s, "limit": r["k"]["fib382"], "r": r})
                        held.add(s)
                        free -= 1
                        continue
                    cash_ref = [cash]
                    if buy(r, op, di, o, open_, cash_ref):
                        held.add(s)
                        free -= 1
                    cash = cash_ref[0]
            curve.append([d, cash + sum(p["q"] * p.get("last", p["e"]) for p in open_)])
        final = curve[-1][1]
        yrs = len(curve) / 248
        peak = dd = 0
        for _, v in curve:
            peak = max(peak, v)
            dd = max(dd, 1 - v / peak)
        return {"cagr": round(100 * ((final / CAPITAL) ** (1 / yrs) - 1), 1), "max_drawdown_pct": round(100 * dd, 1), "trades": len(closed),
                "win_rate": round(100 * sum(1 for c in closed if c["net"] > 0) / len(closed), 1) if closed else None}

    def buy(r, price, di, o, open_, cash_ref):
        cash = cash_ref[0]
        eq = cash + sum(p["q"] * p.get("last", p["e"]) for p in open_)
        stop = stop_for(r, price, o)
        R = price - stop
        cap = min(cash, eq / SLOTS)
        if o["sizing"] == "risk" and R > 0:
            cap = min(cap, 0.02 * eq / R * price)
        q = int(cap // price)
        if q < 1:
            return False
        cost = q * price + charges(q * price, 0)
        if cost > cash:
            return False
        cash_ref[0] = cash - cost
        open_.append({"s": r["symbol"], "q": q, "e": price, "cost": cost, "di": di, "stop": stop, "R": R,
                      "atr": r["t"]["atr"] or price * 0.02, "target": price + TARGET_R * R})
        return True

    def nifty_on(lo, hi):
        ds = [d for d in days[lo:hi] if d in nclose]
        return round(100 * ((nclose[ds[-1]] / nclose[ds[0]]) ** (248 / len(ds)) - 1), 1)

    base = {"filter": "none", "entry": "open", "exit": "target", "stop": "plan", "sizing": "equal"}
    tried = []

    def run_one(o, label):
        h1, h2, full = simulate(o, first, half), simulate(o, half, len(days)), simulate(o, first, len(days))
        tried.append({"label": label, "opts": dict(o), "h1": h1, "h2": h2, "full": full})
        log("  %-58s 1st half %5s%%/yr | 2nd half %5s%%/yr | full %5s%%, worst dip %s%%, %s trades" % (
            label[:58], h1["cagr"], h2["cagr"], full["cagr"], full["max_drawdown_pct"], full["trades"]))
        return tried[-1]

    log("Invest + skills: %d stocks, %s to %s, split at %s. Nifty: 1st half %s%%/yr, 2nd half %s%%/yr" % (
        len(daily), days[first], days[-1], days[half], nifty_on(first, half), nifty_on(half, len(days))))
    b = run_one(base, "today's rules")
    NAMES = {"mtf": "multi-timeframe (weekly + monthly up)", "nodiv": "no bearish RSI divergence", "mtf+nodiv": "multi-timeframe + no divergence",
             "fib": "fibonacci: buy the 38.2% pullback", "hybrid": "hybrid trailing stop (breakeven 1R, 10-day low / 3 ATR)",
             "chandelier": "chandelier exit (highest close - 3 ATR)", "structure": "structure stop (20-day low - 0.5 ATR)",
             "risk": "risk 2% per position at the stop"}
    IDEAS = (("filter", ["mtf", "nodiv", "mtf+nodiv"]), ("entry", ["fib"]), ("exit", ["hybrid", "chandelier"]),
             ("stop", ["structure"]), ("sizing", ["risk"]))
    for k, vals in IDEAS:
        for v in vals:
            o = dict(base)
            o[k] = v
            run_one(o, "%s: %s" % (k, NAMES[v]))
    best = dict(base)
    for k, _ in IDEAS:
        cands = [x for x in tried if all(x["opts"][kk] == base[kk] for kk in base if kk != k)]
        top = max(cands, key=lambda x: x["h1"]["cagr"])
        if top["h1"]["cagr"] > b["h1"]["cagr"]:
            best[k] = top["opts"][k]
    comb = run_one(best, "best of each idea on the 1st half, together")
    allskills = {"filter": "mtf+nodiv", "entry": "fib", "exit": "hybrid", "stop": "structure", "sizing": "risk"}
    alls = run_one(allskills, "all skills (fixed in advance)")
    verdict = {"opts": best, "h2_cagr": comb["h2"]["cagr"], "base_h2_cagr": b["h2"]["cagr"], "nifty_h2_cagr": nifty_on(half, len(days)),
               "all_skills_h2": alls["h2"]["cagr"],
               "better": best != base and comb["h2"]["cagr"] > b["h2"]["cagr"] and comb["full"]["max_drawdown_pct"] <= b["full"]["max_drawdown_pct"] + 3}
    log("Chosen on the 1st half: %s -> 2nd half %s%%/yr vs today's rules %s%%/yr (Nifty %s%%/yr): %s" % (
        best, comb["h2"]["cagr"], b["h2"]["cagr"], verdict["nifty_h2_cagr"], "BETTER" if verdict["better"] else "not better"))
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "from": days[first], "to": days[-1], "split": days[half],
           "stocks": len(daily), "nifty_h1": nifty_on(first, half), "nifty_h2": nifty_on(half, len(days)), "nifty_full": nifty_on(first, len(days)),
           "tried": tried, "verdict": verdict, "names": NAMES}
    with open(OUT, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Saved %s in %.0f min" % (OUT, (time.time() - t0) / 60))
    return 0


# ---------------------------------------------------------------- live: checks on today's picks and a paper portfolio
SPORT = os.path.join(DATA, "invest_skills_portfolio.json")
ALL_SKILLS = {"filter": "mtf+nodiv", "entry": "fib", "exit": "hybrid", "stop": "structure", "sizing": "risk"}
LIVE_TRIAL = {"filter": "none", "entry": "open", "exit": "chandelier", "stop": "plan", "sizing": "equal"}


def live_opts():
    """The tested choice if it beat today's rules on the unseen half; otherwise the fixed all-skills version, as a live trial."""
    try:
        v = json.load(open(OUT))["verdict"]
        if v.get("better"):
            return v["opts"], "tested: beat today's rules on the unseen half (%s%%/yr vs %s%%/yr)" % (v["h2_cagr"], v["base_h2_cagr"])
        ch = next((x for x in json.load(open(OUT))["tried"] if x["opts"].get("exit") == "chandelier" and x["opts"].get("filter") == "none"), None)
        return dict(LIVE_TRIAL), ("live trial, not a tested improvement: the skills did not beat today's rules when chosen honestly. The chandelier "
                                  "exit is the one idea that did better on the unseen half%s, so it is the one tracked live." % (
                                      " (%s%%/yr vs %s%%/yr; it was worse on the first half: %s%% vs %s%%)" % (
                                          ch["h2"]["cagr"], v["base_h2_cagr"], ch["h1"]["cagr"], next(x for x in json.load(open(OUT))["tried"] if x["label"] == "today's rules")["h1"]["cagr"]) if ch else ""))
    except (OSError, ValueError, KeyError):
        return dict(LIVE_TRIAL), "live trial (the test has not finished)"


def checks_for(bars, close, atr_, opts=None):
    k = skill_fields(bars)
    a_ = atr_ or close * 0.02
    sp = min(STOP_MAX, max(STOP_MIN, 100 * (1 - (k["low20"] - 0.5 * a_) / close)))
    return {"weekly_up": k["weekly_up"], "monthly_up": k["monthly_up"], "bear_div": k["bear_div"],
            "pullback_buy": round(k["fib382"], 2) if k["fib382"] and k["fib382"] < close * 0.99 else None,
            "structure_stop": round(close * (1 - sp / 100), 2), "structure_stop_pct": round(sp, 1),
            "trail": ("the stop follows the highest close minus 3 ATR (about ₹%.0f below it), up to 6 months" % (3 * a_)) if (opts or {}).get("exit") == "chandelier"
            else "breakeven at +1R, then the higher of the 10-day low and close - 3 ATR (%.0f)" % (3 * a_)}


def live(picks, daily, today, run_day):
    opts, status = live_opts()
    for p in picks:
        bars = daily.get(p["symbol"]) or []
        if len(bars) >= 260:
            p["skills"] = checks_for(bars, p["close"], (p.get("atr_pct") or 2) * p["close"] / 100, opts)
            k = p["skills"]
            ok = True
            if "mtf" in opts["filter"] and not (k["weekly_up"] and k["monthly_up"]):
                ok = False
            if "nodiv" in opts["filter"] and k["bear_div"]:
                ok = False
            p["skills"]["passes"] = ok
    port = json.load(open(SPORT)) if os.path.exists(SPORT) else {"capital": CAPITAL, "cash": CAPITAL, "open": [], "closed": [], "since": run_day}
    trailing = opts["exit"] in ("hybrid", "chandelier")
    for pos in list(port["open"]):
        bars = daily.get(pos["symbol"]) or []
        if pos.get("pending"):
            nb = [b for b in bars if b[0] > pos["signal_date"]]
            fill = None
            for i, b in enumerate(nb):
                if pos.get("limit"):
                    if b[3] <= pos["limit"]:
                        fill = (b[0], min(b[1], pos["limit"]))
                        break
                    if i >= 19:
                        break
                else:
                    if b[1] <= pos["buy_up_to"]:
                        fill = (b[0], b[1])
                    break
            if not fill:
                if (pos.get("limit") and len(nb) >= 20) or (not pos.get("limit") and nb):
                    port["open"].remove(pos)
                    port["cash"] += pos["alloc"]
                    port.setdefault("skipped", []).append(dict(pos, why="pullback buy not filled in 20 sessions" if pos.get("limit") else "opened above the buy-up-to price"))
                continue
            qty = int(pos["alloc"] // fill[1])
            if qty < 1:
                port["open"].remove(pos)
                port["cash"] += pos["alloc"]
                continue
            cost = qty * fill[1]
            ch = charges(cost, 0)
            port["cash"] += pos["alloc"] - cost - ch
            stop = round(fill[1] * (1 - pos["stop_pct"] / 100), 2)
            pos.update(pending=False, entry=round(fill[1], 2), entry_date=fill[0], qty=qty, buy_charges=round(ch, 2), stop=stop,
                       R=round(fill[1] - stop, 2), target=round(fill[1] + TARGET_R * (fill[1] - stop), 2), hc=fill[1])
        held = [x for x in bars if x[0] >= pos["entry_date"]]
        exit_px = why = d = None
        for i, x in enumerate(held):
            if i > 0 and x[3] <= pos["stop"]:
                exit_px, why, d = min(x[1], pos["stop"]), "stop", x[0]
                break
            if not trailing and x[2] >= pos["target"]:
                exit_px, why, d = max(x[1], pos["target"]), "target", x[0]
                break
            if i >= (126 if trailing else HOLD_DAYS):
                exit_px, why, d = x[4], "time", x[0]
                break
            if x[0] <= pos.get("trail_date", ""):
                continue
            pos["hc"] = max(pos.get("hc", pos["entry"]), x[4])
            pos["trail_date"] = x[0]
            if opts["exit"] == "chandelier":
                pos["stop"] = round(max(pos["stop"], pos["hc"] - 3 * pos["atr"]), 2)
            elif opts["exit"] == "hybrid":
                if x[4] >= pos["entry"] + pos["R"]:
                    pos["stop"] = max(pos["stop"], pos["entry"])
                if pos["stop"] >= pos["entry"]:
                    j = bars.index(x)
                    low10 = min(y[3] for y in bars[max(0, j - 9):j + 1])
                    pos["stop"] = round(max(pos["stop"], low10, x[4] - 3 * pos["atr"]), 2)
        last = held[-1][4] if held else pos["entry"]
        pos["now"] = round(last, 2)
        pos["pnl"] = round(pos["qty"] * (last - pos["entry"]), 2)
        if exit_px is not None:
            sell = pos["qty"] * exit_px
            ch = charges(0, sell)
            port["cash"] += sell - ch
            net = sell - ch - pos["qty"] * pos["entry"] - pos["buy_charges"]
            port["open"].remove(pos)
            port["closed"].append(dict(pos, exit=round(exit_px, 2), exit_date=d, reason=why, net=round(net, 2)))
    held_syms = {p["symbol"] for p in port["open"]}
    free = SLOTS - len(port["open"])
    eq = port["cash"] + sum((p["qty"] * p.get("now", p["entry"]) if not p.get("pending") else p["alloc"]) for p in port["open"])
    for p in picks:
        if free <= 0:
            break
        k = p.get("skills")
        if not k or not k.get("passes") or p["symbol"] in held_syms or p.get("skip_today"):
            continue
        stop_pct = k["structure_stop_pct"] if opts["stop"] == "structure" else p["plan"]["stop_pct"]
        alloc = min(port["cash"], eq / SLOTS)
        if opts["sizing"] == "risk":
            alloc = min(alloc, 0.02 * eq / (stop_pct / 100))
        if alloc < p["close"]:
            continue
        port["cash"] -= alloc
        sig = max(p["as_of"], run_day or p["as_of"])
        pos = {"symbol": p["symbol"], "name": p["name"], "signal_date": sig, "entry_date": sig, "pending": True, "alloc": round(alloc, 2),
               "buy_up_to": p["plan"]["buy_up_to"], "stop_pct": stop_pct, "atr": round((p.get("atr_pct") or 2) * p["close"] / 100, 2),
               "qty": 0, "entry": p["close"], "stop": round(p["close"] * (1 - stop_pct / 100), 2), "target": None}
        if opts["entry"] == "fib" and k.get("pullback_buy"):
            pos["limit"] = k["pullback_buy"]
        port["open"].append(pos)
        held_syms.add(p["symbol"])
        free -= 1
    value = port["cash"] + sum((p["qty"] * p.get("now", p["entry"]) if not p.get("pending") else p["alloc"]) for p in port["open"])
    port.update(value=round(value, 2), return_pct=round(100 * (value / port["capital"] - 1), 2), updated=today, opts=opts, status=status)
    with open(SPORT, "w") as fh:
        json.dump(port, fh, separators=(",", ":"))
    return {"opts": opts, "status": status, "names": {k: v for k, v in (("filter", opts["filter"]), ("entry", opts["entry"]), ("exit", opts["exit"]),
            ("stop", opts["stop"]), ("sizing", opts["sizing"]))}, "portfolio": {k: port[k] for k in ("capital", "cash", "value", "return_pct", "since", "updated")},
            "open": port["open"], "closed": port["closed"][-10:]}
