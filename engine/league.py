"""Strategy league: six intraday ideas run side by side on live prices, each with its own dummy ₹10,000 a trade.

Nothing here is chosen on past data. Each lane trades from today on real 5-minute candles and live prices, with
Groww charges and slippage, and the scoreboard shows what each one actually made. After a few weeks the lane that
earned its place can take over the auto-trader.

  board        today's Board pick (the current tested pick, as the auto-trader takes it): the yardstick
  board_exit   the same Board pick, but managed by the skills' exit (2R target, breakeven after 1R, out by 15:00/15:10)
  orb          india-scanner + india-entry + india-exit: the first 5-minute close above the 9:15-9:30 range on 1.5x
               the range's volume, stop at the range middle, target 2R, out by 15:00 (F&O) / 15:10, long only
  orb_tm       the same, only when india-timemachine's replay of that stock's last 40 sessions says +0.1R or better
               after charges
  orb_full     the skills' whole flow: only stocks on the pre-market scan (20-day breakout, bull flag, reclaimed
               20-day average, oversold bounce), no bad news today (india-news), then the ORB entry and exit
  orb_breadth  ORB both ways with the app's one robust filter: buys above the range when most stocks are up,
               shorts below it when most are down
"""

import datetime
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

from . import config, market, sim

FILE = "league.json"
AMOUNT = config.PER_TRADE
EXPO = AMOUNT * config.LEVERAGE
SLIP = config.SLIPPAGE_PCT / 100
MAX_TRADES = 3
DAY_LOSS = 3000
STEP = 300
LANES = [
    ("board", "Board pick (today's rules)", "The tested Board pick at 9:45 with its own stop, out at 3:15. The yardstick."),
    ("board_exit", "Board pick + skills' exit", "Same 9:45 Board pick, but india-exit manages it: 2R target, stop to breakeven after 1R, out by 15:00 (F&O) / 15:10."),
    ("orb", "Skills: opening-range breakout", "india-entry: first 5-min close above the 9:15-9:30 high on 1.5× the range's volume. india-exit: stop at the range middle, 2R target, out by 15:00/15:10. Long only, max 3 a day."),
    ("orb_tm", "ORB + Time Machine", "Same ORB, taken only when india-timemachine's replay of that stock's last 40 sessions gives +0.1R or more after charges."),
    ("orb_full", "Skills' full flow", "india-scanner's pre-market list (20-day breakout, bull flag, reclaimed 20-day average, oversold bounce) → india-news (no bad headline today) → ORB entry → india-exit."),
    ("orb_breadth", "ORB both ways + breadth", "Buys above the range when most stocks are up, shorts below it when most are down (the app's one robust filter), skills' stop/target/exit."),
]
ST = {"led": None, "sha": None, "saved": None, "news": {}}


def ist(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=5, minutes=30)))


def tick_down(p):
    return round(int(p / 0.05) * 0.05, 2)


def tick_up(p):
    return round(-int(-p / 0.05) * 0.05, 2)


# ---------------------------------------------------------------- skills' pieces
def scan_tags(daily):
    """india-scanner's daily setups (its own rules) from closes up to yesterday."""
    c = [d["c"] for d in daily]
    if len(c) < 30:
        return []
    last, hi20 = c[-1], max(c[-21:-1])
    ma20, ma20p = sum(c[-20:]) / 20, sum(c[-21:-1]) / 20
    run = c[-6] / c[-16] - 1
    rng5 = (max(c[-5:]) - min(c[-5:])) / last

    def rsi(x, n=14):
        if len(x) <= n:
            return None
        g = [max(b - a, 0) for a, b in zip(x[:-1], x[1:])]
        l_ = [max(a - b, 0) for a, b in zip(x[:-1], x[1:])]
        ag, al = sum(g[:n]) / n, sum(l_[:n]) / n
        for i in range(n, len(g)):
            ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + l_[i]) / n
        return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    r, rp = rsi(c), rsi(c[:-1])
    tags = []
    if last > hi20:
        tags.append("20-day breakout")
    if run > 0.10 and rng5 < 0.05:
        tags.append("bull flag")
    if c[-2] < ma20p and last > ma20:
        tags.append("reclaimed 20-day average")
    if rp is not None and rp < 30 and last > c[-2]:
        tags.append("oversold bounce")
    return tags


