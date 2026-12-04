"""F&O open interest for the stocks that have futures: which way new money is going.

    price up   + open interest up   -> Long build-up   (new buyers coming in)
    price up   + open interest down -> Short covering  (short sellers getting out)
    price down + open interest up   -> Short build-up  (new short sellers coming in)
    price down + open interest down -> Long unwinding  (buyers getting out)

Uses the near-month future of each stock (Upstox instruments list), yesterday's close and open interest
from its daily candles, and the live price and open interest from Upstox quotes (needs UPSTOX_TOKEN).
"""

import datetime
import gzip
import io
import json
import os
import time
import urllib.parse
import urllib.request

from . import market

MASTER = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
LABELS = {(1, 1): "Long build-up", (1, -1): "Short covering", (-1, 1): "Short build-up", (-1, -1): "Long unwinding"}
MEANING = {"Long build-up": "price up, open interest up: new buyers coming in",
           "Short covering": "price up, open interest down: short sellers getting out",
           "Short build-up": "price down, open interest up: new short sellers coming in",
           "Long unwinding": "price down, open interest down: buyers getting out"}


def log(m):
    print(m, flush=True)


def futures(today, log=log):
    """{equity symbol (e.g. 'RELIANCE.NS'): {key, expiry, lot}} for the nearest future of each stock."""
    try:
        raw = market.http_get(MASTER, timeout=60)
        rows = json.loads(gzip.GzipFile(fileobj=io.BytesIO(raw)).read().decode()) if raw[:2] == b"\x1f\x8b" else json.loads(raw)
    except Exception as e:  # noqa: BLE001
        log("F&O: instruments list unavailable (%s)" % e)
        return {}
    out = {}
    t0 = datetime.datetime.combine(today, datetime.time()).timestamp() * 1000
    for r in rows:
        if r.get("segment") != "NSE_FO" or r.get("instrument_type") != "FUT":
            continue
        und = r.get("underlying_symbol") or r.get("asset_symbol") or ""
        if not und or (r.get("underlying_type") or "EQUITY") not in ("EQUITY", "EQ"):
            continue
        exp = r.get("expiry") or 0
        if exp < t0:
            continue
        sym = und + ".NS"
        if sym not in out or exp < out[sym]["expiry"]:
            out[sym] = {"key": r["instrument_key"], "expiry": exp, "lot": r.get("lot_size"), "name": r.get("trading_symbol")}
    log("F&O: %d stocks with futures" % len(out))
    return out


def prev_day(fut, today, log=log):
    """Yesterday's close and open interest of each future (public daily candles)."""
    to = (today - datetime.timedelta(days=1)).isoformat()
    fr = (today - datetime.timedelta(days=10)).isoformat()
    for sym, f in fut.items():
        k = urllib.parse.quote(f["key"], safe="")
        got, err = market._upstox_get("/%s/days/1/%s/%s" % (k, to, fr), tries=2)
        cs = sorted(((got or {}).get("data") or {}).get("candles") or [], key=lambda c: c[0])
        if cs:
            f["prev_close"], f["prev_oi"] = cs[-1][4], (cs[-1][6] if len(cs[-1]) > 6 else None)
    ok = sum(1 for f in fut.values() if f.get("prev_oi"))
    log("F&O: yesterday's open interest for %d futures" % ok)
    return fut


def live(fut, token):
    """{equity symbol: {label, oi_chg_pct, price_chg_pct, oi}} from one or two batch quote requests."""
    keys = [f["key"] for f in fut.values() if f.get("prev_oi")]
    by_key = {f["key"]: s for s, f in fut.items()}
    out = {}
    for i in range(0, len(keys), 450):
        q = ",".join(urllib.parse.quote(k, safe="") for k in keys[i:i + 450])
        req = urllib.request.Request("https://api.upstox.com/v2/market-quote/quotes?instrument_key=" + q,
                                     headers={"Accept": "application/json", "Authorization": "Bearer " + token, "User-Agent": "tradingg"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode()).get("data") or {}
        except Exception:  # noqa: BLE001
            continue
        for v in data.values():
            k = v.get("instrument_token") or ""
            s = by_key.get(k)
            f = fut.get(s or "")
            if not f or not v.get("last_price") or v.get("oi") is None or not f.get("prev_oi") or not f.get("prev_close"):
                continue
            pc = (v["last_price"] / f["prev_close"] - 1) * 100
            oc = (v["oi"] / f["prev_oi"] - 1) * 100
            lab = LABELS.get((1 if pc >= 0 else -1, 1 if oc >= 0 else -1))
            out[s] = {"label": lab, "oi_chg": round(oc, 1), "price_chg": round(pc, 2), "oi": v["oi"]}
    return out


def check(a=None):
    """python -m engine.run fnocheck: shows the futures list and one live reading (needs UPSTOX_TOKEN)."""
    today = datetime.date.today()
    fut = futures(today)
    sample = dict(list(fut.items())[:5])
    for s, f in sample.items():
        log("  %s -> %s expiry %s lot %s" % (s, f["key"], datetime.datetime.utcfromtimestamp(f["expiry"] / 1000).date(), f["lot"]))
    prev_day(sample, today)
    for s, f in sample.items():
        log("  %s prev close %s prev OI %s" % (s, f.get("prev_close"), f.get("prev_oi")))
    tok = os.environ.get("UPSTOX_TOKEN", "").strip()
    if tok:
        for s, x in live(sample, tok).items():
            log("  %s %s: price %+.2f%%, OI %+.1f%%" % (s, x["label"], x["price_chg"], x["oi_chg"]))
    return 0
