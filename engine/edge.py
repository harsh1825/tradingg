"""Edge system: the india-intraday-edge skill's rules, running inside the live finder every minute.

Every minute it rebuilds the market view (Nifty and Bank Nifty on weekly, daily, 15/5/1-minute candles, VWAP from
the futures, the option chain every 3 minutes, India VIX, breadth) and, at every 5-minute candle, scores the stock
candidates. Each candidate goes through the skill's hard gates and its 100-point rubric (references/scoring.md):

  market alignment 20 · multi-timeframe 15 · trigger 20 · momentum 10 · option chain 15 · risk geometry 10 · odds 10

70+ = TRADE (75+ at midday), 55-69 = WATCH (with the exact trigger), below = WAIT. A stock TRADE is paper-traded
in the "Edge system" strategy (and so in the Simulator wallet); a Nifty CE/PE TRADE is handed to the Nifty options
trader, which buys one lot at the real option price and manages the exit. Dummy money only.
"""

import concurrent.futures as cf
import datetime
import threading
import time

from . import edge_scan as E
from . import league, market

IDX = E.IDX
ST = {"day": None, "D": {}, "W": {}, "fut": {}, "stock": {}, "loading": False, "chain": {}, "chain_t": {}, "last_min": 0,
      "last_w": 0, "view": {}, "stocks_out": None, "sig_n": 0}
EDGE_MAX = 2                       # the skill trades little: at most 2 stock trades a day
IST = E.IST


def log(L, m):
    (L.log if L else print)("Edge: %s" % m)


# ---------------------------------------------------------------- setup once a day
def setup(L, today, syms):
    ST.update(day=today.isoformat(), D={}, W={}, fut={}, chain={}, chain_t={}, last_w=0, stocks_out=None)
    try:
        rows = E.instruments()
    except Exception as e:  # noqa: BLE001
        rows = []
        log(L, "instrument list failed: %s" % e)
    for name in ("NIFTY", "BANKNIFTY"):
        try:
            b = [x for x in E.daily(IDX[name]) if x["d"] < today.isoformat()]
            ST["D"][name], ST["W"][name] = b, E.weekly(b)
            ST["fut"][name] = E.front_future(rows, name, today) if rows else None
        except Exception as e:  # noqa: BLE001
            log(L, "%s daily failed: %s" % (name, e))
    try:
        ST["vix_daily"] = [x for x in E.daily(IDX["VIX"], 120) if x["d"] < today.isoformat()]
    except Exception:  # noqa: BLE001
        ST["vix_daily"] = []
    nifty_c = [x["c"] for x in ST["D"].get("NIFTY") or []]

    def load():
        def one(s):
            isin = market.ISIN.get(s)
            if not isin:
                return s, None
            try:
                return s, E.stock_daily({"sym": s.replace(".NS", ""), "isin": isin, "sector": ""}, nifty_c, before=today.isoformat())
            except Exception:  # noqa: BLE001
                return s, None
        for s in syms:                                   # one at a time, gently: the live finder needs Upstox too
            s, r = one(s)
            if r:
                ST["stock"][s] = r
            time.sleep(0.35)
        for s in [s for s in syms if s not in ST["stock"]]:     # second pass, one at a time, for any that failed
            time.sleep(0.3)
            s, r = one(s)
            if r:
                ST["stock"][s] = r
        ST["loading"] = False
        log(L, "stock dailies ready: %d" % len(ST["stock"]))
    ST["stock"], ST["loading"] = {}, True
    threading.Thread(target=load, daemon=True).start()


