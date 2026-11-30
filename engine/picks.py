"""Morning picks: before 9:15, the stocks to BUY above yesterday's high or SHORT below yesterday's low,
with the exact Groww order (trigger, limit, stop, target), ranked by how this same rule did on each
stock over its recent sessions; and the evening report card that checks every pick on the day's bars.

Everything a pick uses is known before the market opens: prior sessions' bars, the prior day's
high / low / close, the 20-day trend, Nifty's prior day, and overnight headlines."""

import datetime
import math

from . import config, sim
from .day import ist, STEP, hhmm
from .skills import scan, entry, tm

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


def summarize(rs, tested):
    """Per-trade net R values -> the history numbers a pick is ranked by."""
    avg = sum(rs) / len(rs) if rs else None
    fills = len(rs)
    return {"days": tested, "fills": fills, "wins": sum(1 for x in rs if x > 0),
            "win_rate": round(100 * sum(1 for x in rs if x > 0) / fills, 1) if rs else None,
            "avg_R": round(avg, 3) if avg is not None else None,
            "score": (avg * fills / (fills + 8)) if avg is not None else None}


def net_r(r, p):
    return r["R"] - (0.0009 * r["entry"]) / p["risk"]        # charges + slippage, in R


def history(days_sorted, sess, upto, side, n=60):
    """The same rule replayed on this stock's own sessions before `upto` (each with its own prior days)."""
    idx = [i for i, d in enumerate(days_sorted) if d[0] < upto]
    rs, tested = [], 0
    for i in idx[-n:]:
        p = plan(days_sorted[:i], side)
        if not p:
            continue
        tested += 1
        r = play(p, sess[days_sorted[i][0]])
        if not r or not r.get("filled"):
            continue
        rs.append(net_r(r, p))
    return summarize(rs, tested)


# ---------------------------------------------------------------- market mood (known before 9:15)

def mood(nifty_days, vix_prev=None, mode=None):
    """Nifty's daily closes before the day (oldest first) + India VIX's last close ->
    which sides the picks may take and how many picks."""
    closes = [x[4] for x in nifty_days]
    out = {"trend": "unknown", "sides": ["buy", "sell"], "max_picks": config.PICKS_PER_DAY, "vix": vix_prev}
    if len(closes) >= 26:
        ma20 = sum(closes[-20:]) / 20
        ma20_then = sum(closes[-25:-5]) / 20
        c = closes[-1]
        slope = 100 * (ma20 / ma20_then - 1)
        out.update(nifty_close=round(c, 2), ma20=round(ma20, 2), slope_pct=round(slope, 2),
                   vs_ma20_pct=round(100 * (c / ma20 - 1), 2))
        if c > ma20 and ma20 > ma20_then:
            out["trend"], out["sides"] = "up", ["buy"]
        elif c < ma20 and ma20 < ma20_then:
            out["trend"], out["sides"] = "down", ["sell"]
        else:
            out["trend"] = "sideways"
    mode = config.MOOD_FILTER if mode is None else mode
    out["mode"] = "soft" if mode == "soft" else "hard" if mode else "off"
    if out["mode"] != "hard":
        out["sides"] = ["buy", "sell"]
    if vix_prev is not None and vix_prev >= config.VIX_HIGH:
        out["max_picks"] = config.PICKS_WHEN_VIX_HIGH
    words = {"up": "Nifty is in an uptrend (above a rising 20-day average): BUY picks only",
             "down": "Nifty is in a downtrend (below a falling 20-day average): SHORT picks only",
             "sideways": "Nifty is sideways: both BUY and SHORT picks", "unknown": "Not enough Nifty history: both sides"}
    if out["mode"] == "soft":
        words.update(up="Nifty is in an uptrend (above a rising 20-day average): buys get a bonus, shorts need a stronger setup",
                     down="Nifty is in a downtrend (below a falling 20-day average): shorts get a bonus, buys need a stronger setup",
                     sideways="Nifty is sideways: buys and shorts on equal terms")
    elif out["mode"] == "off":
        words = {k: "Market mood ignored: buys and shorts on equal terms" for k in words}
    out["text"] = words[out["trend"]] + (". India VIX %.1f is high: only %d picks" % (vix_prev, out["max_picks"])
                                         if vix_prev is not None and vix_prev >= config.VIX_HIGH else "")
    return out


