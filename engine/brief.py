"""Combined pre-market brief: everything the installed skills need, from Upstox (data as of the last session).

Nifty 50 / Bank Nifty: daily + weekly trend (multi-timeframe), last session on 1/3/5/15-minute candles, VWAP from the
futures, RSI / MACD / SuperTrend / EMAs, RSI divergence, Fibonacci of the latest swing, pivots, ATR, India VIX,
and the full option chain of the nearest expiry (OI, change in OI, volume, PCR, max pain, IV, walls).
Stocks: Nifty 50 plus a momentum scan of the Nifty 500 on daily candles (trend, RS vs Nifty, volume, breakouts).
"""

import datetime
import json
import os
import urllib.parse
import urllib.request

from . import market

TOKEN = os.environ.get("UPSTOX_TOKEN", "").strip()
IDX = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank", "VIX": "NSE_INDEX|India VIX"}
N50_URLS = ["https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv",
            "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv"]
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def auth(path):
    req = urllib.request.Request("https://api.upstox.com" + path, headers={"Accept": "application/json",
                                 "Authorization": "Bearer " + TOKEN, "User-Agent": "tradingg"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def q(k):
    return urllib.parse.quote(k, safe="")


def daily(key, days=730):
    today = datetime.date.today()
    got, err = market._upstox_get("/%s/days/1/%s/%s" % (q(key), today, today - datetime.timedelta(days=days)), tries=3)
    return [{"d": c[0][:10], "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5]} for c in sorted(got or [], key=lambda c: c[0])]


def minutes(key, day):
    got, err = market._upstox_get("/%s/minutes/1/%s/%s" % (q(key), day, day), tries=3)
    return [{"t": c[0][11:16], "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5], "oi": c[6] if len(c) > 6 else 0}
            for c in sorted(got or [], key=lambda c: c[0])]


# ---------------------------------------------------------------- indicators
def ema(x, n):
    out, e = [], None
    for v in x:
        e = v if e is None else e + (v - e) * 2 / (n + 1)
        out.append(e)
    return out


def rsi_series(c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = [max(b - a, 0) for a, b in zip(c[:-1], c[1:])]
    l_ = [max(a - b, 0) for a, b in zip(c[:-1], c[1:])]
    ag, al = sum(g[:n]) / n, sum(l_[:n]) / n
    out[n] = 100 - 100 / (1 + ag / al) if al else 100
    for i in range(n, len(g)):
        ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + l_[i]) / n
        out[i + 1] = 100 - 100 / (1 + ag / al) if al else 100
    return out


def macd(c):
    m = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    s = ema(m, 9)
    return m[-1], s[-1], m[-1] - s[-1], (m[-2] - s[-2]) if len(m) > 1 else 0


def atr(b, n=14):
    tr = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(b[:-1], b[1:])]
    if len(tr) < n:
        return None
    a = sum(tr[:n]) / n
    for t in tr[n:]:
        a = (a * (n - 1) + t) / n
    return a


def supertrend(b, n=10, m=3.0):
    if len(b) < n + 2:
        return None, None
    tr = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(b[:-1], b[1:])]
    a = sum(tr[:n]) / n
    ub = lb = None
    trend, line = 1, None
    for i in range(n, len(b)):
        a = (a * (n - 1) + tr[i - 1]) / n
        x = b[i]
        mid = (x["h"] + x["l"]) / 2
        u, l_ = mid + m * a, mid - m * a
        if ub is not None:
            u = u if u < ub or b[i - 1]["c"] > ub else ub
            l_ = l_ if l_ > lb or b[i - 1]["c"] < lb else lb
            trend = 1 if x["c"] > ub else -1 if x["c"] < lb else trend
        ub, lb = u, l_
        line = lb if trend > 0 else ub
    return trend, round(line, 2)


def adx(b, n=14):
    if len(b) < 2 * n + 2:
        return None
    pdm, ndm, tr = [], [], []
    for p, x in zip(b[:-1], b[1:]):
        up, dn = x["h"] - p["h"], p["l"] - x["l"]
        pdm.append(up if up > dn and up > 0 else 0)
        ndm.append(dn if dn > up and dn > 0 else 0)
        tr.append(max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])))
    def smooth(v):
        s = sum(v[:n])
        out = [s]
        for t in v[n:]:
            s = s - s / n + t
            out.append(s)
        return out
    st, sp, sn = smooth(tr), smooth(pdm), smooth(ndm)
    dx = [100 * abs(p - m) / (p + m) if (p + m) else 0 for p, m in ((100 * a / t, 100 * c / t) for a, c, t in zip(sp, sn, st))]
    a = sum(dx[:n]) / n
    for d in dx[n:]:
        a = (a * (n - 1) + d) / n
    pdi, ndi = 100 * sp[-1] / st[-1], 100 * sn[-1] / st[-1]
    return round(a, 1), round(pdi, 1), round(ndi, 1)