# ---------------------------------------------------------------- the index layer
def index_view(name, today, live):
    D, W = ST["D"].get(name), ST["W"].get(name)
    if not D:
        return None
    day = None if live else D[-1]["d"]
    bars = E.minutes(IDX[name], day)
    fut = []
    if ST["fut"].get(name):
        try:
            fut = E.minutes(ST["fut"][name], day)
        except Exception:  # noqa: BLE001
            fut = []
    now = time.time()
    if live and bars and len(bars) > 1:
        bars = bars[:-1]                                   # drop the minute still forming
        fut = fut[:-1] if fut else fut
    Dt, Wt = E.trend_block(D), E.trend_block(W)
    I = E.intraday_block(bars, fut) if bars else None
    spot = I["last"] if I else Dt["close"]
    ch = ST["chain"].get(name)
    if E.TOKEN and (not ch or now - ST["chain_t"].get(name, 0) > 180):
        try:
            ch = E.option_chain(IDX[name], spot, today)
            ST["chain"][name], ST["chain_t"][name] = ch, now
        except Exception:  # noqa: BLE001
            pass
    b5 = E.resample(bars, 5) if bars else []
    return {"name": name, "daily": Dt, "weekly": Wt, "intraday": I, "spot": spot, "chain": ch, "b5": b5, "fut5": E.resample(fut, 5) if fut else [],
            "bias": E.bias_of(Dt, Wt, I, ch, spot), "fib": E.fib(D), "pivots": E.floor_pivots(D[-1]), "prev": D[-1]}


def walls(ch):
    if not ch or not ch.get("expiries") or ch["expiries"][0] not in ch:
        return None
    return ch[ch["expiries"][0]]


