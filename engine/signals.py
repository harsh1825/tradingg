"""Intraday signals for one stock, worked out from 5-minute bars, the same way live and in the year test.

Ideas from order-flow dashboards (Tredye, OrderBlock): strength against Nifty, sector strength, VWAP,
the busiest price of the day (point of control), the buying share of volume, volume delta, multi-timeframe
RSI and the room left to the next level, plus market-wide day filters. Each one is only a description
until the year test (engine/signaltest.py) shows whether it adds money to a tested method.

A bar is {"t", "o", "h", "l", "c", "v"}. All functions only look at bars up to "now" (no peeking).
"""


def _tp(b):
    return (b["h"] + b["l"] + b["c"]) / 3.0


def vwap(bars):
    v = sum(b["v"] for b in bars)
    if v <= 0:
        return sum(b["c"] for b in bars) / len(bars)
    return sum(_tp(b) * b["v"] for b in bars) / v


def poc(bars):
    """The busiest price of the session so far: volume per price bucket (0.1% of price), the fullest bucket."""
    c = bars[-1]["c"]
    step = max(0.05, c * 0.001)
    vol = {}
    for b in bars:
        lo, hi = int(b["l"] / step), int(b["h"] / step)
        n = max(1, hi - lo + 1)
        for k in range(lo, hi + 1):
            vol[k] = vol.get(k, 0.0) + (b["v"] or 1) / n          # spread the bar's volume over its range
    k = max(vol, key=lambda x: (vol[x], -abs(x * step - c)))
    return (k + 0.5) * step


def buy_part(b):
    """Buying part of a bar's volume, estimated from where it closed in its range (no tick data in candles)."""
    rng = b["h"] - b["l"]
    return b["v"] * ((b["c"] - b["l"]) / rng if rng > 0 else 0.5)


def buy_share(bars):
    v = sum(b["v"] for b in bars)
    return sum(buy_part(b) for b in bars) / v if v > 0 else 0.5


def delta(bars):
    """(buying - selling) / volume over these bars: -1 all selling ... +1 all buying."""
    v = sum(b["v"] for b in bars)
    return sum(2 * buy_part(b) - b["v"] for b in bars) / v if v > 0 else 0.0


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gain = loss = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gain += max(d, 0)
        loss += max(-d, 0)
    gain, loss = gain / n, loss / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        gain = (gain * (n - 1) + max(d, 0)) / n
        loss = (loss * (n - 1) + max(-d, 0)) / n
    if loss == 0:
        return 100.0
    return 100 - 100 / (1 + gain / loss)


def resample(bars, k):
    """5-minute bars -> k*5-minute bars, counted from the session's first bar."""
    out = []
    for i in range(0, len(bars), k):
        g = bars[i:i + k]
        out.append({"t": g[0]["t"], "o": g[0]["o"], "h": max(b["h"] for b in g), "l": min(b["l"] for b in g),
                    "c": g[-1]["c"], "v": sum(b["v"] for b in g)})
    return out


def levels(prev):
    """Yesterday's high, low, close and the floor pivots from them."""
    h, l, c = max(b["h"] for b in prev), min(b["l"] for b in prev), prev[-1]["c"]
    p = (h + l + c) / 3
    return {"pdh": h, "pdl": l, "pc": c, "P": p, "R1": 2 * p - l, "S1": 2 * p - h, "R2": p + (h - l), "S2": p - (h - l)}


def room(c, side, lv, atr, today_hi=None, today_lo=None):
    """How far (in daily ATRs) to the nearest level in the trade's direction. 9 = nothing in the way."""
    s = 1 if side == "buy" else -1
    ahead = [v for v in lv.values() if s * (v - c) > 0.02 * atr]
    if s > 0 and today_hi and today_hi > c:
        ahead.append(today_hi)
    if s < 0 and today_lo and today_lo < c:
        ahead.append(today_lo)
    return round(min(s * (v - c) for v in ahead) / atr, 2) if ahead and atr else 9.0


def value_area(bars, share=0.7):
    """(low, high) of the price range holding 70% of the session's volume, grown out from the busiest price."""
    c = bars[-1]["c"]
    step = max(0.05, c * 0.001)
    vol = {}
    for b in bars:
        lo, hi = int(b["l"] / step), int(b["h"] / step)
        n = max(1, hi - lo + 1)
        for k in range(lo, hi + 1):
            vol[k] = vol.get(k, 0.0) + (b["v"] or 1) / n
    tot = sum(vol.values())
    k0 = max(vol, key=lambda x: vol[x])
    lo = hi = k0
    got = vol[k0]
    while got < share * tot and (lo - 1 in vol or hi + 1 in vol):
        a, b = vol.get(lo - 1, -1), vol.get(hi + 1, -1)
        if a >= b:
            lo -= 1
            got += max(a, 0)
        else:
            hi += 1
            got += max(b, 0)
    return lo * step, (hi + 1) * step