def mood_adj(side, md):
    """Soft mood: (score change, reason)."""
    if md.get("mode") != "soft" or md.get("trend") not in ("up", "down"):
        return 0.0, None
    with_ = (md["trend"] == "up") == (side == "buy")
    if with_:
        return config.MOOD_WITH, "Goes with the market (Nifty %strend)" % ("up" if md["trend"] == "up" else "down")
    return -config.MOOD_AGAINST, "Against the market (Nifty %strend): made the list on its own strength" % (
        "up" if md["trend"] == "up" else "down")


def tm_odds(sess, day, p, replays=None):
    """The skill's time machine on a morning pick: thousands of replays of the rest of the day from the
    first 5-minute bar at the trigger, drawn from this stock's own last 60 full sessions."""
    full = [sess[d] for d in sorted(sess) if d < day and len(sess[d]) == tm.SESSION_BARS][-60:]
    if len(full) < tm.MIN_SESSIONS:
        return None
    pool = [[] for _ in range(tm.SESSION_BARS)]
    for bars in full:
        for i in range(1, tm.SESSION_BARS):
            pc = bars[i - 1]["c"]
            pool[i].append((bars[i]["o"] / pc, bars[i]["h"] / pc, bars[i]["l"] / pc, bars[i]["c"] / pc))
    last = (FLAT.hour * 60 + FLAT.minute - tm.OPEN_MIN) // 5 - 1
    mc = tm.simulate(pool, p["trigger"], p["stop"], p["target"], 0, last, replays or config.PICK_REPLAYS, 19, 2, p["side"])
    return {"p_target": mc["p_target"], "p_stop": mc["p_stop"], "p_neither": mc["p_neither"], "p_green": mc["p_green"],
            "avg_R": mc["avg_R"], "replays": mc["replays"], "pool_sessions": len(full),
            "bands": [[round(x, 2) for x in b] for b in mc["bands"]][::3],
            "band_times": [tm.clock12(tm.OPEN_MIN + 5 * (j + 1)) for j in range(0, last + 1)][::3]}


def context(before, side, nifty_prev):
    """(bonus, reasons, daily setups) from the stock's own recent days."""
    closes = [x[4] for x in before]
    tags, nums = scan.find_setups(closes) if len(closes) >= 30 else ([], {})
    _, o, h, l, cl, v = before[-1]
    pos = (cl - l) / (h - l) if h > l else 0.5
    ma20 = nums.get("ma20")
    low20 = min(x[3] for x in before[-21:-1])
    reasons, bonus = [], 0.0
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
    return bonus, reasons, tags


def tradable(before):
    """(ok, why, turnover in Rs crore a day)."""
    c = before[-1][4]
    if c < config.MIN_PRICE:
        return False, "too_cheap", 0
    turnover = sum(x[4] * x[5] for x in before[-20:]) / 20 / 1e7
    if turnover < config.MIN_TURNOVER_CR:
        return False, "thin", turnover
    return True, "", turnover


def rank(cands, md, top):
    """Best side per stock among the sides the mood allows, highest score first, at most the mood's cap."""
    best = {}
    for c in cands:
        if c["side"] not in md["sides"]:
            continue
        if c["symbol"] not in best or c["score"] > best[c["symbol"]]["score"]:
            best[c["symbol"]] = c
    return sorted(best.values(), key=lambda x: -x["score"])[:min(top, md["max_picks"])]


# ---------------------------------------------------------------- choosing the day's picks

