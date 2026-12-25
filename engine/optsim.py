"""Nifty options auto-trader (dummy money, the Simulator wallet): reads every completed 1-minute candle.

Each installed india-* skill is one check, worked out here from live Upstox data:
  india-scanner     the day's bias from Nifty's daily chart (20-day average, 20-day high/low, oversold/overbought)
  india-entry       the opening range 9:15-9:30 and a completed 1-minute candle CLOSING beyond it (or a pullback
                    that holds and closes back in the trend), with a volume check on Nifty futures
  candle patterns   engulfing, hammer / shooting star, strong-close candles; VWAP, EMA 9/21, SuperTrend, RSI
  india-news        fresh Google News market headlines (a strong headline against the trade blocks it)
  india-analyst     results due today in the biggest Nifty companies (context, from NSE when it answers)
  india-insiders    bulk / block deals today in the biggest Nifty companies (context, from NSE when it answers)
  india-timemachine replays the trade (stop, 2R target, out by 15:00) from the same clock time on the last 60 sessions
  india-exit        the stop and the 2R target on Nifty; breakeven after 1R; option -35% stop; out by 15:00
  india-risk        entry window 9:30-13:30, at most 2 trades a day, Rs 3,000 daily loss limit, Rs 2,500 max loss a trade
  india-budget      one lot (65) of the weekly at-the-money option, only if it fits the limits
  india-alerts      a phone notification (ntfy) on every entry and exit
  india-broker      paper fills only, at the real option price (never a real order)

Once in a trade, every completed candle is judged again and it gets out on: the stop, the target, the option down 35%,
a reversal candle against it, two closes beyond EMA 21 and VWAP, a 5-minute SuperTrend flip, or 15:00.
Nothing here is tested on past data: it is a live trial, judged on its own results.
"""

import datetime
import gzip
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import market

NIFTY = "NSE_INDEX|Nifty 50"
VIX = "NSE_INDEX|India VIX"
LOT = 65
FILE = "optsim.json"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
UP = os.environ.get("UPSTOX_TOKEN", "").strip()
RISK = {"start": datetime.time(9, 30), "last_entry": datetime.time(13, 30), "flat": datetime.time(15, 0),
        "max_trades": 2, "day_loss": 3000, "trade_loss": 2500, "max_premium_value": 25000}
HEAVY = ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "BHARTIARTL", "TCS", "LT", "ITC", "SBIN", "AXISBANK"]
ST = {"day": None, "led": None, "sha": None, "saved": None, "last_min": 0, "hist": None, "daily": None, "contracts": None,
      "fut": None, "news": [], "news_t": 0, "nse": None, "last_px": 0, "slip": 0.5}


def log(L, m):
    (L.log if L else print)("Options: %s" % m)


