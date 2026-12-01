"""Live trades during the day: the setups, the exit rules and the money, shared by the live scanner
(engine/live.py, every 5 minutes on market days) and the year test (engine/livetest.py), so the test
and the live app run exactly the same rules.

A signal fires on a COMPLETED 5-minute bar. Because free data arrives a minute or two late, the trade
is entered at the NEXT bar's open, and skipped if that open has already run more than CHASE_R of the
risk past the signal price. Stop and target are fixed prices, set from the signal bar:
    stop   = signal close -/+ max(STOP_MIN_PCT of the price, STOP_ATR x the average 5-minute range), capped at STOP_MAX_PCT
    target = signal close +/- TARGET_R x that risk
    time   = out at the close of the HOLD_BARS-th bar after entry (1 hour by default), and always by 3:15 PM.
A bar that touches both the stop and the target counts as the stop.
"""

import datetime
import math

from . import config, sim

STEP = 300
OPEN = datetime.time(9, 15)
FIRST_SIGNAL = datetime.time(9, 30)
LAST_SIGNAL = datetime.time(14, 30)
FLAT = datetime.time(15, 15)

P = {  # the live defaults; the year test tries others and the live scanner adopts the one that passed
    "target_r": 1.5, "hold_bars": 12, "stop_min_pct": 0.35, "stop_max_pct": 0.9, "stop_atr": 1.2, "chase_r": 0.3,
    "setups": ["vwap_bounce", "momentum_burst", "orb_volume", "squeeze_break"],
    "max_open": 99, "max_per_day": config.LIVE_MAX_PER_DAY, "new_per_check": config.LIVE_NEW_PER_CHECK,
    "daily_stop": config.DAILY_STOP, "cooldown_bars": 6,
}
NAMES = {"vwap_bounce": "VWAP bounce in a trend", "momentum_burst": "Momentum burst to a new day high/low",
         "orb_volume": "Opening-range breakout on volume", "squeeze_break": "Breakout from a quiet midday range"}
WHY = {"vwap_bounce": "Trending all morning, pulled back to the day's average price (VWAP) and bounced on rising volume",
       "momentum_burst": "A big 5-minute bar on heavy volume made a new day %s",
       "orb_volume": "Broke the first 15 minutes' range on above-normal volume",
       "squeeze_break": "Quiet for two hours in a tight range, then broke out on heavy volume"}


def clock(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).astimezone(
        datetime.timezone(datetime.timedelta(hours=5, minutes=30)))


def features(prev, bars):
    """Per-bar numbers for one session: VWAP, EMA20 (carried from the previous session), the average
    range and volume of the 20 bars before each bar (reaching back into the previous session)."""
    allb = (prev or [])[-20:] + bars
    k = len(allb) - len(bars)
    ema, out, pv, vv = None, [], 0.0, 0.0
    for b in (prev or [])[-40:]:
        ema = b["c"] if ema is None else ema + (b["c"] - ema) * 2 / 21
    for i, b in enumerate(bars):
        j = k + i
        win = allb[max(0, j - 20):j]
        rng = sum(x["h"] - x["l"] for x in win) / len(win) if win else b["h"] - b["l"]
        vol = sum(x["v"] for x in win) / len(win) if win else b["v"]
        typ = (b["h"] + b["l"] + b["c"]) / 3
        pv += typ * b["v"]
        vv += b["v"]
        ema_before = ema
        ema = b["c"] if ema is None else ema + (b["c"] - ema) * 2 / 21
        out.append({"vwap": pv / vv if vv else typ, "ema": ema, "ema_before": ema_before if ema_before is not None else b["c"],
                    "rng": max(rng, 1e-9), "vol": max(vol, 1.0)})
    return out