def ema(vals, n):
    if not vals:
        return None
    k = 2 / (n + 1)
    e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e


def supertrend(bars, n=10, mult=3.0):
    """Direction of SuperTrend(n, mult) after the last bar: +1 up, -1 down, 0 not enough bars."""
    if len(bars) < n + 2:
        return 0
    trs = [bars[0]["h"] - bars[0]["l"]] + [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(bars, bars[1:])]
    atr = sum(trs[:n]) / n
    up_band = dn_band = None
    d = 1
    for i in range(n, len(bars)):
        atr = (atr * (n - 1) + trs[i]) / n
        mid = (bars[i]["h"] + bars[i]["l"]) / 2
        ub, lb = mid + mult * atr, mid - mult * atr
        if up_band is not None:
            ub = ub if (ub < up_band or bars[i - 1]["c"] > up_band) else up_band
            lb = lb if (lb > dn_band or bars[i - 1]["c"] < dn_band) else dn_band
        c = bars[i]["c"]
        if up_band is not None:
            if d == 1 and c < lb:
                d = -1
            elif d == -1 and c > ub:
                d = 1
        up_band, dn_band = ub, lb
    return d


def structure(bars, w=2):
    """Swing structure from the last two swing highs and lows: +1 higher highs and higher lows, -1 lower highs and
    lower lows, 0 mixed or not enough swings."""
    hs, ls = [], []
    for i in range(w, len(bars) - w):
        win = bars[i - w:i + w + 1]
        if bars[i]["h"] == max(b["h"] for b in win):
            hs.append(bars[i]["h"])
        if bars[i]["l"] == min(b["l"] for b in win):
            ls.append(bars[i]["l"])
    if len(hs) < 2 or len(ls) < 2:
        return 0
    if hs[-1] > hs[-2] and ls[-1] > ls[-2]:
        return 1
    if hs[-1] < hs[-2] and ls[-1] < ls[-2]:
        return -1
    return 0


def daily_of(session):
    return {"o": session[0]["o"], "h": max(b["h"] for b in session), "l": min(b["l"] for b in session), "c": session[-1]["c"],
            "v": sum(b["v"] for b in session), "t": session[0]["t"]}


def daily_feats(daily, c, side, nifty_daily=None, n_c=None):
    """Multi-day features from earlier daily bars (oldest first, today not included) and today's price c."""
    s = 1 if side == "buy" else -1
    out = {}
    if len(daily) >= 15:
        closes = [d["c"] for d in daily] + [c]
        r = rsi(closes[-60:])
        out["rsi_d"] = round(r, 1) if r is not None else None
        trs = [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(daily, daily[1:])]
        a14 = sum(trs[-14:]) / 14
        a60 = sum(trs[-60:]) / len(trs[-60:])
        out["calm"] = round(a14 / a60, 3) if a60 else None
        out["move_atr"] = round(abs(c - daily[-1]["c"]) / a14, 2) if a14 else None
        out["st_d"] = supertrend(daily[-60:] + [{"h": max(c, daily[-1]["c"]), "l": min(c, daily[-1]["c"]), "c": c}])
        out["struct_d"] = structure(daily[-40:])
        out["sma50"] = round((c / (sum(closes[-51:-1]) / len(closes[-51:-1])) - 1) * 100, 2)
        if len(daily) >= 6:
            out["ret5"] = round((c / daily[-5]["c"] - 1) * 100, 2)
        if len(daily) >= 60:
            out["ret60"] = round((c / daily[-60]["c"] - 1) * 100, 2)
    if nifty_daily and n_c:
        if "ret5" in out and len(nifty_daily) >= 6:
            out["rs5"] = round(out["ret5"] - (n_c / nifty_daily[-5]["c"] - 1) * 100, 2)
        if "ret60" in out and len(nifty_daily) >= 60:
            out["rs60"] = round(out["ret60"] - (n_c / nifty_daily[-60]["c"] - 1) * 100, 2)
    return out