def pivots(b, k=5):
    hi = [i for i in range(k, len(b) - k) if b[i]["h"] == max(x["h"] for x in b[i - k:i + k + 1])]
    lo = [i for i in range(k, len(b) - k) if b[i]["l"] == min(x["l"] for x in b[i - k:i + k + 1])]
    return hi, lo


def divergence(b, r):
    """Regular/hidden RSI divergence between the last two swing highs and lows (5-bar pivots)."""
    hi, lo = pivots(b)
    out = []
    if len(hi) >= 2 and r[hi[-1]] and r[hi[-2]]:
        a, z = hi[-2], hi[-1]
        if b[z]["h"] > b[a]["h"] and r[z] < r[a]:
            out.append("bearish regular (price higher high %s, RSI lower %.0f<%.0f)" % (b[z]["d"], r[z], r[a]))
        if b[z]["h"] < b[a]["h"] and r[z] > r[a]:
            out.append("bearish hidden (price lower high, RSI higher)")
    if len(lo) >= 2 and r[lo[-1]] and r[lo[-2]]:
        a, z = lo[-2], lo[-1]
        if b[z]["l"] < b[a]["l"] and r[z] > r[a]:
            out.append("bullish regular (price lower low %s, RSI higher %.0f>%.0f)" % (b[z]["d"], r[z], r[a]))
        if b[z]["l"] > b[a]["l"] and r[z] < r[a]:
            out.append("bullish hidden (price higher low, RSI lower)")
    return out, ([b[i]["d"] + " " + str(round(b[i]["h"], 1)) for i in hi[-3:]], [b[i]["d"] + " " + str(round(b[i]["l"], 1)) for i in lo[-3:]])


def weekly(b):
    out = {}
    for x in b:
        d = datetime.date.fromisoformat(x["d"])
        k = (d - datetime.timedelta(days=d.weekday())).isoformat()
        w = out.get(k)
        if not w:
            out[k] = dict(x, d=k)
        else:
            w.update(h=max(w["h"], x["h"]), l=min(w["l"], x["l"]), c=x["c"], v=w["v"] + x["v"])
    return [out[k] for k in sorted(out)]


def resample(bars, n):
    out = []
    for i in range(0, len(bars), n):
        g = bars[i:i + n]
        out.append({"t": g[0]["t"], "o": g[0]["o"], "h": max(x["h"] for x in g), "l": min(x["l"] for x in g), "c": g[-1]["c"], "v": sum(x["v"] for x in g), "d": g[0]["t"]})
    return out


def trend_of(b):
    c = [x["c"] for x in b]
    e20, e50 = ema(c, 20)[-1], ema(c, 50)[-1]
    e200 = ema(c, 200)[-1] if len(c) >= 200 else None
    st, stl = supertrend(b)
    r = rsi_series(c)
    m, s, h, hp = macd(c)
    return {"close": round(c[-1], 2), "ema20": round(e20, 1), "ema50": round(e50, 1), "ema200": round(e200, 1) if e200 else None,
            "rsi": round(r[-1], 1) if r[-1] else None, "macd_hist": round(h, 2), "macd_hist_prev": round(hp, 2),
            "supertrend": "up" if st == 1 else "down", "st_line": stl, "adx": adx(b), "atr": round(atr(b) or 0, 1)}


def fib(b, look=60):
    seg = b[-look:]
    hi = max(seg, key=lambda x: x["h"])
    lo = min(seg, key=lambda x: x["l"])
    up = seg.index(lo) < seg.index(hi)               # swing low came first: an up-swing
    H, L = hi["h"], lo["l"]
    rng = H - L
    if up:
        ret = {k: round(H - rng * k, 1) for k in (0.236, 0.382, 0.5, 0.618, 0.786)}
        ext = {k: round(L + rng * k, 1) for k in (1.272, 1.618)}
    else:
        ret = {k: round(L + rng * k, 1) for k in (0.236, 0.382, 0.5, 0.618, 0.786)}
        ext = {k: round(H - rng * k, 1) for k in (1.272, 1.618)}
    return {"swing": "up" if up else "down", "low": [lo["d"], round(L, 1)], "high": [hi["d"], round(H, 1)], "retracements": ret, "extensions": ext}