def index_candidate(v, ctx, now_ist, today):
    """Nifty CE/PE: trend day + chain agreement + a fresh 5-minute close beyond the range or the last swing."""
    I, b5, e = v["intraday"], v["b5"], walls(v["chain"])
    bias = v["bias"]["score"]
    out = {"instrument": "NIFTY option", "gates": [], "points": {}, "why": []}
    if not I or len(b5) < 6 or not I.get("or15"):
        out["gates"].append("waiting for the opening range")
        return out
    d = 1 if bias >= 35 else -1 if bias <= -35 else 0
    if not d:
        out["gates"].append("no clear direction (bias %+.0f, needs ±35)" % bias)
        return out
    side = "CE" if d > 0 else "PE"
    out["side"], out["dir"] = side, d
    last = b5[-1]["c"]
    vw = I.get("vwap")
    if vw is None or (last - vw) * d <= 0:
        out["gates"].append("price on the wrong side of VWAP")
    m15 = I["m15"]["structure"]
    if (d > 0 and m15 == "lower highs/lows") or (d < 0 and m15 == "higher highs/lows"):
        out["gates"].append("15-minute structure against it")
    hm = now_ist.strftime("%H:%M")
    if not ("09:30" <= hm <= "14:00"):
        out["gates"].append("outside the option window 9:30-14:00")
    lo, hi = I["or15"]
    lvl = hi if d > 0 else lo
    sh = [x[1] for x in I["m5"]["swing_highs"]] if d > 0 else [x[1] for x in I["m5"]["swing_lows"]]
    swing = sh[-2] if len(sh) >= 2 else None
    trig, trig_txt = False, ""
    for ref, name in ((lvl, "the 9:15-9:30 %s %.1f" % ("high" if d > 0 else "low", lvl)), (swing, "the last 5-min swing %s" % (("high %.1f" % swing) if swing and d > 0 else ("low %.1f" % swing) if swing else ""))):
        if ref is None:
            continue
        if (b5[-1]["c"] - ref) * d > 0 and (b5[-2]["c"] - ref) * d <= 0:
            trig, trig_txt = True, "5-min candle at %s closed beyond %s" % (b5[-1]["t"], name)
            break
    # stop: tighter of VWAP and the last opposite 5-min swing, 20-70 points
    opp = [x[1] for x in (I["m5"]["swing_lows"] if d > 0 else I["m5"]["swing_highs"])]
    cands = [x for x in [vw] + opp[-1:] if x is not None and (last - x) * d > 0]
    stop = (max(cands) if d > 0 else min(cands)) if cands else None
    if stop is None:
        out["gates"].append("no stop level on the right side")
        return out
    R = abs(last - stop)
    if R < 20:
        stop, R = last - d * 20, 20.0
    if R > 70:
        out["gates"].append("stop %.0f points away (max 70)" % R)
    ent = last
    wall = None
    if e:
        ks = [k for k, _, _ in (e["call_walls"] if d > 0 else e["put_walls"])]
        ahead = [k for k in ks if (k - ent) * d > 0]
        wall = (min(ahead) if d > 0 else max(ahead)) if ahead else None
    room = abs(wall - ent) / R if wall else 3.5
    if room < 2:
        out["gates"].append("next %s wall %s is under 2R away" % ("call" if d > 0 else "put", wall))
    if e:
        sp = (e["atm_ce"] if d > 0 else e["atm_pe"]).get("spread_pct")
        if sp is not None and sp > 1.5:
            out["gates"].append("option spread %.1f%% (max 1.5%%)" % sp)
    else:
        out["gates"].append("no option chain")
    # chain agreement checklist (references/option-chain.md)
    chk = 0
    aligned = (last - vw) * d > 0 and I["m5"]["supertrend"] == d and m15 != ("lower highs/lows" if d > 0 else "higher highs/lows")
    chk += aligned
    chk += trig
    if e:
        chk += bool(e["call_unwinding"] or e["put_writing"]) if d > 0 else bool(e["put_unwinding"] or e["call_writing"])
        pc = e.get("pcr_change")
        chk += (pc is None or pc >= 0.8) if d > 0 else (pc is None or pc <= 1.2)
    fr = I.get("futures_read") or ""
    chk += (fr in ("long build-up", "short covering")) if d > 0 else (fr in ("short build-up", "long unwinding"))
    if chk < 3:
        out["gates"].append("option chain confirms only %d of 5" % chk)
    # points
    P = out["points"]
    a = abs(bias)
    P["market"] = 20 if a >= 60 else 14
    mt = sum([E.tf_score(v["weekly"]) * d > 0, E.tf_score(v["daily"]) * d > 0, m15 == ("higher highs/lows" if d > 0 else "lower highs/lows")])
    P["timeframes"] = {3: 15, 2: 9, 1: 3}.get(mt, 0)
    f5 = v["fut5"]
    vx = (f5[-1]["v"] / (sum(x["v"] for x in f5[-21:-1]) / max(1, len(f5[-21:-1])))) if len(f5) > 5 else 0
    P["trigger"] = (10 + (6 if vx >= 1.5 else 0) + 4) if trig else 0
    c5 = [x["c"] for x in b5]
    r5 = E.rsi(c5)[-1] or 50
    P["momentum"] = 2.5 * sum([(last - vw) * d > 0, I["m5"]["supertrend"] == d, I["m5"]["ema9_over_21"] == (d > 0),
                              (50 <= r5 <= 72) if d > 0 else (28 <= r5 <= 50)])
    P["chain"] = {5: 15, 4: 12, 3: 9}.get(chk, 0)
    P["geometry"] = 10 if room >= 3 else 7 if room >= 2.5 else 4 if room >= 2 else 0
    tm = None
    try:
        from . import optsim
        if optsim.ST.get("hist"):
            minute = now_ist.hour * 60 + now_ist.minute - 555
            tm = optsim.timemachine(d, minute, ent, stop, ent + d * 2 * R)
    except Exception:  # noqa: BLE001
        tm = None
    P["odds"] = 3 if not tm else 10 if tm["avg_r"] >= 0.3 else 6 if tm["avg_r"] >= 0.15 else 0
    if ctx.get("vix_shock"):
        P["vix_shock"] = -10
    out.update(score=round(sum(P.values())), trigger=trig, trigger_txt=trig_txt or "waiting for a 5-min close beyond %.1f" % lvl,
               entry=round(ent, 1), stop=round(stop, 1), R=round(R, 1), t1=round(ent + d * R, 1), t2=round(ent + d * 2 * R, 1),
               t3=round(wall, 1) if wall and room >= 3 else round(ent + d * 3 * R, 1), chain_checks=chk, tm=tm,
               why=["bias %+.0f (%s)" % (bias, ", ".join("%s %+.2f" % kv for kv in v["bias"]["components"].items())),
                    "VWAP %.1f, 15-min %s, futures %s" % (vw, m15, fr or "-")] + v["bias"]["chain_reasons"][:2])
    return out


