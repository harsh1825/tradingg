"""The live trade finder: on market days, every 5 minutes from 9:30 AM to 2:30 PM, checks the most
traded Nifty 500 stocks for the setups in engine/intraday.py and posts each trade (buy or short,
entry zone, stop, target, exit-by time) to live.json on the repo's `live` branch, which the app's Live
tab reads every minute. Every trade is also followed with dummy money to its exit, so the day's
right/wrong and ₹ per amount build up as the day goes. Nothing is ever placed with a broker.

    python -m engine.run live --until 12:10      # GitHub runs it twice a day (a job may last 6 hours at most)
"""

import base64
import sys
import datetime
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import signals
from . import config, day as D, intraday as I, market
from .skills import entry

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
LIVE_DIR = os.path.join(DATA, "live")
TEST = os.path.join(DATA, "livetest.json")
BRANCH = "live"
REPO = os.environ.get("GITHUB_REPOSITORY", "")
TOKEN = os.environ.get("GITHUB_TOKEN", "")


def log(m):
    print(time.strftime("%H:%M:%S ", time.gmtime(time.time() + 19800)) + m, flush=True)


def now_ist():
    return entry.to_eastern(entry.utc_now()).replace(tzinfo=None)


# ---------------------------------------------------------------- the live branch (GitHub contents API)

def gh(method, path, body=None):
    req = urllib.request.Request("https://api.github.com/repos/%s/%s" % (REPO, path), method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + TOKEN, "Accept": "application/vnd.github+json",
                                          "User-Agent": "tradingg", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "null")


def ensure_branch():
    try:
        gh("GET", "git/ref/heads/" + BRANCH)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        sha = gh("GET", "git/ref/heads/main")["object"]["sha"]
        gh("POST", "git/refs", {"ref": "refs/heads/" + BRANCH, "sha": sha})
        log("Created the live branch")


def read_live():
    if not (REPO and TOKEN):
        p = os.path.join(ROOT, ".cache", "live.json")
        return (json.load(open(p)), None) if os.path.exists(p) else (None, None)
    try:
        doc = gh("GET", "contents/live.json?ref=" + BRANCH)
        return json.loads(base64.b64decode(doc["content"]).decode()), doc["sha"]
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None
        raise


SHA = {"v": None}


def read_file(name):
    """(object, sha) of a JSON file on the live branch (or the local cache when testing)."""
    if not (REPO and TOKEN):
        p = os.path.join(ROOT, ".cache", name)
        return (json.load(open(p)), None) if os.path.exists(p) else (None, None)
    try:
        doc = gh("GET", "contents/%s?ref=%s" % (name, BRANCH))
        return json.loads(base64.b64decode(doc["content"]).decode()), doc["sha"]
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None
        raise


def write_file(name, obj, sha, message):
    if os.environ.get("TRADINGG_DRY"):                      # dry run: show what would be written, write nothing
        log("DRY write_file %s (%d bytes)" % (name, len(json.dumps(obj, default=str))))
        return sha
    """Save a JSON file on the live branch; returns its new sha."""
    text = json.dumps(obj, separators=(",", ":"))
    if not (REPO and TOKEN):
        os.makedirs(os.path.join(ROOT, ".cache"), exist_ok=True)
        open(os.path.join(ROOT, ".cache", name), "w").write(text)
        return None
    for attempt in range(3):
        try:
            body = {"message": message, "content": base64.b64encode(text.encode()).decode(), "branch": BRANCH}
            if sha:
                body["sha"] = sha
            return gh("PUT", "contents/" + name, body)["content"]["sha"]
        except urllib.error.HTTPError as e:
            if e.code in (409, 422):
                sha = (read_file(name)[1] or None)
                continue
            raise
    return sha