def floor_pivots(x):
    p = (x["h"] + x["l"] + x["c"]) / 3
    return {"P": round(p, 1), "R1": round(2 * p - x["l"], 1), "S1": round(2 * p - x["h"], 1),
            "R2": round(p + x["h"] - x["l"], 1), "S2": round(p - x["h"] + x["l"], 1)}


def session(bars, fut):
    """The last session on 1/3/5/15-minute candles."""
    if not bars:
        return None
    vw = None
    if fut:
        pv = vv = 0
        for x in fut:
            pv += (x["h"] + x["l"] + x["c"]) / 3 * x["v"]
            vv += x["v"]
        vw = pv / vv if vv else None
        basis = fut[-1]["c"] - bars[-1]["c"]
        vw_idx = vw - basis if vw else None
    else:
        vw_idx = None
    out = {"open": bars[0]["o"], "high": max(x["h"] for x in bars), "low": min(x["l"] for x in bars), "close": bars[-1]["c"],
           "hi_time": max(bars, key=lambda x: x["h"])["t"], "lo_time": min(bars, key=lambda x: x["l"])["t"],
           "or15": [min(x["l"] for x in bars[:15]), max(x["h"] for x in bars[:15])],
           "vwap_index_equiv": round(vw_idx, 1) if vw_idx else None,
           "last_hour": [bars[-60]["c"] if len(bars) > 60 else bars[0]["c"], bars[-1]["c"]],
           "fut_close": fut[-1]["c"] if fut else None, "fut_oi_change": (fut[-1]["oi"] - fut[0]["oi"]) if fut and fut[0]["oi"] else None}
    for n, name in ((1, "m1"), (3, "m3"), (5, "m5"), (15, "m15")):
        b = resample(bars, n)
        c = [x["c"] for x in b]
        r = rsi_series(c)
        st, stl = supertrend(b)
        e9, e21 = ema(c, 9)[-1], ema(c, 21)[-1]
        m, s, h, hp = macd(c)
        hi, lo = pivots(b, 3)
        out[name] = {"rsi": round(r[-1], 1) if r[-1] else None, "supertrend": "up" if st == 1 else "down" if st == -1 else None, "st_line": stl,
                     "ema9_gt_ema21": e9 > e21, "macd_hist": round(h, 2),
                     "swing_highs": [(b[i]["t"], round(b[i]["h"], 1)) for i in hi[-3:]], "swing_lows": [(b[i]["t"], round(b[i]["l"], 1)) for i in lo[-3:]]}
    return out


