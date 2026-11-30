"""The money: Indian intraday charges, leverage, and the paper portfolio for each amount."""

import math

from . import config


def charges(buy_value, sell_value):
    def brokerage(v):
        b = min(config.BROKERAGE_FLAT, v * config.BROKERAGE_PCT / 100)
        return b if b >= config.BROKERAGE_MIN else min(config.BROKERAGE_MIN, v * 0.025)
    brk = brokerage(buy_value) + brokerage(sell_value)
    stt = sell_value * config.STT_SELL_PCT / 100
    exch = (buy_value + sell_value) * config.EXCHANGE_PCT / 100
    sebi = (buy_value + sell_value) * config.SEBI_PCT / 100
    ipft = (buy_value + sell_value) * config.IPFT_PCT / 100
    stamp = buy_value * config.STAMP_BUY_PCT / 100
    gst = (brk + exch + sebi + ipft) * config.GST_PCT / 100
    total = brk + stt + exch + sebi + ipft + stamp + gst
    return {"brokerage": round(brk, 2), "stt": round(stt, 2), "exchange": round(exch, 2), "sebi": round(sebi + ipft, 2),
            "stamp": round(stamp, 2), "gst": round(gst, 2), "total": round(total, 2)}


def trade(sig, amount, leverage=config.LEVERAGE, slip_pct=config.SLIPPAGE_PCT):
    """One signal with `amount` of your money at `leverage`. None when one share costs more than the exposure."""
    long = sig["side"] == "buy"
    s = slip_pct / 100
    e, x = sig["entry"], sig["outcome"]["exit"]
    e_fill = e * (1 + s) if long else e * (1 - s)
    x_fill = x * (1 - s) if long else x * (1 + s)
    qty = math.floor(amount * leverage / e_fill)
    if qty < 1:
        return None
    buy_v, sell_v = (qty * e_fill, qty * x_fill) if long else (qty * x_fill, qty * e_fill)
    gross = sell_v - buy_v
    ch = charges(buy_v, sell_v)
    net = gross - ch["total"]
    return {"qty": qty, "exposure": round(qty * e_fill, 2), "entry_fill": round(e_fill, 2), "exit_fill": round(x_fill, 2),
            "gross": round(gross, 2), "charges": ch, "net": round(net, 2), "net_pct": round(100 * net / amount, 3)}


def eligible(sig):
    """(ok, why not). The paper portfolio's filters, using only what was known at the entry."""
    if config.NEED_TM_EDGE:
        t = sig.get("tm")
        if not t:
            return False, "no time-machine odds (%s)" % (sig.get("tm_error") or "not run")
        if t["avg_R"] is None or t["avg_R"] <= 0:
            return False, "time machine average R %s is not above 0" % t["avg_R"]
    if config.WITH_MARKET and sig.get("nifty_at_entry_pct") is not None:
        n = sig["nifty_at_entry_pct"]
        if sig["side"] == "buy" and n < 0:
            return False, "buy against the market (Nifty %+.2f%%)" % n
        if sig["side"] == "sell" and n > 0:
            return False, "short against the market (Nifty %+.2f%%)" % n
    if config.SKIP_RESULTS_NEWS and sig.get("results_news"):
        return False, "results/earnings in today's headlines"
    return True, ""


def portfolio(signals, amount):
    """Take signals in the order they triggered: one position at a time, at most MAX_TRADES_PER_DAY,
    and stop for the day after losing DAILY_LOSS_STOP_PCT of the amount."""
    trades, skipped, net, busy_until = [], [], 0.0, None
    for sig in sorted(signals, key=lambda s: (s["entry_time"], -((s.get("tm") or {}).get("avg_R") or -9), s["symbol"])):
        ok, why = eligible(sig)
        if not ok:
            continue
        tag = "%s %s %s" % (sig["symbol"], "BUY" if sig["side"] == "buy" else "SHORT", sig["entry_time"])
        if len(trades) >= config.MAX_TRADES_PER_DAY:
            skipped.append({"signal": tag, "why": "already %d trades today" % config.MAX_TRADES_PER_DAY})
            continue
        if net <= -amount * config.DAILY_LOSS_STOP_PCT / 100:
            skipped.append({"signal": tag, "why": "daily loss stop reached"})
            continue
        if busy_until and sig["entry_time"] < busy_until:
            skipped.append({"signal": tag, "why": "still in a trade until %s" % busy_until})
            continue
        t = trade(sig, amount)
        if t is None:
            skipped.append({"signal": tag, "why": "one share costs more than %s" % (amount * config.LEVERAGE)})
            continue
        trades.append({"symbol": sig["symbol"], "side": sig["side"], "entry_time": sig["entry_time"],
                       "entry": sig["entry"], "exit_time": sig["outcome"]["exit_time"], "exit": sig["outcome"]["exit"],
                       "reason": sig["outcome"]["reason"], "R": sig["outcome"]["R"], **t})
        net += t["net"]
        busy_until = sig["outcome"]["exit_time"]
    return {"trades": trades, "skipped": skipped, "net": round(net, 2),
            "charges": round(sum(t["charges"]["total"] for t in trades), 2)}
