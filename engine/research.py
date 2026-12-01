"""The proof: the morning-picks rules replayed on about a year of 5-minute NSE bars, day by day,
each day using only what was known before it opened; mood as one factor vs mood as a switch vs mood
ignored, the top 5 only, and random picks (no skill) from the same stocks. News and the time machine are
left out: there is no free archive of old headlines, and 2,000 replays per candidate per day is too slow.

    python -m engine.run research            # ~2 hours on GitHub (Upstox allows 2,000 requests per 30 minutes)

Honest limits: the stock list is today's Nifty 500 (stocks that grew into the index look better in the
past than they were), there are no historical headlines, and fills are modelled on 5-minute bars."""

import concurrent.futures
import datetime
import json
import os
import random
import time

from . import config, market, sim, picks as P, day as D

ROOT = market.ROOT
OUT = os.path.join(ROOT, "data", "research.json")
AMOUNT = 10000          # per pick, like the app's default
NIFTY_PREV = {}         # date -> Nifty's change the day before (for the same small bonus the live picks use)


def log(m):
    print(m, flush=True)


def daily_from_text(text):
    ch = D.entry.parse_chart(text, "")
    return [(D.ist(b["t"]).date(), b["o"], b["h"], b["l"], b["c"], b["v"]) for b in ch["bars"]]


def stock_rows(sym, text):
    """Every day of one stock: the plan for each side, what it did that day, and whether the
    ranking rules would have allowed it (history edge, liquidity). Compact rows only."""
    sess = D.sessions_of(text, sym)[1]
    days = P.daily(sess)
    rows = []
    plans = {"buy": [], "sell": []}
    results = {"buy": [], "sell": []}
    for i in range(len(days)):
        for side in ("buy", "sell"):
            p = P.plan(days[:i], side) if i >= 21 else None
            r = P.play(p, sess[days[i][0]]) if p else None
            plans[side].append(p)
            results[side].append(r)
    for i in range(35, len(days)):
        before = days[:i]
        ok, why, turnover = P.tradable(before)
        if not ok:
            continue
        d = days[i][0]
        nifty_prev = NIFTY_PREV.get(d)
        for side in ("buy", "sell"):
            p, r = plans[side][i], results[side][i]
            if not p:
                continue
            past = [(plans[side][j], results[side][j]) for j in range(max(0, i - 60), i) if plans[side][j]]
            rs = [P.net_r(rr, pp) for pp, rr in past if rr and rr.get("filled")]
            hist = P.summarize(rs, len(past))
            filled = bool(r and r.get("filled"))
            money = None
            if filled:
                s = sim.trade({"side": side, "entry": r["entry"], "outcome": {"exit": r["exit"]}}, AMOUNT)
                money = s["net"] if s else None
            edge = hist["fills"] >= config.MIN_HISTORY_FILLS and hist["score"] is not None and hist["score"] > 0
            score = None
            if edge:
                bonus, _, _ = P.context(before, side, nifty_prev)
                score = hist["score"] + bonus
            rows.append({"d": d, "s": sym, "side": side, "edge": edge, "score": score, "filled": filled,
                         "R": r["R"] if filled else None, "nR": round(P.net_r(r, p), 3) if filled else None,
                         "net": money, "symbol": sym})
    return rows


def stats(day_trades, days):
    """day_trades: {date: [net rupees of each filled pick]} over `days` (all trading days tested)."""
    nets = [x for d in days for x in day_trades.get(d, [])]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    cum, peak, dd, curve = 0.0, 0.0, 0.0, []
    daily = []
    for d in days:
        n = sum(day_trades.get(d, []))
        daily.append(n)
        cum += n
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
        curve.append([d.isoformat(), round(cum)])
    traded = [x for x in daily if x != 0]
    half = len(days) // 2
    first = sum(daily[:half])
    second = sum(daily[half:])
    months = {}
    for d, n in zip(days, daily):
        months[d.strftime("%Y-%m")] = months.get(d.strftime("%Y-%m"), 0) + n
    return {"days": len(days), "trades": len(nets), "net": round(sum(nets)),
            "win_rate": round(100 * len(wins) / len(nets), 1) if nets else None,
            "avg_trade": round(sum(nets) / len(nets), 1) if nets else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
            "max_drawdown": round(dd), "green_days": sum(1 for x in traded if x > 0),
            "red_days": sum(1 for x in traded if x < 0),
            "green_day_pct": round(100 * sum(1 for x in traded if x > 0) / len(traded), 1) if traded else None,
            "best_day": round(max(traded)) if traded else None, "worst_day": round(min(traded)) if traded else None,
            "first_half": round(first), "second_half": round(second),
            "months": {k: round(v) for k, v in sorted(months.items())},
            "curve": curve[::5] + ([curve[-1]] if curve and len(curve) % 5 != 1 else [])}


