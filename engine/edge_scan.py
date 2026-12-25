#!/usr/bin/env python3
"""India intraday edge scan: one JSON with everything the combined workflow scores.

  python3 edge_scan.py --out edge.json [--universe nifty500|nifty200|nifty50] [--top 25] [--no-stocks]

Data: Upstox. Candles are public (no login). The option chain needs an Upstox access token in the
UPSTOX_TOKEN environment variable (never paste it into chat; without it the chain section is skipped).

Works live during NSE hours (today's 1-minute candles) and outside them (the last session), and says which.
Standard library only.
"""

import argparse
import concurrent.futures as cf
import csv
import datetime as dt
import gzip
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.upstox.com"
TOKEN = os.environ.get("UPSTOX_TOKEN", "").strip()
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
IDX = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank", "VIX": "NSE_INDEX|India VIX"}
LISTS = {"nifty500": "ind_nifty500list.csv", "nifty200": "ind_nifty200list.csv", "nifty50": "ind_nifty50list.csv"}
LIST_HOSTS = ["https://www.niftyindices.com/IndexConstituent/", "https://nsearchives.nseindia.com/content/indices/",
              "https://archives.nseindia.com/content/indices/"]
UA = {"User-Agent": "Mozilla/5.0 (edge-scan)", "Accept": "application/json"}


# ---------------------------------------------------------------- http
_PACE = {"t": 0.0}
try:
    import threading as _th
    _LOCK = _th.Lock()
except Exception:  # noqa: BLE001
    _LOCK = None


def _pace(gap=0.15):
    """At most about 6 Upstox requests a second from this module, across threads."""
    if _LOCK is None:
        return
    with _LOCK:
        wait = _PACE["t"] + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        _PACE["t"] = time.time()


def get(url, auth=False, tries=5, raw=False, timeout=30):
    if "upstox.com" in url:
        _pace()
    h = dict(UA)
    if auth:
        h["Authorization"] = "Bearer " + TOKEN
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                b = r.read()
                return b if raw else json.loads(b.decode())
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                time.sleep((5 if e.code == 429 else 1.5) * (2 ** i if e.code == 429 else i + 1))   # 429: 5, 10, 20, 40 s
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if i < tries - 1:
                time.sleep(1.5 * (i + 1))
                continue
            raise


def q(k):
    return urllib.parse.quote(k, safe="")


def _rows(doc):
    return sorted(((doc or {}).get("data") or {}).get("candles") or [], key=lambda c: c[0])