def chain(key, spot):
    cs = auth("/v2/option/contract?instrument_key=" + q(key)).get("data") or []
    today = datetime.date.today().isoformat()
    exps = sorted({c["expiry"] for c in cs if c["expiry"] >= today})
    if not exps:
        return None
    exp = exps[0]
    rows = auth("/v2/option/chain?instrument_key=%s&expiry_date=%s" % (q(key), exp)).get("data") or []
    strikes = []
    for r in rows:
        ce, pe = r.get("call_options") or {}, r.get("put_options") or {}
        cm, pm = ce.get("market_data") or {}, pe.get("market_data") or {}
        cg, pg = ce.get("option_greeks") or {}, pe.get("option_greeks") or {}
        strikes.append({"k": r["strike_price"], "ce_ltp": cm.get("ltp"), "ce_oi": cm.get("oi") or 0, "ce_prev_oi": cm.get("prev_oi") or 0,
                        "ce_vol": cm.get("volume") or 0, "ce_iv": cg.get("iv"), "ce_bid": cm.get("bid_price"), "ce_ask": cm.get("ask_price"),
                        "pe_ltp": pm.get("ltp"), "pe_oi": pm.get("oi") or 0, "pe_prev_oi": pm.get("prev_oi") or 0, "pe_vol": pm.get("volume") or 0,
                        "pe_iv": pg.get("iv"), "pe_bid": pm.get("bid_price"), "pe_ask": pm.get("ask_price"), "ce_delta": cg.get("delta"), "pe_delta": pg.get("delta")})
    strikes.sort(key=lambda s: s["k"])
    if not strikes:
        return {"expiry": exp, "note": "empty chain"}
    tce, tpe = sum(s["ce_oi"] for s in strikes), sum(s["pe_oi"] for s in strikes)
    pain = min(strikes, key=lambda s: sum(max(0, s["k"] - x["k"]) * x["ce_oi"] + max(0, x["k"] - s["k"]) * x["pe_oi"] for x in strikes))["k"]
    atm = min(strikes, key=lambda s: abs(s["k"] - spot))
    near = [s for s in strikes if abs(s["k"] - spot) <= 0.03 * spot]
    top_ce = sorted(near, key=lambda s: -s["ce_oi"])[:4]
    top_pe = sorted(near, key=lambda s: -s["pe_oi"])[:4]
    add_ce = sorted(near, key=lambda s: -(s["ce_oi"] - s["ce_prev_oi"]))[:3]
    add_pe = sorted(near, key=lambda s: -(s["pe_oi"] - s["pe_prev_oi"]))[:3]
    i = strikes.index(atm)
    band = strikes[max(0, i - 5):i + 6]
    return {"expiry": exp, "spot": spot, "pcr_oi": round(tpe / tce, 2) if tce else None,
            "pcr_oi_change": round(sum(s["pe_oi"] - s["pe_prev_oi"] for s in strikes) / (sum(s["ce_oi"] - s["ce_prev_oi"] for s in strikes) or 1), 2),
            "max_pain": pain, "atm": atm["k"], "atm_ce": [atm["ce_ltp"], atm["ce_iv"], atm["ce_bid"], atm["ce_ask"]],
            "atm_pe": [atm["pe_ltp"], atm["pe_iv"], atm["pe_bid"], atm["pe_ask"]],
            "call_walls": [(s["k"], s["ce_oi"], s["ce_oi"] - s["ce_prev_oi"]) for s in top_ce],
            "put_walls": [(s["k"], s["pe_oi"], s["pe_oi"] - s["pe_prev_oi"]) for s in top_pe],
            "most_call_added": [(s["k"], s["ce_oi"] - s["ce_prev_oi"]) for s in add_ce],
            "most_put_added": [(s["k"], s["pe_oi"] - s["pe_prev_oi"]) for s in add_pe],
            "band": [{k: s[k] for k in ("k", "ce_ltp", "ce_oi", "ce_prev_oi", "ce_vol", "ce_iv", "pe_ltp", "pe_oi", "pe_prev_oi", "pe_vol", "pe_iv", "ce_bid", "ce_ask", "pe_bid", "pe_ask")} for s in band]}


def nifty50():
    for u in N50_URLS:
        try:
            text = market.http_get(u, timeout=20).decode("utf-8", "replace")
            syms = [line.split(",")[2].strip() + ".NS" for line in text.splitlines()[1:] if line.count(",") >= 3]
            if len(syms) >= 45:
                return syms
        except Exception:  # noqa: BLE001
            pass
    return None


def futures_key(name, today):
    import gzip
    import io
    raw = market.http_get("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz", timeout=60)
    rows = json.loads(gzip.GzipFile(fileobj=io.BytesIO(raw)).read().decode())
    t0 = datetime.datetime.combine(today, datetime.time()).timestamp() * 1000
    f = [r for r in rows if r.get("segment") == "NSE_FO" and r.get("instrument_type") == "FUT" and r.get("underlying_symbol") == name and (r.get("expiry") or 0) >= t0]
    return min(f, key=lambda r: r["expiry"])["instrument_key"] if f else None


def stock_row(sym, b, nifty_c):
    c = [x["c"] for x in b]
    if len(c) < 60:
        return None
    t = trend_of(b)
    v20 = sum(x["v"] for x in b[-21:-1]) / 20
    rs20 = (c[-1] / c[-21]) / (nifty_c[-1] / nifty_c[-21]) - 1 if len(nifty_c) > 21 else 0
    wk = weekly(b)
    wc = [x["c"] for x in wk]
    div, _ = divergence(b, rsi_series(c))
    return dict(t, sym=sym.replace(".NS", ""), chg1=round(100 * (c[-1] / c[-2] - 1), 2), chg5=round(100 * (c[-1] / c[-6] - 1), 2),
                vol_x=round(b[-1]["v"] / v20, 2) if v20 else None, rs20=round(100 * rs20, 2), hi20=c[-1] >= max(c[-21:-1]),
                lo20=c[-1] <= min(c[-21:-1]), near_hi52=round(100 * (c[-1] / max(c[-250:]) - 1), 2),
                weekly_up=(ema(wc, 10)[-1] > ema(wc, 30)[-1]) if len(wc) >= 30 else None, turnover_cr=round(c[-1] * b[-1]["v"] / 1e7, 1),
                divergence=div, last=b[-1]["d"], prev_high=b[-1]["h"], prev_low=b[-1]["l"])


