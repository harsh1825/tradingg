"""Morning picks: before 9:15, the stocks to BUY above yesterday's high or SHORT below yesterday's low,
with the exact Groww order (trigger, limit, stop, target), ranked by how this same rule did on each
stock over its recent sessions; and the evening report card that checks every pick on the day's bars.

Everything a pick uses is known before the market opens: prior sessions' bars, the prior day's
high / low / close, the 20-day trend, Nifty's prior day, and overnight headlines."""

import datetime
import math

from . import config, sim
from .day import ist, STEP, hhmm
from .skills import scan, entry

TICK = 0.05
CUTOFF = datetime.time(14, 30)      # an entry order not filled by 2:30 PM is cancelled
FLAT = datetime.time(*map(int, config.FLAT_BY.split(":")))


def up(x):
    return round(math.ceil(round(x / TICK, 6)) * TICK, 2)


def down(x):
    return round(math.floor(round(x / TICK, 6)) * TICK, 2)


# ---------------------------------------------------------------- daily view of 5-minute sessions

def daily(sess):
    """{date: bars} -> [(date, o, h, l, c, volume)] oldest first."""
    out = []
    for d in sorted(sess):
        b = sess[d]
        if len(b) < 60:          # half a session or less: not a usable day
            continue
        out.append((d, b[0]["o"], max(x["h"] for x in b), min(x["l"] for x in b), b[-1]["c"], sum(x["v"] for x in b)))
    return out


def atr(days, n=14):
    if len(days) < n + 1:
        return None
    trs = [max(h - l, abs(h - days[i - 1][4]), abs(l - days[i - 1][4])) for i, (_, o, h, l, c, v) in enumerate(days) if i]
    return sum(trs[-n:]) / n


# ---------------------------------------------------------------- the plan for one stock and one side

def plan(days_before, side):
    """The order for the next session from the sessions before it (oldest first). None if not tradable."""
    if len(days_before) < 21:
        return None
    _, o, h, l, c, v = days_before[-1]
    a = atr(days_before)
    if not a:
        return None
    risk_raw = min(max(0.5 * a, 0.005 * c), 0.02 * c)       # half the daily range, kept within 0.5% to 2%
    if side == "buy":
        trig = up(h * 1.0005)
        stop = down(trig - risk_raw)
        risk = round(trig - stop, 2)
        target = up(trig + config.TARGET_R * risk)
        limit = up(trig + 0.25 * risk)
    else:
        trig = down(l * 0.9995)
        stop = up(trig + risk_raw)
        risk = round(stop - trig, 2)
        target = down(trig - config.TARGET_R * risk)
        limit = down(trig - 0.25 * risk)
    if risk <= 0 or stop <= 0 or target <= 0:
        return None
    return {"side": side, "trigger": trig, "limit": limit, "stop": stop, "target": target, "risk": risk,
            "prev": {"high": round(h, 2), "low": round(l, 2), "close": round(c, 2)},
            "atr_pct": round(100 * a / c, 2)}


def play(p, bars):
    """The plan on one session's 5-minute bars, the way Groww would fill it: an SL-limit entry
    (trigger, limit) live from 9:15 to 2:30, then a stop-loss and a target; out at 3:15.
    A bar that touches the stop and the target counts as the stop. None = never filled."""
    long = p["side"] == "buy"
    trig, lim, stop, tgt = p["trigger"], p["limit"], p["stop"], p["target"]
    fill = fill_t = None
    for i, b in enumerate(bars):
        t = ist(b["t"])
        end = t + datetime.timedelta(seconds=STEP)
        if i == 0 and ((long and b["o"] > lim) or (not long and b["o"] < lim)):
            return {"filled": False, "status": "skipped: opened beyond the limit"}
        if fill is None:
            if t.time() >= CUTOFF:
                return None
            if long and b["h"] >= trig:
                if b["o"] >= trig:
                    fill = b["o"] if b["o"] <= lim else (lim if b["l"] <= lim else None)
                else:
                    fill = trig
            elif not long and b["l"] <= trig:
                if b["o"] <= trig:
                    fill = b["o"] if b["o"] >= lim else (lim if b["h"] >= lim else None)
                else:
                    fill = trig
            if fill is None:
                continue
            fill_t = hhmm(t)
            if (long and b["l"] <= stop) or (not long and b["h"] >= stop):      # same bar: assume the worst
                return done(p, fill, fill_t, stop, hhmm(end), "stop")
            continue
        if end.time() > FLAT:
            break
        if long:
            if b["o"] <= stop:
                return done(p, fill, fill_t, b["o"], hhmm(end), "stop (gapped)")
            if b["l"] <= stop:
                return done(p, fill, fill_t, stop, hhmm(end), "stop")
            if b["o"] >= tgt:
                return done(p, fill, fill_t, b["o"], hhmm(end), "target (gapped)")
            if b["h"] >= tgt:
                return done(p, fill, fill_t, tgt, hhmm(end), "target")
        else:
            if b["o"] >= stop:
                return done(p, fill, fill_t, b["o"], hhmm(end), "stop (gapped)")
            if b["h"] >= stop:
                return done(p, fill, fill_t, stop, hhmm(end), "stop")
            if b["o"] <= tgt:
                return done(p, fill, fill_t, b["o"], hhmm(end), "target (gapped)")
            if b["l"] <= tgt:
                return done(p, fill, fill_t, tgt, hhmm(end), "target")
        last = b
    if fill is None:
        return None
    held = [b for b in bars if (ist(b["t"]) + datetime.timedelta(seconds=STEP)).time() <= FLAT]
    last = held[-1]
    end = ist(last["t"]) + datetime.timedelta(seconds=STEP)
    return done(p, fill, fill_t, last["c"], hhmm(end), "3:15 exit" if end.time() >= FLAT else "data ended early")


