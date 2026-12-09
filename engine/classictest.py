"""Tredye's 6 built-in strategy-tester strategies, as intraday trades on 15-minute bars over a year.

MA crossover (EMA 9/21), RSI mean reversion (14; 30/70 back to 50), SuperTrend (10, 3) flips, Bollinger breakout
(20, 2; out at the middle), MACD signal cross (12/26/9 on the far side of zero; 2R target, 1R stop) and
Donchian breakout (20-bar high/low; out on the 10-bar opposite). Entries 9:30 to 2:30 at the next bar's open,
everything out by 3:15, a hard stop at 0.5 x daily ATR. Like a person following one strategy: the first 3
trades of the day across the 200 most-traded stocks. Rs 10,000 a trade, Groww charges and slippage.

    python -m engine.run classictest
"""

import concurrent.futures
import datetime
import json
import os
import time

from . import config, day as D, intraday as I, livetest as LT, market
from . import signals as G
from .siptest import daily_atr
from .signaltest import money

OUT = os.path.join(LT.ROOT, "data", "classictest.json")
PER_DAY = 3
FIRST, LAST_ENTRY, FLAT = datetime.time(9, 30), datetime.time(14, 30), datetime.time(15, 15)


def log(m):
    print(m, flush=True)


def ema_arr(v, n):
    k, out, e = 2 / (n + 1), [], None
    for x in v:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