def run(a):
    today = datetime.date.today()
    out = {"made": datetime.datetime.now(IST).isoformat(timespec="minutes")}
    nd = daily(IDX["NIFTY"])
    last_day = nd[-1]["d"]
    out["last_session"] = last_day
    nifty_c = [x["c"] for x in nd]
    for name in ("NIFTY", "BANKNIFTY"):
        b = nd if name == "NIFTY" else daily(IDX[name])
        c = [x["c"] for x in b]
        r = rsi_series(c)
        div, sw = divergence(b, r)
        wk = weekly(b)
        try:
            fk = futures_key(name, today)
            fut = minutes(fk, last_day) if fk else []
        except Exception:  # noqa: BLE001
            fk, fut = None, []
        bars = minutes(IDX[name], last_day)
        d = {"daily": trend_of(b), "weekly": trend_of(wk), "divergence_daily": div, "swings": sw, "fib": fib(b),
             "pivots_next": floor_pivots(b[-1]), "last5": [(x["d"], x["o"], x["h"], x["l"], x["c"]) for x in b[-5:]],
             "session": session(bars, fut), "future": fk}
        try:
            d["chain"] = chain(IDX[name], c[-1])
        except Exception as e:  # noqa: BLE001
            d["chain"] = {"error": str(e)[:200]}
        out[name] = d
    vb = daily(IDX["VIX"], 120)
    out["VIX"] = {"close": vb[-1]["c"] if vb else None, "chg": round(100 * (vb[-1]["c"] / vb[-2]["c"] - 1), 2) if len(vb) > 1 else None,
                  "avg20": round(sum(x["c"] for x in vb[-20:]) / 20, 2) if len(vb) >= 20 else None}
    # stocks
    uni, _src = market.universe(print)
    n50 = set(nifty50() or [])
    rows = []
    for u in uni:
        s = u["symbol"] if u["symbol"].endswith(".NS") else u["symbol"] + ".NS"
        isin = market.ISIN.get(s)
        if not isin:
            continue
        try:
            b = daily("NSE_EQ|" + isin, 420)
            r = stock_row(s, b, nifty_c)
            if r:
                r["n50"] = s in n50
                r["sector"] = u.get("industry")
                rows.append(r)
        except Exception:  # noqa: BLE001
            pass
    liquid = [r for r in rows if r["turnover_cr"] >= 50]
    out["n50_count"] = len(n50)
    out["breadth"] = {"up": sum(1 for r in rows if r["chg1"] > 0), "down": sum(1 for r in rows if r["chg1"] < 0),
                      "above_ema20": sum(1 for r in rows if r["close"] > r["ema20"]), "n": len(rows)}
    sect = {}
    for r in rows:
        sect.setdefault(r["sector"], []).append(r["chg5"])
    out["sectors_5d"] = sorted(((k, round(sum(v) / len(v), 2), len(v)) for k, v in sect.items() if len(v) >= 5), key=lambda x: -x[1])
    key = lambda r: (r["rs20"] + 2 * (r["vol_x"] or 0))
    longs = [r for r in liquid if r["close"] > r["ema20"] > r["ema50"] and r["supertrend"] == "up" and r["weekly_up"] and 50 <= (r["rsi"] or 0) <= 72]
    shorts = [r for r in liquid if r["close"] < r["ema20"] < r["ema50"] and r["supertrend"] == "down" and r["weekly_up"] is False and 28 <= (r["rsi"] or 100) <= 50]
    out["long_candidates"] = sorted(longs, key=key, reverse=True)[:12]
    out["short_candidates"] = sorted(shorts, key=lambda r: (-r["rs20"] + 2 * (r["vol_x"] or 0)), reverse=True)[:12]
    out["n50_table"] = sorted([{k: r[k] for k in ("sym", "close", "chg1", "chg5", "rs20", "rsi", "supertrend", "weekly_up", "vol_x", "hi20", "lo20", "divergence")}
                               for r in rows if r["n50"]], key=lambda r: -r["rs20"])
    os.makedirs("data", exist_ok=True)
    with open("data/brief.json", "w") as f:
        json.dump(out, f, separators=(",", ":"), default=str)
    print("BRIEF_JSON_START")
    print(json.dumps(out, separators=(",", ":"), default=str))
    print("BRIEF_JSON_END")