def done(p, fill, fill_t, exit_p, exit_t, why):
    long = p["side"] == "buy"
    move = (exit_p - fill) if long else (fill - exit_p)
    return {"filled": True, "entry": round(fill, 2), "entry_time": fill_t, "exit": round(exit_p, 2),
            "exit_time": exit_t, "reason": why, "R": round(move / p["risk"], 2), "move_pct": round(100 * move / fill, 3)}


def history(days_sorted, sess, upto, side, n=60):
    """The same rule replayed on this stock's own sessions before `upto` (each with its own prior days)."""
    idx = [i for i, d in enumerate(days_sorted) if d[0] < upto]
    rs, fills, tested = [], 0, 0
    for i in idx[-n:]:
        p = plan(days_sorted[:i], side)
        if not p:
            continue
        tested += 1
        r = play(p, sess[days_sorted[i][0]])
        if not r or not r.get("filled"):
            continue
        fills += 1
        cost_r = (0.0009 * r["entry"]) / p["risk"]        # charges + slippage, in R
        rs.append(r["R"] - cost_r)
    avg = sum(rs) / len(rs) if rs else None
    return {"days": tested, "fills": fills, "wins": sum(1 for x in rs if x > 0),
            "win_rate": round(100 * sum(1 for x in rs if x > 0) / len(rs), 1) if rs else None,
            "avg_R": round(avg, 3) if avg is not None else None,
            "score": (avg * fills / (fills + 8)) if avg is not None else None}


# ---------------------------------------------------------------- choosing the day's picks

def choose(day, stocks, info, sessions, nifty, news=None, top=10):
    """The picks for `day`, from everything known before it opens."""
    cands = []
    nd = daily(nifty) if nifty else []
    nd = [x for x in nd if x[0] < day]
    nifty_prev = round(100 * (nd[-1][4] / nd[-2][4] - 1), 2) if len(nd) >= 2 else None
    counts = {"stocks": len(stocks), "usable": 0, "too_cheap": 0, "thin": 0, "no_edge": 0}
    for sym in stocks:
        sess = sessions.get(sym) or {}
        days = daily(sess)
        before = [x for x in days if x[0] < day]
        if len(before) < 35:
            continue
        counts["usable"] += 1
        c = before[-1][4]
        if c < config.MIN_PRICE:
            counts["too_cheap"] += 1
            continue
        turnover = sum(x[4] * x[5] for x in before[-20:]) / 20 / 1e7          # Rs crore a day
        if turnover < config.MIN_TURNOVER_CR:
            counts["thin"] += 1
            continue
        closes = [x[4] for x in before]
        tags, nums = scan.find_setups(closes) if len(closes) >= 30 else ([], {})
        _, o, h, l, cl, v = before[-1]
        pos = (cl - l) / (h - l) if h > l else 0.5
        ma20 = nums.get("ma20")
        low20 = min(x[3] for x in before[-21:-1])
        best = None
        for side in ("buy", "sell"):
            p = plan(before, side)
            if not p:
                continue
            hist = history(days, sess, day, side)
            if hist["fills"] < config.MIN_HISTORY_FILLS or hist["score"] is None or hist["score"] <= 0:
                continue
            reasons, bonus = [], 0.0
            reasons.append("Same rule on this stock, last %d sessions: %d trades, %s%% won, avg %+.2fR after costs"
                           % (hist["days"], hist["fills"], hist["win_rate"], hist["avg_R"]))
            if side == "buy":
                if pos >= 0.7:
                    bonus += 0.03
                    reasons.append("Closed near yesterday's high (strength into the close)")
                if ma20 and cl > ma20:
                    bonus += 0.03
                    reasons.append("Above its 20-day average (uptrend)")
                for tg, txt in (("breakout_20d", "Fresh 20-day closing high"), ("bull_flag", "Bull flag: strong run, tight last 5 days"),
                                ("reclaim_ma20", "Just climbed back above the 20-day average")):
                    if tg in tags:
                        bonus += 0.03
                        reasons.append(txt)
                if nifty_prev is not None and nifty_prev > 0:
                    bonus += 0.01
            else:
                if pos <= 0.3:
                    bonus += 0.03
                    reasons.append("Closed near yesterday's low (weakness into the close)")
                if ma20 and cl < ma20:
                    bonus += 0.03
                    reasons.append("Below its 20-day average (downtrend)")
                if cl < low20:
                    bonus += 0.03
                    reasons.append("Fresh 20-day closing low")
                if nifty_prev is not None and nifty_prev < 0:
                    bonus += 0.01
            score = hist["score"] + bonus
            if not best or score > best["score"]:
                best = dict(p, symbol=sym, name=info.get(sym, {}).get("name", ""),
                            industry=info.get(sym, {}).get("industry", ""), hist=hist, score=round(score, 4),
                            reasons=reasons, setups=tags, turnover_cr=round(turnover, 1))
        if best:
            cands.append(best)
        else:
            counts["no_edge"] += 1
    cands.sort(key=lambda x: -x["score"])
    picks = []
    for cnd in cands:
        flags, items = [], []
        if news is not None:
            items, results = news(cnd["symbol"], cnd["name"])
            if results:
                flags.append("Results/earnings in the news: skipped")
                continue
        cnd["news"], cnd["flags"] = items, flags
        cnd["rank"] = len(picks) + 1
        picks.append(cnd)
        if len(picks) >= top:
            break
    return {"date": day.isoformat(), "based_on": max((x[0] for x in daily(nifty) if x[0] < day), default=None),
            "nifty_prev_pct": nifty_prev, "counts": dict(counts, candidates=len(cands)), "picks": picks,
            "rules": {"entry": "SL-limit order at the trigger: buy above yesterday's high / short below yesterday's low",
                      "live": "9:15 AM to 2:30 PM (cancel if not filled)", "stop": "half the average daily range (0.5%-2%)",
                      "target": "%dx the risk" % config.TARGET_R, "exit": "everything out by 3:15 PM",
                      "split": "the amount is split equally across the %d picks, x%d intraday leverage" % (top, config.LEVERAGE)}}


