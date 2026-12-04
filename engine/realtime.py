"""Real-time mode for the live finder (needs the UPSTOX_TOKEN secret).

Every few seconds, one Upstox batch request returns the last price and the last completed 1-minute
candle of all 200 stocks. 1-minute candles are rolled up into 5-minute bars the moment each 5-minute
window ends, so the setups are judged a few seconds after the close instead of about a minute later,
and the dummy trade is entered at the live price at the moment of the alert (not the next bar's open).
Open trades are watched on every price update, so stops and targets are caught as they happen.
The app's Live tab refreshes every 15 seconds.
"""

import datetime
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config, fno, intraday as I, market

UP = os.environ.get("UPSTOX_TOKEN", "").strip()
POLL = 5            # seconds between price updates
WRITE_EVERY = 60    # seconds between posts of live.json when nothing new happened (the app reads prices itself)


def batch_day(keys):
    """{isin: today's open/high/low/last} for all keys (Upstox batch quote, daily interval)."""
    out = {}
    for i in range(0, len(keys), 450):
        q = ",".join(urllib.parse.quote(k, safe="") for k in keys[i:i + 450])
        req = urllib.request.Request("https://api.upstox.com/v3/market-quote/ohlc?interval=1d&instrument_key=" + q,
                                     headers={"Accept": "application/json", "Authorization": "Bearer " + UP, "User-Agent": "tradingg"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode()).get("data") or {}
        except Exception:  # noqa: BLE001
            continue
        for v in data.values():
            isin = (v.get("instrument_token") or "").split("|")[-1]
            o = v.get("live_ohlc") or {}
            if o.get("open"):
                out[isin] = {"o": o["open"], "h": o["high"], "l": o["low"], "c": v.get("last_price") or o.get("close"),
                             "pc": (v.get("prev_ohlc") or {}).get("close")}
    return out


def strength(o, h, l, c, avg_range):
    """OrderBlock-style strength: today's one-directional move from the open over the stock's average daily
    range, counted only when one side of the open is more than twice the other (else 0)."""
    if not avg_range or avg_range <= 0:
        return 0.0
    up, dn = h - o, o - l
    if up > 2 * dn:
        return round((c - o) / avg_range, 2)
    if dn > 2 * up:
        return round((c - o) / avg_range, 2)
    return 0.0


def pivots(prev_bars):
    if not prev_bars:
        return None
    H, Lo, C = max(b["h"] for b in prev_bars), min(b["l"] for b in prev_bars), prev_bars[-1]["c"]
    P = (H + Lo + C) / 3
    return {"P": P, "R1": 2 * P - Lo, "R2": P + (H - Lo), "S1": 2 * P - H, "S2": P - (H - Lo), "pdh": H, "pdl": Lo}


def order_block(bars, bull):
    """The order-block zone: the last opposite-colour 5-minute candle right before the day's strongest
    3-candle push in the trend's direction (where the big buying or selling started)."""
    if len(bars) < 4:
        return None
    best, k0 = 0, None
    for k in range(len(bars) - 2):
        mv = (bars[k + 2]["c"] - bars[k]["o"]) if bull else (bars[k]["o"] - bars[k + 2]["c"])
        if mv > best:
            best, k0 = mv, k
    if k0 is None:
        return None
    ob = None
    for j in range(k0, max(-1, k0 - 6), -1):
        b = bars[j]
        if (b["c"] < b["o"]) if bull else (b["c"] > b["o"]):
            ob = b
            break
    ob = ob or bars[k0]
    return {"lo": round(ob["l"], 2), "hi": round(ob["h"], 2), "t": I.clock(ob["t"]).strftime("%H:%M")}


def card(s, x, sc, bars, prev_bars, info, oi, atr=None):
    bull = sc > 0
    lp = x["c"]
    ob = order_block(bars, bull)
    pv = pivots(prev_bars)
    if not ob or not pv:
        return None
    floor = 0.25 * atr if atr else lp * 0.004            # never a stop closer than a quarter of a normal day
    stop = ob["lo"] - 0.05 if bull else ob["hi"] + 0.05
    stop = min(stop, lp - floor) if bull else max(stop, lp + floor)
    cap = 0.6 * atr if atr else lp * 0.012               # never wider than 0.6x a normal day: a day trade, not a swing
    far = ((lp - stop) if bull else (stop - lp)) > cap
    if far:
        stop = lp - cap if bull else lp + cap
    stop = I.tick(stop)
    risk = (lp - stop) if bull else (stop - lp)
    if risk <= 0:
        return None
    levels = sorted([pv["R1"], pv["R2"], pv["pdh"], x["h"] + (x["h"] - x["l"]) * 0.5]) if bull else \
        sorted([pv["S1"], pv["S2"], pv["pdl"], x["l"] - (x["h"] - x["l"]) * 0.5], reverse=True)
    ahead = [v for v in levels if ((v - lp) if bull else (lp - v)) >= risk]      # at least 1x the risk away
    t1 = ahead[0] if ahead else (lp + 2 * risk if bull else lp - 2 * risk)
    t2 = ahead[1] if len(ahead) > 1 else (t1 + risk if bull else t1 - risk)
    nfo = info.get(s) or {}
    return {"s": s[:-3], "name": nfo.get("name", s[:-3]), "sector": nfo.get("industry", ""), "side": "buy" if bull else "sell",
            "score": sc, "ltp": round(lp, 2), "chg": round(100 * (lp / x["pc"] - 1), 2) if x.get("pc") else None,
            "zone": dict(ob, far=far), "S1": round(pv["S1"], 2), "R1": round(pv["R1"], 2), "R2": round(pv["R2"], 2),
            "stop": stop, "t1": round(t1, 2), "t2": round(t2, 2), "risk_pct": round(100 * risk / lp, 2),
            "rr": round(abs(t1 - lp) / risk, 2), "oi": oi,
            "chart": [round(b["c"], 2) for b in bars], "open": round(x["o"], 2)}


FUT_WEIGHT = {"agree": 1.15, "none": 1.0, "warn": 0.9, "disagree": 0.6}


def verdict(side, label):
    """What the futures market says about a card: agree / warn / disagree / none."""
    if not label:
        return {"v": "none", "say": "No futures for this stock"}
    buy = side == "buy"
    if label == ("Long build-up" if buy else "Short build-up"):
        return {"v": "agree", "say": "Futures agree: fresh " + ("buying" if buy else "selling") + " (" + label + ")"}
    if label == ("Short covering" if buy else "Long unwinding"):
        return {"v": "warn", "say": ("The rise is from short sellers getting out, so it may fade" if buy else
                                     "The fall is from buyers getting out, so it may slow") + " (" + label + ")"}
    plain = {"Long build-up": "new buyers are coming in", "Short covering": "short sellers are getting out",
             "Short build-up": "new short sellers are coming in", "Long unwinding": "buyers are getting out"}
    return {"v": "disagree", "say": "Futures disagree: " + plain.get(label, label) + " (" + label + ")"}


def market_extras(doc, day, by_isin, info, sipstats, prev, bars5, oi, flow_every=300):
    """Market screen data: depth histogram, sector flow through the day, stock paths for the funnel,
    and the top 3 up / down cards with levels."""
    rows = []
    for isin, x in day.items():
        s = by_isin.get(isin)
        pc = x.get("pc") or ((prev or {}).get(s) or [{}])[-1].get("c")
        if not s or not pc or not x.get("c"):
            continue
        x = dict(x, pc=pc)
        st = (sipstats or {}).get(s) or {}
        sc = strength(x["o"], x["h"], x["l"], x["c"], st.get("avg_range"))
        rows.append((s, x, 100 * (x["c"] / pc - 1), sc))
    edges = [-5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5]
    hist = [0] * (len(edges) + 1)
    for _, _, chg, _ in rows:
        i = sum(1 for e in edges if chg >= e)
        hist[i] += 1
    up = sum(1 for r in rows if r[2] > 0)
    doc["depth"] = {"edges": edges, "counts": hist, "up": up, "down": len(rows) - up, "n": len(rows)}
    now = time.time()
    fl = doc.setdefault("flow", {"t": [], "s": {}})
    if not fl["t"] or now - fl.get("last", 0) >= flow_every:
        sect = {}
        for s, x, chg, _ in rows:
            sect.setdefault((info.get(s) or {}).get("industry") or "Other", []).append(chg)
        fl["t"].append(I.clock(now).strftime("%H:%M"))
        for name, v in sect.items():
            if len(v) >= 3:
                fl["s"].setdefault(name, [None] * (len(fl["t"]) - 1)).append(round(sum(v) / len(v), 2))
        for name, v in fl["s"].items():
            while len(v) < len(fl["t"]):
                v.append(None)
        fl["last"] = now
        # funnel: the 50 biggest risers and fallers, each as its % move from the open, candle by candle
        pick = sorted(rows, key=lambda r: -r[2])[:50] + sorted(rows, key=lambda r: r[2])[:50]
        doc["paths"] = [{"s": s[:-3], "p": [round(100 * (b["c"] / x["o"] - 1), 2) for b in (bars5.get(s) or [])]}
                        for s, x, chg, _ in pick if bars5.get(s)]
    top = {"bull": [], "bear": []}
    for side, want in (("bull", 1), ("bear", -1)):
        pool = []
        for s, x, chg, sc in sorted([r for r in rows if r[3] * want > 0], key=lambda r: -abs(r[3])):
            c = card(s, x, sc, bars5.get(s) or [], (prev or {}).get(s), info, (oi or {}).get(s), ((sipstats or {}).get(s) or {}).get("atr"))
            if c:
                c["fut"] = verdict(c["side"], (c.get("oi") or {}).get("label"))
                pool.append(c)
            if len(pool) >= 10:                       # the 10 strongest, then futures move them up or down
                break
        pool.sort(key=lambda c: -abs(c["score"]) * FUT_WEIGHT[c["fut"]["v"]])
        top[side] = pool[:3]
    doc["top"] = top
    if oi:
        cnt = {}
        for v in oi.values():
            cnt[v["label"]] = cnt.get(v["label"], 0) + 1
        doc["oi_summary"] = {"counts": cnt, "n": len(oi)}


def board(day, by_isin, info, sipstats, prev=None, oi=None):
    rows, sect = [], {}
    for isin, x in day.items():
        s = by_isin.get(isin)
        st = (sipstats or {}).get(s)
        if not s or not st or not st.get("avg_range"):
            continue
        sc = strength(x["o"], x["h"], x["l"], x["c"], st["avg_range"])
        ind = (info.get(s) or {}).get("industry") or "Other"
        g = sect.setdefault(ind, {"name": ind, "bull": 0, "bear": 0, "n": 0, "sum": 0.0})
        g["n"] += 1
        g["sum"] += sc
        g["bull"] += sc > 0
        g["bear"] += sc < 0
        pc = x.get("pc") or ((prev or {}).get(s) or [{}])[-1].get("c")
        chg = round(100 * (x["c"] / pc - 1), 2) if pc else None
        rows.append({"s": s[:-3], "score": sc, "chg": chg, "ltp": x["c"], "oi": ((oi or {}).get(s) or {}).get("label")})
    bull = sorted([r for r in rows if r["score"] > 0], key=lambda r: -r["score"])[:10]
    bear = sorted([r for r in rows if r["score"] < 0], key=lambda r: r["score"])[:10]
    secs = sorted([dict(g, avg=round(g["sum"] / g["n"], 2)) for g in sect.values() if g["n"] >= 3], key=lambda g: -g["avg"])
    for g in secs:
        g.pop("sum", None)
    return {"time": I.clock(time.time()).strftime("%H:%M"), "bull": bull, "bear": bear, "sectors": secs,
            "counts": {"bull": sum(1 for r in rows if r["score"] > 0), "bear": sum(1 for r in rows if r["score"] < 0),
                       "flat": sum(1 for r in rows if r["score"] == 0)}}


def available():
    return bool(UP)


def batch(keys):
    """{isin: (last_price, prev 1-minute candle dict)} for up to 500 instrument keys per request."""
    out = {}
    for i in range(0, len(keys), 450):
        q = ",".join(urllib.parse.quote(k, safe="") for k in keys[i:i + 450])
        req = urllib.request.Request("https://api.upstox.com/v3/market-quote/ohlc?interval=I1&instrument_key=" + q,
                                     headers={"Accept": "application/json", "Authorization": "Bearer " + UP, "User-Agent": "tradingg"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode()).get("data") or {}
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise
            continue
        except Exception:  # noqa: BLE001
            continue
        for v in data.values():
            isin = (v.get("instrument_token") or "").split("|")[-1]
            out[isin] = (v.get("last_price"), v.get("prev_ohlc"))
    return out


SIP = {"top": 2, "rv_min": 2.5, "k_atr": 0.35, "chase_r": 0.3}       # the version that passed the year test


def sip_pick(doc, syms, bars5, sipstats, info, L):
    """Stocks in Play: the top 2 by first-candle relative volume; a stop order above/below that candle."""
    rows = []
    for s in syms:
        b = bars5.get(s) or []
        st = sipstats.get(s)
        if not b or not st or I.clock(b[0]["t"]).time() != datetime.time(9, 15) or b[0]["c"] < config.MIN_PRICE:
            continue
        b0 = b[0]
        rv = b0["v"] / st["avg_first_vol"] if st["avg_first_vol"] else 0
        if rv < SIP["rv_min"] or b0["c"] == b0["o"]:
            continue
        rows.append((rv, s, b0, st["atr"]))
    rows.sort(key=lambda r: -r[0])
    made = []
    for rv, s, b0, atr in rows[:SIP["top"]]:
        side = "buy" if b0["c"] > b0["o"] else "sell"
        Lg = side == "buy"
        trig = I.tick(b0["h"] + 0.05 if Lg else b0["l"] - 0.05)
        risk = round(SIP["k_atr"] * atr, 2)
        nfo = info.get(s, {})
        t = {"id": "%s-sip-%d" % (s[:-3], b0["t"]), "n": len(doc["trades"]) + 1, "symbol": s, "name": nfo.get("name", s[:-3]),
             "industry": nfo.get("industry", ""), "setup": "stocks_in_play", "tested": True,
             "setup_name": "Stocks in Play: opening-range breakout (passed the year test)",
             "why": "Its first 5 minutes traded %.1f× its usual volume (the most unusual in the Nifty 500 today). The first candle was %s, so %s %s its %s of ₹%s"
                    % (rv, "green" if Lg else "red", "buy" if Lg else "short", "above" if Lg else "below", "high" if Lg else "low",
                       b0["h"] if Lg else b0["l"]),
             "side": side, "trigger": trig, "signal_price": trig, "risk": risk, "stop": I.tick(trig - risk if Lg else trig + risk),
             "target": None, "chase_limit": I.tick(trig + SIP["chase_r"] * risk if Lg else trig - SIP["chase_r"] * risk),
             "rv": round(rv, 1), "strength": round(rv, 2), "signal_t": b0["t"], "signal_time": "09:20", "exit_by": "15:15",
             "alert_time": L.now_ist().strftime("%H:%M"), "alert_ts": int(time.time()), "volume_x": round(rv, 1),
             "qty": {str(a): I.qty_for(trig, a) for a in config.AMOUNTS}, "status": "waiting"}
        doc["trades"].append(t)
        made.append(t)
        L.log("STOCKS IN PLAY: %s %s trigger %.2f stop %.2f (RV %.1f)" % (side.upper(), s, trig, t["stop"], rv))
    doc["sip"] = {"time": L.now_ist().strftime("%H:%M"), "picked": [t["symbol"] for t in made],
                  "candidates": len(rows), "rules": SIP}
    return made


BOARD = {"at": datetime.time(9, 45), "until": datetime.time(9, 52), "top": 1, "k_atr": 0.35}   # passed the year test


def board_pick(doc, day, by_isin, info, sipstats, L, at=None):
    """Board pick: at 9:45 the single strongest stock on the market board (biggest one-directional move from
    the open against its usual daily range): buy if up, short if down, stop 0.35x its daily range, out at 3:15."""
    rows = []
    for isin, x in day.items():
        s = by_isin.get(isin)
        st = (sipstats or {}).get(s)
        if not s or not st or not st.get("avg_range") or not x.get("c") or x["c"] < config.MIN_PRICE:
            continue
        sc = strength(x["o"], x["h"], x["l"], x["c"], st["avg_range"])
        if sc:
            rows.append((abs(sc), sc, s, x, st))
    rows.sort(key=lambda r: -r[0])
    made = []
    for _, sc, s, x, st in rows[:BOARD["top"]]:
        side = "buy" if sc > 0 else "sell"
        Lg = side == "buy"
        lp = x["c"]
        risk = round(BOARD["k_atr"] * st["atr"], 2)
        now = at or time.time()
        flat = datetime.datetime.combine(I.clock(now).date(), I.FLAT, I.clock(now).tzinfo).timestamp()
        nfo = info.get(s, {})
        t = {"id": "%s-board-%d" % (s[:-3], int(now)), "n": len(doc["trades"]) + 1, "symbol": s, "name": nfo.get("name", s[:-3]),
             "industry": nfo.get("industry", ""), "setup": "board_pick", "tested": True,
             "setup_name": "Board pick: strongest stock at 9:45 (passed the year test)",
             "why": "At 9:45 it had moved %.2f× its usual daily range %s since the open, in one clear direction: the strongest in the Nifty 500"
                    % (abs(sc), "up" if Lg else "down"),
             "side": side, "signal_price": round(lp, 2), "risk": risk, "stop": I.tick(lp - risk if Lg else lp + risk), "target": None,
             "chase_limit": I.tick(lp + 0.3 * risk if Lg else lp - 0.3 * risk), "strength": round(sc, 2), "score": round(sc, 2),
             "signal_t": int(now) - int(now) % 300, "signal_time": I.clock(now).strftime("%H:%M"), "alert_time": I.clock(now).strftime("%H:%M"),
             "alert_ts": int(now), "qty": {str(a): I.qty_for(lp, a) for a in config.AMOUNTS}, "status": "open", "entry": round(lp, 2),
             "entry_ts": int(now) - (60 if at else 0), "entry_time": I.clock(now).strftime("%H:%M"), "deadline_ts": int(flat), "exit_by": "15:15",
             "now": round(lp, 2), "R": 0.0}
        if at:
            t["late"] = ("The finder started late today (%s), so this pick was rebuilt from the 9:45 prices. The entry is the 9:45 price: "
                         "check the price now before you enter." % L.now_ist().strftime("%H:%M"))
        L.set_money(t, {"status": "open", "entry": lp, "now": lp})
        doc["trades"].append(t)
        made.append(t)
        L.log("BOARD PICK: %s %s at %.2f stop %.2f (strength %+.2f)" % (side.upper(), s, lp, t["stop"], sc))
    doc["board_pick"] = {"time": I.clock(at).strftime("%H:%M") if at else L.now_ist().strftime("%H:%M"), "picked": [t["symbol"] for t in made],
                         "rules": {k: str(v) for k, v in BOARD.items()}}
    if at:
        doc["board_pick"]["late"] = L.now_ist().strftime("%H:%M")
    return made


def board_late(doc, bars5, syms, by_isin, info, sipstats, prm, L, today):
    """The finder started after 9:52 (GitHub can start a run an hour late): rebuild the 9:45 board from the
    5-minute bars, take the pick at the 9:45 price, then replay the bars since to see if the stop was hit."""
    at = datetime.datetime.combine(today, BOARD["at"], I.clock(time.time()).tzinfo).timestamp()
    isin = {s: i for i, s in by_isin.items()}
    day = {}
    for s in syms:
        b = [x for x in bars5.get(s) or [] if x["t"] < at]
        if len(b) >= 6 and s in isin:                         # 9:15 to 9:40 bars: the whole first half hour
            day[isin[s]] = {"o": b[0]["o"], "h": max(x["h"] for x in b), "l": min(x["l"] for x in b), "c": b[-1]["c"]}
    if len(day) < 0.8 * len(syms):
        return []
    made = board_pick(doc, day, by_isin, info, sipstats, L, at=at)
    for t in made:
        for b in bars5.get(t["symbol"]) or []:
            if b["t"] >= at and t["status"] == "open":
                manage(t, b, None, prm, L)
    return made


def sip_watch(t, lp, L):
    """A waiting stop order: fills when the price crosses the trigger (orders live from 9:25), skipped if it
    already ran more than 0.3R past it, cancelled if not triggered by 2:30. True if anything changed."""
    now_t = L.now_ist().time()
    if now_t < datetime.time(9, 25) or lp is None:
        return False
    Lg = t["side"] == "buy"
    if now_t >= datetime.time(14, 30):
        t.update(status="skipped", why_skipped="not triggered by 2:30 PM: order cancelled")
        return True
    if not t.get("armed"):                      # the order goes in at 9:25: skip if the price already ran away
        if (lp > t["chase_limit"]) if Lg else (lp < t["chase_limit"]):
            t.update(status="skipped", why_skipped="the price was already past the trigger by more than 0.3 of the risk at 9:25")
            return True
        t["armed"] = True
    crossed = lp >= t["trigger"] if Lg else lp <= t["trigger"]
    if not crossed:
        return False
    now = time.time()
    flat = datetime.datetime.combine(I.clock(now).date(), I.FLAT, I.clock(now).tzinfo).timestamp()
    t.update(status="open", entry=round(lp, 2), entry_ts=int(now), entry_time=I.clock(int(now)).strftime("%H:%M"),
             deadline_ts=int(flat), stop=I.tick(lp - t["risk"] if Lg else lp + t["risk"]), now=round(lp, 2), R=0.0)
    L.set_money(t, {"status": "open", "entry": lp, "now": lp})
    L.log("FILLED stocks in play %s %s at %.2f" % (t["side"].upper(), t["symbol"], lp))
    return True


def run(doc, syms, info, prev, prm, until, L, sipstats=None):
    """L is engine.live (scan helpers, writing live.json)."""
    by_isin = {market.ISIN[s]: s for s in syms}
    keys = ["NSE_EQ|" + market.ISIN[s] for s in syms]
    today = L.now_ist().date()
    L.log("Real-time mode: %d stocks, a price update every %ds" % (len(syms), POLL))
    bars5 = {}
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for s, sess in zip(syms, ex.map(L.fetch_intraday, syms)):     # today's completed 5-minute bars so far
            cutoff = time.time() - I.STEP
            bars5[s] = [b for b in (sess or {}).get(today, []) if b["t"] <= cutoff] if sess else []
    sip_done = any(t.get("setup") == "stocks_in_play" for t in doc["trades"])
    if not sip_done and L.now_ist().time() >= datetime.time(9, 20) and sipstats:
        sip_pick(doc, syms, bars5, sipstats, info, L)
        sip_done = True
    mins = {s: {} for s in syms}
    last = {}
    done_windows = set()
    started = int(time.time())
    first_window = started - started % I.STEP                         # minutes before we started are missing here
    trades = doc["trades"]
    for t in trades:                                                    # carried over from the 5-minute mode
        if t["status"] == "pending":
            t.update(status="skipped", why_skipped="carried over between modes")
        if t["status"] == "open" and "entry_ts" not in t:
            t["entry_ts"] = t["signal_t"] + I.STEP
            t["deadline_ts"] = t["entry_ts"] + prm["hold_bars"] * I.STEP
    last_write = 0
    changed = True
    last_board = 0
    try:
        fut = fno.prev_day(fno.futures(today, L.log), today, L.log)
    except Exception as e:  # noqa: BLE001 - open interest is extra
        L.log("F&O open interest off today: %s" % e)
        fut = {}
    board_done = any(t.get("setup") == "board_pick" for t in doc["trades"]) or bool((doc.get("board_pick") or {}).get("time"))
    if not board_done and L.now_ist().time() >= BOARD["until"] and sipstats:
        try:
            if board_late(doc, bars5, syms, by_isin, info, sipstats, prm, L, today):
                L.log("Board pick rebuilt from the 9:45 prices (the finder started late)")
        except Exception as e:  # noqa: BLE001
            L.log("Board pick rebuild failed: %s" % e)
        board_done = bool((doc.get("board_pick") or {}).get("time"))
    doc.update(mode="real-time", poll_seconds=POLL)
    while True:
        n = L.now_ist()
        if n >= until or n.time() >= datetime.time(15, 20):
            break
        t0 = time.time()
        nt = L.now_ist().time()
        if not board_done and BOARD["at"] <= nt < BOARD["until"] and sipstats:
            try:
                board_pick(doc, batch_day(keys), by_isin, info, sipstats, L)
                changed = True
            except Exception as e:  # noqa: BLE001
                L.log("Board pick failed: %s" % e)
            board_done = True
        elif not board_done and nt >= BOARD["until"]:
            doc["board_pick"] = {"time": None, "picked": [], "missed": "the 9:45 prices could not be rebuilt today"}
            board_done = True
        if t0 - last_board >= 60 and L.now_ist().time() >= datetime.time(9, 16):
            try:
                dd = batch_day(keys)
                oi = fno.live(fut, UP) if fut else {}
                doc["board"] = board(dd, by_isin, info, sipstats, prev, oi)
                market_extras(doc, dd, by_isin, info, sipstats, prev, bars5, oi)
                changed = True
            except Exception as e:  # noqa: BLE001 - the board is extra
                L.log("Market board failed: %s" % e)
            last_board = t0
        try:
            q = batch(keys)
        except urllib.error.HTTPError as e:
            L.log("Upstox refused the token (HTTP %d): back to 5-minute mode" % e.code)
            return False
        now = time.time()
        for isin, (lp, c) in q.items():
            s = by_isin.get(isin)
            if not s:
                continue
            if lp:
                last[s] = lp
            if c and c.get("ts"):
                ts = int(c["ts"]) // 1000
                if ts not in mins[s]:
                    mins[s][ts] = {"t": ts, "o": c["open"], "h": c["high"], "l": c["low"], "c": c["close"], "v": c.get("volume") or 0}
                    for t in trades:
                        if t["symbol"] == s and t["status"] == "open":
                            changed |= manage(t, mins[s][ts], None, prm, L)
        for t in trades:                                                # every price update
            if t["status"] == "open" and t["symbol"] in last:
                changed |= manage(t, None, last[t["symbol"]], prm, L)
            elif t["status"] == "waiting":
                changed |= sip_watch(t, last.get(t["symbol"]), L)
        # a 5-minute window just ended: roll up and look for setups
        w = int(now) - int(now) % I.STEP - I.STEP
        have = sum(1 for s in syms if sum(1 for k in mins[s] if w <= k < w + I.STEP) == 5)
        if w not in done_windows and now >= w + I.STEP + 2 and (have >= 0.97 * len(syms) or now >= w + I.STEP + 15
                                                                   or w < first_window + I.STEP):
            done_windows.add(w)
            cands = []
            for s in syms:
                m = [mins[s][k] for k in sorted(mins[s]) if w <= k < w + I.STEP]
                if len(m) == 5 and w >= first_window + I.STEP:
                    b = {"t": w, "o": m[0]["o"], "h": max(x["h"] for x in m), "l": min(x["l"] for x in m), "c": m[-1]["c"],
                         "v": sum(x["v"] for x in m)}
                else:                                                   # missed a minute: ask for the 5-minute bars
                    sess = L.fetch_intraday(s)
                    got = [x for x in (sess or {}).get(today, []) if x["t"] == w] if sess else []
                    if not got:
                        continue
                    b = got[0]
                if bars5[s] and bars5[s][-1]["t"] >= w:
                    continue
                bars5[s].append(b)
                cands += L.candidates(doc, s, bars5[s], prev.get(s), prm)
            if not sip_done and sipstats and I.clock(w).time() == datetime.time(9, 15):
                sip_pick(doc, syms, bars5, sipstats, info, L)
                sip_done = changed = True
            new = L.take(doc, cands, info, prm, live_price=last)
            changed |= bool(new)
            doc["last_check"] = L.now_ist().strftime("%H:%M:%S")
            doc["totals"] = L.totals(trades)
        if changed or now - last_write >= WRITE_EVERY:
            doc["totals"] = L.totals(trades)
            doc.update(status="running", updated_at=L.now_ist().strftime("%H:%M:%S"), stocks_answered=len(q),
                       next_check="live")
            L.write_live(doc)
            last_write, changed = now, False
        time.sleep(max(0.5, POLL - (time.time() - t0)))
    return True


def manage(t, candle, lp, prm, L):
    """Stop, target or time on a new 1-minute candle (after the entry minute) or a new price. True if it closed."""
    Lg = t["side"] == "buy"
    now = time.time()
    if candle is not None:
        if candle["t"] < t["entry_ts"] - t["entry_ts"] % 60 + 60:
            return False
        lo, hi, px_t = candle["l"], candle["h"], candle["t"]
    else:
        lo = hi = lp
        px_t = now
    hit_stop = (lo <= t["stop"]) if Lg else (hi >= t["stop"])
    hit_tgt = t.get("target") is not None and ((hi >= t["target"]) if Lg else (lo <= t["target"]))
    deadline = t["deadline_ts"]
    if hit_stop:
        x, why = t["stop"], "stop"
    elif hit_tgt:
        x, why = t["target"], "target"
    elif now >= deadline and lp is not None:
        x, why = lp, "time" if L.now_ist().time() < I.FLAT else "3:15"
    else:
        if lp is not None:
            t["now"] = round(lp, 2)
            t["R"] = round(((lp - t["entry"]) if Lg else (t["entry"] - lp)) / t["risk"], 2)
            L.set_money(t, {"status": "open", "entry": t["entry"], "now": lp})
        return False
    t.update(status="closed", exit=round(x, 2), exit_time=I.clock(int(px_t)).strftime("%H:%M"), reason=why,
             R=round(((x - t["entry"]) if Lg else (t["entry"] - x)) / t["risk"], 2), exit_t=int(now))
    t.pop("now", None)
    L.set_money(t, {"status": "closed", "entry": t["entry"], "exit": x})
    t["result"] = "right" if t["money"].get(str(config.PER_TRADE), {}).get("net", 0) > 0 else "wrong"
    L.log("CLOSED %s %s %s at %.2f (%+.2fR)" % (t["side"].upper(), t["symbol"], why, x, t["R"]))
    return True
