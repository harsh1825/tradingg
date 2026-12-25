"""Checks that the UPSTOX_TOKEN secret works, without ever printing it."""

import json
import os
import urllib.error
import urllib.request

TOKEN = os.environ.get("UPSTOX_TOKEN", "").strip()
TESTS = [("fundamentals (key ratios, RELIANCE)", "/v2/fundamentals/INE002A01018/key-ratios"),
         ("live price (LTP, RELIANCE)", "/v3/market-quote/ltp?instrument_key=NSE_EQ%7CINE002A01018"),
         ("full quote (RELIANCE)", "/v2/market-quote/quotes?instrument_key=NSE_EQ%7CINE002A01018"),
         ("real-time feed (websocket authorize)", "/v3/feed/market-data-feed/authorize")]


def run(a=None):
    if not TOKEN:
        print("UPSTOX_TOKEN is not set in GitHub secrets")
        return 1
    print("Token present (%d characters)" % len(TOKEN))
    try:                                                   # when it expires (from the token's own payload; the token is never printed)
        import base64
        import datetime
        part = TOKEN.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode())
        if claims.get("exp"):
            ist = datetime.datetime.utcfromtimestamp(claims["exp"]) + datetime.timedelta(hours=5, minutes=30)
            print("EXPIRES %s IST" % ist.strftime("%a %d %b %Y %H:%M"))
        print("Token type hints: %s" % ", ".join("%s=%s" % (k, claims[k]) for k in ("isExtended", "isPlusPlan", "iat") if k in claims))
    except Exception:  # noqa: BLE001
        print("EXPIRES unknown (not a readable token)")
    for name, path in TESTS:
        req = urllib.request.Request("https://api.upstox.com" + path, headers={
            "Accept": "application/json", "Authorization": "Bearer " + TOKEN, "User-Agent": "tradingg"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                body = json.loads(r.read().decode())
            data = body.get("data")
            hint = ""
            if isinstance(data, dict):
                hint = ", keys: " + ", ".join(list(data)[:6])
                if "authorized_redirect_uri" in data or "authorizedRedirectUri" in data:
                    hint += " (websocket URL received)"
            elif isinstance(data, list):
                hint = ", %d items" % len(data)
            print("OK   %-40s %s%s" % (name, body.get("status"), hint))
        except urllib.error.HTTPError as e:
            msg = e.read().decode()[:200]
            print("FAIL %-40s HTTP %d %s" % (name, e.code, msg))
        except Exception as e:  # noqa: BLE001
            print("FAIL %-40s %s" % (name, e))
    for path in ("/v2/fundamentals/INE002A01018/income-statement?type=consolidated&time_period=quarterly",
                 "/v2/fundamentals/INE002A01018/share-holdings"):
        req = urllib.request.Request("https://api.upstox.com" + path, headers={
            "Accept": "application/json", "Authorization": "Bearer " + TOKEN, "User-Agent": "tradingg"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                print("SAMPLE", path.split("?")[0], json.dumps(json.loads(r.read().decode()))[:1500])
        except urllib.error.HTTPError as e:
            print("SAMPLE FAIL", path, e.code, e.read().decode()[:300])
    # the shape of the batch 1-minute OHLC answer (for the real-time live finder)
    keys = "NSE_EQ%7CINE002A01018,NSE_EQ%7CINE040A01034"
    for path in ("/v3/market-quote/ohlc?interval=I1&instrument_key=" + keys, "/v3/market-quote/ltp?instrument_key=" + keys):
        req = urllib.request.Request("https://api.upstox.com" + path, headers={
            "Accept": "application/json", "Authorization": "Bearer " + TOKEN, "User-Agent": "tradingg"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                print("SAMPLE", path.split("?")[0], json.dumps(json.loads(r.read().decode()))[:900])
        except urllib.error.HTTPError as e:
            print("SAMPLE FAIL", path.split("?")[0], e.code, e.read().decode()[:200])
    return 0
