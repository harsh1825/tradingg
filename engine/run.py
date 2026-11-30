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

from . import config, day as D, market, record, sim
from .skills import entry

ROOT = market.ROOT
DATA = os.path.join(ROOT, "data")
DAYS = os.path.join(DATA, "days")
CACHE = os.path.join(ROOT, ".cache")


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


def rebuild():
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


# ---------------------------------------------------------------- modes

def get_charts(syms, rng, interval, offline):
    if offline is not None:
        return {s: offline[s] for s in syms if s in offline}, [s for s in syms if s not in offline]
    return market.fetch_many(syms, rng, interval, log=log)


def run_daily(a):
    day = datetime.date.fromisoformat(a.date) if a.date else today_ist()
    if os.path.exists(os.path.join(DAYS, day.isoformat() + ".json")) and not a.force:
        log("%s is already saved. Nothing to do." % day)
        return 0
    ok, why = entry.trading_day(day)
    if not ok:
        log("%s: no session (%s). Nothing to do." % (day, why))
        return 0
    offline = load_offline(a.offline) if a.offline else None
    rows = market.universe(log)[0] if not offline else [{"symbol": s, "name": s, "industry": ""}
                                                        for s in offline if not s.startswith("^")]
    rows = rows[:a.limit] if a.limit else rows
    info = {r["symbol"]: r for r in rows}
    syms = [r["symbol"] for r in rows]
    t0 = time.time()
    charts, failed = get_charts(syms, "5d", "5m", offline)
    idx, _ = get_charts([config.NIFTY], "5d", "5m", offline)
    vixc, _ = get_charts([config.VIX], "1mo", "1d", offline)
    log("Fetched %d of %d charts in %.0fs (%d failed)" % (len(charts), len(syms), time.time() - t0, len(failed)))
    sessions = {s: D.sessions_of(t, s)[1] for s, t in charts.items()}
    have = sum(1 for s in sessions.values() if s.get(day) and D.ist(s[day][-1]["t"]).time() >= datetime.time(15, 10))
    if have < max(1, len(syms) // 2):
        log("Only %d of %d stocks have a full session for %s: Yahoo has not posted the day yet. Stopping."
            % (have, len(syms), day))
        return 2
    nifty = D.sessions_of(idx[config.NIFTY], config.NIFTY)[1] if idx else {}
    vix = daily_sessions(vixc[config.VIX]) if vixc else {}
    first = D.analyse(day, syms, info, sessions, {}, nifty, vix, news_raw=None, replays=1, log=log)
    hit = sorted({s["symbol"] for s in first["signals"]})
    log("%d signals on %d stocks; fetching 60 days of bars and headlines for them" % (len(first["signals"]), len(hit)))
    hist, _ = get_charts(hit, config.HISTORY, "5m", offline)
    for s, t in hist.items():
        sessions[s] = D.sessions_of(t, s)[1]
    news_raw = {} if offline is not None else {s: market.headlines(s, info.get(s, {}).get("name", "")) for s in hit}
    doc = D.analyse(day, hit, info, sessions, hist, nifty, vix, news_raw=news_raw, replays=a.replays, log=log)
    doc["counts"].update(stocks=len(syms), with_data=first["counts"]["with_data"], too_cheap=first["counts"]["too_cheap"],
                         fetch_failed=len(failed))
    finish(doc)
    rebuild()
    notify(doc)
    return 0


def run_backfill(a):
    offline = load_offline(a.offline) if a.offline else None
    rows = market.universe(log)[0] if not offline else [{"symbol": s, "name": s, "industry": ""}
                                                        for s in offline if not s.startswith("^")]
    rows = rows[:a.limit] if a.limit else rows
    info = {r["symbol"]: r for r in rows}
    syms = [r["symbol"] for r in rows]
    t0 = time.time()
    market.PACE["gap"] = 0.95          # about 2,000 requests: stay under Upstox's 2,000 per 30 minutes
    charts, failed = get_charts(syms, config.HISTORY, "5m", offline)
    idx, _ = get_charts([config.NIFTY], config.HISTORY, "5m", offline)
    vixc, _ = get_charts([config.VIX], "3mo", "1d", offline)
    log("Fetched %d of %d 60-day charts in %.0fs" % (len(charts), len(syms), time.time() - t0))
    sessions = {s: D.sessions_of(t, s)[1] for s, t in charts.items()}
    nifty = D.sessions_of(idx[config.NIFTY], config.NIFTY)[1] if idx else {}
    vix = daily_sessions(vixc[config.VIX]) if vixc else {}
    dates = sorted(nifty) if nifty else sorted({d for s in sessions.values() for d in s})
    now = entry.to_eastern(entry.utc_now())
    dates = [d for d in dates if d < now.date() or now.time() >= datetime.time(15, 40)]
    usable = dates[tmmin():]
    if a.days:
        usable = usable[-a.days:]
    log("Backfilling %d sessions: %s to %s" % (len(usable), usable[0] if usable else "-", usable[-1] if usable else "-"))
    for d in usable:
        if os.path.exists(os.path.join(DAYS, d.isoformat() + ".json")) and not a.force:
            log("%s already saved" % d)
            continue
        t1 = time.time()
        doc = D.analyse(d, syms, info, sessions, charts, nifty, vix, news_raw=None, replays=a.replays, log=log)
        doc["counts"]["fetch_failed"] = len(failed)
        finish(doc, backfill=True)
        log("  (%.0fs)" % (time.time() - t1))
    rebuild()
    return 0


def run_probe():
    """Can this machine reach NSE and Yahoo? Writes nothing."""
    rows = market.universe(log)[0]
    syms = [config.NIFTY] + [r["symbol"] for r in rows[:5]]
    for rng in ("5d", config.HISTORY):
        t0 = time.time()
        got, failed = market.fetch_many(syms, rng, "5m", log=log)
        log("%s: %d of %d answered in %.1fs; failed %s" % (rng, len(got), len(syms), time.time() - t0, failed))
        for s, t in list(got.items())[:2]:
            sess = D.sessions_of(t, s)[1]
            log("  %s: %d sessions, last %s with %d bars" % (s, len(sess), max(sess) if sess else "-",
                                                         len(sess[max(sess)]) if sess else 0))
    return 0


def tmmin():
    from .skills import tm
    return tm.MIN_SESSIONS


def main(argv=None):
    ap = argparse.ArgumentParser(description="Tradingg daily run")
    ap.add_argument("mode", choices=["daily", "backfill", "rebuild", "probe"])
    ap.add_argument("--date")
    ap.add_argument("--days", type=int)
    ap.add_argument("--replays", type=int, default=config.REPLAYS)
    ap.add_argument("--offline")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.mode == "daily":
        return run_daily(a)
    if a.mode == "backfill":
        return run_backfill(a)
    if a.mode == "probe":
        return run_probe()
    rebuild()
    return 0


if __name__ == "__main__":
    sys.exit(main())
