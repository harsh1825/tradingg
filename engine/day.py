"""One trading day, A to Z, with the day-trader-skill rules: opening-range breakouts (buy) and
breakdowns (short), the exit plan, what actually happened, the time machine, context and news."""

import datetime
import json
from decimal import Decimal

from . import config
from .skills import entry, exit_, tm, news, scan

STEP = 300
FLAT = datetime.time(*map(int, config.FLAT_BY.split(":")))
CFG = {"no_entries_before": "09:45", "no_entries_after": config.FLAT_BY}


def ist(ts):
    return entry.to_eastern(entry.utc_of(ts))


def utc_at(day, t):
    return entry.eastern_to_utc(datetime.datetime.combine(day, t))


def hhmm(dt):
    return dt.strftime("%H:%M")


# ---------------------------------------------------------------- bars

def sessions_of(text, sym):
    """Chart JSON -> (meta, {date: [bars of the regular session, oldest first]})."""
    ch = entry.parse_chart(text, sym)
    out = {}
    for b in ch["bars"]:
        if b["t"] % STEP:
            continue
        loc = ist(b["t"])
        if not (datetime.time(9, 15) <= loc.time() < datetime.time(15, 30)):
            continue
        out.setdefault(loc.date(), {})[b["t"]] = b
    return ch["meta"], {d: [v[t] for t in sorted(v)] for d, v in out.items()}


def prev_session(sess, day):
    before = [d for d in sess if d < day]
    return max(before) if before else None


def mirror(bars, k):
    return [{"t": b["t"], "o": k - b["o"], "h": k - b["l"], "l": k - b["h"], "c": k - b["c"], "v": b["v"]}
            for b in bars]


# ---------------------------------------------------------------- one signal

def find_signal(sym, bars, prev_close, day, side):
    """The skill's entry timer on this day's bars. Short = the same rule on mirrored prices."""
    now = utc_at(day, datetime.time(15, 40))
    if side == "buy":
        k = None
        chart = {"symbol": sym, "meta": {}, "bars": bars, "prev_close": prev_close, "data_time": None}
    else:
        k = round(2 * max(b["h"] for b in bars), 2)
        chart = {"symbol": sym, "meta": {}, "bars": mirror(bars, k), "prev_close": None, "data_time": None}
    res = entry.evaluate(chart, now, setup="orb", or_minutes=config.OR_MINUTES, cfg=CFG)
    if res["status"] != "triggered":
        return None
    t = res["trigger"]
    orng = res["opening_range"]
    if side == "buy":
        price, oh, ol = t["close"], orng["high"], orng["low"]
    else:
        price, oh, ol = k - t["close"], round(k - orng["low"], 2), round(k - orng["high"], 2)
    end = datetime.datetime.combine(day, datetime.time(*map(int, t["close_time"].split(":"))))
    return {"symbol": sym, "side": side, "bar": t["bar_index"], "entry_time": t["close_time"],
            "entry_dt": end, "entry": round(price, 2), "or_high": oh, "or_low": ol, "mirror_k": k,
            "volume_x": t.get("volume_x")}


def exit_plan(sig):
    """The skill's exit planner: stop at the range midpoint, target at 2R. Short via mirrored prices."""
    if sig["side"] == "buy":
        c = exit_.compute(sig["entry"], config.STOP_RULE, None, "r", Decimal(config.TARGET_R),
                          or_high=sig["or_high"], or_low=sig["or_low"])
        stop, target = float(c["stop"]), float(c["target"])
    else:
        k = Decimal(repr(sig["mirror_k"]))
        e = k - Decimal(repr(sig["entry"]))
        c = exit_.compute(e, config.STOP_RULE, None, "r", Decimal(config.TARGET_R),
                          or_high=k - Decimal(repr(sig["or_low"])), or_low=k - Decimal(repr(sig["or_high"])))
        stop, target = float(k - c["stop"]), float(k - c["target"])
    risk = abs(sig["entry"] - stop)
    return {"stop": round(stop, 2), "target": round(target, 2), "risk": round(risk, 2),
            "stop_label": c["stop_label"], "target_label": c["target_label"]}


