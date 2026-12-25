"""Tradingg daily run.

    python -m engine.run daily                 # today (IST), after the 3:30 close
    python -m engine.run daily --date 2026-12-01
    python -m engine.run backfill              # every past session Yahoo still has 5-minute bars for
    python -m engine.run rebuild               # recompute the track record from data/days
    --offline FILE   a .json.gz of {symbol: chart text} instead of Yahoo (tests)
    --limit N        only the first N stocks (tests)
"""

import argparse
import datetime
import glob
import gzip
import json
import os
import sys
import time
import urllib.request

from . import config, day as D, market, newsfeed, record, sim, picks as P
from .skills import entry

ROOT = market.ROOT
DATA = os.path.join(ROOT, "data")
DAYS = os.path.join(DATA, "days")
CACHE = os.path.join(ROOT, ".cache")
NEWS = os.path.join(DATA, "news.json")


def log(msg):
    print(msg, flush=True)


def today_ist():
    return entry.to_eastern(entry.utc_now()).date()


def daily_sessions(text):
    """A daily chart -> {date: [{'c': close}]} (for India VIX)."""
    ch = entry.parse_chart(text, "")
    out = {}
    for b in ch["bars"]:
        out[D.ist(b["t"]).date()] = [{"c": b["c"], "t": b["t"]}]
    return out


