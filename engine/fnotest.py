"""Nifty options year test: buy one lot of the weekly ATM call or put on a 1-minute opening-range breakout.

Rules come from the installed india-* skills: opening range 9:15 to 9:30 (or 9:45), entry on the first completed
bar that CLOSES beyond the range (filled at the next 1-minute open), stop at the range midpoint (or the far side,
or the option down 30%), target 1R / 2R / none, flat by 15:00, one trade a day, no entry after 13:30.
Calls on breakouts up, puts on breakdowns.

Upstox gives past option prices only on its paid Plus plan, so each option price is worked out from the Nifty
1-minute candle and India VIX (Black-76, VIX as the volatility, time left to the weekly Tuesday expiry), plus a
bid/ask cost on both sides and Groww's F&O charges. A check at the end compares that model with real option
prices on the last trading days (contracts that are still live), so the test says how far to trust it.

Honest test: every version is chosen on the first half of the year and judged on the unseen second half.
"""

import datetime
import json
import math
import os
import urllib.parse
import urllib.request

from . import market

NIFTY = "NSE_INDEX|Nifty 50"
VIX = "NSE_INDEX|India VIX"
LOT = 65
RATE = 0.065
STRIKE_STEP = 50
TOKEN = os.environ.get("UPSTOX_TOKEN", "")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def log(m):
    print(m, flush=True)


# ---------------------------------------------------------------- data
def minutes(key, days):
    k = urllib.parse.quote(key, safe="")
    out = {}
    end = datetime.date.today()
    while days > 0:
        fr = end - datetime.timedelta(days=min(28, days))
        got, err = market._upstox_get("/%s/minutes/1/%s/%s" % (k, end, fr))
        if err:
            log("  %s %s..%s: %s" % (key, fr, end, err))
        for c in got or []:
            out[c[0]] = c
        days -= (end - fr).days + 1
        end = fr - datetime.timedelta(days=1)
    by_day = {}
    for ts in sorted(out):
        t = datetime.datetime.fromisoformat(ts)
        m = (t.hour * 60 + t.minute) - (9 * 60 + 15)
        if 0 <= m < 375:
            c = out[ts]
            by_day.setdefault(t.date(), []).append((m, c[1], c[2], c[3], c[4]))
    return by_day


def daily(key, days):
    k = urllib.parse.quote(key, safe="")
    end = datetime.date.today()
    got, err = market._upstox_get("/%s/days/1/%s/%s" % (k, end, end - datetime.timedelta(days=days)))
    rows = sorted(got or [], key=lambda c: c[0])
    return [(datetime.date.fromisoformat(c[0][:10]), c[1], c[2], c[3], c[4]) for c in rows]


