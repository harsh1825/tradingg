"""Check the Edge system on real data: the pre-market plan, then the last session replayed at a few clock times."""

import datetime
import time

from . import config, edge, live, market
from . import edge_scan as E
from . import day as D

IST = E.IST


class FakeL:
    files = {}

    @staticmethod
    def log(m):
        print(m, flush=True)

    @staticmethod
    def read_file(n):
        return FakeL.files.get(n), None

    @staticmethod
    def write_file(n, o, sha, msg):
        FakeL.files[n] = o
        return "x"


def run(a):
    rows, _ = market.universe(print)
    from . import livetest
    syms = [s for s in livetest.liquid(config.LIVE_STOCKS, print) if s in market.ISIN]
    cache = market.load_cache()
    nd = E.daily(E.IDX["NIFTY"])
    last_day = datetime.date.fromisoformat(nd[-1]["d"])
    print("last session", last_day, "stocks", len(syms))
    sip = live.sip_stats(syms, cache, last_day)
    edge.setup(FakeL, last_day + datetime.timedelta(days=1), syms)   # completed sessions up to the last one
    while edge.ST["loading"]:
        time.sleep(3)
    print("stock dailies", len(edge.ST["stock"]))
    real_minutes = E.minutes
    sess5 = {}
    for s in syms:
        try:
            sess5[s] = D.sessions_of(cache[s], s)[1].get(last_day, [])
        except Exception:  # noqa: BLE001
            sess5[s] = []
    print("5-min sessions with data:", sum(1 for v in sess5.values() if v))
    t915 = int(datetime.datetime.combine(last_day, datetime.time(9, 15), IST).timestamp())
    for hm in ("09:50", "10:30", "11:15", "13:00"):
        hh, mm = map(int, hm.split(":"))
        now_ist = datetime.datetime.combine(last_day, datetime.time(hh, mm), IST)
        cut = now_ist.strftime("%H:%M")

        def fake_minutes(key, day=None, _cut=cut):
            bars = real_minutes(key, last_day.isoformat())
            return [b for b in bars if b["t"] < _cut]
        E.minutes = fake_minutes
        edge.ST["chain"], edge.ST["chain_t"] = {}, {}
        v = edge.index_view("NIFTY", last_day, True)
        ctx = {"nifty_bias": v["bias"]["score"], "nifty_chain": v["bias"]["components"].get("chain", 0), "breadth_up": None,
               "vix_shock": False, "nifty_day_pct": 100 * (v["intraday"]["last"] / v["intraday"]["open"] - 1)}
        ic = edge.index_candidate(v, ctx, now_ist, last_day)
        ts = int(now_ist.timestamp())
        elapsed = (ts - t915) / (375 * 60)
        led = {"trades": [], "open": []}
        sc = []
        up = dn = 0
        for side in ("long", "short"):
            pool = sorted(edge.ST["stock"].items(), key=lambda kv: -E.daily_side_score(kv[1], side))[:40]
            for s, sd in pool:
                b5 = [b for b in sess5.get(s) or [] if b["t"] + 300 <= ts]
                if not b5:
                    continue
                Lv = edge.stock_live(b5, b5[-1]["c"], sd, ctx["nifty_day_pct"], elapsed, t915)
                c = edge.stock_candidate(s, side, sd, Lv, ctx, sip, set(), led, last_day.isoformat(), t915, ts)
                if c.get("score") is not None:
                    sc.append(c)
        sc.sort(key=lambda c: (not c["gates"], c["score"]), reverse=True)
        print("\n=== %s replay at %s | Nifty %.1f bias %+.0f | chain %s" % (last_day, hm, v["spot"], v["bias"]["score"],
              "yes" if v["chain"] else "no (past chains are not available)"))
        print("NIFTY option:", {k: ic.get(k) for k in ("side", "score", "trigger", "trigger_txt", "entry", "stop", "t2", "chain_checks", "gates", "points")})
        for c in sc[:6]:
            print("  %-12s %-4s score %3s trig %-5s gates %s | %s" % (c["symbol"], c["side"], c["score"], c["trigger"], c["gates"][:2], c["points"]))
        print("  candidates scored:", len(sc), "passing all gates:", sum(1 for c in sc if not c["gates"]),
              "TRADE-ready (>=70, trigger, no gates):", [c["symbol"] for c in sc if not c["gates"] and c["trigger"] and c["score"] >= 70])
    E.minutes = real_minutes
    # the pre-market path exactly as Monday 8:50 will run it
    edge.ST["day"] = None
    doc = {}
    edge.ST["last_min"] = 0
    today = datetime.datetime.now(IST).date()
    edge.setup(FakeL, today, syms)
    while edge.ST["loading"]:
        time.sleep(3)
    edge.ST["day"] = today.isoformat()
    edge.ST["last_min"] = 0
    time.sleep(5)
    ok = edge.step(doc, FakeL, {}, {}, sip, set(), today, syms)
    print("\npre-market step ok:", ok)
    print({k: doc.get("edge", {}).get(k) for k in ("time", "phase", "data", "verdict", "watch", "market")})