def write_live(doc):
    try:
        from . import autosim
        autosim.attach(doc, sys.modules[__name__])        # the auto-trader books the tested pick and adds its summary
    except Exception as e:  # noqa: BLE001
        log("Auto-trader failed: %s" % e)
    if os.environ.get("TRADINGG_DRY"):
        e = doc.get("edge") or {}
        log("DRY write_live: keys %s | edge %s %s best=%s | league lanes %s | opt %s | auto %s" % (
            sorted(doc)[:30], e.get("verdict"), e.get("phase"), (e.get("best") or {}).get("symbol") or (e.get("best") or {}).get("instrument"),
            [x["key"] for x in (doc.get("league") or {}).get("lanes", [])], ((doc.get("opt") or {}).get("now") or {}).get("state"),
            bool(doc.get("auto"))))
        log("DRY edge watch: %s" % [(w["symbol"], w["side"], w["trigger"]) for w in e.get("watch") or []])
        return
    text = json.dumps(doc, separators=(",", ":"))
    if not (REPO and TOKEN):
        os.makedirs(os.path.join(ROOT, ".cache"), exist_ok=True)
        open(os.path.join(ROOT, ".cache", "live.json"), "w").write(text)
        return
    for attempt in range(3):
        try:
            body = {"message": "live %s" % doc["updated_at"], "content": base64.b64encode(text.encode()).decode(), "branch": BRANCH}
            if SHA["v"]:
                body["sha"] = SHA["v"]
            SHA["v"] = gh("PUT", "contents/live.json", body)["content"]["sha"]
            return
        except urllib.error.HTTPError as e:
            if e.code in (409, 422):
                SHA["v"] = read_live()[1]
                continue
            log("Could not post live.json: HTTP %d" % e.code)
            return
        except Exception as e:  # noqa: BLE001
            log("Could not post live.json: %s" % e)
            time.sleep(3)


# ---------------------------------------------------------------- data

def fetch_intraday(sym):
    k = urllib.parse.quote("NSE_EQ|" + market.ISIN[sym], safe="")
    got, err = market._upstox_get("/intraday/%s/minutes/5" % k, tries=3)
    if not got:
        return None
    return D.sessions_of(market.to_chart(sym, got, "5m"), sym)[1]


def settings():
    """The year test's chosen version when one passed, else the defaults (marked unproven)."""
    prm, proven, test = dict(I.P), False, None
    if os.path.exists(TEST):
        test = json.load(open(TEST))
        ch = test.get("chosen")
        if ch:
            prm.update(target_r=ch["target_r"], hold_bars=ch["hold_bars"], setups=ch["setups"],
                       stop_min_pct=ch.get("stop_min_pct", prm["stop_min_pct"]),
                       stop_max_pct=max(prm["stop_max_pct"], 1.5 * ch.get("stop_min_pct", prm["stop_min_pct"])))
            proven = True
    return prm, proven, test


# ---------------------------------------------------------------- one trade

def t_ist(ts):
    return I.clock(ts).strftime("%H:%M")


def new_trade(sym, info, setup, side, strength, bars, i, f, prm, n):
    p = I.plan(setup, side, bars[i], f[i], prm)
    sig_end = bars[i]["t"] + I.STEP
    exit_by = min(sig_end + I.STEP * prm["hold_bars"], int(datetime.datetime.combine(
        I.clock(bars[i]["t"]).date(), I.FLAT, I.clock(bars[i]["t"]).tzinfo).timestamp()))
    why = I.WHY[setup] % ("high" if side == "buy" else "low") if "%s" in I.WHY[setup] else I.WHY[setup]
    return dict(p, id="%s-%s-%d" % (sym[:-3], side, bars[i]["t"]), n=n, symbol=sym, name=info.get("name", sym[:-3]),
                industry=info.get("industry", ""), setup_name=I.NAMES[setup], why=why, strength=round(strength, 2),
                signal_t=bars[i]["t"], signal_time=t_ist(sig_end), exit_by=t_ist(exit_by),
                volume_x=round(bars[i]["v"] / f[i]["vol"], 1), alert_time=now_ist().strftime("%H:%M"),
                qty={str(a): I.qty_for(p["signal_price"], a) for a in config.AMOUNTS}, status="pending",
                alert_ts=int(time.time()))