def outcome(sig, plan, bars):
    """What happened after the entry, bar by bar: the stop is checked before the target
    (a bar that touches both counts as the stop), out at the 3:15 close otherwise."""
    long = sig["side"] == "buy"
    e, stop, target = sig["entry"], plan["stop"], plan["target"]
    hold = [b for b in bars if ist(b["t"]) >= sig["entry_dt"] and (ist(b["t"]) + datetime.timedelta(seconds=STEP)).time() <= FLAT]
    exit_p, why, when = None, None, None
    for b in hold:
        start = ist(b["t"])
        end = hhmm(start + datetime.timedelta(seconds=STEP))
        if long:
            if b["o"] <= stop:
                exit_p, why = b["o"], "stop (gapped through)"
            elif b["l"] <= stop:
                exit_p, why = stop, "stop"
            elif b["o"] >= target:
                exit_p, why = b["o"], "target (gapped through)"
            elif b["h"] >= target:
                exit_p, why = target, "target"
        else:
            if b["o"] >= stop:
                exit_p, why = b["o"], "stop (gapped through)"
            elif b["h"] >= stop:
                exit_p, why = stop, "stop"
            elif b["o"] <= target:
                exit_p, why = b["o"], "target (gapped through)"
            elif b["l"] <= target:
                exit_p, why = target, "target"
        if exit_p is not None:
            when = end
            break
    if exit_p is None:
        if not hold:
            return None
        last = hold[-1]
        end = ist(last["t"]) + datetime.timedelta(seconds=STEP)
        exit_p, when = last["c"], hhmm(end)
        why = "3:15 exit" if end.time() >= FLAT else "data ended early"
    move = (exit_p - e) if long else (e - exit_p)
    return {"exit_time": when, "exit": round(exit_p, 2), "reason": why,
            "R": round(move / plan["risk"], 2) if plan["risk"] else None,
            "move_pct": round(100.0 * move / e, 3)}


def time_machine(text60, sig, plan, replays):
    raw = {"symbol": sig["symbol"], "side": sig["side"], "date": sig["entry_dt"].date().isoformat(),
           "setup": "orb", "entry": sig["entry"], "entry_bar": sig["bar"], "stop": plan["stop"],
           "target": plan["target"], "stop_rule": config.STOP_RULE,
           "opening_range": {"high": sig["or_high"], "low": sig["or_low"], "minutes": config.OR_MINUTES}}
    p = tm.normalize_plan(raw)
    doc = tm.time_machine(text60, p, entry.eastern_to_utc(sig["entry_dt"]), replays=replays, until=config.FLAT_BY)
    m, h = doc["mc"], doc["history"] or {}
    out = {k: m.get(k) for k in ("p_target", "p_stop", "p_neither", "p_green", "avg_R", "median_close",
                                 "p5_close", "p95_close", "pool_sessions", "bars_left", "replays")}
    out["verdict"] = doc.get("verdict")
    out["history"] = {k: h.get(k) for k in ("sessions", "triggered", "target", "stop", "close", "green", "avg_R")}
    out["bands"] = [[round(x, 2) for x in b] for b in m.get("bands", [])]
    out["band_times"] = m.get("band_times")
    return out


# ---------------------------------------------------------------- context

def daily_setups(sess, day):
    closes = [sess[d][-1]["c"] for d in sorted(sess) if d < day and sess[d]]
    if len(closes) < 30:
        return []
    tags, _ = scan.find_setups(closes)
    return tags


def index_move(sess, day, at=None):
    """Nifty: change vs yesterday's close at a time (or at the close), the gap, and yesterday's close."""
    bars = sess.get(day) or []
    p = prev_session(sess, day)
    if not bars or p is None:
        return None
    pc = sess[p][-1]["c"]
    upto = [b for b in bars if at is None or ist(b["t"]) + datetime.timedelta(seconds=STEP) <= at]
    last = upto[-1]["c"] if upto else bars[0]["o"]
    return {"prev_close": round(pc, 2), "open": round(bars[0]["o"], 2), "last": round(last, 2),
            "gap_pct": round(100 * (bars[0]["o"] / pc - 1), 2), "change_pct": round(100 * (last / pc - 1), 2)}


def events(day):
    out = []
    ds = day.isoformat()
    # Nifty weekly expiry: Tuesday, or the trading day before it when Tuesday is a holiday
    tue = day + datetime.timedelta(days=(1 - day.weekday()) % 7)
    exp = tue
    while not entry.trading_day(exp)[0]:
        exp -= datetime.timedelta(days=1)
    if exp == day:
        last_tue = (tue + datetime.timedelta(days=7)).month != tue.month
        out.append("Nifty monthly F&O expiry" if last_tue else "Nifty weekly F&O expiry")
    if ds in config.RBI_POLICY_DAYS:
        out.append("RBI policy decision")
    if ds in config.BUDGET_DAYS:
        out.append("Union Budget")
    return out