def snapshot(bars, prev_sessions, atr, side, nifty=None, nifty_prev_close=None, vbase=None, daily=None, nifty_daily=None):
    """Every signal for one stock at the close of bars[-1].
    bars: today's 5-minute bars so far; prev_sessions: earlier sessions (oldest first, at least 1);
    nifty: Nifty 50's 5-minute bars today up to the same time (optional)."""
    s = 1 if side == "buy" else -1
    c, o = bars[-1]["c"], bars[0]["o"]
    prev = prev_sessions[-1]
    pc = prev[-1]["c"]
    lv = levels(prev)
    vw, pk = vwap(bars), poc(bars)
    closes = [b["c"] for p in prev_sessions[-2:] for b in p] + [b["c"] for b in bars]
    c15 = [b["c"] for p in prev_sessions[-4:] for b in resample(p, 3)] + [b["c"] for b in resample(bars, 3)]
    n = len(bars)
    if vbase:                                    # live: average volume of the first n bars, worked out once a day
        avg_v = vbase[n - 1] if n - 1 < len(vbase) else 0
    else:
        past = [sum(b["v"] for b in p[:n]) for p in prev_sessions[-14:] if len(p) >= n]
        avg_v = sum(past) / len(past) if past else 0
    out = {
        "pct_o": round((c / o - 1) * 100, 3), "pct_pc": round((c / pc - 1) * 100, 3), "gap": round((o / pc - 1) * 100, 3),
        "vwap": round(vw, 2), "vwap_atr": round((c - vw) / atr, 3) if atr else 0,
        "poc": round(pk, 2), "poc_atr": round((c - pk) / atr, 3) if atr else 0,
        "buy_share": round(buy_share(bars), 3), "delta30": round(delta(bars[-6:]), 3),
        "rsi5": None, "rsi15": None,
        "room_atr": room(c, side, lv, atr, max(b["h"] for b in bars[:-1]) if n > 1 else None,
                         min(b["l"] for b in bars[:-1]) if n > 1 else None),
        "rvol": round(sum(b["v"] for b in bars) / avg_v, 2) if avg_v else None,
        "R1": round(lv["R1"], 2), "S1": round(lv["S1"], 2), "pdh": lv["pdh"], "pdl": lv["pdl"],
    }
    r5, r15 = rsi(closes), rsi(c15)
    out["rsi5"] = round(r5, 1) if r5 is not None else None
    out["rsi15"] = round(r15, 1) if r15 is not None else None
    if nifty:
        no = nifty[0]["o"]
        out["n_pct_o"] = round((nifty[-1]["c"] / no - 1) * 100, 3)
        if nifty_prev_close:
            out["n_pct_pc"] = round((nifty[-1]["c"] / nifty_prev_close - 1) * 100, 3)
        out["rs_o"] = round(out["pct_o"] - out["n_pct_o"], 3)
        if "n_pct_pc" in out:
            out["rs_pc"] = round(out["pct_pc"] - out["n_pct_pc"], 3)
    val, vah = value_area(bars)
    out["va"] = 1 if c > vah else (-1 if c < val else 0)
    b15 = [b for p in prev_sessions[-3:] for b in resample(p, 3)] + resample(bars, 3)
    out["st15"] = supertrend(b15)
    e20 = ema([b["c"] for b in b15][-60:], 20)
    out["ema20_15"] = round((c / e20 - 1) * 100, 3) if e20 else 0
    h1 = [b for p in prev_sessions[-4:] for b in resample(p, 12)] + resample(bars, 12)
    r1 = rsi([b["c"] for b in h1])
    out["rsi1h"] = round(r1, 1) if r1 is not None else None
    out["struct_1h"] = structure(h1[-30:])
    if daily:
        out.update(daily_feats(daily, c, side, nifty_daily, nifty[-1]["c"] if nifty else None))
    out["flow"] = flow_count(out, side)
    out["radar"] = radar(out, side)
    return out


def radar(x, side):
    """A candle-only take on Tredye's Radar: VWAP, value area, RSI 15m, 1h swing structure, daily swing structure.
    +1 for each that leans with the trade, -1 against: -5 ... +5."""
    s = 1 if side == "buy" else -1
    sc = (1 if s * x["vwap_atr"] > 0 else -1) + s * x.get("va", 0)
    if x.get("rsi15") is not None:
        sc += 1 if s * (x["rsi15"] - 50) > 0 else -1
    sc += s * x.get("struct_1h", 0) + s * x.get("struct_d", 0)
    return sc