def choose(day, stocks, info, sessions, nifty, news=None, top=10, vix=None):
    """The picks for `day`, from everything known before it opens."""
    cands = []
    nd = [x for x in (daily(nifty) if nifty else []) if x[0] < day]
    nifty_prev = round(100 * (nd[-1][4] / nd[-2][4] - 1), 2) if len(nd) >= 2 else None
    vd = sorted(d for d in (vix or {}) if d < day)
    vix_prev = round(vix[vd[-1]][-1]["c"], 2) if vd else None
    md = mood(nd, vix_prev)
    counts = {"stocks": len(stocks), "usable": 0, "too_cheap": 0, "thin": 0, "no_edge": 0}
    for sym in stocks:
        sess = sessions.get(sym) or {}
        days = daily(sess)
        before = [x for x in days if x[0] < day]
        if len(before) < 35:
            continue
        counts["usable"] += 1
        ok, why, turnover = tradable(before)
        if not ok:
            counts[why] += 1
            continue
        found = False
        for side in ("buy", "sell"):
            p = plan(before, side)
            if not p:
                continue
            hist = history(days, sess, day, side)
            if hist["fills"] < config.MIN_HISTORY_FILLS or hist["score"] is None or hist["score"] <= 0:
                continue
            bonus, reasons, tags = context(before, side, nifty_prev)
            reasons.insert(0, "Same rule on this stock, last %d sessions: %d trades, %s%% won, avg %+.2fR after costs"
                           % (hist["days"], hist["fills"], hist["win_rate"], hist["avg_R"]))
            cands.append(dict(p, symbol=sym, name=info.get(sym, {}).get("name", ""),
                              industry=info.get(sym, {}).get("industry", ""), hist=hist,
                              score=round(hist["score"] + bonus, 4), reasons=reasons, setups=tags,
                              turnover_cr=round(turnover, 1)))
            found = True
        if not found:
            counts["no_edge"] += 1
    for c in cands:
        d, why = mood_adj(c["side"], md)
        if d:
            c["score"] = round(c["score"] + d, 4)
            c["reasons"].append(why)
    ranked = rank(cands, md, len(cands) or 1)
    cap = min(top, md["max_picks"])
    picks, skipped = [], []
    for cnd in ranked[:cap * 3]:
        flags, items, sent = [], [], 0
        try:
            cnd["tm"] = tm_odds(sessions.get(cnd["symbol"]) or {}, day, cnd)
        except Exception:  # noqa: BLE001 - odds are extra, never a reason to lose a pick
            cnd["tm"] = None
        if cnd["tm"]:
            t = cnd["tm"]
            cnd["score"] = round(cnd["score"] + max(-config.TM_CAP, min(config.TM_CAP, config.TM_WEIGHT * t["avg_R"])), 4)
            cnd["reasons"].append("Time machine, %d replays of tomorrow: target %d%%, stop %d%%, avg %+.2fR"
                                  % (t["replays"], round(100 * t["p_target"]), round(100 * t["p_stop"]), t["avg_R"]))
        if news is not None:
            items, results, sent = news(cnd["symbol"], cnd["name"])
            against = -sent if cnd["side"] == "buy" else sent
            if results:
                skipped.append({"symbol": cnd["symbol"], "side": cnd["side"], "why": "results / board meeting due"})
                continue
            if against >= 2:
                skipped.append({"symbol": cnd["symbol"], "side": cnd["side"], "why": "news points the other way"})
                continue
            if against:
                cnd["score"] = round(cnd["score"] - max(-config.NEWS_CAP, min(config.NEWS_CAP, config.NEWS_STEP * against)), 4)
            if against < 0:
                cnd["reasons"].append("Fresh news backs this side (%d stor%s)" % (-against, "y" if against == -1 else "ies"))
            elif against == 1:
                flags.append("One news story points the other way: read it before placing")
        cnd["news"], cnd["flags"], cnd["news_score"] = items, flags, sent
        picks.append(cnd)
    picks = sorted(picks, key=lambda x: -x["score"])[:cap]
    for i, cnd in enumerate(picks):
        cnd["rank"] = i + 1
    return {"date": day.isoformat(), "based_on": nd[-1][0].isoformat() if nd else None,
            "nifty_prev_pct": nifty_prev, "mood": md, "counts": dict(counts, candidates=len(cands)), "picks": picks,
            "news_skipped": skipped,
            "rules": {"entry": "SL-limit order at the trigger: buy above yesterday's high / short below yesterday's low",
                      "live": "9:15 AM to 2:30 PM (cancel if not filled)", "stop": "half the average daily range (0.5%-2%)",
                      "target": "%dx the risk" % config.TARGET_R, "exit": "everything out by 3:15 PM",
                      "money": "the amount is per pick, x%d intraday leverage" % config.LEVERAGE}}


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
        r["net_R"] = round(net_r(r, p), 2)
        r["status"] = "right" if r["net_R"] > 0 else "wrong"      # right = made money after charges
        r["day_high"], r["day_low"] = day_hl
        r["sim"] = {}
        for a in config.AMOUNTS:
            s = sim.trade({"side": p["side"], "entry": r["entry"], "outcome": {"exit": r["exit"]}}, a)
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