def daily(key, days=500):
    t = dt.datetime.now(IST).date()
    return [{"d": c[0][:10], "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5]}
            for c in _rows(get("%s/v3/historical-candle/%s/days/1/%s/%s" % (API, q(key), t, t - dt.timedelta(days=days))))]


def minutes(key, day=None):
    """1-minute candles: today's (live) when day is None, else that past session."""
    if day is None:
        rows = _rows(get("%s/v3/historical-candle/intraday/%s/minutes/1" % (API, q(key))))
    else:
        rows = _rows(get("%s/v3/historical-candle/%s/minutes/1/%s/%s" % (API, q(key), day, day)))
    out = []
    for c in rows:
        hm = c[0][11:16]
        if "09:15" <= hm <= "15:29":
            out.append({"d": c[0][:10], "t": hm, "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5] or 0, "oi": (c[6] if len(c) > 6 else 0) or 0})
    return out


# ---------------------------------------------------------------- indicators
def ema(x, n):
    out, e = [], None
    for v in x:
        e = v if e is None else e + (v - e) * 2 / (n + 1)
        out.append(e)
    return out


def rsi(c, n=14):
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


def macd_hist(c):
    m = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    s = ema(m, 9)
    return [a - b for a, b in zip(m, s)]


def true_ranges(b):
    return [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(b[:-1], b[1:])]


def atr(b, n=14):
    tr = true_ranges(b)
    if len(tr) < n:
        return None
    a = sum(tr[:n]) / n
    for t in tr[n:]:
        a = (a * (n - 1) + t) / n
    return a


def supertrend(b, n=10, m=3.0):
    if len(b) < n + 2:
        return 0, None
    tr = true_ranges(b)
    a = sum(tr[:n]) / n
    ub = lb = None
    trend, line = 1, None
    for i in range(n, len(b)):
        a = (a * (n - 1) + tr[i - 1]) / n
        x = b[i]
        mid = (x["h"] + x["l"]) / 2
        u, lo = mid + m * a, mid - m * a
        if ub is not None:
            u = u if u < ub or b[i - 1]["c"] > ub else ub
            lo = lo if lo > lb or b[i - 1]["c"] < lb else lb
            trend = 1 if x["c"] > ub else -1 if x["c"] < lb else trend
        ub, lb = u, lo
        line = lb if trend > 0 else ub
    return trend, round(line, 2)


def adx(b, n=14):
    if len(b) < 2 * n + 2:
        return None
    pdm, ndm = [], []
    for p, x in zip(b[:-1], b[1:]):
        up, dn = x["h"] - p["h"], p["l"] - x["l"]
        pdm.append(up if up > dn and up > 0 else 0)
        ndm.append(dn if dn > up and dn > 0 else 0)
    tr = true_ranges(b)

    def smooth(v):
        s = sum(v[:n])
        out = [s]
        for t in v[n:]:
            s = s - s / n + t
            out.append(s)
        return out
    st, sp, sn = smooth(tr), smooth(pdm), smooth(ndm)
    di = [(100 * a / t if t else 0, 100 * c / t if t else 0) for a, c, t in zip(sp, sn, st)]
    dx = [100 * abs(p - m) / (p + m) if p + m else 0 for p, m in di]
    a = sum(dx[:n]) / n
    for d in dx[n:]:
        a = (a * (n - 1) + d) / n
    return {"adx": round(a, 1), "plus_di": round(di[-1][0], 1), "minus_di": round(di[-1][1], 1)}


def pivots(b, k):
    hi = [i for i in range(k, len(b) - k) if b[i]["h"] == max(x["h"] for x in b[i - k:i + k + 1])]
    lo = [i for i in range(k, len(b) - k) if b[i]["l"] == min(x["l"] for x in b[i - k:i + k + 1])]
    return hi, lo


def divergence(b, r, k=5):
    hi, lo = pivots(b, k)
    out = []
    if len(hi) >= 2 and r[hi[-1]] and r[hi[-2]]:
        a, z = hi[-2], hi[-1]
        if b[z]["h"] > b[a]["h"] and r[z] < r[a]:
            out.append("bearish regular")
        elif b[z]["h"] < b[a]["h"] and r[z] > r[a]:
            out.append("bearish hidden")
    if len(lo) >= 2 and r[lo[-1]] and r[lo[-2]]:
        a, z = lo[-2], lo[-1]
        if b[z]["l"] < b[a]["l"] and r[z] > r[a]:
            out.append("bullish regular")
        elif b[z]["l"] > b[a]["l"] and r[z] < r[a]:
            out.append("bullish hidden")
    return out


def weekly(b):
    out = {}
    for x in b:
        d = dt.date.fromisoformat(x["d"])
        k = (d - dt.timedelta(days=d.weekday())).isoformat()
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
        out.append({"d": g[0]["d"], "t": g[0]["t"], "o": g[0]["o"], "h": max(x["h"] for x in g), "l": min(x["l"] for x in g),
                    "c": g[-1]["c"], "v": sum(x["v"] for x in g)})
    return out


def vwap(bars):
    pv = vv = 0.0
    for x in bars:
        pv += (x["h"] + x["l"] + x["c"]) / 3 * x["v"]
        vv += x["v"]
    return pv / vv if vv else None


def trend_block(b):
    c = [x["c"] for x in b]
    r = rsi(c)
    mh = macd_hist(c)
    st, stl = supertrend(b)
    return {"close": round(c[-1], 2), "ema20": round(ema(c, 20)[-1], 2), "ema50": round(ema(c, 50)[-1], 2),
            "ema200": round(ema(c, 200)[-1], 2) if len(c) >= 200 else None, "rsi": round(r[-1], 1) if r[-1] else None,
            "macd_hist": round(mh[-1], 2), "macd_hist_prev": round(mh[-2], 2) if len(mh) > 1 else None,
            "supertrend": st, "st_line": stl, "adx": adx(b), "atr": round(atr(b) or 0, 2), "divergence": divergence(b, r)}


def tf_score(t):
    """-1..+1: where this timeframe points."""
    s = 0
    s += 1 if t["close"] > t["ema20"] else -1
    s += 1 if t["ema20"] > t["ema50"] else -1
    s += 1 if t["supertrend"] > 0 else -1
    s += 1 if t["macd_hist"] > 0 else -1
    if t["macd_hist_prev"] is not None:
        s += 0.5 if t["macd_hist"] > t["macd_hist_prev"] else -0.5
    return round(s / 4.5, 2)


def fib(b, look=60):
    seg = b[-look:]
    hi, lo = max(seg, key=lambda x: x["h"]), min(seg, key=lambda x: x["l"])
    up = seg.index(lo) < seg.index(hi)
    H, L = hi["h"], lo["l"]
    R = H - L
    lv = (0.236, 0.382, 0.5, 0.618, 0.786)
    if up:
        ret, ext = {k: round(H - R * k, 1) for k in lv}, {k: round(L + R * k, 1) for k in (1.272, 1.618)}
    else:
        ret, ext = {k: round(L + R * k, 1) for k in lv}, {k: round(H - R * k, 1) for k in (1.272, 1.618)}
    return {"swing": "up" if up else "down", "from": [lo["d"] if up else hi["d"], round(L if up else H, 1)],
            "to": [hi["d"] if up else lo["d"], round(H if up else L, 1)], "retracements": ret, "extensions": ext}


def floor_pivots(x):
    p = (x["h"] + x["l"] + x["c"]) / 3
    return {"P": round(p, 1), "R1": round(2 * p - x["l"], 1), "R2": round(p + x["h"] - x["l"], 1),
            "S1": round(2 * p - x["h"], 1), "S2": round(p - x["h"] + x["l"], 1)}


def intraday_block(bars, fut):
    """Session view on 1/3/5/15-minute candles; VWAP from the futures (indices have no volume)."""
    if not bars:
        return None
    last = bars[-1]["c"]
    vw = None
    if fut:
        fv = vwap(fut)
        if fv:
            vw = round(fv - (fut[-1]["c"] - last), 2)          # moved onto the index by removing the basis
    orb = bars[:15]
    out = {"bars": len(bars), "last_time": bars[-1]["t"], "open": bars[0]["o"], "high": max(x["h"] for x in bars),
           "low": min(x["l"] for x in bars), "last": last, "or15": [min(x["l"] for x in orb), max(x["h"] for x in orb)] if len(orb) == 15 else None,
           "vwap": vw, "above_vwap": (last > vw) if vw else None, "fut_oi_change": (fut[-1]["oi"] - fut[0]["oi"]) if fut and fut[0]["oi"] else None,
           "fut_price_change": round(fut[-1]["c"] - fut[0]["o"], 2) if fut else None}
    if out["fut_oi_change"] is not None:
        up, oi = out["fut_price_change"] > 0, out["fut_oi_change"] > 0
        out["futures_read"] = {(True, True): "long build-up", (True, False): "short covering", (False, True): "short build-up",
                               (False, False): "long unwinding"}[(up, oi)]
    if out["or15"]:
        lo, hi = out["or15"]
        brk = None
        for x in resample(bars[15:], 5):
            if x["c"] > hi:
                brk = ("up", x["t"])
                break
            if x["c"] < lo:
                brk = ("down", x["t"])
                break
        out["orb_first_5m_close"] = brk
    for n, name in ((1, "m1"), (3, "m3"), (5, "m5"), (15, "m15")):
        b = resample(bars, n)
        c = [x["c"] for x in b]
        r = rsi(c)
        st, stl = supertrend(b)
        mh = macd_hist(c)
        hi, lo = pivots(b, 2 if n >= 5 else 3)
        hh = len(hi) >= 2 and b[hi[-1]]["h"] > b[hi[-2]]["h"]
        hl = len(lo) >= 2 and b[lo[-1]]["l"] > b[lo[-2]]["l"]
        lh = len(hi) >= 2 and b[hi[-1]]["h"] < b[hi[-2]]["h"]
        ll = len(lo) >= 2 and b[lo[-1]]["l"] < b[lo[-2]]["l"]
        out[name] = {"rsi": round(r[-1], 1) if r[-1] else None, "supertrend": st, "st_line": stl,
                     "ema9_over_21": ema(c, 9)[-1] > ema(c, 21)[-1], "macd_hist": round(mh[-1], 2),
                     "structure": "higher highs/lows" if hh and hl else "lower highs/lows" if lh and ll else "mixed",
                     "swing_highs": [(b[i]["t"], round(b[i]["h"], 1)) for i in hi[-3:]],
                     "swing_lows": [(b[i]["t"], round(b[i]["l"], 1)) for i in lo[-3:]]}
    return out


def instruments():
    raw = get("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz", raw=True, timeout=90)
    return json.loads(gzip.GzipFile(fileobj=io.BytesIO(raw)).read().decode())


def front_future(rows, name, today):
    t0 = dt.datetime.combine(today, dt.time()).timestamp() * 1000
    f = [r for r in rows if r.get("segment") == "NSE_FO" and r.get("instrument_type") == "FUT"
         and r.get("underlying_symbol") == name and (r.get("expiry") or 0) >= t0]
    return min(f, key=lambda r: r["expiry"])["instrument_key"] if f else None


def option_chain(key, spot, today):
    cs = get("%s/v2/option/contract?instrument_key=%s" % (API, q(key)), auth=True).get("data") or []
    exps = sorted({c["expiry"] for c in cs if c["expiry"] >= today.isoformat()})
    out = {"expiries": exps[:3]}
    for exp in exps[:2]:
        rows = get("%s/v2/option/chain?instrument_key=%s&expiry_date=%s" % (API, q(key), exp), auth=True).get("data") or []
        ks = []
        for r in rows:
            ce, pe = r.get("call_options") or {}, r.get("put_options") or {}
            cm, pm, cg, pg = ce.get("market_data") or {}, pe.get("market_data") or {}, ce.get("option_greeks") or {}, pe.get("option_greeks") or {}
            ks.append({"k": r["strike_price"], "ce_key": ce.get("instrument_key"), "pe_key": pe.get("instrument_key"),
                       "ce": cm.get("ltp"), "ce_prev": cm.get("close_price"), "ce_oi": cm.get("oi") or 0, "ce_doi": (cm.get("oi") or 0) - (cm.get("prev_oi") or 0),
                       "ce_vol": cm.get("volume") or 0, "ce_iv": cg.get("iv"), "ce_delta": cg.get("delta"), "ce_bid": cm.get("bid_price"), "ce_ask": cm.get("ask_price"),
                       "pe": pm.get("ltp"), "pe_prev": pm.get("close_price"), "pe_oi": pm.get("oi") or 0, "pe_doi": (pm.get("oi") or 0) - (pm.get("prev_oi") or 0),
                       "pe_vol": pm.get("volume") or 0, "pe_iv": pg.get("iv"), "pe_delta": pg.get("delta"), "pe_bid": pm.get("bid_price"), "pe_ask": pm.get("ask_price")})
        ks.sort(key=lambda s: s["k"])
        if not ks:
            continue
        toi_c, toi_p = sum(s["ce_oi"] for s in ks), sum(s["pe_oi"] for s in ks)
        dc, dp = sum(s["ce_doi"] for s in ks), sum(s["pe_doi"] for s in ks)
        pain = min(ks, key=lambda s: sum(max(0, s["k"] - x["k"]) * x["ce_oi"] + max(0, x["k"] - s["k"]) * x["pe_oi"] for x in ks))["k"]
        atm = min(ks, key=lambda s: abs(s["k"] - spot))
        near = [s for s in ks if abs(s["k"] - spot) <= 0.025 * spot]
        i = ks.index(atm)

        def spread(b, a, p):
            return round(100 * (a - b) / p, 2) if b and a and p else None
        e = {"expiry": exp, "pcr_oi": round(toi_p / toi_c, 2) if toi_c else None,
             "pcr_change": round(dp / dc, 2) if dc > 0 else None, "call_oi_added": dc, "put_oi_added": dp, "max_pain": pain, "atm": atm["k"],
             "atm_ce": {"ltp": atm["ce"], "prev": atm["ce_prev"], "iv": atm["ce_iv"], "delta": atm["ce_delta"], "spread_pct": spread(atm["ce_bid"], atm["ce_ask"], atm["ce"]), "key": atm["ce_key"]},
             "atm_pe": {"ltp": atm["pe"], "prev": atm["pe_prev"], "iv": atm["pe_iv"], "delta": atm["pe_delta"], "spread_pct": spread(atm["pe_bid"], atm["pe_ask"], atm["pe"]), "key": atm["pe_key"]},
             "call_walls": [(s["k"], s["ce_oi"], s["ce_doi"]) for s in sorted(near, key=lambda s: -s["ce_oi"])[:3]],
             "put_walls": [(s["k"], s["pe_oi"], s["pe_doi"]) for s in sorted(near, key=lambda s: -s["pe_oi"])[:3]],
             "call_writing": [(s["k"], s["ce_doi"]) for s in sorted(near, key=lambda s: -s["ce_doi"])[:3] if s["ce_doi"] > 0],
             "put_writing": [(s["k"], s["pe_doi"]) for s in sorted(near, key=lambda s: -s["pe_doi"])[:3] if s["pe_doi"] > 0],
             "call_unwinding": [(s["k"], s["ce_doi"]) for s in sorted(near, key=lambda s: s["ce_doi"])[:3] if s["ce_doi"] < 0],
             "put_unwinding": [(s["k"], s["pe_doi"]) for s in sorted(near, key=lambda s: s["pe_doi"])[:3] if s["pe_doi"] < 0],
             "band": [{k: s[k] for k in ("k", "ce", "ce_oi", "ce_doi", "ce_vol", "ce_iv", "pe", "pe_oi", "pe_doi", "pe_vol", "pe_iv")} for s in ks[max(0, i - 4):i + 5]]}
        if dc or dp:
            e["oi_read"] = ("puts written faster than calls (support building)" if dp > dc else "calls written faster than puts (resistance building)")
        out[exp] = e
    return out


def chain_score(ch, spot):
    """-1..+1 from the nearest expiry's OI positioning."""
    if not ch or not ch.get("expiries") or ch["expiries"][0] not in ch:
        return 0.0, []
    e = ch[ch["expiries"][0]]
    s, why = 0.0, []
    if e["pcr_oi"] is not None:
        if e["pcr_oi"] >= 1.2:
            s += 0.3; why.append("PCR %.2f put-heavy (support)" % e["pcr_oi"])
        elif e["pcr_oi"] <= 0.7:
            s -= 0.3; why.append("PCR %.2f call-heavy (resistance)" % e["pcr_oi"])
    if e["call_oi_added"] or e["put_oi_added"]:
        r = (e["put_oi_added"] - e["call_oi_added"]) / (abs(e["put_oi_added"]) + abs(e["call_oi_added"]) or 1)
        s += 0.4 * r; why.append("OI added today: puts %s vs calls %s" % (format(e["put_oi_added"], ","), format(e["call_oi_added"], ",")))
    cw = min((k for k, _, _ in e["call_walls"] if k >= spot), default=None)
    pw = max((k for k, _, _ in e["put_walls"] if k <= spot), default=None)
    if cw and pw:
        pos = (spot - pw) / (cw - pw) if cw > pw else 0.5
        s += 0.3 * (0.5 - pos)
        why.append("between put wall %s and call wall %s (%.0f%% of the way up)" % (pw, cw, 100 * pos))
    return round(max(-1, min(1, s)), 2), why


def bias_of(D, W, I, ch, spot):
    """-100 (strongly bearish) .. +100 (strongly bullish) from weekly, daily, VWAP, 5/15-minute and the chain."""
    cs, cwhy = chain_score(ch, spot)
    comp = {"weekly": tf_score(W), "daily": tf_score(D)}
    if I:
        comp["vwap"] = 1 if I["above_vwap"] else -1 if I["above_vwap"] is False else 0
        comp["m5"] = (I["m5"]["supertrend"] + (1 if I["m5"]["ema9_over_21"] else -1)) / 2
        comp["m15"] = 1 if I["m15"]["structure"] == "higher highs/lows" else -1 if I["m15"]["structure"] == "lower highs/lows" else 0
    comp["chain"] = cs
    wts = {"weekly": 10, "daily": 15, "vwap": 20, "m5": 15, "m15": 15, "chain": 25}
    tot = sum(wts[k] for k in comp)
    return {"score": round(100 * sum(wts[k] * v for k, v in comp.items()) / tot, 1), "components": comp, "chain_reasons": cwhy,
            "note": "-100 strongly bearish .. +100 strongly bullish; |score| < 35 means no clear edge"}


# ---------------------------------------------------------------- stocks
def universe(name):
    for h in LIST_HOSTS:
        try:
            text = get(h + LISTS[name], raw=True, timeout=30).decode("utf-8", "replace")
            rows = [{"sym": r["Symbol"].strip(), "isin": r["ISIN Code"].strip(), "sector": (r.get("Industry") or "").strip()}
                    for r in csv.DictReader(io.StringIO(text)) if r.get("Symbol") and r.get("ISIN Code")]
            if len(rows) >= 40:
                return rows
        except Exception:  # noqa: BLE001
            continue
    return []


def stock_daily(u, nifty_c, before=None):
    b = daily("NSE_EQ|" + u["isin"], 420)
    if before:
        b = [x for x in b if x["d"] < before]              # completed sessions only
    if len(b) < 60:
        return None
    c = [x["c"] for x in b]
    t = trend_block(b)
    wk = weekly(b)
    wc = [x["c"] for x in wk]
    v20 = sum(x["v"] for x in b[-21:-1]) / 20
    t.update(sym=u["sym"], isin=u["isin"], sector=u["sector"], last_day=b[-1]["d"], prev_high=b[-1]["h"], prev_low=b[-1]["l"],
             chg1=round(100 * (c[-1] / c[-2] - 1), 2), chg5=round(100 * (c[-1] / c[-6] - 1), 2),
             rs20=round(100 * ((c[-1] / c[-21]) / (nifty_c[-1] / nifty_c[-21]) - 1), 2) if len(nifty_c) > 21 else 0.0,
             vol_x=round(b[-1]["v"] / v20, 2) if v20 else None, avg_vol=v20, turnover_cr=round(c[-1] * v20 / 1e7, 1),
             hi20=c[-1] >= max(c[-21:-1]), lo20=c[-1] <= min(c[-21:-1]), from_hi52=round(100 * (c[-1] / max(x["h"] for x in b[-250:]) - 1), 2),
             weekly_up=(ema(wc, 10)[-1] > ema(wc, 30)[-1]) if len(wc) >= 30 else None)
    return t


def daily_side_score(s, side):
    d = 1 if side == "long" else -1
    pts = 0
    pts += 5 if (s["close"] - s["ema20"]) * d > 0 else 0
    pts += 5 if (s["ema20"] - s["ema50"]) * d > 0 else 0
    pts += 4 if s["supertrend"] == d else 0
    pts += 3 if s["weekly_up"] is (d > 0) else 0
    pts += 3 if s["macd_hist"] * d > 0 else 0
    rs = s["rs20"] * d
    pts += 15 if rs > 15 else 11 if rs > 8 else 7 if rs > 3 else 3 if rs > 0 else 0
    vx = s["vol_x"] or 0
    pts += 8 if vx >= 2 else 5 if vx >= 1.3 else 2 if vx >= 0.8 else 0
    if s["chg1"] * d < -4:
        pts -= 15                                          # fell (or jumped) hard against the side last session
    elif s["chg1"] * d > 1:
        pts += 2
    r = s["rsi"] or 50
    if (d > 0 and r > 78) or (d < 0 and r < 22):
        pts -= 8                                           # stretched: bounce/pullback risk
    if (d > 0 and "bearish regular" in s["divergence"]) or (d < 0 and "bullish regular" in s["divergence"]):
        pts -= 5
    return pts                                             # 0..43


def stock_live(s, side, nifty_today_pct, elapsed_frac):
    bars = minutes("NSE_EQ|" + s["isin"])
    if len(bars) < 16:
        return None
    d = 1 if side == "long" else -1
    last = bars[-1]["c"]
    vw = vwap(bars)
    orb = bars[:15]
    hi, lo = max(x["h"] for x in orb), min(x["l"] for x in orb)
    vol_today = sum(x["v"] for x in bars)
    rvol = vol_today / (s["avg_vol"] * max(elapsed_frac, 0.05)) if s["avg_vol"] else None
    b5 = resample(bars, 5)
    st5, stl5 = supertrend(b5, 7, 2.5)
    c5 = [x["c"] for x in b5]
    r5 = rsi(c5)
    brk = None
    for x in resample(bars[15:], 5):
        if x["c"] > hi:
            brk = ("up", x["t"])
            break
        if x["c"] < lo:
            brk = ("down", x["t"])
            break
    day_pct = 100 * (last / bars[0]["o"] - 1)
    ext_atr = abs(last - vw) / s["atr"] if (vw and s["atr"]) else None
    return {"last": last, "time": bars[-1]["t"], "or15": [lo, hi], "vwap": round(vw, 2) if vw else None, "rvol": round(rvol, 2) if rvol else None,
            "orb_first_5m_close": brk, "st5": st5, "st5_line": stl5, "rsi5": round(r5[-1], 1) if r5[-1] else None,
            "day_pct": round(day_pct, 2), "rs_today": round(day_pct - nifty_today_pct, 2), "ext_from_vwap_atr": round(ext_atr, 2) if ext_atr else None,
            "trigger_ok": bool(brk and brk[0] == ("up" if d > 0 else "down")) and (last > hi if d > 0 else last < lo),
            "vwap_side_ok": bool(vw) and (last - vw) * d > 0, "st5_ok": st5 == d}


def live_side_score(L, side):
    if not L:
        return 0, ["no live candles"]
    d = 1 if side == "long" else -1
    pts, why = 0, []
    if L["trigger_ok"]:
        pts += 12; why.append("first 5-min close %s the 9:15-9:30 range at %s" % ("above" if d > 0 else "below", L["orb_first_5m_close"][1]))
    if L["vwap_side_ok"]:
        pts += 6; why.append("%s VWAP" % ("above" if d > 0 else "below"))
    if L["st5_ok"]:
        pts += 4; why.append("5-min SuperTrend %s" % ("up" if d > 0 else "down"))
    rv = L["rvol"] or 0
    pts += 8 if rv >= 2 else 5 if rv >= 1.3 else 0
    if rv:
        why.append("relative volume %.1fx" % rv)
    if L["rs_today"] * d > 0.5:
        pts += 5; why.append("%+.1f%% vs Nifty today" % L["rs_today"])
    if L["ext_from_vwap_atr"] is not None and L["ext_from_vwap_atr"] > 0.8:
        pts -= 12; why.append("EXTENDED %.1f ATR from VWAP: do not chase" % L["ext_from_vwap_atr"])
    return pts, why                                        # up to 35


# ---------------------------------------------------------------- main
def phase(now):
    hm = now.strftime("%H:%M")
    if now.weekday() >= 5:
        return "weekend"
    if hm < "09:15":
        return "pre-market"
    if hm < "09:30":
        return "opening range (no entries yet)"
    if hm < "11:30":
        return "prime window"
    if hm < "13:30":
        return "midday (half size, A+ only)"
    if hm < "15:00":
        return "late (no new stock entries; manage exits)"
    if hm <= "15:30":
        return "closing (flat by now)"
    return "closed"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="edge.json")
    ap.add_argument("--universe", default="nifty500", choices=sorted(LISTS))
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--no-stocks", action="store_true")
    a = ap.parse_args()
    now = dt.datetime.now(IST)
    today = now.date()
    out = {"generated_ist": now.isoformat(timespec="seconds"), "phase": phase(now), "token": bool(TOKEN), "notes": []}
    nd = daily(IDX["NIFTY"])
    live_bars = []
    try:
        live_bars = minutes(IDX["NIFTY"])
    except Exception as e:  # noqa: BLE001
        out["notes"].append("intraday endpoint failed: %s" % e)
    live = bool(live_bars) and live_bars[0]["d"] == today.isoformat()
    sess_day = today.isoformat() if live else nd[-1]["d"]
    if live and nd and nd[-1]["d"] == today.isoformat():
        nd = nd[:-1]                                       # daily trend from completed sessions only
    if not live and now.weekday() < 5 and "09:15" <= now.strftime("%H:%M") <= "15:30":
        out["phase"] = "market closed today (holiday or no data yet): plan for the next session"
    out["data"] = {"mode": "LIVE (today, ~1 minute delay)" if live else "LAST SESSION (not real-time)", "session": sess_day,
                   "last_completed_day": nd[-1]["d"]}
    try:
        rows = instruments()
    except Exception as e:  # noqa: BLE001
        rows = []
        out["notes"].append("instrument list failed (no futures VWAP): %s" % e)
    nifty_today_pct = 0.0
    for name in ("NIFTY", "BANKNIFTY"):
        b = nd if name == "NIFTY" else [x for x in daily(IDX[name]) if not (live and x["d"] == today.isoformat())]
        wk = weekly(b)
        bars = live_bars if (live and name == "NIFTY") else minutes(IDX[name], None if live else sess_day)
        fk = front_future(rows, name, today) if rows else None
        fut = []
        if fk:
            try:
                fut = minutes(fk, None if live else sess_day)
            except Exception:  # noqa: BLE001
                fut = []
        D, W = trend_block(b), trend_block(wk)
        I = intraday_block(bars, fut)
        spot = I["last"] if I else D["close"]
        blk = {"daily": D, "weekly": W, "fib": fib(b), "pivots": floor_pivots(b[-1]), "prev_day": b[-1], "intraday": I, "spot": spot}
        if name == "NIFTY" and I:
            nifty_today_pct = 100 * (I["last"] / I["open"] - 1)
        ch = None
        if TOKEN:
            try:
                ch = option_chain(IDX[name], spot, today)
            except Exception as e:  # noqa: BLE001
                out["notes"].append("%s option chain failed: %s" % (name, e))
        else:
            out["notes"].append("No UPSTOX_TOKEN: option chain skipped (judge options from price only, or skip options).")
        blk["chain"] = ch
        blk["bias"] = bias_of(D, W, I, ch, spot)
        out[name] = blk
    vb = daily(IDX["VIX"], 120)
    out["VIX"] = {"last": vb[-1]["c"] if vb else None, "prev": vb[-2]["c"] if len(vb) > 1 else None,
                  "avg20": round(sum(x["c"] for x in vb[-20:]) / 20, 2) if len(vb) >= 20 else None, "day": vb[-1]["d"] if vb else None}
    if not a.no_stocks:
        uni = universe(a.universe)
        if not uni:
            out["notes"].append("stock list not reachable; stocks skipped")
        nifty_c = [x["c"] for x in nd]
        rows_s = []
        with cf.ThreadPoolExecutor(4) as ex:
            for r in ex.map(lambda u: _safe(stock_daily, u, nifty_c), uni):
                if r:
                    rows_s.append(r)
        out["breadth"] = {"n": len(rows_s), "up_last_day": sum(1 for r in rows_s if r["chg1"] > 0),
                          "above_ema20": sum(1 for r in rows_s if r["close"] > r["ema20"])}
        sect = {}
        for r in rows_s:
            sect.setdefault(r["sector"], []).append(r["chg5"])
        out["sectors_5d"] = sorted(((k, round(sum(v) / len(v), 2), len(v)) for k, v in sect.items() if len(v) >= 4), key=lambda x: -x[1])
        liquid = [r for r in rows_s if r["turnover_cr"] >= 50 and r["close"] >= 50]
        elapsed = 0.0
        if live:
            m = now.hour * 60 + now.minute - 555
            elapsed = max(0.0, min(1.0, m / 375))
        lists = {}
        for side in ("long", "short"):
            cand = sorted(liquid, key=lambda r: -daily_side_score(r, side))[:max(a.top, 10) * 2 if live else a.top]
            res = []
            for r in cand:
                ds = daily_side_score(r, side)
                item = {k: r[k] for k in ("sym", "sector", "close", "prev_high", "prev_low", "chg1", "chg5", "rs20", "rsi", "atr", "vol_x",
                                          "turnover_cr", "hi20", "lo20", "from_hi52", "weekly_up", "divergence", "supertrend", "st_line", "ema20")}
                item["daily_score"] = ds
                if live:
                    L = _safe(stock_live, r, side, nifty_today_pct, elapsed)
                    ls, why = live_side_score(L, side)
                    item.update(live=L, live_score=ls, live_why=why)
                item["score"] = ds + item.get("live_score", 0)
                res.append(item)
            lists[side] = sorted(res, key=lambda x: -x["score"])[:a.top]
        out["stocks"] = lists
    with open(a.out, "w") as f:
        json.dump(out, f, separators=(",", ":"), default=str)
    print("wrote %s | %s | session %s | phase %s | Nifty bias %s | Bank Nifty bias %s" % (
        a.out, out["data"]["mode"], sess_day, out["phase"], out["NIFTY"]["bias"]["score"], out["BANKNIFTY"]["bias"]["score"]))


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        return None


if __name__ == "__main__":
    sys.exit(main())