def load_offline(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- finishing a day

def finish(doc, backfill=False):
    doc["backfill"] = backfill
    doc["portfolio"] = {str(a): sim.portfolio(doc["signals"], a) for a in config.AMOUNTS}
    taken = {(t["symbol"], t["side"], t["entry_time"]) for pf in doc["portfolio"].values() for t in pf["trades"]}
    ranked = sorted((s for s in doc["signals"] if s.get("tm")), key=lambda s: -(s["tm"]["avg_R"] or -9))[:10]
    keep_bands = taken | {(s["symbol"], s["side"], s["entry_time"]) for s in ranked}
    for s in doc["signals"]:
        key = (s["symbol"], s["side"], s["entry_time"])
        s["taken"] = key in taken
        ok, why = sim.eligible(s)
        s["eligible"], s["why_not"] = ok, why
        if s.get("tm") and key not in keep_bands:
            s["tm"].pop("bands", None)
            s["tm"].pop("band_times", None)
    os.makedirs(DAYS, exist_ok=True)
    with open(os.path.join(DAYS, doc["date"] + ".json"), "w", encoding="utf-8") as fh:
        fh.write(D.dumps(doc))
    log("Saved %s: %d signals, %d planned, paper net %s" % (
        doc["date"], doc["counts"]["signals"], doc["counts"]["planned"],
        ", ".join("%dk Rs %+.0f" % (int(a) // 1000, pf["net"]) for a, pf in doc["portfolio"].items())))


def rebuild_picks():
    docs = []
    for path in sorted(glob.glob(os.path.join(DATA, "picks", "*.json"))):
        with open(path, encoding="utf-8") as fh:
            docs.append(json.load(fh))
    graded = [d for d in docs if d.get("report")]
    rec = {"days": [d["date"] for d in graded], "amounts": {}}
    for a in config.AMOUNTS:
        st = record.amount_stats([(d["date"], P.portfolio_view(d, a)) for d in graded], a, capital=a * config.PICKS_PER_DAY)
        st["checklist"] = record.checklist(st)
        st["ready"] = all(i["ok"] for i in st["checklist"])
        rec["amounts"][str(a)] = st
    picks_all = [p for d in graded for p in d["picks"]]
    filled = [p for p in picks_all if (p.get("result") or {}).get("filled")]
    rec["picks"] = {"total": len(picks_all), "filled": len(filled),
                    "right": sum(1 for p in filled if p["result"]["status"] == "right"),
                    "wrong": sum(1 for p in filled if p["result"]["status"] == "wrong"),
                    "avg_R": round(sum(p["result"]["R"] for p in filled) / len(filled), 3) if filled else None,
                    "buy": sum(1 for p in filled if p["side"] == "buy"), "short": sum(1 for p in filled if p["side"] == "sell")}
    rec["backfilled_days"] = [d["date"] for d in graded if d.get("backfill")]
    rec["settings"] = {"leverage": config.LEVERAGE, "picks_per_day": config.PICKS_PER_DAY, "target_r": config.TARGET_R,
                       "mood_filter": config.MOOD_FILTER, "vix_high": config.VIX_HIGH, "per_pick": True,
                       "flat_by": config.FLAT_BY, "slippage_pct": config.SLIPPAGE_PCT}
    index = [{"date": d["date"], "picks": len(d["picks"]), "graded": bool(d.get("report")), "backfill": d.get("backfill", False),
              "right": (d.get("report") or {}).get("right"), "wrong": (d.get("report") or {}).get("wrong"),
              "filled": (d.get("report") or {}).get("filled"),
              "net": {k: v["net"] for k, v in ((d.get("report") or {}).get("totals") or {}).items()}} for d in docs]
    with open(os.path.join(DATA, "picks_record.json"), "w", encoding="utf-8") as fh:
        json.dump(rec, fh, separators=(",", ":"), default=str)
    with open(os.path.join(DATA, "picks_index.json"), "w", encoding="utf-8") as fh:
        json.dump({"days": index}, fh, separators=(",", ":"))
    log("Picks record: %d graded days" % len(graded))


def rebuild():
    rebuild_picks()
    docs = []
    for path in sorted(glob.glob(os.path.join(DAYS, "*.json"))):
        with open(path, encoding="utf-8") as fh:
            docs.append(json.load(fh))
    rec = record.build(docs)
    index = [{"date": d["date"], "signals": len(d["signals"]), "mood": d["market"]["mood"],
              "nifty_pct": (d["market"]["nifty"] or {}).get("change_pct"), "backfill": d.get("backfill", False),
              "net": {a: pf["net"] for a, pf in d["portfolio"].items()},
              "trades": {a: len(pf["trades"]) for a, pf in d["portfolio"].items()}} for d in docs]
    with open(os.path.join(DATA, "record.json"), "w", encoding="utf-8") as fh:
        json.dump(rec, fh, separators=(",", ":"), default=str)
    with open(os.path.join(DATA, "index.json"), "w", encoding="utf-8") as fh:
        json.dump({"days": index, "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}, fh,
                  separators=(",", ":"))
    log("Track record: %d days" % len(docs))
    return rec


def notify(doc):
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return
    pf = doc["portfolio"]
    lines = ["%d setups (%d buy, %d short). Nifty %s%%." % (
        len(doc["signals"]), sum(s["side"] == "buy" for s in doc["signals"]),
        sum(s["side"] == "sell" for s in doc["signals"]), (doc["market"]["nifty"] or {}).get("change_pct"))]
    lines += ["Rs %dk paper: %d trades, net Rs %+.0f" % (int(a) // 1000, len(p["trades"]), p["net"]) for a, p in pf.items()]
    req = urllib.request.Request("https://ntfy.sh/" + topic, data="\n".join(lines).encode("utf-8"),
                                 headers={"Title": "Tradingg %s" % doc["date"], "Tags": "chart_with_upwards_trend",
                                          "Click": os.environ.get("APP_URL", "")})
    try:
        urllib.request.urlopen(req, timeout=15)
        log("Phone notification sent")
    except Exception as e:  # noqa: BLE001
        log("Phone notification failed: %s" % e)


# ---------------------------------------------------------------- data

PICKS = os.path.join(DATA, "picks")


def setup(a):
    """Universe, 5-minute charts (cached between runs), Nifty and India VIX."""
    offline = load_offline(a.offline) if a.offline else None
    if offline is not None:
        rows = [{"symbol": s, "name": s, "industry": ""} for s in offline if not s.startswith("^")]
    else:
        rows = market.universe(log)[0]
    rows = rows[:a.limit] if a.limit else rows
    info = {r["symbol"]: r for r in rows}
    syms = [r["symbol"] for r in rows]
    t0 = time.time()
    if offline is not None:
        charts = {s: offline[s] for s in syms + [config.NIFTY] if s in offline}
        vixc = {config.VIX: offline[config.VIX]} if config.VIX in offline else {}
    else:
        cache = {} if a.fresh else market.load_cache()
        everything = syms + [config.NIFTY]
        missing = [s for s in everything if s not in cache]
        have = [s for s in everything if s in cache]
        if missing:
            market.PACE["gap"] = 0.95 if len(missing) > 150 else 0.45
            log("Fetching %d stocks' %s history (no cached copy)" % (len(missing), config.HISTORY))
            got, _ = market.fetch_many(missing, config.HISTORY, "5m", log=log)
            cache.update(got)
        if have:
            market.PACE["gap"] = 0.5
            log("Updating %d cached stocks with the last 5 days" % len(have))
            got, _ = market.fetch_many(have, "5d", "5m", log=log)
            for s, txt in got.items():
                cache[s] = market.merge(cache.get(s), txt)
        market.save_cache({s: cache[s] for s in everything if s in cache})
        charts = {s: cache[s] for s in everything if s in cache}
        vixc, _ = market.fetch_many([config.VIX], "6mo", "1d", log=log)
    log("Data ready for %d of %d stocks in %.0fs" % (len(charts) - (config.NIFTY in charts), len(syms), time.time() - t0))
    sessions = {s: D.sessions_of(txt, s)[1] for s, txt in charts.items()}
    nifty = sessions.pop(config.NIFTY, {})
    vix = daily_sessions(vixc[config.VIX]) if vixc.get(config.VIX) else {}
    return {"offline": offline, "info": info, "syms": syms, "charts": charts, "sessions": sessions,
            "nifty": nifty, "vix": vix}


def news_fn(env, day):
    """Reads every feed once (NSE filings + the business news sites), writes data/news.json for the app,
    and returns get(sym, name) -> (items, results_due, sentiment) that adds Google News per stock."""
    if env["offline"] is not None:
        return None
    rows = [{"symbol": s, "name": env["info"].get(s, {}).get("name", "")} for s in env["syms"]]
    return stock_news(rows, day)


def invest_news(a):
    if getattr(a, "offline", None):
        return None
    try:
        return stock_news(market.universe(log)[0], today_ist())
    except Exception as e:  # noqa: BLE001
        log("Invest news skipped: %s" % e)
        return None


def stock_news(rows, day):
    now = entry.utc_now()
    feed, status = newsfeed.collect(rows, log=log)
    meets = newsfeed.results_on(feed, day)
    doc = newsfeed.market_doc(feed, status, day)
    doc["results_today"] = sorted(s[:-3] for s in meets)
    save_json(NEWS, doc)
    if meets:
        log("Board meetings for results on %s: %s" % (day, ", ".join(sorted(s[:-3] for s in meets))))

    def get(sym, name):
        g, results = D.headlines_for(sym, name, market.headlines(sym, name), now)
        mine, _ = newsfeed.for_stock(feed, sym)
        for it in mine:
            if it["kind"] == "results" and it["time"]:
                age = (now.replace(tzinfo=None) - datetime.datetime.fromisoformat(it["time"][:-1])).total_seconds() / 3600
                results = results or age <= 24
        items, seen, sent = [], set(), 0
        for x in [newsfeed.short(it) for it in mine] + [dict(x, source="Google News") for x in g]:
            k = "".join(ch for ch in x["title"].lower() if ch.isalnum())[:80]
            if k in seen:
                continue
            seen.add(k)
            if "sentiment" not in x:
                x["sentiment"] = newsfeed.score(x["title"])[0]
            sent += x["sentiment"]
            items.append(x)
        return items[:8], bool(results or sym in meets), sent
    return get


def picks_path(day):
    return os.path.join(PICKS, day.isoformat() + ".json")


def save_json(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(D.dumps(doc))


def load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def orb_day(env, day, replays, with_news, backfill=False):
    """The opening-range scan of the finished session (the skill's own rule), kept as the Scanner tab."""
    first = D.analyse(day, env["syms"], env["info"], env["sessions"], {}, env["nifty"], env["vix"], replays=1, log=log)
    hit = sorted({s["symbol"] for s in first["signals"]})
    raw = None
    if with_news and env["offline"] is None:
        raw = {s: market.headlines(s, env["info"].get(s, {}).get("name", "")) for s in hit}
    doc = D.analyse(day, hit, env["info"], env["sessions"], env["charts"], env["nifty"], env["vix"],
                    news_raw=raw, replays=replays, log=log)
    doc["counts"].update(stocks=len(env["syms"]), with_data=first["counts"]["with_data"],
                         too_cheap=first["counts"]["too_cheap"])
    finish(doc, backfill=backfill)


def make_picks(env, day, with_news):
    doc = P.choose(day, env["syms"], env["info"], env["sessions"], env["nifty"],
                   news=news_fn(env, day) if with_news else None, top=config.PICKS_PER_DAY, vix=env["vix"])
    doc["generated_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc["news_checked"] = bool(with_news and env["offline"] is None)
    for p in doc["picks"]:
        p["qty"] = {str(a): int(a * config.LEVERAGE // p["trigger"]) for a in config.AMOUNTS}
    save_json(picks_path(day), doc)
    log("Picks for %s: %d (%s)" % (day, len(doc["picks"]), ", ".join(
        "%s %s" % ("BUY" if p["side"] == "buy" else "SHORT", p["symbol"][:-3]) for p in doc["picks"])))
    return doc


def grade_picks(env, day):
    path = picks_path(day)
    if not os.path.exists(path):
        return None
    doc = P.grade(load_json(path), env["sessions"])
    save_json(path, doc)
    r = doc["report"]
    log("Report card %s: %d filled, %d right, %d wrong, %d not triggered; Rs 10k: %+.0f" % (
        day, r["filled"], r["right"], r["wrong"], r["not_triggered"], r["totals"]["10000"]["net"]))
    return doc


def complete(env, day):
    """Does most of the universe have a full session for `day`?"""
    n = sum(1 for s in env["sessions"].values() if s.get(day) and D.ist(s[day][-1]["t"]).time() >= datetime.time(15, 10))
    return n >= max(1, len(env["sessions"]) // 2)


# ---------------------------------------------------------------- modes

def run_evening(a):
    """After the close: today's report card, the opening-range scan, and tomorrow's picks."""
    day = datetime.date.fromisoformat(a.date) if a.date else today_ist()
    env = setup(a)
    if entry.trading_day(day)[0]:
        if not complete(env, day):
            log("The data for %s is not complete yet. Stopping (the 5:10 PM run will try again)." % day)
            return 2
        grade_picks(env, day)
        if not a.skip_scanner and (a.force or not os.path.exists(os.path.join(DAYS, day.isoformat() + ".json"))):
            orb_day(env, day, a.replays, with_news=False)
    nxt = P.next_session(day)
    if a.force or not os.path.exists(picks_path(nxt)):
        make_picks(env, nxt, with_news=True)
    rebuild()
    try:                                       # Invest: the 1-3 month list and its dummy portfolio
        from . import longterm
        longterm.run(argparse.Namespace(limit=None), invest_news(a))
    except Exception as e:  # noqa: BLE001 - the day's picks are already saved
        log("Invest list failed: %s" % e)
    return 0


def run_morning(a):
    """Before 9:15: re-check overnight headlines for today's picks (levels never change)."""
    day = today_ist()
    path = picks_path(day)
    try:                                       # Invest: overnight news and results dates for the 1-3 month list
        from . import longterm
        longterm.morning(invest_news(a))
    except Exception as e:  # noqa: BLE001
        log("Invest morning check failed: %s" % e)
    if not os.path.exists(path) or a.offline:
        log("No picks for %s" % day)
        rebuild()
        return 0
    doc = load_json(path)
    get = stock_news(market.universe(log)[0], day)
    for p in doc["picks"]:
        items, results, sent = get(p["symbol"], p["name"])
        p["news"], p["news_score"] = items, sent
        flags = [f for f in p.get("flags", []) if not f.startswith(("Results", "News "))]
        if results:
            flags.append("Results / board meeting due: skip this one today")
        against = -sent if p["side"] == "buy" else sent
        if against >= 2:
            flags.append("News overnight points the other way: skip this one today")
        elif against == 1:
            flags.append("News one item points the other way: read it before placing")
        p["flags"] = flags
    doc["news_checked_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    save_json(path, doc)
    rebuild()
    return 0


def run_backfill(a):
    """Every past session the cached history covers: that day's picks (from the days before it), the
    report card, and the opening-range scan; then the next session's picks."""
    env = setup(a)
    dates = sorted(env["nifty"]) or sorted({d for s in env["sessions"].values() for d in s})
    now = entry.to_eastern(entry.utc_now())
    dates = [d for d in dates if d < now.date() or now.time() >= datetime.time(15, 40)]
    usable = [d for d in dates[35:] if entry.trading_day(d)[0]]
    if a.days:
        usable = usable[-a.days:]
    log("Backfilling %d sessions: %s to %s" % (len(usable), usable[0] if usable else "-", usable[-1] if usable else "-"))
    for d in usable:
        t1 = time.time()
        if a.force or not os.path.exists(picks_path(d)):
            make_picks(env, d, with_news=False)
            doc = load_json(picks_path(d))
            doc["backfill"] = True
            save_json(picks_path(d), doc)
        grade_picks(env, d)
        if not a.skip_scanner and (a.force or not os.path.exists(os.path.join(DAYS, d.isoformat() + ".json"))):
            orb_day(env, d, a.backfill_replays, with_news=False, backfill=True)
        log("  %s done in %.0fs" % (d, time.time() - t1))
    last = usable[-1] if usable else today_ist()
    nxt = P.next_session(max(last, today_ist() if now.time() >= datetime.time(15, 40) else last))
    make_picks(env, nxt, with_news=True)
    rebuild()
    return 0


def run_probe():
    """Can this machine reach NSE and Upstox? Writes nothing."""
    rows = market.universe(log)[0]
    syms = [config.NIFTY] + [r["symbol"] for r in rows[:5]]
    for rng in ("5d", config.HISTORY):
        t0 = time.time()
        got, failed = market.fetch_many(syms, rng, "5m", log=log)
        log("%s: %d of %d answered in %.1fs; failed %s" % (rng, len(got), len(syms), time.time() - t0, failed))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Tradingg")
    ap.add_argument("mode", choices=["evening", "daily", "morning", "backfill", "rebuild", "probe", "research", "news", "livetest", "live", "longterm", "longtest", "siptest", "tokencheck", "boardtest", "fnocheck", "optprobe", "fnotest", "brief", "edgescan", "edgetest", "signaltest", "classictest", "obtest", "investlab", "investskills"])
    ap.add_argument("--date")
    ap.add_argument("--days", type=int)
    ap.add_argument("--replays", type=int, default=config.REPLAYS)
    ap.add_argument("--backfill-replays", type=int, default=1000)
    ap.add_argument("--offline")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="ignore the cached history")
    ap.add_argument("--skip-scanner", action="store_true")
    ap.add_argument("--until", default="15:20", help="live: stop at this IST time")
    ap.add_argument("--dry", action="store_true", help="live: run the loop but write nothing")
    a = ap.parse_args(argv)
    if getattr(a, "dry", False):
        os.environ["TRADINGG_DRY"] = "1"
    if a.mode in ("evening", "daily"):
        return run_evening(a)
    if a.mode == "morning":
        return run_morning(a)
    if a.mode == "backfill":
        return run_backfill(a)
    if a.mode == "probe":
        return run_probe()
    if a.mode == "news":
        stock_news(market.universe(log)[0], P.next_session(today_ist()) if entry.to_eastern(entry.utc_now()).time() >= datetime.time(15, 30) else today_ist())
        return 0
    if a.mode == "investskills":
        from . import investskills
        return investskills.run(a)
    if a.mode == "investlab":
        from . import longterm
        return longterm.lab(a)
    if a.mode == "longterm":
        from . import longterm
        return longterm.run(a, invest_news(a))
    if a.mode == "longtest":
        from . import longterm
        return longterm.test(a)
    if a.mode == "tokencheck":
        from . import tokencheck
        return tokencheck.run(a)
    if a.mode == "edgetest":
        from . import edgetest
        return edgetest.run(a)
    if a.mode == "edgescan":
        import subprocess
        import sys as _s
        r = subprocess.run([_s.executable, "engine/edge_scan.py", "--out", "data/edge.json"] + (a.args.split() if getattr(a, "args", None) else []))
        print("EDGE_JSON_START")
        print(open("data/edge.json").read() if os.path.exists("data/edge.json") else "{}")
        print("EDGE_JSON_END")
        return r.returncode
    if a.mode == "brief":
        from . import brief
        return brief.run(a)
    if a.mode == "fnotest":
        from . import fnotest
        return fnotest.run(a)
    if a.mode == "optprobe":
        from . import optprobe
        return optprobe.run(a)
    if a.mode == "fnocheck":
        from . import fno
        return fno.check(a)
    if a.mode == "obtest":
        from . import obtest
        return obtest.run(a)
    if a.mode == "classictest":
        from . import classictest
        return classictest.run(a)
    if a.mode == "signaltest":
        from . import signaltest
        return signaltest.run(a)
    if a.mode == "boardtest":
        from . import boardtest
        return boardtest.run(a)
    if a.mode == "siptest":
        from . import siptest
        return siptest.run(a)
    if a.mode == "livetest":
        from . import livetest
        return livetest.run(a)
    if a.mode == "live":
        from . import live
        return live.run(a)
    if a.mode == "research":
        from . import research
        return research.run(a)
    rebuild()
    return 0


if __name__ == "__main__":
    sys.exit(main())