def rsi_arr(v, n=14):
    out = [None] * len(v)
    if len(v) <= n:
        return out
    g = sum(max(v[i] - v[i - 1], 0) for i in range(1, n + 1)) / n
    l_ = sum(max(v[i - 1] - v[i], 0) for i in range(1, n + 1)) / n
    out[n] = 100 if l_ == 0 else 100 - 100 / (1 + g / l_)
    for i in range(n + 1, len(v)):
        d = v[i] - v[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l_ = (l_ * (n - 1) + max(-d, 0)) / n
        out[i] = 100 if l_ == 0 else 100 - 100 / (1 + g / l_)
    return out


def st_arr(bars, n=10, mult=3.0):
    out = [0] * len(bars)
    trs = [bars[0]["h"] - bars[0]["l"]] + [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(bars, bars[1:])]
    if len(bars) < n + 2:
        return out
    atr = sum(trs[:n]) / n
    ub_ = lb_ = None
    d = 1
    for i in range(n, len(bars)):
        atr = (atr * (n - 1) + trs[i]) / n
        mid = (bars[i]["h"] + bars[i]["l"]) / 2
        ub, lb = mid + mult * atr, mid - mult * atr
        if ub_ is not None:
            ub = ub if (ub < ub_ or bars[i - 1]["c"] > ub_) else ub_
            lb = lb if (lb > lb_ or bars[i - 1]["c"] < lb_) else lb_
            c = bars[i]["c"]
            if d == 1 and c < lb:
                d = -1
            elif d == -1 and c > ub:
                d = 1
        ub_, lb_ = ub, lb
        out[i] = d
    return out


def signals_for(name, bars):
    """[(i, side, exit_rule)] entry signals at the close of bar i, and a function exit(j, side) -> bool."""
    c = [b["c"] for b in bars]
    n = len(bars)
    ent = [None] * n
    if name == "MA crossover":
        f, s = ema_arr(c, 9), ema_arr(c, 21)
        for i in range(22, n):
            if f[i - 1] <= s[i - 1] and f[i] > s[i]:
                ent[i] = "buy"
            elif f[i - 1] >= s[i - 1] and f[i] < s[i]:
                ent[i] = "sell"
        ex = lambda j, sd: (f[j] < s[j]) if sd == "buy" else (f[j] > s[j])  # noqa: E731
    elif name == "RSI mean reversion":
        r = rsi_arr(c)
        for i in range(16, n):
            if r[i - 1] is not None and r[i - 1] < 30 <= r[i]:
                ent[i] = "buy"
            elif r[i - 1] is not None and r[i - 1] > 70 >= r[i]:
                ent[i] = "sell"
        ex = lambda j, sd: r[j] is not None and ((r[j] >= 50) if sd == "buy" else (r[j] <= 50))  # noqa: E731
    elif name == "SuperTrend":
        d = st_arr(bars)
        for i in range(13, n):
            if d[i - 1] == -1 and d[i] == 1:
                ent[i] = "buy"
            elif d[i - 1] == 1 and d[i] == -1:
                ent[i] = "sell"
        ex = lambda j, sd: d[j] == (-1 if sd == "buy" else 1)  # noqa: E731
    elif name == "Bollinger breakout":
        mid, up, dn = [None] * n, [None] * n, [None] * n
        for i in range(19, n):
            w = c[i - 19:i + 1]
            m = sum(w) / 20
            sd_ = (sum((x - m) ** 2 for x in w) / 20) ** 0.5
            mid[i], up[i], dn[i] = m, m + 2 * sd_, m - 2 * sd_
        for i in range(20, n):
            if c[i] > up[i] and c[i - 1] <= up[i - 1]:
                ent[i] = "buy"
            elif c[i] < dn[i] and c[i - 1] >= dn[i - 1]:
                ent[i] = "sell"
        ex = lambda j, sd: mid[j] is not None and ((c[j] < mid[j]) if sd == "buy" else (c[j] > mid[j]))  # noqa: E731
    elif name == "MACD cross":
        m = [a - b for a, b in zip(ema_arr(c, 12), ema_arr(c, 26))]
        sg = ema_arr(m, 9)
        for i in range(35, n):
            if m[i - 1] <= sg[i - 1] and m[i] > sg[i] and m[i] < 0:
                ent[i] = "buy"
            elif m[i - 1] >= sg[i - 1] and m[i] < sg[i] and m[i] > 0:
                ent[i] = "sell"
        ex = None                                         # 2R target / 1R stop
    elif name == "Donchian breakout":
        for i in range(21, n):
            if c[i] > max(b["h"] for b in bars[i - 20:i]):
                ent[i] = "buy"
            elif c[i] < min(b["l"] for b in bars[i - 20:i]):
                ent[i] = "sell"
        ex = lambda j, sd: (c[j] < min(b["l"] for b in bars[j - 10:j])) if sd == "buy" else (c[j] > max(b["h"] for b in bars[j - 10:j]))  # noqa: E731
    return ent, ex


NAMES = ["MA crossover", "RSI mean reversion", "SuperTrend", "Bollinger breakout", "MACD cross", "Donchian breakout"]


def day_trades(name, warm, today, atr):
    bars = warm + today
    k0 = len(warm)
    ent, ex = signals_for(name, bars)
    out, j = [], k0
    while j < len(bars) - 1:
        close_t = (I.clock(bars[j]["t"]) + datetime.timedelta(minutes=15)).time()
        if ent[j] and FIRST <= close_t <= LAST_ENTRY:
            side = ent[j]
            e = bars[j + 1]["o"]
            s_ = 1 if side == "buy" else -1
            stop = e - s_ * 0.5 * atr
            r = 0.35 * atr
            tgt = e + s_ * 2 * r if name == "MACD cross" else None
            if name == "MACD cross":
                stop = e - s_ * r
            x = None
            k = j + 1
            while k < len(bars):
                b = bars[k]
                if (b["l"] <= stop) if side == "buy" else (b["h"] >= stop):
                    x = stop
                    break
                if tgt is not None and ((b["h"] >= tgt) if side == "buy" else (b["l"] <= tgt)):
                    x = tgt
                    break
                end = (I.clock(b["t"]) + datetime.timedelta(minutes=15)).time()
                if end >= FLAT or k == len(bars) - 1:
                    x = b["c"]
                    break
                if ex and ex(k, side):
                    x = b["c"]
                    break
                k += 1
            m = money(side, e, x) if x else None
            if m:
                out.append(dict(m, t=bars[j + 1]["t"], side=side))
            j = k + 1
            continue
        j += 1
    return out


def stock_rows(sym, text):
    sess = D.sessions_of(text, sym)[1]
    days = sorted(d for d in sess if len(sess[d]) >= 60)
    rows = {nm: {} for nm in NAMES}
    for n in range(35, len(days)):
        d = days[n]
        today = G.resample(sess[d], 3)
        if sess[d][0]["c"] < config.MIN_PRICE:
            continue
        warm = [b for x in days[n - 3:n] for b in G.resample(sess[x], 3)]
        atr = daily_atr([sess[x] for x in days[n - 15:n]])
        if atr <= 0:
            continue
        for nm in NAMES:
            tr = day_trades(nm, warm, today, atr)
            if tr:
                rows[nm][d.isoformat()] = [dict(t_, s=sym, d=d.isoformat()) for t_ in tr]
    return rows


def run(a):
    t0 = time.time()
    span = "%dd" % int(config.RESEARCH_DAYS * 1.5 + 10)
    if a.offline:
        import gzip
        with gzip.open(a.offline, "rt", encoding="utf-8") as fh:
            off = json.load(fh)
        syms = [s for s in off if not s.startswith("^")]
        get = lambda s: off.get(s)  # noqa: E731
    else:
        market.universe(log)
        syms = LT.liquid(a.limit or 200)
        market.PACE["gap"] = 0.95
        get = lambda s: LT.year_text(s, span)  # noqa: E731
    allrows = {nm: {} for nm in NAMES}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(get, s): s for s in syms}
        for k, fu in enumerate(concurrent.futures.as_completed(futs), 1):
            s = futs[fu]
            try:
                text = fu.result()
                if text:
                    for nm, byd in stock_rows(s, text).items():
                        for d, tr in byd.items():
                            allrows[nm].setdefault(d, []).extend(tr)
            except Exception as e:  # noqa: BLE001
                log("  %s failed: %s" % (s, e))
            if k % 50 == 0:
                log("  %d/%d stocks, %.0f min" % (k, len(syms), (time.time() - t0) / 60))
    alld = sorted({d for nm in NAMES for d in allrows[nm]})[-config.RESEARCH_DAYS:]
    half = len(alld) // 2
    doc = {"generated_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"), "from": alld[0] if alld else None,
           "to": alld[-1] if alld else None, "days": len(alld), "stocks": len(syms), "per_day": PER_DAY, "strategies": {}}
    log("\nTredye's strategy tester strategies, intraday 15m, first %d trades a day, Rs %d a trade, after charges:" % (PER_DAY, config.PER_TRADE))
    for nm in NAMES:
        def pick(ds):
            tr = []
            for d in ds:
                tr += sorted(allrows[nm].get(d, []), key=lambda x: x["t"])[:PER_DAY]
            return {k: v for k, v in LT.stats(tr, ds).items() if k != "curve"}
        full, h1, h2 = pick(alld), pick(alld[:half]), pick(alld[half:])
        doc["strategies"][nm] = {"full": full, "h1": h1, "h2": h2}
        log("  %-20s %+8d  (%d trades, win %s%%, PF %s, worst dip %s)  1st half %+d  2nd half %+d" % (
            nm, full["net"], full["trades"], full["win_rate"], full["profit_factor"], full["max_drawdown"], h1["net"], h2["net"]))
    with open(OUT, "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Saved %s in %.0f min" % (OUT, (time.time() - t0) / 60))
    return 0