def flow_count(x, side):
    """The 4 order-flow checks that candles can answer (VWAP, busiest price, buy share, delta): how many agree."""
    s = 1 if side == "buy" else -1
    return sum([s * x["vwap_atr"] > 0, s * x["poc_atr"] > 0, s * (x["buy_share"] - 0.5) > 0.03, s * x["delta30"] > 0])


# ---------------------------------------------------------------- the filters the year test tries
# f(x, side, ctx) -> True (keep the trade) / False. x = snapshot(...); ctx = market context at that time:
# {"sector_pct": sector's average % from open, "sector_rank": 1 = strongest for this side,
#  "breadth": share of stocks above yesterday's close, "n_strength": Nifty's one-sided score, "vix": India VIX}

def _s(side):
    return 1 if side == "buy" else -1


FILTERS = {
    "stronger than Nifty (from yesterday's close)": lambda x, sd, c: _s(sd) * x.get("rs_pc", 0) > 0,
    "stronger than Nifty by 1%+": lambda x, sd, c: _s(sd) * x.get("rs_pc", 0) > 1.0,
    "sector moving the same way": lambda x, sd, c: _s(sd) * c.get("sector_pct", 0) > 0,
    "sector in the top 5 for this side": lambda x, sd, c: (c.get("sector_rank") or 99) <= 5,
    "above VWAP (below for shorts)": lambda x, sd, c: _s(sd) * x["vwap_atr"] > 0,
    "beyond the busiest price": lambda x, sd, c: _s(sd) * x["poc_atr"] > 0,
    "buyers' share 53%+ (sellers' for shorts)": lambda x, sd, c: _s(sd) * (x["buy_share"] - 0.5) > 0.03,
    "last 30 min volume delta agrees": lambda x, sd, c: _s(sd) * x["delta30"] > 0,
    "3 of 4 flow checks agree": lambda x, sd, c: x["flow"] >= 3,
    "all 4 flow checks agree": lambda x, sd, c: x["flow"] >= 4,
    "RSI(5m) not stretched (<75 / >25)": lambda x, sd, c: x["rsi5"] is None or (x["rsi5"] < 75 if sd == "buy" else x["rsi5"] > 25),
    "RSI(15m) not stretched (<70 / >30)": lambda x, sd, c: x["rsi15"] is None or (x["rsi15"] < 70 if sd == "buy" else x["rsi15"] > 30),
    "RSI(15m) with the trade (>55 / <45)": lambda x, sd, c: x["rsi15"] is not None and (x["rsi15"] > 55 if sd == "buy" else x["rsi15"] < 45),
    "room to the next level 0.5 ATR+": lambda x, sd, c: x["room_atr"] >= 0.5,
    "room to the next level 1 ATR+": lambda x, sd, c: x["room_atr"] >= 1.0,
    "volume 1.5x usual so far": lambda x, sd, c: (x["rvol"] or 0) >= 1.5,
    "gap the same way": lambda x, sd, c: _s(sd) * x["gap"] > 0,
    "no big gap (under 1%)": lambda x, sd, c: abs(x["gap"]) < 1.0,
    "Nifty moving the same way": lambda x, sd, c: _s(sd) * x.get("n_pct_o", 0) > 0,
    "breadth with the trade": lambda x, sd, c: _s(sd) * (c.get("breadth", 0.5) - 0.5) > 0,
    "Nifty trending one way": lambda x, sd, c: _s(sd) * c.get("n_strength", 0) > 0,
    "India VIX under 16": lambda x, sd, c: (c.get("vix") or 99) < 16,
    "India VIX under 20": lambda x, sd, c: (c.get("vix") or 99) < 20,
    # round 2: Tredye's Radar, Strength boards, Calm Zone and the strategy tester's indicators
    "beyond the value area (70% of volume)": lambda x, sd, c: _s(sd) * x.get("va", 0) > 0,
    "RSI(1h) with the trade (>50 / <50)": lambda x, sd, c: x.get("rsi1h") is not None and _s(sd) * (x["rsi1h"] - 50) > 0,
    "RSI(daily) with the trade (>50 / <50)": lambda x, sd, c: x.get("rsi_d") is not None and _s(sd) * (x["rsi_d"] - 50) > 0,
    "RSI 15m, 1h and daily all agree": lambda x, sd, c: all(x.get(k) is not None and _s(sd) * (x[k] - 50) > 0 for k in ("rsi15", "rsi1h", "rsi_d")),
    "1h swing structure with the trade": lambda x, sd, c: _s(sd) * x.get("struct_1h", 0) > 0,
    "daily swing structure with the trade": lambda x, sd, c: _s(sd) * x.get("struct_d", 0) > 0,
    "daily swing structure not against": lambda x, sd, c: _s(sd) * x.get("struct_d", 0) >= 0,
    "SuperTrend(15m) with the trade": lambda x, sd, c: _s(sd) * x.get("st15", 0) > 0,
    "SuperTrend(daily) with the trade": lambda x, sd, c: _s(sd) * x.get("st_d", 0) > 0,
    "beyond the 20 EMA on 15m": lambda x, sd, c: _s(sd) * x.get("ema20_15", 0) > 0,
    "beyond the 50-day average": lambda x, sd, c: _s(sd) * x.get("sma50", 0) > 0,
    "beat Nifty over the last 5 days": lambda x, sd, c: _s(sd) * x.get("rs5", 0) > 0,
    "beat Nifty over the last 3 months": lambda x, sd, c: x.get("rs60") is None or _s(sd) * x["rs60"] > 0,
    "sector beat Nifty over 5 days": lambda x, sd, c: _s(sd) * c.get("sector_rs5", 0) > 0,
    "calmer than usual (ATR below its 60-day average)": lambda x, sd, c: (x.get("calm") or 9) < 1.0,
    "wilder than usual (ATR above its 60-day average)": lambda x, sd, c: (x.get("calm") or 0) > 1.0,
    "not stretched: under 1 ATR from yesterday's close": lambda x, sd, c: (x.get("move_atr") if x.get("move_atr") is not None else 0) < 1.0,
    "radar score 3+ of 5 with the trade": lambda x, sd, c: x.get("radar", 0) >= 3,
    "radar score 5 of 5": lambda x, sd, c: x.get("radar", 0) >= 5,
}