# ---------------------------------------------------------------- the stock layer
def stock_live(b5, last, sd, nifty_day_pct, elapsed, t915):
    orb = [b for b in b5 if t915 <= b["t"] < t915 + 900]
    if len(orb) < 3 or len(b5) < 4:
        return None
    hi, lo = max(b["h"] for b in orb), min(b["l"] for b in orb)
    vw = E.vwap(b5)
    vol = sum(b["v"] for b in b5)
    rvol = vol / (sd["avg_vol"] * max(elapsed, 0.05)) if sd.get("avg_vol") else None
    brk = None
    for b in b5[3:]:
        if b["c"] > hi:
            brk = ("up", datetime.datetime.fromtimestamp(b["t"], IST).strftime("%H:%M"))
            break
        if b["c"] < lo:
            brk = ("down", datetime.datetime.fromtimestamp(b["t"], IST).strftime("%H:%M"))
            break
    st5, _ = E.supertrend(b5, 7, 2.5)
    c5 = [b["c"] for b in b5]
    r5 = E.rsi(c5)[-1]
    b15 = [dict(b, d="", t="") for b in E.resample([dict(x, d="", t="") for x in b5], 3)]
    hp, lp = E.pivots(b15, 2)
    s15 = "mixed"
    if len(hp) >= 2 and len(lp) >= 2:
        if b15[hp[-1]]["h"] > b15[hp[-2]]["h"] and b15[lp[-1]]["l"] > b15[lp[-2]]["l"]:
            s15 = "up"
        elif b15[hp[-1]]["h"] < b15[hp[-2]]["h"] and b15[lp[-1]]["l"] < b15[lp[-2]]["l"]:
            s15 = "down"
    day_pct = 100 * (last / b5[0]["o"] - 1)
    return {"last": last, "or15": [lo, hi], "vwap": vw, "rvol": rvol, "brk": brk, "st5": st5, "rsi5": r5,
            "ema9_over_21": E.ema(c5, 9)[-1] > E.ema(c5, 21)[-1] if len(c5) >= 21 else None, "s15": s15,
            "day_pct": day_pct, "rs_today": day_pct - nifty_day_pct, "ext_atr": abs(last - vw) / sd["atr"] if vw and sd.get("atr") else None,
            "move_atr": abs(last - b5[0]["o"]) / sd["atr"] if sd.get("atr") else None}


