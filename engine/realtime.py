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
WRITE_EVERY = 20    # seconds between posts of live.json when nothing new happened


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


def run(doc, syms, info, prev, prm, until, L):
    """L is engine.live (scan helpers, writing live.json)."""
    by_isin = {market.ISIN[s]: s for s in syms}
    keys = ["NSE_EQ|" + market.ISIN[s] for s in syms]
    today = L.now_ist().date()
    L.log("Real-time mode: %d stocks, a price update every %ds" % (len(syms), POLL))
    bars5 = {}
    for s, sess in zip(syms, map(L.fetch_intraday, syms)):          # today's completed 5-minute bars so far
        cutoff = time.time() - I.STEP
        bars5[s] = [b for b in (sess or {}).get(today, []) if b["t"] <= cutoff] if sess else []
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
    doc.update(mode="real-time", poll_seconds=POLL)
    while True:
        n = L.now_ist()
        if n >= until or n.time() >= datetime.time(15, 20):
            break
        t0 = time.time()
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
    hit_tgt = (hi >= t["target"]) if Lg else (lo <= t["target"])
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