def checks(x, side, ctx, names):
    """The plain-words checklist for a card: [(name, passed)] for the chosen filters."""
    out = []
    for nm in names:
        f = FILTERS.get(nm)
        if f:
            try:
                out.append((nm, bool(f(x, side, ctx))))
            except Exception:  # noqa: BLE001
                pass
    return out


def vol_base(prev_sessions):
    """Average cumulative volume after 1, 2, ... bars over the last 14 sessions (for live relative volume)."""
    ps = [p for p in prev_sessions[-14:] if len(p) >= 60]
    if not ps:
        return []
    n = min(len(p) for p in ps)
    out, run = [], [0.0] * len(ps)
    for i in range(n):
        for j, p in enumerate(ps):
            run[j] += p[i]["v"]
        out.append(sum(run) / len(ps))
    return out


def strength_of(bars, avg_rng):
    """The board's one-sided strength for any bars (also Nifty's)."""
    if not bars or not avg_rng:
        return 0.0
    o, c = bars[0]["o"], bars[-1]["c"]
    h, l = max(b["h"] for b in bars), min(b["l"] for b in bars)
    return (c - o) / avg_rng if (h - o > 2 * (o - l) or o - l > 2 * (h - o)) else 0.0


def mood(breadth, n_strength, fut_counts, vix):
    """A 0-100 market mood (display only, not tested): breadth 35%, Nifty's one-way move 25%,
    futures build-up 25%, India VIX 15%. 50 = neutral."""
    parts = {}
    parts["breadth"] = max(-1.0, min(1.0, (breadth - 0.5) * 2.5)) if breadth is not None else 0.0
    parts["nifty"] = max(-1.0, min(1.0, (n_strength or 0) / 1.0))
    fc = fut_counts or {}
    tot = sum(fc.values())
    parts["futures"] = ((fc.get("Long build-up", 0) + fc.get("Short covering", 0) - fc.get("Short build-up", 0)
                         - fc.get("Long unwinding", 0)) / tot) if tot else 0.0
    parts["vix"] = max(-1.0, min(1.0, (16 - vix) / 6)) if vix else 0.0
    w = {"breadth": 0.35, "nifty": 0.25, "futures": 0.25, "vix": 0.15}
    score = round(50 + 50 * sum(parts[k] * w[k] for k in w))
    label = ("Risk-off" if score < 35 else "Cautious" if score < 45 else "Neutral" if score <= 55 else
             "Constructive" if score <= 65 else "Risk-on")
    return {"score": score, "label": label, "parts": {k: round(v, 2) for k, v in parts.items()}, "weights": w}