# ---------------------------------------------------------------- option model
def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def price(S, K, T, vol, cp):
    if T <= 0 or vol <= 0:
        return max(0.0, (S - K) if cp == "CE" else (K - S))
    S = S * math.exp(RATE * T)          # forward price: the interest carry makes calls dearer than puts
    sd = vol * math.sqrt(T)
    d1 = (math.log(S / K) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if cp == "CE":
        return S * ncdf(d1) - K * ncdf(d2)
    return K * ncdf(-d2) - S * ncdf(-d1)


def implied(P, S, K, T, cp):
    lo, hi = 0.01, 2.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if price(S, K, T, mid, cp) > P:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def expiry_for(d):
    """Nearest weekly Tuesday expiry after day d (the expiry day itself trades next week's contract)."""
    ahead = (1 - d.weekday()) % 7 or 7
    return d + datetime.timedelta(days=ahead)


def years_left(d, m, exp):
    now = datetime.datetime.combine(d, datetime.time(9, 15)) + datetime.timedelta(minutes=m)
    end = datetime.datetime.combine(exp, datetime.time(15, 30))
    return max(0.0, (end - now).total_seconds() / (365 * 86400))


def charges(buy, sell):
    """Groww F&O options: ₹20 an order, STT 0.15% of the sell premium (from 1 Apr 2026), NSE 0.03503%,
    SEBI ₹10 a crore, stamp 0.003% on the buy, GST 18% on brokerage + exchange + SEBI."""
    brk = 40.0
    stt = sell * 0.0015
    exch = (buy + sell) * 0.0003503
    sebi = (buy + sell) * 1e-6
    stamp = buy * 0.00003
    gst = 0.18 * (brk + exch + sebi)
    return brk + stt + exch + sebi + stamp + gst


# ---------------------------------------------------------------- strategy
STOPS = ("mid", "far", "prem30")
TARGETS = (1.0, 2.0, None)
FILTERS = ("none", "trend", "gap", "vixlow", "vixhigh", "narrow", "trend+gap")


def allowed(f, dirn, ctx, S, orw):
    if f == "none":
        return True
    ok = True
    if "trend" in f:
        ok &= (dirn > 0) == ctx["up_trend"]
    if "gap" in f:
        ok &= (dirn > 0) == (S > ctx["prev_close"])
    if f == "vixlow":
        ok &= ctx["vix_low"]
    if f == "vixhigh":
        ok &= not ctx["vix_low"]
    if f == "narrow":
        ok &= orw <= 0.5 * ctx["avg_range"]
    return ok


def one_day(d, bars, vixm, ctx, orn, conf, stop, target, filt, spread):
    if len(bars) < 300:
        return None
    idx = {b[0]: b for b in bars}
    orb = [b for b in bars if b[0] < orn]
    if len(orb) < orn - 3:
        return None
    orh, orl = max(b[2] for b in orb), min(b[3] for b in orb)
    mid, orw = (orh + orl) / 2, orh - orl
    exp = expiry_for(d)

    def vol(m):
        v = vixm.get(m)
        return (v or ctx["vix_prev"]) / 100.0

    entry = None
    for b in bars:
        m = b[0]
        if m < orn or m + 1 > 255:
            continue
        if conf == 5 and (m + 1) % 5:
            continue
        c = b[4]
        dirn = 1 if c > orh else -1 if c < orl else 0
        if not dirn or not allowed(filt, dirn, ctx, c, orw):
            continue
        nb = idx.get(m + 1)
        if not nb:
            continue
        entry = (m + 1, nb[1], dirn)
        break
    if not entry:
        return None
    em, S0, dirn = entry
    cp = "CE" if dirn > 0 else "PE"
    K = round(S0 / STRIKE_STEP) * STRIKE_STEP
    p0 = price(S0, K, years_left(d, em, exp), vol(em), cp) + spread
    risk = abs(S0 - mid) if stop in ("mid", "prem30") else (S0 - orl if dirn > 0 else orh - S0)
    if risk <= 0:
        return None
    sl = (mid if stop == "mid" else orl if dirn > 0 else orh) if stop != "prem30" else None
    if sl is not None and (S0 - sl) * dirn <= 0:
        return None
    tg = S0 + dirn * target * risk if target else None
    exit_S, xm, why = None, None, "15:00"
    for b in bars:
        m = b[0]
        if m < em:
            continue
        o, h, l, c = b[1], b[2], b[3], b[4]
        worst, best = (l, h) if dirn > 0 else (h, l)
        if sl is not None and (worst - sl) * dirn <= 0:
            exit_S, xm, why = (o if (o - sl) * dirn <= 0 else sl), m, "stop"
            break
        if stop == "prem30" and price(worst, K, years_left(d, m, exp), vol(m), cp) <= 0.7 * (p0 - spread):
            exit_S, xm, why = worst, m, "stop"
            break
        if tg is not None and (best - tg) * dirn >= 0:
            exit_S, xm, why = (o if (o - tg) * dirn >= 0 else tg), m, "target"
            break
        if m >= 345:
            exit_S, xm = c, m
            break
    if exit_S is None:
        exit_S, xm = bars[-1][4], bars[-1][0]
    p1 = max(0.05, price(exit_S, K, years_left(d, xm, exp), vol(xm), cp) - spread)
    buy, sell = p0 * LOT, p1 * LOT
    return {"day": d.isoformat(), "side": cp, "strike": K, "in": round(p0, 2), "out": round(p1, 2),
            "gross": round(sell - buy, 2), "cost": round(charges(buy, sell), 2), "why": why,
            "at": "%02d:%02d" % divmod(9 * 60 + 15 + em, 60)}


def summarise(trades):
    n = len(trades)
    g = sum(t["gross"] for t in trades)
    c = sum(t["cost"] for t in trades)
    return {"trades": n, "won": sum(1 for t in trades if t["gross"] - t["cost"] > 0),
            "gross": round(g), "charges": round(c), "net": round(g - c)}


# ---------------------------------------------------------------- calibration on real live contracts
def calibrate(days, nifty, vixm_by_day):
    if not TOKEN:
        return {"note": "no token"}
    req = urllib.request.Request("https://api.upstox.com/v2/option/contract?instrument_key=" + urllib.parse.quote(NIFTY, safe=""),
                                 headers={"Accept": "application/json", "Authorization": "Bearer " + TOKEN, "User-Agent": "tradingg"})
    with urllib.request.urlopen(req, timeout=30) as r:
        contracts = json.loads(r.read().decode()).get("data") or []
    by = {(c["expiry"], c["strike_price"], c["instrument_type"]): c["instrument_key"] for c in contracts}
    rows = []
    for d in days[-10:]:
        bars = {b[0]: b for b in nifty.get(d, [])}
        if 45 not in bars or 285 not in bars:
            continue
        listed = sorted({c["expiry"] for c in contracts if c.get("weekly") is not None})
        exp_s = next((e for e in listed if e >= expiry_for(d).isoformat()), None)
        if not exp_s:
            continue
        exp = datetime.date.fromisoformat(exp_s)
        S0 = bars[45][4]
        K = round(S0 / STRIKE_STEP) * STRIKE_STEP
        for cp in ("CE", "PE"):
            key = by.get((exp.isoformat(), float(K), cp)) or by.get((exp.isoformat(), K, cp))
            if not key:
                continue
            got, err = market._upstox_get("/%s/minutes/1/%s/%s" % (urllib.parse.quote(key, safe=""), d, d))
            real = {}
            for c in got or []:
                t = datetime.datetime.fromisoformat(c[0])
                real[(t.hour * 60 + t.minute) - 555] = c[4]
            if 45 not in real or 285 not in real:
                continue
            vm = vixm_by_day.get(d, {})
            S1 = bars[285][4]
            v0, v1 = (vm.get(45) or 14) / 100, (vm.get(285) or 14) / 100
            m0 = price(S0, K, years_left(d, 45, exp), v0, cp)
            m1 = price(S1, K, years_left(d, 285, exp), v1, cp)
            rows.append({"day": d.isoformat(), "side": cp, "strike": K, "expiry": exp.isoformat(),
                         "real_1000": real[45], "model_1000": round(m0, 1), "real_1400": real[285], "model_1400": round(m1, 1),
                         "real_change": round(real[285] - real[45], 1), "model_change": round(m1 - m0, 1),
                         "iv_real": round(100 * implied(real[45], S0, K, years_left(d, 45, exp), cp), 1), "vix": round(v0 * 100, 1)})
    if not rows:
        return {"note": "no live contract candles matched"}
    ch_err = [abs(r["model_change"] - r["real_change"]) for r in rows]
    move = [abs(r["real_change"]) for r in rows]
    return {"rows": rows, "avg_change_error": round(sum(ch_err) / len(rows), 1), "avg_real_change": round(sum(move) / len(rows), 1),
            "avg_level_error_pct": round(100 * sum(abs(r["model_1000"] - r["real_1000"]) / r["real_1000"] for r in rows) / len(rows), 1)}


# ---------------------------------------------------------------- run
def run(a):
    log("Fetching a year of Nifty and India VIX 1-minute candles...")
    nifty = minutes(NIFTY, 372)
    vix1 = minutes(VIX, 372)
    vixm = {d: {b[0]: b[4] for b in bs} for d, bs in vix1.items()}
    nd = daily(NIFTY, 480)
    vd = {r[0]: r[4] for r in daily(VIX, 480)}
    days = sorted(d for d in nifty if len(nifty[d]) >= 300)
    log("Nifty days: %d (%s to %s), VIX 1-minute days: %d" % (len(days), days[0], days[-1], len(vixm)))

    closes = [(r[0], r[4], r[2] - r[3]) for r in nd]
    ctxs = {}
    for d in days:
        prior = [c for c in closes if c[0] < d]
        if len(prior) < 30:
            continue
        ema = prior[0][1]
        for c in prior[-60:]:
            ema = ema + (c[1] - ema) * 2 / 21
        vprior = [vd[c[0]] for c in prior[-60:] if c[0] in vd]
        vprev = vprior[-1] if vprior else 14.0
        med = sorted(vprior)[len(vprior) // 2] if vprior else vprev
        ctxs[d] = {"prev_close": prior[-1][1], "up_trend": prior[-1][1] > ema, "vix_prev": vprev,
                   "vix_low": vprev <= med, "avg_range": sum(c[2] for c in prior[-14:]) / 14}
    days = [d for d in days if d in ctxs]
    half = len(days) // 2
    first, second = set(days[:half]), set(days[half:])
    log("Test days %d: first half %s..%s, second half %s..%s" % (len(days), days[0], days[half - 1], days[half], days[-1]))

    results = []
    for orn in (15, 30):
        for conf in (1, 5):
            for stop in STOPS:
                for target in TARGETS:
                    for filt in FILTERS:
                        trades = [t for d in days for t in [one_day(d, nifty[d], vixm.get(d, {}), ctxs[d], orn, conf, stop, target, filt, 1.0)] if t]
                        name = "OR%d %dm-close stop:%s target:%s filter:%s" % (orn, conf, stop, ("%gR" % target) if target else "15:00", filt)
                        results.append({"name": name, "cfg": [orn, conf, stop, target, filt],
                                        "first": summarise([t for t in trades if datetime.date.fromisoformat(t["day"]) in first]),
                                        "second": summarise([t for t in trades if datetime.date.fromisoformat(t["day"]) in second]),
                                        "all": summarise(trades), "trades": trades})
    pool = [r for r in results if r["first"]["trades"] >= 20]
    pool.sort(key=lambda r: -r["first"]["net"])
    best = pool[0]
    skills = next(r for r in results if r["cfg"] == [15, 5, "mid", 2.0, "none"])
    both = [r for r in results if r["first"]["net"] > 0 and r["second"]["net"] > 0 and r["first"]["trades"] >= 20]
    gross_pos = [r for r in results if r["all"]["gross"] > 0]
    o, c, s, t, f = best["cfg"]
    tough = summarise([x for d in days if d in second for x in [one_day(d, nifty[d], vixm.get(d, {}), ctxs[d], o, c, s, t, f, 2.0)] if x])
    try:
        cal = calibrate(days, nifty, vixm)
    except Exception as e:  # noqa: BLE001
        cal = {"note": "calibration failed: %s" % e}

    log("\n=== Nifty ATM weekly options, 1 lot (%d), %d versions ===" % (LOT, len(results)))
    log("Skills' default (OR15, 5-min close, stop mid, 2R, flat 15:00): first %s | second %s | all %s" % (skills["first"], skills["second"], skills["all"]))
    log("Best on the first half: %s" % best["name"])
    log("   first %s" % best["first"])
    log("   SECOND (unseen) %s" % best["second"])
    log("   second half with a 2-point bid/ask each side: %s" % tough)
    log("Top 5 on the first half, and how they did on the second:")
    for r in pool[:5]:
        log("   %-60s first %7d  second %7d  (trades %d/%d)" % (r["name"], r["first"]["net"], r["second"]["net"], r["first"]["trades"], r["second"]["trades"]))
    log("Versions positive after charges in BOTH halves: %d of %d" % (len(both), len(pool)))
    for r in sorted(both, key=lambda r: -min(r["first"]["net"], r["second"]["net"]))[:8]:
        log("   %-60s first %7d  second %7d" % (r["name"], r["first"]["net"], r["second"]["net"]))
    log("Versions positive before charges over the year: %d of %d" % (len(gross_pos), len(results)))
    log("Model check on real live option prices: %s" % json.dumps({k: v for k, v in cal.items() if k != "rows"}))
    for r in cal.get("rows", []):
        log("   %s" % r)

    lite = [{k: v for k, v in r.items() if k != "trades"} for r in results]
    doc = {"made": datetime.datetime.now(IST).isoformat(timespec="minutes"), "days": [days[0].isoformat(), days[-1].isoformat()],
           "split": days[half].isoformat(), "lot": LOT, "versions": lite, "best": {k: v for k, v in best.items() if k != "trades"},
           "best_trades": best["trades"], "skills_default": {k: v for k, v in skills.items() if k != "trades"},
           "skills_trades": skills["trades"], "both_halves": [r["name"] for r in both], "second_tough": tough, "calibration": cal}
    os.makedirs("data", exist_ok=True)
    with open("data/fnotest.json", "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    log("Wrote data/fnotest.json")