def update(tr, bars, prm):
    j = next((k for k, b in enumerate(bars) if b["t"] == tr["signal_t"] + I.STEP), None)
    if j is None:
        return
    r = I.walk(tr, bars, j, prm)
    if not r:
        return
    tr["status"] = r["status"]
    for k in ("entry", "exit", "reason", "R", "now", "why_skipped"):
        tr.pop(k, None) if k not in r else None
    if r["status"] == "skipped":
        tr["why_skipped"] = r["why"]
        return
    tr["entry"], tr["entry_time"] = r["entry"], t_ist(r["entry_time"])
    if r["status"] == "closed":
        tr.update(exit=r["exit"], exit_time=t_ist(r["exit_time"]), reason=r["reason"], R=r["R"])
    else:
        tr.update(now=round(r["now"], 2), R=r["R"])
    tr["money"] = {}
    for a in config.AMOUNTS:
        m = I.money(tr, r, a)
        if m:
            tr["money"][str(a)] = {"qty": m["qty"], "net": m["net"], "charges": m["charges"]["total"], "gross": m["gross"]}
    tr["result"] = ("right" if tr["money"].get("10000", {}).get("net", 0) > 0 else "wrong") if r["status"] == "closed" else None


def set_money(tr, r):
    tr["money"] = {}
    for a in config.AMOUNTS:
        m = I.money(tr, r, a)
        if m:
            tr["money"][str(a)] = {"qty": m["qty"], "net": m["net"], "charges": m["charges"]["total"], "gross": m["gross"]}


def candidates(doc, s, bars, prev_bars, prm):
    """Setups on the last completed bar of stock s, unless it already has a trade on or just closed one."""
    trades = doc["trades"]
    if len(bars) < 4 or any(t["symbol"] == s and t["status"] in ("pending", "open") for t in trades):
        return []
    last_exit = max([t.get("exit_t", 0) for t in trades if t["symbol"] == s and t["status"] == "closed"] or [0])
    if time.time() - last_exit < prm["cooldown_bars"] * I.STEP:
        return []
    i = len(bars) - 1
    if any(t["symbol"] == s and t["signal_t"] >= bars[i]["t"] for t in trades):
        return []
    f = I.features(prev_bars, bars)
    return [(strength, s, setup, side, bars, i, f) for setup, side, strength in I.signals_at(i, bars, f, prm["setups"])]


def take(doc, cands, info, prm, live_price=None):
    """The strongest new trades (at most new_per_check). With live prices, the dummy enters at the price
    at the moment of the alert, or skips if it already ran past the entry zone."""
    trades, new = doc["trades"], []
    for strength, s, setup, side, bars, i, f in sorted(cands, key=lambda c: -c[0]):
        if len(new) >= prm["new_per_check"] or len([t for t in trades if t["status"] != "skipped"]) >= prm["max_per_day"]:
            break
        if any(t["symbol"] == s and t["status"] in ("pending", "open") for t in trades):
            continue
        tr = new_trade(s, info.get(s, {}), setup, side, strength, bars, i, f, prm, len(trades) + 1)
        if live_price is not None:
            lp = live_price.get(s)
            Lg = side == "buy"
            if lp is None or (Lg and (lp > tr["chase_limit"] or lp <= tr["stop"])) or (not Lg and (lp < tr["chase_limit"] or lp >= tr["stop"])):
                tr.update(status="skipped", why_skipped="price ran past the entry zone before the alert")
            else:
                now = time.time()
                flat = datetime.datetime.combine(I.clock(now).date(), I.FLAT, I.clock(now).tzinfo).timestamp()
                dl = min(now + prm["hold_bars"] * I.STEP, flat)
                tr.update(status="open", entry=round(lp, 2), entry_ts=int(now), entry_time=t_ist(int(now)), deadline_ts=int(dl),
                          exit_by=t_ist(int(dl)), now=round(lp, 2), R=0.0)
                set_money(tr, {"status": "open", "entry": lp, "now": lp})
        trades.append(tr)
        new.append(tr)
        log("NEW %s %s %s at %.2f stop %.2f target %.2f%s" % (tr["side"].upper(), s, setup, tr["signal_price"], tr["stop"], tr["target"],
                                                             " (skipped)" if tr["status"] == "skipped" else ""))
    return new


def totals(trades):
    out = {}
    for a in config.AMOUNTS:
        k = str(a)
        closed = [t for t in trades if t["status"] == "closed" and k in t.get("money", {})]
        opn = [t for t in trades if t["status"] == "open" and k in t.get("money", {})]
        out[k] = {"closed": len(closed), "right": sum(1 for t in closed if t["money"][k]["net"] > 0),
                  "net": round(sum(t["money"][k]["net"] for t in closed), 2),
                  "open_pnl": round(sum(t["money"][k]["net"] for t in opn), 2),
                  "charges": round(sum(t["money"][k]["charges"] for t in closed), 2)}
    return out


