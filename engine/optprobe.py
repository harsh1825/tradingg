"""Probe: which Upstox endpoints give past Nifty option prices minute by minute (needed for an honest year test)."""
import datetime
import json
import os
import urllib.parse
import urllib.request

TOKEN = os.environ.get("UPSTOX_TOKEN", "")
NIFTY = "NSE_INDEX|Nifty 50"


def get(path, auth=True):
    h = {"Accept": "application/json", "User-Agent": "tradingg"}
    if auth and TOKEN:
        h["Authorization"] = "Bearer " + TOKEN
    try:
        with urllib.request.urlopen(urllib.request.Request("https://api.upstox.com" + path, headers=h), timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"status": "error", "http": e.code, "body": e.read().decode("utf-8", "replace")[:300]}
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "err": str(e)[:200]}


def show(name, d, n=3):
    data = d.get("data")
    if isinstance(data, dict) and "candles" in data:
        c = data["candles"]
        print("%-34s %s  candles=%d  first=%s  last=%s" % (name, d.get("status"), len(c), c[-1][:5] if c else None, c[0][:5] if c else None))
    elif isinstance(data, list):
        print("%-34s %s  items=%d  sample=%s" % (name, d.get("status"), len(data), json.dumps(data[:n])[:400]))
    else:
        print("%-34s %s" % (name, json.dumps(d)[:400]))
    return data


def run(a):
    q = urllib.parse.quote
    print("token present:", bool(TOKEN))
    today = datetime.date.today()
    # 1) Nifty index, 1-minute, a month a year ago (public v3)
    f, t = today - datetime.timedelta(days=365), today - datetime.timedelta(days=335)
    show("nifty 1m a year ago (v3)", get("/v3/historical-candle/%s/minutes/1/%s/%s" % (q(NIFTY, safe=""), t, f), auth=False))
    # 2) current option contracts
    cur = show("current option contracts", get("/v2/option/contract?instrument_key=" + q(NIFTY, safe="")), 1)
    if isinstance(cur, list) and cur:
        k = cur[0]["instrument_key"]
        show("live contract 1m last 5d (v3)", get("/v3/historical-candle/%s/minutes/1/%s/%s" % (q(k, safe=""), today, today - datetime.timedelta(days=5))))
    # 3) expired instruments
    ex = show("expired expiries", get("/v2/expired-instruments/expiries?instrument_key=" + q(NIFTY, safe="")), 5)
    if isinstance(ex, list) and ex:
        old = sorted(ex)[max(0, len(ex) - 40)]
        cs = show("expired contracts " + old, get("/v2/expired-instruments/option/contract?instrument_key=%s&expiry_date=%s" % (q(NIFTY, safe=""), old)), 1)
        if isinstance(cs, list) and cs:
            k = cs[len(cs) // 2]["instrument_key"]
            e = datetime.date.fromisoformat(old)
            show("expired contract 1m", get("/v2/expired-instruments/historical-candle/%s/1minute/%s/%s" % (q(k, safe=""), e, e - datetime.timedelta(days=6))))
        print("expiries available:", len(ex), "oldest", min(ex), "newest", max(ex))
