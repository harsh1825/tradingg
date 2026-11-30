"""The track record: every day's paper portfolio, per amount, and the go-live checklist."""

from . import config


def amount_stats(days, amount, capital=None):
    """days: [(date, portfolio for this amount)] oldest first. capital: what the % figures are of."""
    capital = capital or amount
    curve, cum, peak, max_dd = [], 0.0, 0.0, 0.0
    wins, losses, streak, worst_streak = [], [], 0, 0
    day_nets, trades_n, charges = [], 0, 0.0
    for d, pf in days:
        for t in pf["trades"]:
            trades_n += 1
            charges += t["charges"]["total"]
            if t["net"] > 0:
                wins.append(t["net"])
                streak = 0
            else:
                losses.append(t["net"])
                streak += 1
                worst_streak = max(worst_streak, streak)
        cum += pf["net"]
        day_nets.append((d, pf["net"]))
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        curve.append([d, round(cum, 2)])
    gross_win, gross_loss = sum(wins), -sum(losses)
    pf_ratio = round(gross_win / gross_loss, 2) if gross_loss > 0 else (None if not wins else 99.0)
    traded_days = [x for x in day_nets if x[1] != 0]
    return {
        "amount": amount, "days": len(days), "trades": trades_n, "net": round(cum, 2),
        "return_pct": round(100 * cum / capital, 2), "capital": capital, "win_rate": round(100 * len(wins) / trades_n, 1) if trades_n else None,
        "avg_win": round(gross_win / len(wins), 2) if wins else None,
        "avg_loss": round(-gross_loss / len(losses), 2) if losses else None,
        "profit_factor": pf_ratio, "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": round(100 * max_dd / capital, 2), "losing_streak": worst_streak,
        "charges": round(charges, 2),
        "best_day": max(traded_days, key=lambda x: x[1]) if traded_days else None,
        "worst_day": min(traded_days, key=lambda x: x[1]) if traded_days else None,
        "green_days": sum(1 for _, n in day_nets if n > 0), "red_days": sum(1 for _, n in day_nets if n < 0),
        "curve": curve,
    }


def checklist(st):
    c = config.CHECKLIST
    pf = st["profit_factor"]
    items = [
        ("At least %d trading days of paper results" % c["min_days"], st["days"] >= c["min_days"],
         "%d so far" % st["days"]),
        ("At least %d paper trades" % c["min_trades"], st["trades"] >= c["min_trades"], "%d so far" % st["trades"]),
        ("Profitable after all charges", st["net"] > 0, "net Rs %s" % format(round(st["net"]), ",")),
        ("Profit factor %.1f or better (rupees won / rupees lost)" % c["min_profit_factor"],
         pf is not None and pf >= c["min_profit_factor"], "now %s" % (pf if pf is not None else "-")),
        ("Worst drawdown under %d%% of the money in use" % c["max_drawdown_pct"],
         st["max_drawdown_pct"] <= c["max_drawdown_pct"] and st["trades"] > 0, "worst %.1f%%" % st["max_drawdown_pct"]),
        ("No more than %d losing trades in a row" % c["max_losing_streak"],
         st["losing_streak"] <= c["max_losing_streak"] and st["trades"] > 0, "worst %d" % st["losing_streak"]),
    ]
    return [{"rule": r, "ok": bool(ok), "now": now} for r, ok, now in items]


def signal_stats(day_docs):
    """How the raw rule did on every signal (before the portfolio's filters), in R."""
    out = {}
    for side in ("buy", "sell", "all"):
        rs = [s["outcome"]["R"] for doc in day_docs for s in doc["signals"]
              if (side == "all" or s["side"] == side) and s["outcome"]["R"] is not None]
        edge = [s["outcome"]["R"] for doc in day_docs for s in doc["signals"]
                if (side == "all" or s["side"] == side) and s["outcome"]["R"] is not None
                and (s.get("tm") or {}).get("avg_R") is not None and s["tm"]["avg_R"] > 0]
        out[side] = {"signals": len(rs), "avg_R": round(sum(rs) / len(rs), 3) if rs else None,
                     "win_rate": round(100 * sum(1 for r in rs if r > 0) / len(rs), 1) if rs else None,
                     "tm_edge_signals": len(edge),
                     "tm_edge_avg_R": round(sum(edge) / len(edge), 3) if edge else None}
    return out


def build(day_docs):
    day_docs = sorted(day_docs, key=lambda d: d["date"])
    amounts = {}
    for a in config.AMOUNTS:
        st = amount_stats([(d["date"], d["portfolio"][str(a)]) for d in day_docs], a)
        st["checklist"] = checklist(st)
        st["ready"] = all(i["ok"] for i in st["checklist"])
        amounts[str(a)] = st
    return {"days": [d["date"] for d in day_docs], "first": day_docs[0]["date"] if day_docs else None,
            "last": day_docs[-1]["date"] if day_docs else None, "amounts": amounts,
            "signals": signal_stats(day_docs),
            "backfilled_days": [d["date"] for d in day_docs if d.get("backfill")],
            "settings": {"leverage": config.LEVERAGE, "slippage_pct": config.SLIPPAGE_PCT,
                         "max_trades_per_day": config.MAX_TRADES_PER_DAY,
                         "daily_loss_stop_pct": config.DAILY_LOSS_STOP_PCT, "need_tm_edge": config.NEED_TM_EDGE,
                         "with_market": config.WITH_MARKET, "skip_results_news": config.SKIP_RESULTS_NEWS,
                         "target_r": config.TARGET_R, "flat_by": config.FLAT_BY, "replays": config.REPLAYS}}