# ---------------------------------------------------------------- data
def _auth_get(path, timeout=15):
    req = urllib.request.Request("https://api.upstox.com" + path, headers={"Accept": "application/json",
                                 "Authorization": "Bearer " + UP, "User-Agent": "tradingg"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _bars(raw, closed_only=True):
    now = time.time()
    out = []
    for c in sorted(raw or [], key=lambda c: c[0]):
        t = int(datetime.datetime.fromisoformat(c[0]).timestamp())
        if closed_only and t + 60 > now - 1:
            continue
        out.append({"t": t, "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": (c[5] if len(c) > 5 else 0) or 0})
    return out


def intraday(key):
    got, err = market._upstox_get("/intraday/%s/minutes/1" % urllib.parse.quote(key, safe=""), tries=2)
    return _bars(got)


def history(today):
    """Last ~60 sessions of Nifty 1-minute bars, {day: [(minute, o, h, l, c)]}, and a year of daily bars."""
    k = urllib.parse.quote(NIFTY, safe="")
    hist = {}
    end = today - datetime.timedelta(days=1)
    for _ in range(3):
        fr = end - datetime.timedelta(days=28)
        got, err = market._upstox_get("/%s/minutes/1/%s/%s" % (k, end, fr), tries=2)
        for c in got or []:
            t = datetime.datetime.fromisoformat(c[0])
            m = t.hour * 60 + t.minute - 555
            if 0 <= m < 375:
                hist.setdefault(t.date(), []).append((m, c[1], c[2], c[3], c[4]))
        end = fr - datetime.timedelta(days=1)
    hist = {d: sorted(v) for d, v in hist.items() if len(v) > 300}
    keep = sorted(hist)[-60:]
    got, err = market._upstox_get("/%s/days/1/%s/%s" % (k, today - datetime.timedelta(days=1), today - datetime.timedelta(days=400)), tries=2)
    daily = [(c[0][:10], c[1], c[2], c[3], c[4]) for c in sorted(got or [], key=lambda c: c[0])]
    return {d: hist[d] for d in keep}, daily


def nifty_future(today):
    try:
        raw = market.http_get("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz", timeout=60)
        rows = json.loads(gzip.GzipFile(fileobj=io.BytesIO(raw)).read().decode()) if raw[:2] == b"\x1f\x8b" else json.loads(raw)
    except Exception:  # noqa: BLE001
        return None
    t0 = datetime.datetime.combine(today, datetime.time()).timestamp() * 1000
    futs = [r for r in rows if r.get("segment") == "NSE_FO" and r.get("instrument_type") == "FUT"
            and (r.get("underlying_symbol") or r.get("asset_symbol")) == "NIFTY" and (r.get("expiry") or 0) >= t0]
    return min(futs, key=lambda r: r["expiry"])["instrument_key"] if futs else None


def contracts():
    doc = _auth_get("/v2/option/contract?instrument_key=" + urllib.parse.quote(NIFTY, safe=""), timeout=30)
    return doc.get("data") or []


def ltp(keys):
    q = ",".join(urllib.parse.quote(k, safe="") for k in keys)
    data = _auth_get("/v2/market-quote/ltp?instrument_key=" + q).get("data") or {}
    out = {}
    for v in data.values():
        k = v.get("instrument_token")
        if k and v.get("last_price"):
            out[k] = v["last_price"]
    return out


def pick_contract(spot, side, today):
    """Weekly expiry: the nearest one after today (on expiry day, next week's); strike at the money."""
    cs = ST["contracts"] or []
    exps = sorted({c["expiry"] for c in cs if c["expiry"] > today.isoformat()})
    if not exps:
        return None
    exp = exps[0]
    k = round(spot / 50) * 50
    for c in cs:
        if c["expiry"] == exp and float(c["strike_price"]) == float(k) and c["instrument_type"] == side:
            return {"key": c["instrument_key"], "name": "NIFTY %d %s %s" % (k, side, datetime.date.fromisoformat(exp).strftime("%d %b")),
                    "strike": k, "expiry": exp, "lot": c.get("lot_size") or LOT}
    return None


# ---------------------------------------------------------------- indicators and candles
def ema(vals, n):
    out, e = [], None
    for v in vals:
        e = v if e is None else e + (v - e) * 2 / (n + 1)
        out.append(e)
    return out


def rsi(closes, n=14):
    if len(closes) <= n:
        return 50.0
    g = l_ = 0.0
    for a, b in zip(closes[-n - 1:-1], closes[-n:]):
        d = b - a
        g, l_ = g + max(d, 0), l_ + max(-d, 0)
    return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


def five(bars):
    out = {}
    for b in bars:
        k = b["t"] - b["t"] % 300
        x = out.get(k)
        if not x:
            out[k] = dict(b, t=k)
        else:
            x.update(h=max(x["h"], b["h"]), l=min(x["l"], b["l"]), c=b["c"], v=x["v"] + b["v"])
    ks = sorted(out)
    if ks and ks[-1] + 300 > time.time():
        ks = ks[:-1]                                           # the 5-minute bar still forming
    return [out[k] for k in ks]


def supertrend(bars, n=10, mult=3.0):
    if len(bars) < n + 1:
        return 0
    trs = []
    for i in range(1, len(bars)):
        p, b = bars[i - 1], bars[i]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])))
    atr = sum(trs[:n]) / n
    up_band = dn_band = None
    trend = 1
    for i in range(n, len(bars)):
        atr = (atr * (n - 1) + trs[i - 1]) / n
        b = bars[i]
        mid = (b["h"] + b["l"]) / 2
        ub, lb = mid + mult * atr, mid - mult * atr
        if up_band is not None:
            ub = ub if ub < up_band or bars[i - 1]["c"] > up_band else up_band
            lb = lb if lb > dn_band or bars[i - 1]["c"] < dn_band else dn_band
        if up_band is not None:
            trend = 1 if b["c"] > up_band else -1 if b["c"] < dn_band else trend
        up_band, dn_band = ub, lb
    return trend