def headlines_for(sym, name, raw, now_utc):
    if not raw:
        return [], False
    try:
        items = news.parse_rss(raw, sym)
    except Exception:  # noqa: BLE001
        return [], False
    news.tag(items, {sym: name})
    keep, results = [], False
    for it in sorted(items, key=lambda x: x["time"] or datetime.datetime.min, reverse=True):
        t = it["time"]
        age_h = (now_utc - t.replace(tzinfo=None)).total_seconds() / 3600 if t else None
        if age_h is not None and age_h > 36:
            continue
        if "earnings" in it["tags"] and age_h is not None and age_h <= 24:
            results = True
        keep.append({"title": it["title"], "link": it["link"], "tags": it["tags"],
                     "time": entry.to_eastern(t.replace(tzinfo=None)).strftime("%d %b %H:%M") if t else None})
    return keep[:5], results


# ---------------------------------------------------------------- the whole day

def analyse(day, stocks, info, sessions, history60, nifty, vix, news_raw=None, replays=config.REPLAYS, log=print):
    """stocks: symbols; info: {sym: {name, industry}}; sessions: {sym: {date: bars}} with at least `day`;
    history60: {sym: chart text with 60 days} for the time machine (may be missing);
    nifty / vix: sessions dicts. Returns the day document."""
    now_utc = utc_at(day, datetime.time(15, 40))
    market = index_move(nifty, day) or {}
    vixd = None
    if vix:
        vd = sorted(d for d in vix if d <= day)
        if len(vd) >= 2:
            a, b = vix[vd[-2]][-1]["c"], vix[vd[-1]][-1]["c"]
            vixd = {"close": round(b, 2), "change_pct": round(100 * (b / a - 1), 2)}
    chg = market.get("change_pct")
    mood = None if chg is None else ("up" if chg > 0.25 else "down" if chg < -0.25 else "flat")
    doc = {"date": day.isoformat(), "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "market": {"nifty": market, "vix": vixd, "mood": mood, "events": events(day)},
           "counts": {"stocks": len(stocks), "with_data": 0, "too_cheap": 0, "signals": 0, "planned": 0},
           "signals": [], "rules": {"or_minutes": config.OR_MINUTES, "stop": "opening-range midpoint",
                                    "target_r": config.TARGET_R, "flat_by": config.FLAT_BY,
                                    "no_entries_before": CFG["no_entries_before"]}}
    nifty_day = nifty.get(day) or []
    for sym in stocks:
        sess = sessions.get(sym) or {}
        bars = sess.get(day)
        if not bars or len(bars) < 10:
            continue
        doc["counts"]["with_data"] += 1
        p = prev_session(sess, day)
        prev_close = sess[p][-1]["c"] if p else None
        if bars[0]["o"] < config.MIN_PRICE:
            doc["counts"]["too_cheap"] += 1
            continue
        for side in ("buy", "sell"):
            sig = find_signal(sym, bars, prev_close, day, side)
            if not sig:
                continue
            doc["counts"]["signals"] += 1
            if sig["entry_dt"].time() >= FLAT:
                continue
            try:
                plan = exit_plan(sig)
            except exit_.PlanError as e:
                sig["skip"] = str(e)
                continue
            res = outcome(sig, plan, bars)
            if res is None:
                continue
            doc["counts"]["planned"] += 1
            nm = index_move(nifty, day, at=sig["entry_dt"]) if nifty_day else None
            item = {"symbol": sym, "name": info.get(sym, {}).get("name", ""),
                    "industry": info.get(sym, {}).get("industry", ""), "side": sig["side"],
                    "entry_time": sig["entry_time"], "entry": sig["entry"], "bar": sig["bar"],
                    "or": {"high": sig["or_high"], "low": sig["or_low"]}, "volume_x": sig["volume_x"],
                    "prev_close": round(prev_close, 2) if prev_close else None,
                    "plan": plan, "outcome": res, "nifty_at_entry_pct": nm["change_pct"] if nm else None,
                    "setups": daily_setups(sess, day), "closes": [round(b["c"], 2) for b in bars],
                    "times": [hhmm(ist(b["t"])) for b in bars]}
            text60 = history60.get(sym)
            if text60:
                try:
                    item["tm"] = time_machine(text60, sig, plan, replays)
                except tm.TMError as e:
                    item["tm_error"] = str(e)
            else:
                item["tm_error"] = "no 60-day history fetched"
            if news_raw is not None:
                item["news"], item["results_news"] = headlines_for(sym, item["name"], news_raw.get(sym), now_utc)
            doc["signals"].append(item)
    doc["signals"].sort(key=lambda s: (s["entry_time"], s["symbol"], s["side"]))
    return doc


def dumps(doc):
    return json.dumps(doc, separators=(",", ":"), default=str)
