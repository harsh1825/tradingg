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

from . import config, intraday as I, market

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


def board(day, by_isin, info, sipstats, prev=None):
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
        rows.append({"s": s[:-3], "score": sc, "chg": chg, "ltp": x["c"]})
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


def board_pick(doc, day, by_isin, info, sipstats, L):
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
        now = time.time()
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
             "entry_ts": int(now), "entry_time": I.clock(now).strftime("%H:%M"), "deadline_ts": int(flat), "exit_by": "15:15",
             "now": round(lp, 2), "R": 0.0}
        L.set_money(t, {"status": "open", "entry": lp, "now": lp})
        doc["trades"].append(t)
        made.append(t)
        L.log("BOARD PICK: %s %s at %.2f stop %.2f (strength %+.2f)" % (side.upper(), s, lp, t["stop"], sc))
    doc["board_pick"] = {"time": L.now_ist().strftime("%H:%M"), "picked": [t["symbol"] for t in made], "rules": {k: str(v) for k, v in BOARD.items()}}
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
    board_done = any(t.get("setup") == "board_pick" for t in doc["trades"]) or bool(doc.get("board_pick"))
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
            doc["board_pick"] = {"time": None, "picked": [], "missed": "the finder started after 9:52 today"}
            board_done = True
        if t0 - last_board >= 60 and L.now_ist().time() >= datetime.time(9, 16):
            try:
                doc["board"] = board(batch_day(keys), by_isin, info, sipstats, prev)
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