def pattern(bars):
    """The last completed candle: +1 bullish, -1 bearish, 0 none, with its name."""
    if len(bars) < 2:
        return 0, ""
    p, b = bars[-2], bars[-1]
    rng = max(b["h"] - b["l"], 0.01)
    body = abs(b["c"] - b["o"])
    if b["c"] > b["o"] and p["c"] < p["o"] and b["c"] >= p["o"] and b["o"] <= p["c"]:
        return 1, "bullish engulfing"
    if b["c"] < b["o"] and p["c"] > p["o"] and b["c"] <= p["o"] and b["o"] >= p["c"]:
        return -1, "bearish engulfing"
    lower, upper = min(b["o"], b["c"]) - b["l"], b["h"] - max(b["o"], b["c"])
    if lower >= 2 * body and upper <= 0.3 * rng and body > 0:
        return 1, "hammer"
    if upper >= 2 * body and lower <= 0.3 * rng and body > 0:
        return -1, "shooting star"
    if body >= 0.6 * rng and b["c"] > b["o"] and (b["h"] - b["c"]) <= 0.25 * rng:
        return 1, "strong green close"
    if body >= 0.6 * rng and b["c"] < b["o"] and (b["c"] - b["l"]) <= 0.25 * rng:
        return -1, "strong red close"
    return 0, ""


def vwap(fbars):
    pv = vv = 0.0
    for b in fbars:
        tp = (b["h"] + b["l"] + b["c"]) / 3
        pv += tp * b["v"]
        vv += b["v"]
    return pv / vv if vv else None


# ---------------------------------------------------------------- skills as checks
def scanner_bias(daily):
    """india-scanner on the daily chart: +1 up, -1 down, 0 none."""
    if len(daily) < 25:
        return 0, "not enough daily history"
    closes = [d[4] for d in daily]
    sma20 = sum(closes[-20:]) / 20
    hi20, lo20 = max(closes[-21:-1]), min(closes[-21:-1])
    r = rsi(closes, 14)
    c = closes[-1]
    if c >= hi20:
        return 1, "closed at a 20-day high (breakout)"
    if c <= lo20:
        return -1, "closed at a 20-day low (breakdown)"
    if r < 30:
        return 1, "oversold (daily RSI %.0f): bounce watch" % r
    if r > 70:
        return -1, "overbought (daily RSI %.0f)" % r
    return (1, "above its 20-day average") if c > sma20 else (-1, "below its 20-day average")