def bad_news(sym):
    """india-news: a Google News India headline from the last day with a clearly bad word."""
    if sym in ST["news"]:
        return ST["news"][sym]
    name = sym.replace(".NS", "")
    out = None
    try:
        url = "https://news.google.com/rss/search?q=" + urllib.parse.quote('"%s" share when:1d' % name) + "&hl=en-IN&gl=IN&ceid=IN:en"
        root = ET.fromstring(market.http_get(url, timeout=10))
        bad = re.compile(r"plunge|crash|tumble|slump|sinks|fraud|raid|probe|downgrade|resign|default|penalty|ban|sebi order|loss widens|falls \d", re.I)
        for it in root.iter("item"):
            t = it.findtext("title") or ""
            if bad.search(t):
                out = t[:120]
                break
    except Exception:  # noqa: BLE001
        out = None
    ST["news"][sym] = out
    return out


def timemachine(stats, idx, side, entry, stop, flat_idx):
    """india-timemachine: replay the same stop and 2R target from the same 5-minute bar on the last 40 sessions."""
    days = stats.get("s40") or []
    r = abs(entry - stop) / entry
    if not days or r <= 0:
        return None
    qty = int(EXPO // entry)
    if qty < 1:
        return None
    cost_r = sim.charges(qty * entry, qty * entry)["total"] / (qty * entry * r) + 2 * SLIP / r
    res = []
    d = 1 if side == "buy" else -1
    for day in days:
        bars = {int(day[i]): (day[i], day[i + 1], day[i + 2], day[i + 3]) for i in range(0, len(day) - 3, 4)}
        if idx - 1 not in bars:
            continue
        P = bars[idx - 1][3]
        out = None
        for k in sorted(bars):
            if k < idx:
                continue
            _, h, l, c = bars[k]
            if k >= flat_idx:
                out = max(-1.0, min(2.0, d * (c - P) / (P * r)))
                break
            worst, best = ((P - l) / P, (h - P) / P) if d > 0 else ((h - P) / P, (P - l) / P)
            if worst >= r:
                out = -1.0
                break
            if best >= 2 * r:
                out = 2.0
                break
        if out is not None:
            res.append(out - cost_r)
    if len(res) < 15:
        return None
    return {"sessions": len(res), "avg_r": round(sum(res) / len(res), 2)}


# ---------------------------------------------------------------- ledger
def ledger(L, today):
    if ST["led"] is None:
        got, sha = L.read_file(FILE)
        ST["led"], ST["sha"] = (got or {"started": today, "trades": [], "open": [], "last_w": 0, "day": today}), sha
        ST["saved"] = repr(ST["led"])
    led = ST["led"]
    if led.get("day") != today:
        led.update(day=today, last_w=0)
        led["open"] = [p for p in led["open"] if False]
    return led


def save(L, today):
    if repr(ST["led"]) != ST["saved"]:
        try:
            ST["sha"] = L.write_file(FILE, ST["led"], ST["sha"], "league " + today)
            ST["saved"] = repr(ST["led"])
        except Exception as e:  # noqa: BLE001
            L.log("League not saved: %s" % e)


def lane_today(led, lane, today):
    tr = [t for t in led["trades"] if t["lane"] == lane and t["date"] == today]
    op = [p for p in led["open"] if p["lane"] == lane]
    return tr, op


def can_take(led, lane, today, sym):
    tr, op = lane_today(led, lane, today)
    if len(tr) + len(op) >= MAX_TRADES:
        return False
    if sum(t["net"] for t in tr) <= -DAY_LOSS:
        return False
    return not any(p["symbol"] == sym for p in op) and not any(t["symbol"] == sym for t in tr)


def open_pos(led, lane, sym, side, price, stop, target, ts, flat, why, today, extra=None):
    e = price * (1 + SLIP) if side == "buy" else price * (1 - SLIP)
    qty = int(EXPO // e)
    if qty < 1:
        return None
    p = {"lane": lane, "symbol": sym, "side": side, "entry": round(e, 2), "qty": qty, "stop": stop, "target": target,
         "R": round(abs(price - stop), 2), "be": False, "entry_ts": ts, "entry_time": ist(ts).strftime("%H:%M"), "flat": flat,
         "why": why, "date": today}
    if extra:
        p.update(extra)
    led["open"].append(p)
    return p


def close_pos(led, p, price, ts, why):
    long = p["side"] == "buy"
    x = price * (1 - SLIP) if long else price * (1 + SLIP)
    buy, sell = (p["qty"] * p["entry"], p["qty"] * x) if long else (p["qty"] * x, p["qty"] * p["entry"])
    ch = sim.charges(buy, sell)["total"]
    t = dict(p, exit=round(x, 2), exit_time=ist(ts).strftime("%H:%M"), exit_why=why, gross=round(sell - buy, 2), charges=ch,
             net=round(sell - buy - ch, 2))
    led["open"].remove(p)
    led["trades"].append(t)


def manage(led, p, hi, lo, close, ts):
    """Stop, target, breakeven after 1R, flat time: on a 5-minute bar (hi/lo) or a live price (hi=lo=close)."""
    d = 1 if p["side"] == "buy" else -1
    if ist(ts).strftime("%H:%M") >= p["flat"]:
        close_pos(led, p, close, ts, "out by %s" % p["flat"])
        return True
    worst, best = (lo, hi) if d > 0 else (hi, lo)
    if (worst - p["stop"]) * d <= 0:
        close_pos(led, p, p["stop"] if hi != lo else close, ts, "breakeven stop" if p["be"] else "stop loss")
        return True
    if p.get("target") and (best - p["target"]) * d >= 0:
        close_pos(led, p, p["target"] if hi != lo else close, ts, "2R target")
        return True
    if p.get("target") and not p["be"] and (best - (p["entry"] + d * p["R"])) * d >= 0:
        p["stop"], p["be"] = p["entry"], True
    return False


# ---------------------------------------------------------------- one step of the live loop
def step(doc, L, bars5, last, sipstats, cas, today):
    td = today.isoformat()
    led = ledger(L, td)
    now = time.time()
    changed = False
    # live prices: stops, targets, flat times
    for p in list(led["open"]):
        px = last.get(p["symbol"])
        if px:
            changed |= manage(led, p, px, px, px, now)
    # Board pick lanes follow the live finder's own trade
    for t in doc.get("trades") or []:
        if t.get("setup") != "board_pick" or t.get("late"):
            continue
        m = (t.get("money") or {}).get(str(AMOUNT)) or {}
        if t.get("status") == "closed" and m.get("net") is not None and not any(x["lane"] == "board" and x.get("src") == t["id"] for x in led["trades"]):
            led["trades"].append({"lane": "board", "src": t["id"], "symbol": t["symbol"], "side": t["side"], "entry": t.get("entry"),
                                  "exit": t.get("exit"), "entry_time": t.get("entry_time"), "exit_time": t.get("exit_time"),
                                  "exit_why": t.get("reason"), "qty": m.get("qty"), "net": m["net"], "charges": m.get("charges"), "date": td})
            changed = True
        if t.get("entry") and t.get("stop") and not any(x.get("src") == t["id"] for x in led["open"] + led["trades"] if x["lane"] == "board_exit"):
            ets = t.get("entry_ts") or int(datetime.datetime.combine(today, datetime.time(9, 45), ist(0).tzinfo).timestamp())
            flat = "15:00" if t["symbol"] in cas else "15:10"
            d = 1 if t["side"] == "buy" else -1
            R = abs(t["entry"] - t["stop"])
            open_pos(led, "board_exit", t["symbol"], t["side"], t["entry"], t["stop"], round(t["entry"] + d * 2 * R, 2), ets, flat,
                     "Board pick at %s, skills' exit" % t.get("entry_time", "9:45"), td, {"src": t["id"]})
            p = led["open"][-1]
            for b in (bars5.get(t["symbol"]) or []):                    # catch up on bars since the entry
                if b["t"] >= ets and p in led["open"]:
                    manage(led, p, b["h"], b["l"], b["c"], b["t"] + STEP)
            changed = True
    # new completed 5-minute windows: exits on the bar, then entries
    ref = next((s for s in bars5 if bars5[s]), None)
    if not ref:
        return changed
    windows = sorted({b["t"] for s in list(bars5)[:60] for b in bars5[s] or []})
    t915 = int(datetime.datetime.combine(today, datetime.time(9, 15), ist(0).tzinfo).timestamp())
    for w in windows:
        if w <= led["last_w"] or w + STEP > now:
            continue
        led["last_w"] = w
        changed = True
        for p in list(led["open"]):
            b = next((x for x in bars5.get(p["symbol"]) or [] if x["t"] == w), None)
            if b and w >= p["entry_ts"]:
                manage(led, p, b["h"], b["l"], b["c"], w + STEP)
        hm = ist(w).strftime("%H:%M")
        if not ("09:30" <= hm <= "13:25"):
            continue
        up = dn = 0
        for s, st in sipstats.items():
            if s.startswith("_") or not bars5.get(s):
                continue
            dl = st.get("daily") or []
            bb = [x for x in bars5[s] if x["t"] <= w]
            if dl and bb:
                up += bb[-1]["c"] > dl[-1]["c"]
                dn += bb[-1]["c"] < dl[-1]["c"]
        breadth = up / (up + dn) if up + dn else 0.5
        sigs = []
        for s, bl in bars5.items():
            st = sipstats.get(s) or {}
            dl = st.get("daily") or []
            if not dl:
                continue
            orb = [b for b in bl if t915 <= b["t"] < t915 + 900]
            cur = next((b for b in bl if b["t"] == w), None)
            prv = next((b for b in bl if b["t"] == w - STEP), None)
            if len(orb) < 3 or not cur or not prv:
                continue
            if cur["c"] < 20 or dl[-1]["c"] * dl[-1]["v"] < 5e7:            # skills' liquidity: ₹20+ and ₹5 crore a day
                continue
            orh, orl = max(b["h"] for b in orb), min(b["l"] for b in orb)
            vols = [b["v"] for b in orb if b["v"]]
            vx = cur["v"] / (sum(vols) / len(vols)) if vols else 0
            if vx < 1.5:
                continue
            nxt = next((b for b in bl if b["t"] == w + STEP), None)
            price = nxt["o"] if nxt else (last.get(s) or cur["c"])
            mid = (orh + orl) / 2
            if cur["c"] > orh and prv["c"] <= orh and price > mid:
                sigs.append((vx, s, "buy", price, tick_down(mid), orh, orl))
            elif cur["c"] < orl and prv["c"] >= orl and price < mid:
                sigs.append((vx, s, "sell", price, tick_up(mid), orh, orl))
        sigs.sort(reverse=True)
        for vx, s, side, price, stop, orh, orl in sigs:
            st = sipstats.get(s) or {}
            flat = "15:00" if s in cas else "15:10"
            d = 1 if side == "buy" else -1
            R = abs(price - stop)
            if R <= 0 or R / price > 0.03:
                continue
            tgt = round(price + d * 2 * R, 2)
            ts = w + STEP
            why = "%s 5-min close %s the 9:15-9:30 range (%.1f-%.1f) on %.1f× volume" % (ist(w).strftime("%H:%M"), "above" if d > 0 else "below", orl, orh, vx)
            if side == "buy" and can_take(led, "orb", td, s):
                open_pos(led, "orb", s, side, price, stop, tgt, ts, flat, why, td)
            if side == "buy" and can_take(led, "orb_tm", td, s):
                idx = (w - t915) // STEP + 1
                tm = timemachine(st, idx, side, price, stop, 69 if flat == "15:00" else 71)
                if tm and tm["avg_r"] >= 0.1:
                    open_pos(led, "orb_tm", s, side, price, stop, tgt, ts, flat, why + "; time machine %+.2fR on %d sessions" % (tm["avg_r"], tm["sessions"]), td, {"tm": tm})
            if side == "buy" and can_take(led, "orb_full", td, s):
                tags = scan_tags(st.get("daily") or [])
                if tags:
                    bad = bad_news(s)
                    if not bad:
                        open_pos(led, "orb_full", s, side, price, stop, tgt, ts, flat, why + "; pre-market scan: " + ", ".join(tags) + "; no bad news", td, {"tags": tags})
            if can_take(led, "orb_breadth", td, s) and ((side == "buy" and breadth > 0.5) or (side == "sell" and breadth < 0.5)):
                open_pos(led, "orb_breadth", s, side, price, stop, tgt, ts, flat, why + "; breadth %d%% up" % round(100 * breadth), td)
    if changed:
        attach(doc, td)
        save(L, td)
    return changed


def attach(doc, td):
    led = ST["led"]
    out = []
    for key, name, about in LANES:
        tr = [t for t in led["trades"] if t["lane"] == key]
        op = [p for p in led["open"] if p["lane"] == key]
        tt = [t for t in tr if t["date"] == td]
        out.append({"key": key, "name": name, "about": about, "n": len(tr), "wins": sum(1 for t in tr if t["net"] > 0),
                    "net": round(sum(t["net"] for t in tr), 2), "today": round(sum(t["net"] for t in tt), 2),
                    "days": len({t["date"] for t in tr}), "open": op, "recent": tr[-8:][::-1]})
    doc["league"] = {"started": led["started"], "lanes": out, "amount": AMOUNT,
                     "note": "Live trial from %s: every lane trades real prices with dummy ₹%s a trade, Groww charges and slippage. "
                             "Judge after 4-6 weeks; the leader can then take over the auto-trader." % (led["started"], format(AMOUNT, ","))}