def run(a):
    t0 = time.time()
    rows_u = market.universe(log)[0]
    if a.limit:
        rows_u = rows_u[:a.limit]
    syms = [r["symbol"] for r in rows_u]
    span = "%dd" % int(config.RESEARCH_DAYS * 1.5 + 60)          # calendar days for ~RESEARCH_DAYS sessions + warm-up
    market.PACE["gap"] = 0.95
    offline = None
    if a.offline:
        import gzip
        with gzip.open(a.offline, "rt", encoding="utf-8") as fh:
            offline = json.load(fh)
        syms = [s for s in offline if not s.startswith("^")]
        nifty = P.daily(D.sessions_of(offline[config.NIFTY], config.NIFTY)[1])
        vix = {d: c for d, o, h, l, c, v in daily_from_text(offline[config.VIX])}
    else:
        nifty_txt, _ = market.fetch_upstox(config.NIFTY, "%dd" % int(config.RESEARCH_DAYS * 1.5 + 120), "1d")
        vix_txt, _ = market.fetch_upstox(config.VIX, "%dd" % int(config.RESEARCH_DAYS * 1.5 + 120), "1d")
        nifty = daily_from_text(nifty_txt) if nifty_txt else []
        vix = {d: c for d, o, h, l, c, v in (daily_from_text(vix_txt) if vix_txt else [])}
    for i in range(1, len(nifty)):
        if i + 1 < len(nifty):
            NIFTY_PREV[nifty[i + 1][0]] = round(100 * (nifty[i][4] / nifty[i - 1][4] - 1), 2)
    log("Nifty %d days, VIX %d days. Fetching %s of 5-minute bars for %d stocks." % (len(nifty), len(vix), span, len(syms)))
    rows, done, failed = [], 0, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        fetch = (lambda s, rng_, iv: (offline.get(s), None)) if offline else market.fetch_upstox
        futs = {ex.submit(fetch, s, span, "5m"): s for s in syms}
        for f in concurrent.futures.as_completed(futs):
            s = futs[f]
            text, err = f.result()
            done += 1
            if text:
                try:
                    rows += stock_rows(s, text)
                except Exception as e:  # noqa: BLE001 - one bad stock must not stop the test
                    failed.append((s, str(e)))
            else:
                failed.append((s, err))
            if done % 25 == 0 or done == len(syms):
                log("  %d/%d stocks, %d rows, %d failed, %.0f min" % (done, len(syms), len(rows), len(failed), (time.time() - t0) / 60))
    by_day = {}
    for r in rows:
        by_day.setdefault(r["d"], []).append(r)
    days = sorted(d for d in by_day if D.entry.trading_day(d)[0])
    days = days[-config.RESEARCH_DAYS:]
    log("Testing %d trading days: %s to %s" % (len(days), days[0], days[-1]))
    variants = {"rules": {}, "hard_mood": {}, "no_mood": {}, "top5": {}, "random": {}}
    moods = {}
    rng = random.Random(19)
    random_runs = 30
    rand_sum = {}
    for d in days:
        before = [x for x in nifty if x[0] < d]
        vd = [k for k in vix if k < d]
        vx = round(vix[max(vd)], 2) if vd else None
        md = P.mood(before, vx)
        hard = P.mood(before, vx, mode=True)
        off = P.mood(before, vx, mode=False)
        moods[d] = md["trend"]
        pool = by_day[d]
        edge = [dict(r) for r in pool if r["edge"]]
        for c in edge:
            c["symbol"] = c["s"]
        adj = []
        for c in edge:
            a = dict(c)
            a["score"] = c["score"] + P.mood_adj(c["side"], md)[0]
            adj.append(a)
        for name, cs, m, top in (("rules", adj if md["mode"] == "soft" else edge, md, config.PICKS_PER_DAY),
                                 ("hard_mood", edge, hard, config.PICKS_PER_DAY),
                                 ("no_mood", edge, off, config.PICKS_PER_DAY),
                                 ("top5", adj if md["mode"] == "soft" else edge, md, 5)):
            chosen = P.rank(cs, m, top)
            variants[name][d] = [c["net"] for c in chosen if c["filled"] and c["net"] is not None]
        n_rules = len(P.rank(adj, md, config.PICKS_PER_DAY))
        allowed = {}
        for r in pool:
            if r["side"] in md["sides"]:
                allowed.setdefault(r["s"], []).append(r)
        names = sorted(allowed)
        tot = 0.0
        for _ in range(random_runs):
            for s in rng.sample(names, min(n_rules, len(names))):
                c = rng.choice(allowed[s])
                if c["filled"] and c["net"] is not None:
                    tot += c["net"]
        rand_sum[d] = tot / random_runs
    variants["random"] = {d: [v] if v else [] for d, v in rand_sum.items()}
    out = {"generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "from": days[0].isoformat(), "to": days[-1].isoformat(), "stocks": len(syms), "failed": len(failed),
           "amount_per_pick": AMOUNT, "leverage": config.LEVERAGE,
           "mood_days": {k: sum(1 for v in moods.values() if v == k) for k in ("up", "down", "sideways", "unknown")},
           "variants": {}}
    labels = {"rules": "Tradingg rules (top %d, mood as one factor)" % config.PICKS_PER_DAY, "hard_mood": "Mood as a switch (up: buys only, down: shorts only)",
              "no_mood": "Mood ignored", "top5": "Top 5 only (mood as one factor)", "random": "Random stocks, same orders (no skill)"}
    for k, v in variants.items():
        st = stats(v, days)
        st["label"] = labels[k]
        if k == "random":
            st["note"] = "Average of %d random draws a day: same number of picks, same sides, same order rules" % random_runs
            st["win_rate"] = st["profit_factor"] = st["avg_trade"] = None
            st["trades"] = None
        out["variants"][k] = st
        log("%-38s net Rs %+8d  trades %s  win %s%%  PF %s  maxDD %s  halves %+d / %+d" % (
            labels[k], st["net"], st["trades"], st["win_rate"], st["profit_factor"], st["max_drawdown"],
            st["first_half"], st["second_half"]))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, separators=(",", ":"), default=str)
    log("Saved %s in %.0f min" % (OUT, (time.time() - t0) / 60))
    return 0