def stock_candidate(s, side, sd, Lv, ctx, sip, cas, led, td, t915, ts):
    d = 1 if side == "long" else -1
    out = {"instrument": "stock", "symbol": s, "side": "buy" if d > 0 else "sell", "gates": [], "points": {}, "why": []}
    if not Lv:
        out["gates"].append("no intraday candles")
        return out
    last = Lv["last"]
    if sd["turnover_cr"] < 50 or last < 50:
        out["gates"].append("not liquid enough")
    trig = bool(Lv["brk"] and Lv["brk"][0] == ("up" if d > 0 else "down")) and ((last > Lv["or15"][1]) if d > 0 else (last < Lv["or15"][0]))
    if Lv["ext_atr"] is not None and Lv["ext_atr"] > 0.8 and (last - Lv["vwap"]) * d > 0:
        out["gates"].append("extended %.1f ATR from VWAP: don't chase" % Lv["ext_atr"])
    if Lv["move_atr"] and Lv["move_atr"] > 1.5:
        out["gates"].append("already moved %.1f daily ATR today" % Lv["move_atr"])
    if any(t["symbol"] == s and t["date"] == td for t in led["trades"] + led["open"] if t["lane"] == "edge"):
        out["gates"].append("already traded today")
    mid = sum(Lv["or15"]) / 2
    cands = [x for x in (mid, Lv["vwap"]) if x is not None and (last - x) * d > 0]
    if not cands:
        out["gates"].append("no stop level on the right side")
        return out
    stop = max(cands) if d > 0 else min(cands)
    R = abs(last - stop)
    if R / last < 0.0025:
        R = last * 0.0025
        stop = last - d * R
    if R / last > 0.012:
        out["gates"].append("stop %.1f%% away (max 1.2%%)" % (100 * R / last))
    stop = league.tick_down(stop) if d > 0 else league.tick_up(stop)
    R = abs(last - stop)
    obst = sd["prev_high"] if d > 0 else sd["prev_low"]
    room = abs(obst - last) / R if (obst - last) * d > 0 else 3.5
    if room < 2:
        out["gates"].append("yesterday's %s %.2f is under 2R away" % ("high" if d > 0 else "low", obst))
    # points (references/scoring.md)
    P = out["points"]
    b = ctx["nifty_bias"] * d
    P["market"] = 20 if b >= 60 else 14 if b >= 35 else 8 if b >= 15 else 0
    br = ctx["breadth_up"]
    if br is not None and ((d > 0 and br < 0.45) or (d < 0 and br > 0.55)):
        P["market"] = min(P["market"], 6)
    mt = sum([sd["weekly_up"] is (d > 0), (sd["close"] - sd["ema20"]) * d > 0 and sd["supertrend"] == d, Lv["s15"] == ("up" if d > 0 else "down")])
    P["timeframes"] = {3: 15, 2: 9, 1: 3}.get(mt, 0)
    P["trigger"] = (10 + (6 if (Lv["rvol"] or 0) >= 1.3 else 0) + 4) if trig else 0
    r5 = Lv["rsi5"] or 50
    P["momentum"] = 2.5 * sum([(last - Lv["vwap"]) * d > 0, Lv["st5"] == d, Lv["ema9_over_21"] is (d > 0), (50 <= r5 <= 72) if d > 0 else (28 <= r5 <= 50)])
    P["chain"] = 8 if ctx["nifty_chain"] * d > 0.15 else 0
    P["geometry"] = 10 if room >= 3 else 7 if room >= 2.5 else 4 if room >= 2 else 0
    flat = "15:00" if s in cas else "15:10"
    tm = league.timemachine(sip.get(s) or {}, (ts - t915) // 300, out["side"], last, stop, 69 if flat == "15:00" else 71)
    P["odds"] = 3 if not tm else 10 if tm["avg_r"] >= 0.3 else 6 if tm["avg_r"] >= 0.1 else 0
    if (d > 0 and "bearish regular" in sd["divergence"]) or (d < 0 and "bullish regular" in sd["divergence"]):
        P["divergence"] = -10
    if ctx.get("vix_shock"):
        P["vix_shock"] = -10
    out.update(score=round(sum(P.values())), trigger=trig,
               trigger_txt=("5-min close %s the 9:15-9:30 range at %s" % ("above" if d > 0 else "below", Lv["brk"][1])) if trig else
               "waiting for a 5-min close %s %.2f" % ("above" if d > 0 else "below", Lv["or15"][1] if d > 0 else Lv["or15"][0]),
               entry=round(last, 2), stop=stop, R=round(R, 2), t1=round(last + d * R, 2), t2=round(last + d * 2 * R, 2), t3=round(last + d * 3 * R, 2),
               flat=flat, tm=tm,
               why=["RS %+.1f%% vs Nifty (20 days), %+.1f%% today" % (sd["rs20"], Lv["rs_today"]),
                    "relative volume %.1fx, VWAP %.2f, 15-min %s" % (Lv["rvol"] or 0, Lv["vwap"], Lv["s15"]),
                    "daily: RSI %.0f, SuperTrend %s, weekly %s" % (sd["rsi"] or 0, "up" if sd["supertrend"] > 0 else "down", "up" if sd["weekly_up"] else "down")])
    return out


# ---------------------------------------------------------------- one step of the live loop
def phase(now_ist):
    return E.phase(now_ist)


def step(doc, L, bars5, last, sipstats, cas, today, syms):
    now_ist = datetime.datetime.now(IST)
    td = today.isoformat()
    if ST["day"] != td:
        setup(L, today, syms)
    minute = int(time.time()) // 60
    if minute == ST["last_min"] or time.time() % 60 < 4:
        return False
    ST["last_min"] = minute
    hm = now_ist.strftime("%H:%M")
    live = "09:15" <= hm <= "15:30"
    views = {}
    for name in ("NIFTY", "BANKNIFTY"):
        try:
            v = index_view(name, today, live)
            if live and name == "NIFTY" and (not v or not v["intraday"]):
                live = False                               # no candles for today (holiday, or the feed is late)
                v = index_view(name, today, False)
            if v:
                views[name] = v
        except Exception as e:  # noqa: BLE001
            log(L, "%s view failed: %s" % (name, e))
    nv = views.get("NIFTY")
    if not nv:
        return False
    vd = ST.get("vix_daily") or []
    vix_now = None
    try:
        vb = E.minutes(IDX["VIX"]) if live else []
        vix_now = vb[-1]["c"] if vb else (vd[-1]["c"] if vd else None)
    except Exception:  # noqa: BLE001
        vix_now = vd[-1]["c"] if vd else None
    vix_prev = vd[-1]["c"] if vd else None
    vix_shock = bool(vix_now and vix_prev and vix_now / vix_prev - 1 > 0.08)
    up = dn = 0
    for s in syms:
        st = sipstats.get(s) or {}
        dl = st.get("daily") or []
        px = last.get(s)
        if dl and px:
            up += px > dl[-1]["c"]
            dn += px < dl[-1]["c"]
    breadth = up / (up + dn) if (up + dn) else None
    nI = nv["intraday"]
    ctx = {"nifty_bias": nv["bias"]["score"], "nifty_chain": nv["bias"]["components"].get("chain", 0), "breadth_up": breadth if live else None,
           "vix_shock": vix_shock, "nifty_day_pct": 100 * (nI["last"] / nI["open"] - 1) if nI and live else 0.0}
    cands = []
    ic = index_candidate(nv, ctx, now_ist, today) if live else None
    if ic and ic.get("score") is not None:
        cands.append(ic)
    # stocks: at every new 5-minute window, using the finder's own 5-minute candles
    t915 = int(datetime.datetime.combine(today, datetime.time(9, 15), IST).timestamp())
    led = league.ledger(L, td)
    w = (int(time.time()) - t915) // 300 * 300 + t915 - 300
    if live and ST["stock"] and (w != ST["last_w"] or ST["stocks_out"] is None):
        ST["last_w"] = w
        elapsed = max(0.05, min(1.0, (time.time() - t915) / (375 * 60)))
        sc = []
        for side in ("long", "short"):
            pool = sorted(ST["stock"].items(), key=lambda kv: -E.daily_side_score(kv[1], side))[:40]
            for s, sd in pool:
                b5 = [b for b in (bars5.get(s) or []) if b["t"] + 300 <= time.time()]
                px = last.get(s) or (b5[-1]["c"] if b5 else None)
                if not b5 or not px:
                    continue
                Lv = stock_live(b5, px, sd, ctx["nifty_day_pct"], elapsed, t915)
                c = stock_candidate(s, side, sd, Lv, ctx, sipstats, cas, led, td, t915, int(time.time()))
                if c.get("score") is not None:
                    sc.append(c)
        ST["stocks_out"] = sorted(sc, key=lambda c: (not c["gates"], c["score"]), reverse=True)[:12]
    if ST["stocks_out"]:
        cands += ST["stocks_out"]
    # verdict
    midday = "11:30" <= hm < "13:30"
    need = 75 if midday else 70
    ok = [c for c in cands if not c["gates"]]
    ok.sort(key=lambda c: -c["score"])
    best = ok[0] if ok else None
    verdict = "WAIT"
    if best and best["score"] >= need and best.get("trigger") and ("09:30" <= hm <= ("14:00" if best["instrument"] != "stock" else "13:30")):
        verdict = "TRADE"
    elif best and best["score"] >= 55:
        verdict = "WATCH"
    if best and best.get("instrument") == "stock" and best["symbol"]:
        best["news"] = league.bad_news(best["symbol"]) if verdict == "TRADE" else None
        if best["news"]:
            best["gates"].append("bad headline: " + best["news"])
            verdict = "WATCH"
    taken = None
    if verdict == "TRADE":
        taken = act(doc, L, best, led, td, cas)
    ph = phase(now_ist) if live else ("pre-market plan for today" if hm < "09:15" else "closed")
    runners = [c for c in sorted(cands, key=lambda c: (not c["gates"], c["score"]), reverse=True) if c is not best][:2]
    watch = []
    if not live and ST["stock"]:
        for side in ("long", "short"):
            for s, sd in sorted(ST["stock"].items(), key=lambda kv: -E.daily_side_score(kv[1], side))[:3]:
                watch.append({"symbol": s, "side": "buy" if side == "long" else "sell", "trigger": sd["prev_high"] if side == "long" else sd["prev_low"],
                              "daily_score": E.daily_side_score(sd, side), "rs20": sd["rs20"]})
    bn = views.get("BANKNIFTY")
    e = walls(nv["chain"])
    doc["edge"] = {"time": now_ist.strftime("%H:%M"), "phase": ph, "data": "live" if live else "last session",
                   "verdict": verdict, "need": need, "best": slim(best), "runners": [slim(c) for c in runners], "taken": taken,
                   "watch": watch, "loading": ST["loading"],
                   "market": {"nifty": round(nv["spot"], 1), "nifty_bias": nv["bias"]["score"], "banknifty": round(bn["spot"], 1) if bn else None,
                              "banknifty_bias": bn["bias"]["score"] if bn else None, "vix": vix_now, "vix_prev": vix_prev,
                              "breadth_up": round(100 * breadth) if breadth is not None and live else None,
                              "vwap": nI.get("vwap") if nI else None, "futures": nI.get("futures_read") if nI else None,
                              "pcr": e["pcr_oi"] if e else None, "max_pain": e["max_pain"] if e else None,
                              "call_wall": (e["call_walls"][0][0] if e and e["call_walls"] else None), "put_wall": (e["put_walls"][0][0] if e and e["put_walls"] else None),
                              "oi_read": e.get("oi_read") if e else None, "expiry": e["expiry"] if e else None,
                              "weekly": E.tf_score(nv["weekly"]), "daily": E.tf_score(nv["daily"]),
                              "m15": nI["m15"]["structure"] if nI else None}}
    return True


def slim(c):
    if not c:
        return None
    keep = ("instrument", "symbol", "side", "dir", "score", "gates", "points", "trigger", "trigger_txt", "entry", "stop", "R", "t1", "t2", "t3",
            "why", "tm", "chain_checks", "flat", "news")
    return {k: c[k] for k in keep if k in c}


def act(doc, L, best, led, td, cas):
    """TRADE: stocks go to the Edge lane (and so the wallet); Nifty options go to the options trader."""
    if best["instrument"] == "stock":
        mine = [t for t in led["trades"] + led["open"] if t["lane"] == "edge" and t["date"] == td]
        if len(mine) >= EDGE_MAX:
            return "skipped: already %d Edge trades today" % len(mine)
        if sum(t.get("net") or 0 for t in led["trades"] if t["lane"] == "edge" and t["date"] == td) <= -league.DAY_LOSS:
            return "skipped: daily loss limit"
        p = league.open_pos(led, "edge", best["symbol"], best["side"], best["entry"], best["stop"], best["t2"], int(time.time()), best["flat"],
                            "Edge %d/100: %s; %s" % (best["score"], best["trigger_txt"], "; ".join(best["why"][:2])), td,
                            {"score": best["score"], "t1": best["t1"], "t3": best["t3"]})
        if p:
            league.attach(doc, td)
            league.save(L, td)
            return "bought" if best["side"] == "buy" else "shorted"
        return "skipped: size"
    ST["sig_n"] += 1
    doc["edge_option_signal"] = {"id": "edge-%s-%d" % (td, ST["sig_n"]), "ts": time.time(), "dir": best["dir"], "entry": best["entry"],
                                 "stop": best["stop"], "target": best["t2"], "R": best["R"], "score": best["score"],
                                 "how": "Edge %d/100: %s" % (best["score"], best["trigger_txt"]), "tm": best.get("tm")}
    return "sent to the Nifty options trader"