def signals_at(i, bars, f, enabled):
    """[(setup, side, strength)] firing on completed bar i of the session."""
    b, x = bars[i], f[i]
    t = clock(b["t"]).time()
    if not (FIRST_SIGNAL <= t <= LAST_SIGNAL) or i < 3:
        return []
    out = []
    body_up, body_dn = b["c"] > b["o"], b["c"] < b["o"]
    vr = b["v"] / x["vol"]
    rr = (b["h"] - b["l"]) / x["rng"]
    hi_before = max(y["h"] for y in bars[:i])
    lo_before = min(y["l"] for y in bars[:i])
    if "vwap_bounce" in enabled and i >= 12 and t >= datetime.time(10, 0):
        above = sum(1 for k in range(i - 12, i) if bars[k]["c"] > f[k]["vwap"])
        rising = x["ema"] > f[i - 6]["ema"]
        if above >= 10 and rising and b["l"] <= x["vwap"] * 1.001 and b["c"] > x["vwap"] and body_up and vr >= 1.2:
            out.append(("vwap_bounce", "buy", vr))
        below = sum(1 for k in range(i - 12, i) if bars[k]["c"] < f[k]["vwap"])
        falling = x["ema"] < f[i - 6]["ema"]
        if below >= 10 and falling and b["h"] >= x["vwap"] * 0.999 and b["c"] < x["vwap"] and body_dn and vr >= 1.2:
            out.append(("vwap_bounce", "sell", vr))
    if "momentum_burst" in enabled and t >= datetime.time(9, 45) and rr >= 2.0 and vr >= 2.5:
        span = b["h"] - b["l"]
        if b["c"] > hi_before and b["c"] > x["vwap"] and (b["c"] - b["l"]) >= 0.75 * span:
            out.append(("momentum_burst", "buy", vr * rr))
        if b["c"] < lo_before and b["c"] < x["vwap"] and (b["h"] - b["c"]) >= 0.75 * span:
            out.append(("momentum_burst", "sell", vr * rr))
    if "orb_volume" in enabled and t <= datetime.time(11, 30):
        orh, orl = max(y["h"] for y in bars[:3]), min(y["l"] for y in bars[:3])
        first_up = all(bars[k]["c"] <= orh for k in range(3, i))
        first_dn = all(bars[k]["c"] >= orl for k in range(3, i))
        if b["c"] > orh and first_up and vr >= 1.5 and body_up:
            out.append(("orb_volume", "buy", vr))
        if b["c"] < orl and first_dn and vr >= 1.5 and body_dn:
            out.append(("orb_volume", "sell", vr))
    if "squeeze_break" in enabled and t >= datetime.time(11, 0) and i >= 25:
        box = bars[i - 24:i]
        bh, bl = max(y["h"] for y in box), min(y["l"] for y in box)
        if (bh - bl) <= 4.0 * x["rng"] and vr >= 2.0:
            if b["c"] > bh and body_up:
                out.append(("squeeze_break", "buy", vr))
            if b["c"] < bl and body_dn:
                out.append(("squeeze_break", "sell", vr))
    return out


def tick(p):
    return round(round(p / 0.05) * 0.05, 2)


def plan(setup, side, sig_bar, x, prm=None):
    prm = prm or P
    c = sig_bar["c"]
    risk = max(c * prm["stop_min_pct"] / 100, prm["stop_atr"] * x["rng"])
    risk = min(risk, c * prm["stop_max_pct"] / 100)
    L = side == "buy"
    return {"setup": setup, "side": side, "signal_price": round(c, 2), "risk": round(risk, 2),
            "stop": tick(c - risk if L else c + risk), "target": tick(c + prm["target_r"] * risk if L else c - prm["target_r"] * risk),
            "chase_limit": tick(c + prm["chase_r"] * risk if L else c - prm["chase_r"] * risk)}


def walk(p, bars, j, prm=None):
    """Enter at bars[j].open (the bar after the signal) and manage to the exit. Returns the trade, or
    {'status': 'skipped'} when the open ran past the chase limit or already past the stop."""
    prm = prm or P
    if j >= len(bars):
        return None                                   # not entered yet (live: the next bar is not out)
    L = p["side"] == "buy"
    e = bars[j]["o"]
    if (L and (e > p["chase_limit"] or e <= p["stop"])) or (not L and (e < p["chase_limit"] or e >= p["stop"])):
        return {"status": "skipped", "why": "price ran past the entry zone before the alert could be used", "entry_time": bars[j]["t"]}
    last = j + prm["hold_bars"] - 1
    for k in range(j, len(bars)):
        b = bars[k]
        tt = clock(b["t"]).time()
        hit_stop = b["l"] <= p["stop"] if L else b["h"] >= p["stop"]
        hit_tgt = b["h"] >= p["target"] if L else b["l"] <= p["target"]
        if hit_stop:
            return done(p, e, bars[j]["t"], p["stop"], b["t"], "stop")
        if hit_tgt:
            return done(p, e, bars[j]["t"], p["target"], b["t"], "target")
        end_t = (clock(b["t"]) + datetime.timedelta(minutes=5)).time()
        if k >= last or end_t >= FLAT:
            return done(p, e, bars[j]["t"], b["c"], b["t"] + STEP, "time" if k >= last else "3:15")
    return {"status": "open", "entry": round(e, 2), "entry_time": bars[j]["t"], "now": bars[-1]["c"],
            "bars_held": len(bars) - j, "R": round(((bars[-1]["c"] - e) if L else (e - bars[-1]["c"])) / p["risk"], 2)}


def done(p, e, et, x, xt, why):
    L = p["side"] == "buy"
    r = ((x - e) if L else (e - x)) / p["risk"]
    return {"status": "closed", "entry": round(e, 2), "entry_time": et, "exit": round(x, 2), "exit_time": xt,
            "reason": why, "R": round(r, 2)}


def money(p, res, amount):
    """₹ for one trade with `amount` of your money (5x intraday), after slippage and Groww charges."""
    if not res or res.get("status") not in ("closed", "open"):
        return None
    x = res.get("exit", res.get("now"))
    return sim.trade({"side": p["side"], "entry": res["entry"], "outcome": {"exit": x}}, amount)


def qty_for(price, amount):
    return math.floor(amount * config.LEVERAGE / price)