def news_check(now):
    """india-news: Google News India market headlines of the last hour; a strong one against the trade blocks it."""
    if time.time() - ST["news_t"] > 300:
        ST["news_t"] = time.time()
        try:
            url = "https://news.google.com/rss/search?q=" + urllib.parse.quote("Nifty OR Sensex OR \"stock market\" when:1h") + "&hl=en-IN&gl=IN&ceid=IN:en"
            root = ET.fromstring(market.http_get(url, timeout=15))
            items = []
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                try:
                    ts = datetime.datetime.strptime(it.findtext("pubDate") or "", "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=datetime.timezone.utc)
                except ValueError:
                    continue
                items.append({"title": title, "ts": ts.timestamp()})
            ST["news"] = sorted(items, key=lambda x: -x["ts"])[:20]
        except Exception:  # noqa: BLE001
            pass
    neg = re.compile(r"crash|plunge|tumble|slump|sell-?off|sinks|tank|bloodbath|war|attack|panic|slides", re.I)
    pos = re.compile(r"surge|soar|rall(y|ies)|jumps|record high|zooms|skyrocket|boom", re.I)
    fresh = [x for x in ST["news"] if time.time() - x["ts"] <= 20 * 60]
    mood = 0
    for x in fresh:
        mood += (1 if pos.search(x["title"]) else 0) - (1 if neg.search(x["title"]) else 0)
    return mood, fresh[:3]


def nse_context(today):
    """india-analyst and india-insiders: results due today and bulk/block deals in the 10 biggest Nifty companies.
    NSE often refuses cloud servers; then this is shown as not reachable and does not vote."""
    if ST["nse"] is not None:
        return ST["nse"]
    out = {"results": None, "deals": None}
    try:
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124 Safari/537.36", "Accept": "application/json", "Referer": "https://www.nseindia.com/"}
        op.open(urllib.request.Request("https://www.nseindia.com/", headers=h), timeout=10).read()
        ev = json.loads(op.open(urllib.request.Request("https://www.nseindia.com/api/event-calendar", headers=h), timeout=10).read().decode())
        d = today.strftime("%d-%b-%Y")
        out["results"] = sorted({e.get("symbol") for e in ev if e.get("symbol") in HEAVY and e.get("date") == d and "result" in (e.get("purpose") or "").lower()})
        bd = json.loads(op.open(urllib.request.Request("https://www.nseindia.com/api/snapshot-capital-market-largedeal", headers=h), timeout=10).read().decode())
        deals = []
        for key in ("BULK_DEALS_DATA", "BLOCK_DEALS_DATA"):
            for x in bd.get(key) or []:
                if x.get("symbol") in HEAVY:
                    deals.append("%s %s %s" % (x.get("symbol"), x.get("buySell") or "", x.get("clientName") or ""))
        out["deals"] = deals[:5]
    except Exception:  # noqa: BLE001
        pass
    ST["nse"] = out
    return out


def timemachine(dirn, minute, entry, stop, target):
    """india-timemachine: replay this trade from the same clock time on the last 60 sessions."""
    R = abs(entry - stop)
    if not ST["hist"] or R <= 0:
        return None
    res = []
    for d, bars in ST["hist"].items():
        start = next((b for b in bars if b[0] >= minute), None)
        if not start:
            continue
        P = start[4]
        r_pts = R * P / entry
        out = None
        for m, o, h, l, c in bars:
            if m <= start[0]:
                continue
            if m >= 345:
                out = max(-1.0, min(2.0, dirn * (c - P) / r_pts))
                break
            worst, best = (P - l, h - P) if dirn > 0 else (h - P, P - l)
            if worst >= r_pts:
                out = -1.0
                break
            if best >= 2 * r_pts:
                out = 2.0
                break
        if out is not None:
            res.append(out)
    if not res:
        return None
    n = len(res)
    return {"sessions": n, "target_first": round(100 * sum(1 for x in res if x == 2.0) / n),
            "stop_first": round(100 * sum(1 for x in res if x == -1.0) / n), "avg_r": round(sum(res) / n, 2)}


def charges(buy, sell):
    brk = 40.0
    exch = (buy + sell) * 0.0003503
    sebi = (buy + sell) * 1e-6
    return round(brk + sell * 0.0015 + exch + sebi + buy * 0.00003 + 0.18 * (brk + exch + sebi), 2)


def notify(msg):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return
    try:
        urllib.request.urlopen(urllib.request.Request("https://ntfy.sh/" + topic, data=msg.encode(), headers={"Title": "Tradingg: Nifty options"}), timeout=10)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- ledger
def ledger(L, today):
    if ST["led"] is None:
        got, sha = L.read_file(FILE)
        ST["led"], ST["sha"] = (got or {"started": today, "lot": LOT, "trades": [], "open": None}), sha
        ST["saved"] = repr(ST["led"])
    return ST["led"]


def save(L, today):
    led = ST["led"]
    if repr(led) != ST["saved"]:
        try:
            ST["sha"] = L.write_file(FILE, led, ST["sha"], "nifty options " + today)
            ST["saved"] = repr(led)
        except Exception as e:  # noqa: BLE001
            log(L, "ledger not saved: %s" % e)


# ---------------------------------------------------------------- the decision
def judge(nb, fb, fut_bars, vix_bars, now_ist, today):
    """All checks on the latest completed candles; returns (direction or 0, plan or None, checks)."""
    t915 = int(datetime.datetime.combine(today, datetime.time(9, 15), now_ist.tzinfo).timestamp())
    orb = [b for b in nb if t915 <= b["t"] < t915 + 900]
    checks = []
    if len(orb) < 12 or len(nb) < 25:
        return 0, None, [{"skill": "india-entry", "ok": None, "text": "building the opening range (9:15-9:30)"}]
    orh, orl = max(b["h"] for b in orb), min(b["l"] for b in orb)
    last, prev = nb[-1], nb[-2]
    closes = [b["c"] for b in nb]
    e9, e21 = ema(closes, 9), ema(closes, 21)
    vw = vwap(fut_bars) if fut_bars else None
    ref = (vw - (fut_bars[-1]["c"] - last["c"])) if (vw and fut_bars) else None   # VWAP moved onto the index (basis removed)
    st5 = supertrend(fb)
    r5 = rsi([b["c"] for b in fb], 14)
    pat, pname = pattern(nb)

    # india-entry: fresh close beyond the range, or a pullback to EMA 9 / VWAP that closes back in the trend
    dirn, how = 0, ""
    if last["c"] > orh and prev["c"] <= orh:
        dirn, how = 1, "closed above the opening-range high %.1f" % orh
    elif last["c"] < orl and prev["c"] >= orl:
        dirn, how = -1, "closed below the opening-range low %.1f" % orl
    elif last["c"] > orh and prev["l"] <= e9[-2] * 1.0002 and last["c"] > e9[-1] and pat > 0:
        dirn, how = 1, "above the range, pulled back to EMA 9 and closed back up (%s)" % pname
    elif last["c"] < orl and prev["h"] >= e9[-2] * 0.9998 and last["c"] < e9[-1] and pat < 0:
        dirn, how = -1, "below the range, pulled back to EMA 9 and closed back down (%s)" % pname
    side_txt = "inside the range %.1f-%.1f" % (orl, orh) if orl <= last["c"] <= orh else ("above the range" if last["c"] > orh else "below the range")
    if fut_bars and len(fut_bars) >= 21:
        vavg = sum(b["v"] for b in fut_bars[-21:-1]) / 20
        vol_ok = fut_bars[-1]["v"] >= 1.2 * vavg if vavg else True
        vol_txt = "futures volume %.1f× the 20-minute average" % (fut_bars[-1]["v"] / vavg if vavg else 0)
    else:
        vol_ok, vol_txt = True, "futures volume not available"
    checks.append({"skill": "india-entry", "ok": bool(dirn) and vol_ok, "text": (how if dirn else "no fresh signal: Nifty " + side_txt) + "; " + vol_txt})
    d = dirn or (1 if last["c"] > (orh + orl) / 2 else -1)        # direction the other checks are judged for

    bias, btxt = scanner_bias(ST["daily"] or [])
    checks.append({"skill": "india-scanner", "ok": bias == d, "text": "daily chart: " + btxt})
    votes = [("candle pattern", pat == d, pname or "no clear pattern on the last candle"),
             ("VWAP", ref is not None and (last["c"] - ref) * d > 0, ("Nifty %s VWAP %.1f" % ("above" if last["c"] > ref else "below", ref)) if ref else "no futures VWAP"),
             ("EMA 9/21", (e9[-1] - e21[-1]) * d > 0, "EMA 9 %s EMA 21" % ("above" if e9[-1] > e21[-1] else "below")),
             ("SuperTrend 5-min", st5 == d, "5-minute SuperTrend %s" % ("up" if st5 > 0 else "down" if st5 < 0 else "-")),
             ("RSI 5-min", (50 <= r5 <= 75) if d > 0 else (25 <= r5 <= 50), "RSI %.0f" % r5)]
    for name, ok, txt in votes:
        checks.append({"skill": "chart: " + name, "ok": ok, "text": txt})
    mood, fresh = news_check(now_ist)
    news_block = mood * d < 0
    checks.append({"skill": "india-news", "ok": not news_block,
                   "text": ("strong headline against this side: " if news_block else "no strong headline against it. ") + (" | ".join(x["title"][:90] for x in fresh) if fresh else "no market headline in the last 20 minutes")})
    nse = nse_context(today)
    checks.append({"skill": "india-analyst", "ok": None, "text": ("results today: " + ", ".join(nse["results"])) if nse["results"] else
                   ("no results today in the 10 biggest Nifty companies" if nse["results"] is not None else "NSE not reachable from the server (context only)")})
    checks.append({"skill": "india-insiders", "ok": None, "text": ("; ".join(nse["deals"])) if nse["deals"] else
                   ("no bulk/block deals in the 10 biggest Nifty companies" if nse["deals"] is not None else "NSE not reachable from the server (context only)")})
    vix = vix_bars[-1]["c"] if vix_bars else None
    checks.append({"skill": "India VIX", "ok": None, "text": "VIX %.1f" % vix if vix else "VIX not available"})

    # india-exit: stop and target on Nifty
    if dirn:
        if "range" in how and "pulled" not in how:
            stop = (orh + orl) / 2
        else:
            stop = (min(prev["l"], last["l"]) if dirn > 0 else max(prev["h"], last["h"]))
        R = abs(last["c"] - stop)
        R = max(15.0, min(60.0, R))
        stop = last["c"] - dirn * R
        target = last["c"] + dirn * 2 * R
        checks.append({"skill": "india-exit", "ok": True, "text": "stop Nifty %.1f, target %.1f (2R), breakeven after 1R, out by 15:00" % (stop, target)})
        minute = (now_ist.hour * 60 + now_ist.minute) - 555
        tm = timemachine(dirn, minute, last["c"], stop, target)
        tm_ok = bool(tm) and tm["avg_r"] >= 0.15
        checks.append({"skill": "india-timemachine", "ok": tm_ok, "text": ("%d past sessions from this time: target first %d%%, stop first %d%%, average %.2fR (needs 0.15R+ to cover option costs)" %
                       (tm["sessions"], tm["target_first"], tm["stop_first"], tm["avg_r"])) if tm else "no history to replay"})
        plan = {"dir": dirn, "entry_nifty": round(last["c"], 1), "stop": round(stop, 1), "target": round(target, 1), "R": round(R, 1), "how": how, "tm": tm}
    else:
        plan = None
        checks.append({"skill": "india-exit", "ok": None, "text": "sets the stop and target when a signal comes"})
        checks.append({"skill": "india-timemachine", "ok": None, "text": "replays the trade on 60 past sessions when a signal comes"})
    agree = sum(1 for _, ok, _ in votes if ok) + (1 if bias == d else 0)
    go = bool(dirn) and vol_ok and not news_block and agree >= 4 and plan and plan["tm"] and plan["tm"]["avg_r"] >= 0.15
    return (dirn if go else 0), plan, checks, agree


def exit_reason(pos, nb, fb, fut_bars, live_spot, now_ist):
    d = pos["dir"]
    if now_ist.time() >= RISK["flat"]:
        return "15:00: out by the skills' flat time"
    if live_spot is not None and (live_spot - pos["stop"]) * d <= 0:
        return "stop: Nifty %.1f reached the stop %.1f" % (live_spot, pos["stop"])
    if live_spot is not None and (live_spot - pos["target"]) * d >= 0:
        return "target: Nifty %.1f reached the 2R target %.1f" % (live_spot, pos["target"])
    if pos.get("now") and pos["now"] <= 0.65 * pos["entry"]:
        return "option down 35%"
    if not nb or nb[-1]["t"] <= pos["checked_t"]:
        return None
    pos["checked_t"] = nb[-1]["t"]
    after = [b for b in nb if b["t"] >= pos["entry_t"]]
    if len(after) < 2:
        return None
    closes = [b["c"] for b in nb]
    e9, e21 = ema(closes, 9), ema(closes, 21)
    pat, pname = pattern(nb)
    vw = vwap(fut_bars) if fut_bars else None
    ref = (vw - (fut_bars[-1]["c"] - nb[-1]["c"])) if (vw and fut_bars) else None
    gain = (nb[-1]["c"] - pos["entry_nifty"]) * d
    if gain >= pos["R"] and (pos["stop"] - pos["entry_nifty"]) * d < 0:
        pos["stop"] = pos["entry_nifty"]
        pos["notes"].append("%s: up 1R, stop moved to breakeven %.1f" % (now_ist.strftime("%H:%M"), pos["stop"]))
    if pat == -d and (nb[-1]["c"] - e9[-1]) * d < 0:
        return "reversal candle against the trade (%s) and a close beyond EMA 9" % pname
    if all((b["c"] - e) * d < 0 for b, e in zip(nb[-2:], e21[-2:])) and ref is not None and (nb[-1]["c"] - ref) * d < 0:
        return "two closes beyond EMA 21 and on the wrong side of VWAP"
    if fb and supertrend(fb) == -d and pos.get("st_at_entry") == d:
        return "5-minute SuperTrend flipped against the trade"
    return None


def tick(doc, L, now_ist, today):
    """Called from the live loop; works once a new 1-minute candle closes, and on live prices while in a trade."""
    if not UP:
        return False
    if now_ist.tzinfo is None:                                       # the live finder's clock is plain IST
        now_ist = now_ist.replace(tzinfo=IST)
    td = today.isoformat()
    led = ledger(L, td)
    if ST["day"] != td:
        ST.update(day=td, hist=None, nse=None)
        try:
            ST["hist"], ST["daily"] = history(today)
            ST["contracts"] = contracts()
            ST["fut"] = nifty_future(today)
            log(L, "history %d sessions, %d contracts, future %s" % (len(ST["hist"] or {}), len(ST["contracts"] or []), ST["fut"]))
        except Exception as e:  # noqa: BLE001
            log(L, "setup failed: %s" % e)
    t = now_ist.time()
    pos = led.get("open")
    changed = False
    # live price check while in a trade, every loop (~5 s)
    spot = None
    if pos and time.time() - ST["last_px"] >= 5:
        ST["last_px"] = time.time()
        try:
            px = ltp([pos["key"], NIFTY])
            spot = px.get(NIFTY) or next((v for k, v in px.items() if "Nifty" in k), None)
            if px.get(pos["key"]):
                pos["now"] = px[pos["key"]]
                pos["now_nifty"] = spot
                changed = True
        except Exception:  # noqa: BLE001
            pass
    minute = int(time.time()) // 60
    new_min = minute != ST["last_min"] and time.time() % 60 >= 3
    if not new_min and not (pos and spot is not None):
        return changed
    nb = fb = fut = vix = None
    if new_min:
        ST["last_min"] = minute
        if t < datetime.time(9, 16) or t > datetime.time(15, 31):
            return changed
        nb = intraday(NIFTY)
        nb = [b for b in nb if datetime.datetime.fromtimestamp(b["t"], IST).date() == today]
        fb = five(nb)
        fut = intraday(ST["fut"]) if ST["fut"] else []
        fut = [b for b in fut if datetime.datetime.fromtimestamp(b["t"], IST).date() == today]
        vix = intraday(VIX)
    if pos:
        why = exit_reason(pos, nb or [], fb or [], fut or [], spot, now_ist)
        if why:
            try:
                px = ltp([pos["key"]]).get(pos["key"]) or pos.get("now") or pos["entry"]
            except Exception:  # noqa: BLE001
                px = pos.get("now") or pos["entry"]
            out = max(0.05, round(px - ST["slip"], 2))
            buy, sell = pos["entry"] * pos["qty"], out * pos["qty"]
            ch = charges(buy, sell)
            tr = dict(pos, exit=out, exit_time=now_ist.strftime("%H:%M"), exit_nifty=spot or (nb[-1]["c"] if nb else None), why=why,
                      gross=round(sell - buy, 2), charges=ch, net=round(sell - buy - ch, 2), date=td)
            led["trades"].append(tr)
            led["open"] = None
            notify("EXIT %s at ₹%.2f (%s). Net ₹%+.0f" % (pos["name"], out, why, tr["net"]))
            log(L, "exit %s %s net %.0f" % (pos["name"], why, tr["net"]))
            pos, changed = None, True
    if new_min and nb:
        res = judge(nb, fb, fut, vix, now_ist, today)
        dirn, plan, checks = res[0], res[1], res[2]
        # entries come from the Edge system (engine/edge.py): its Nifty CE/PE call at 70+ out of 100
        sig = doc.get("edge_option_signal")
        dirn, plan = 0, None
        used = ST.setdefault("used", set())
        if sig and sig["id"] not in used and time.time() - sig["ts"] < 150:
            dirn = sig["dir"]
            plan = {"dir": dirn, "entry_nifty": round(nb[-1]["c"], 1), "stop": sig["stop"], "target": sig["target"], "R": sig["R"],
                    "how": sig["how"], "tm": sig.get("tm")}
        ed = doc.get("edge") or {}
        checks.insert(0, {"skill": "Edge system", "ok": True if dirn else None,
                          "text": ("%s: %s" % (ed.get("verdict"), (ed.get("best") or {}).get("trigger_txt") or "")) if ed else "starting"})
        agree = res[3] if len(res) > 3 else 0
        today_tr = [x for x in led["trades"] if x["date"] == td]
        day_net = sum(x["net"] for x in today_tr)
        risk_txt, risk_ok = [], True
        if not (RISK["start"] <= t <= RISK["last_entry"]):
            risk_ok = False
            risk_txt.append("outside the entry window 9:30-13:30")
        if len(today_tr) >= RISK["max_trades"]:
            risk_ok = False
            risk_txt.append("already %d trades today (max %d)" % (len(today_tr), RISK["max_trades"]))
        if day_net <= -RISK["day_loss"]:
            risk_ok = False
            risk_txt.append("daily loss limit ₹%d reached" % RISK["day_loss"])
        if today_tr and today_tr[-1]["net"] < 0 and today_tr[-1]["exit_time"] >= (now_ist - datetime.timedelta(minutes=5)).strftime("%H:%M"):
            risk_ok = False
            risk_txt.append("5-minute pause after a loss")
        if pos:
            risk_ok = False
            risk_txt.append("already in a trade")
        checks.append({"skill": "india-risk", "ok": risk_ok, "text": "; ".join(risk_txt) or "inside all limits (window 9:30-13:30, max 2 trades, ₹3,000 day loss, ₹2,500 a trade)"})
        budget_txt, opt = "", None
        if plan:
            opt = pick_contract(plan["entry_nifty"], "CE" if plan["dir"] > 0 else "PE", today)
            if opt:
                try:
                    opt["px"] = ltp([opt["key"]]).get(opt["key"])
                except Exception:  # noqa: BLE001
                    opt["px"] = None
            if opt and opt.get("px"):
                value = opt["px"] * opt["lot"]
                est_loss = 0.55 * plan["R"] * opt["lot"] + charges(value, value)
                fits = value <= RISK["max_premium_value"] and est_loss <= RISK["trade_loss"] and value <= (led_cash(doc) or 1e9)
                budget_txt = "%s at ₹%.2f: 1 lot (%d) = ₹%s; loss at the stop about ₹%.0f with charges%s" % (
                    opt["name"], opt["px"], opt["lot"], format(round(value), ","), est_loss, "" if fits else " - too big for the limits")
                if not fits:
                    risk_ok = False
            else:
                budget_txt = "option price not available"
                risk_ok = False
        checks.append({"skill": "india-budget", "ok": (bool(opt and opt.get("px")) and risk_ok) if plan else None, "text": budget_txt or "sizes one lot when a signal comes"})
        state = "watching"
        if dirn and risk_ok and opt and opt.get("px") and not pos:
            used.add(sig["id"])
            entry = round(opt["px"] + ST["slip"], 2)
            pos = {"id": "opt-%s-%s" % (td, now_ist.strftime("%H%M")), "key": opt["key"], "name": opt["name"], "side": "CE" if dirn > 0 else "PE",
                   "dir": dirn, "qty": opt["lot"], "entry": entry, "now": opt["px"], "entry_time": now_ist.strftime("%H:%M"), "entry_t": nb[-1]["t"] + 60,
                   "checked_t": nb[-1]["t"], "entry_nifty": plan["entry_nifty"], "stop": plan["stop"], "target": plan["target"], "R": plan["R"],
                   "how": plan["how"], "tm": plan["tm"], "agree": agree, "st_at_entry": supertrend(fb) if fb else 0,
                   "why_in": [c["skill"] + ": " + c["text"] for c in checks if c["ok"]], "notes": []}
            led["open"] = pos
            notify("BUY %s at ₹%.2f (1 lot). Stop Nifty %.1f, target %.1f. %s" % (pos["name"], entry, pos["stop"], pos["target"], plan["how"]))
            log(L, "entry %s at %.2f" % (pos["name"], entry))
            state = "entered"
        elif pos:
            state = "in a trade"
        elif dirn and not risk_ok:
            state = "signal blocked by risk/budget"
        elif ed:
            state = "Edge system: %s" % ed.get("verdict", "WAIT")
        ST["checks"] = {"time": now_ist.strftime("%H:%M"), "state": state, "nifty": nb[-1]["c"], "checks": checks}
        changed = True
    save(L, td)
    if changed:
        attach(doc, today)
    return changed


def led_cash(doc):
    return None                                                         # the wallet lives on the phone; the limit above caps the size


def attach(doc, today):
    led = ST["led"]
    if not led:
        return
    td = today.isoformat()
    tr = led["trades"]
    doc["opt"] = {"started": led["started"], "lot": LOT, "open": led.get("open"), "trades": tr[-30:],
                  "today": [x for x in tr if x["date"] == td], "net": round(sum(x["net"] for x in tr), 2),
                  "n": len(tr), "wins": sum(1 for x in tr if x["net"] > 0), "now": ST.get("checks"), "rules": RISK_TEXT}


RISK_TEXT = ("Entries come from the Edge system: a Nifty CE/PE scored 70+ out of 100 (see the Live tab). The skill checks below still run every minute. Before the Edge system, it bought 1 lot (65) of the weekly at-the-money call (or put) only when "
             "india-entry fires (a close beyond the 9:15-9:30 range, or a pullback that holds), with futures volume, at least 4 of 6 "
             "chart checks agreeing (daily bias from india-scanner, candle pattern, VWAP, EMA 9/21, 5-minute SuperTrend, RSI), no strong "
             "headline against it (india-news), the 60-session replay positive (india-timemachine), and inside india-risk / india-budget "
             "limits. Out on the stop, the 2R target, the option down 35%, a reversal candle, two closes beyond EMA 21 and VWAP, a SuperTrend "
             "flip, or 15:00. Dummy money, real option prices, Groww F&O charges. Not tested on past data: a live trial.")