# ---------------------------------------------------------------- the loop

def _pack(session):
    """One session's 5-minute bars as a flat float array: bar number from 9:15, high, low, close."""
    import array
    a = array.array("f")
    for b in session:
        c = I.clock(b["t"])
        a.extend(((c.hour * 60 + c.minute - 555) // 5, b["h"], b["l"], b["c"]))
    return a


def sip_stats(syms, cache, today):
    """Per stock: the average volume of its first 5-minute candle over the last 14 sessions, and its 14-day
    average daily range (for Stocks in Play)."""
    from . import siptest
    out = {}
    for s in syms:
        try:
            sess = D.sessions_of(cache[s], s)[1]
        except Exception:  # noqa: BLE001
            continue
        alldays = [d for d in sorted(sess) if d < today and len(sess[d]) >= 60]
        days = alldays[-15:]
        if len(days) < 15:
            continue
        rng35 = [max(b["h"] for b in sess[d]) - min(b["l"] for b in sess[d]) for d in alldays[-35:]]
        firsts = [sess[d][0]["v"] for d in days[-14:] if I.clock(sess[d][0]["t"]).time() == datetime.time(9, 15)]
        if len(firsts) < 10:
            continue
        out[s] = {"avg_first_vol": sum(firsts) / len(firsts), "atr": siptest.daily_atr([sess[d] for d in days]),
                  "avg_range": sum(rng35) / len(rng35),
                  "hist": [sess[d] for d in days[-4:]],                 # for the signals: RSI warm-up, yesterday's levels
                  "vbase": signals.vol_base([sess[d] for d in days[-14:]]),
                  "s40": [_pack(sess[d]) for d in alldays[-40:]],          # for the strategy league's time machine
                  "daily": [signals.daily_of(sess[d]) for d in alldays[-80:]]}   # multi-day signals (RSI daily, structure...)
    out["_market"] = market_base(cache, today)
    nd = out["_market"].get("ndaily") or []
    for s in syms:                                            # 5-day strength against Nifty, for the sector's 5-day strength
        dl = (out.get(s) or {}).get("daily") or []
        if len(dl) >= 6 and len(nd) >= 6:
            out[s]["rs5"] = (dl[-1]["c"] / dl[-5]["c"] - 1) * 100 - (nd[-1]["c"] / nd[-5]["c"] - 1) * 100
    log("Stocks in Play: stats for %d stocks; market %s" % (len(out) - 1, {k: v for k, v in out["_market"].items() if k not in ("filters", "ndaily", "tested")}))
    return out


def market_base(cache, today):
    """Nifty's previous close and usual daily range, India VIX's last close, and the filters the signal year
    test kept (data/signaltest.json), for the live signals."""
    out = {"npc": None, "n_avg_rng": None, "vix": None, "filters": {}}
    try:
        ns = D.sessions_of(cache[config.NIFTY], config.NIFTY)[1]
        nd = [d for d in sorted(ns) if d < today]
        out["npc"] = ns[nd[-1]][-1]["c"]
        r = [max(b["h"] for b in ns[d]) - min(b["l"] for b in ns[d]) for d in nd[-35:]]
        out["n_avg_rng"] = sum(r) / len(r)
        out["ndaily"] = [signals.daily_of(ns[d]) for d in nd[-80:]]
    except Exception as e:  # noqa: BLE001
        log("Nifty history not available: %s" % e)
    try:
        txt = market.fetch_upstox(config.VIX, "15d", "1d")[0]
        from .run import daily_sessions
        vs = daily_sessions(txt)
        vd = [d for d in sorted(vs) if d < today]
        out["vix"] = vs[vd[-1]][0]["c"] if vd else None
    except Exception as e:  # noqa: BLE001
        log("India VIX not available: %s" % e)
    try:
        st = json.load(open(os.path.join(os.path.dirname(TEST), "signaltest.json")))
        for m in ("board1", "sip2"):
            v = (st.get("methods", {}).get(m) or {}).get("chosen_on_first_half") or {}
            if v.get("kept"):
                out["filters"][m] = v["filters"]
        out["signaltest"] = {"to": st.get("to"), "days": st.get("days")}
    except (OSError, ValueError):
        pass
    try:
        # data/live_filters.json, when present, decides: single filters that helped in both halves of the year on the
        # 200 most-traded stocks AND on the 481-stock list (the automatic first-half choice of combinations overfitted)
        lf = json.load(open(os.path.join(os.path.dirname(TEST), "live_filters.json")))
        for m in ("board1", "sip2"):
            if m in lf:
                out["filters"][m] = (lf[m] or {}).get("filters") or []
        out["live_filters"] = lf.get("decided")
    except (OSError, ValueError):
        pass
    return out


def fetch_nifty_today(today):
    """Nifty 50's 5-minute bars today so far (public candles)."""
    k = urllib.parse.quote(market.INDEX_KEYS[config.NIFTY], safe="")
    got, err = market._upstox_get("/intraday/%s/minutes/5" % k, tries=2)
    if not got:
        return []
    return D.sessions_of(market.to_chart(config.NIFTY, got, "5m"), config.NIFTY)[1].get(today, [])


def run(a):
    today = now_ist().date()
    ok, why = entry.trading_day(today)
    if not ok and os.environ.get("TRADINGG_DRY"):
        log("DRY run on a non-trading day (%s): running the loop anyway, writing nothing" % why)
        ok = True
    if not ok:
        log("No market today (%s)" % why)
        open(".nomarket", "w").write(why)                  # the workflow then stops its daily relay
        return 0
    until = datetime.datetime.combine(today, datetime.time(*map(int, a.until.split(":"))))
    rows, isin = market.universe(log)
    info = {r["symbol"]: r for r in rows}
    if a.offline:
        return 0
    from . import livetest
    syms = [s for s in livetest.liquid(config.LIVE_STOCKS, log) if s in market.ISIN]
    cache = market.load_cache()
    prev = {}
    for s in syms:
        try:
            sess = D.sessions_of(cache[s], s)[1]
            ds = [d for d in sorted(sess) if d < today]
            if ds:
                prev[s] = sess[ds[-1]]
        except Exception:  # noqa: BLE001
            pass
    prm, proven, test = settings()
    ensure_branch() if REPO and TOKEN else None
    doc, SHA["v"] = read_live()
    if not doc or doc.get("date") != today.isoformat():
        doc = {"date": today.isoformat(), "trades": []}
    doc.update(stocks=len(syms), proven=proven, plan={"budget": config.BUDGET, "per_trade": config.PER_TRADE},
               settings={k: prm[k] for k in ("target_r", "hold_bars", "setups", "new_per_check", "max_per_day", "daily_stop", "stop_min_pct")},
               my_max_open=config.MY_MAX_OPEN, fresh_min=config.LIVE_FRESH_MIN,
               setup_names=I.NAMES, test=({k: test["chosen"]["stats"][k] for k in ("net", "trades", "win_rate", "profit_factor")}
                                          if test and test.get("chosen") else None), status="running")
    market.PACE["gap"] = 0.2
    log("Live: %d stocks, %s settings %s; running until %s" % (len(syms), "PROVEN" if proven else "unproven", doc["settings"], a.until))
    from . import realtime
    import sys
    rt_done = False
    if realtime.available():
        try:
            st = sip_stats(syms, cache, today)
            st.setdefault("_market", {})["tested"] = set(syms[:config.TESTED_STOCKS])   # liquid() is sorted by turnover
            rt_done = realtime.run(doc, syms, info, prev, prm, until, sys.modules[__name__], st)
        except Exception as e:  # noqa: BLE001 - fall back to the 5-minute mode
            log("Real-time mode stopped (%s): back to 5-minute mode" % e)
    doc["mode"] = "real-time" if rt_done else "every 5 minutes"
    if not rt_done:
        syms = syms[:200]                     # the free 5-minute data allows about 200 stocks every 5 minutes
        doc["stocks"] = len(syms)
    while not rt_done:
        n = now_ist()
        if n >= until or n.time() >= datetime.time(15, 20):
            break
        nxt = n.replace(second=0, microsecond=0) + datetime.timedelta(minutes=5 - n.minute % 5, seconds=50)
        if n.time() < datetime.time(9, 20):
            nxt = max(nxt, datetime.datetime.combine(today, datetime.time(9, 20, 50)))
        doc.update(status="running", next_check=nxt.strftime("%H:%M"), updated_at=n.strftime("%H:%M:%S"))
        wait = (nxt - now_ist()).total_seconds()
        if wait > 0:
            time.sleep(wait)
        scan(doc, syms, info, prev, prm)
        n2 = now_ist()
        doc.update(updated_at=n2.strftime("%H:%M:%S"),
                   next_check=(n2.replace(second=0, microsecond=0) + datetime.timedelta(minutes=5 - n2.minute % 5)).strftime("%H:%M"))
        write_live(doc)
    doc.update(status="closed for the day" if now_ist().time() >= datetime.time(15, 15) else "paused until the next run",
               updated_at=now_ist().strftime("%H:%M:%S"), next_check=None)
    write_live(doc)
    if now_ist().time() >= datetime.time(15, 15):
        save_day(doc)
    return 0


def scan(doc, syms, info, prev, prm):
    t0 = time.time()
    cutoff = time.time() - I.STEP                       # bars that started more than 5 minutes ago are complete
    trades = doc["trades"]
    busy = {t["symbol"] for t in trades if t["status"] in ("pending", "open")}
    last_exit = {}
    for t in trades:
        if t["status"] == "closed" and t.get("exit_t"):
            last_exit[t["symbol"]] = max(last_exit.get(t["symbol"], 0), t["exit_t"])
    cands, got = [], 0
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for s, sess in zip(syms, ex.map(fetch_intraday, syms)):
            if not sess:
                continue
            d = max(sess)
            if d.isoformat() != doc["date"]:
                continue
            bars = [b for b in sess[d] if b["t"] <= cutoff]
            if len(bars) < 4:
                continue
            got += 1
            for t in trades:
                if t["symbol"] == s and t["status"] in ("pending", "open"):
                    update(t, bars, prm)
                    if t["status"] == "closed":
                        t["exit_t"] = int(time.time())
            if s in busy or time.time() - last_exit.get(s, 0) < prm["cooldown_bars"] * I.STEP:
                continue
            f = I.features(prev.get(s), bars)
            i = len(bars) - 1
            if any(t["symbol"] == s and t["signal_t"] >= bars[i]["t"] for t in trades):
                continue
            for setup, side, strength in I.signals_at(i, bars, f, prm["setups"]):
                cands.append((strength, s, setup, side, bars, i, f))
    cands.sort(key=lambda c: -c[0])
    new = 0
    for strength, s, setup, side, bars, i, f in cands:
        open_now = sum(1 for t in trades if t["status"] in ("pending", "open"))
        if (open_now >= prm["max_open"] or new >= prm["new_per_check"]
                or len([t for t in trades if t["status"] != "skipped"]) >= prm["max_per_day"]):
            break
        if any(t["symbol"] == s and t["status"] in ("pending", "open") for t in trades):
            continue
        tr = new_trade(s, info.get(s, {}), setup, side, strength, bars, i, f, prm, len(trades) + 1)
        trades.append(tr)
        new += 1
        log("NEW %s %s %s at %.2f stop %.2f target %.2f (%s)" % (tr["side"].upper(), s, setup, tr["signal_price"], tr["stop"],
                                                                 tr["target"], tr["why"]))
    doc["totals"] = totals(trades)
    doc["last_check"] = now_ist().strftime("%H:%M")
    doc["stocks_answered"] = got
    log("Checked %d/%d stocks in %.0fs: %d trades today (%d open)" % (got, len(syms), time.time() - t0, len(trades),
                                                                       sum(1 for t in trades if t["status"] in ("pending", "open"))))


def save_day(doc):
    os.makedirs(LIVE_DIR, exist_ok=True)
    with open(os.path.join(LIVE_DIR, doc["date"] + ".json"), "w") as fh:
        json.dump(doc, fh, separators=(",", ":"))
    idx_p = os.path.join(DATA, "live_index.json")
    idx = json.load(open(idx_p)) if os.path.exists(idx_p) else {"days": []}
    idx["days"] = [d for d in idx["days"] if d["date"] != doc["date"]]
    idx["days"].append({"date": doc["date"], "trades": len([t for t in doc["trades"] if t["status"] == "closed"]),
                        "totals": doc.get("totals", {}), "proven": doc.get("proven")})
    idx["days"].sort(key=lambda d: d["date"])
    with open(idx_p, "w") as fh:
        json.dump(idx, fh, separators=(",", ":"))
    log("Saved the day: %s" % doc.get("totals", {}).get("10000"))