# ---------------------------------------------------------------- the evening report card

def grade(doc, sess_by_sym, top=10):
    """Check every pick on the day's bars and price it for each amount (split across the picks)."""
    day = datetime.date.fromisoformat(doc["date"])
    totals = {str(a): {"net": 0.0, "charges": 0.0, "filled": 0, "wins": 0, "losses": 0} for a in config.AMOUNTS}
    n = max(1, len(doc["picks"]))
    for p in doc["picks"]:
        bars = (sess_by_sym.get(p["symbol"]) or {}).get(day)
        if not bars:
            p["result"] = {"filled": False, "status": "no data"}
            continue
        r = play(p, bars)
        day_hl = (round(max(b["h"] for b in bars), 2), round(min(b["l"] for b in bars), 2))
        if not r or not r.get("filled"):
            p["result"] = {"filled": False, "status": (r or {}).get("status") or "not triggered",
                           "day_high": day_hl[0], "day_low": day_hl[1], "open": round(bars[0]["o"], 2)}
            continue
        r["status"] = "right" if r["R"] > 0 else "wrong"
        r["day_high"], r["day_low"] = day_hl
        r["sim"] = {}
        for a in config.AMOUNTS:
            s = sim.trade({"side": p["side"], "entry": r["entry"], "outcome": {"exit": r["exit"]}}, a / n)
            r["sim"][str(a)] = s
            t = totals[str(a)]
            if s:
                t["net"] += s["net"]
                t["charges"] += s["charges"]["total"]
                t["filled"] += 1
                t["wins"] += s["net"] > 0
                t["losses"] += s["net"] <= 0
        r["closes"] = [round(b["c"], 2) for b in bars]
        p["result"] = r
    for t in totals.values():
        t["net"], t["charges"] = round(t["net"], 2), round(t["charges"], 2)
    filled = [p for p in doc["picks"] if p.get("result", {}).get("filled")]
    doc["report"] = {"graded_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "filled": len(filled), "right": sum(1 for p in filled if p["result"]["status"] == "right"),
                     "wrong": sum(1 for p in filled if p["result"]["status"] == "wrong"),
                     "not_triggered": len(doc["picks"]) - len(filled), "totals": totals}
    return doc


def portfolio_view(doc, amount):
    """The report card in the shape record.amount_stats expects."""
    trades = []
    for p in doc["picks"]:
        r = p.get("result") or {}
        s = (r.get("sim") or {}).get(str(amount))
        if r.get("filled") and s:
            trades.append({"net": s["net"], "charges": s["charges"]})
    return {"trades": trades, "net": round(sum(t["net"] for t in trades), 2)}


def next_session(day):
    d = day + datetime.timedelta(days=1)
    while not entry.trading_day(d)[0]:
        d += datetime.timedelta(days=1)
    return d
