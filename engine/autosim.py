"""The auto-trader: a dummy wallet that takes the tested pick by itself every market day.

It starts with Rs 1,00,000 and puts Rs 10,000 (the amount every year test used) into each Board pick at the
moment the live finder takes it, with the same stop and the 3:15 exit, Groww charges and slippage. Nothing
real is ever bought or sold. A pick rebuilt late (the finder started after 9:52) is not taken: the auto-trader
could not have been there at 9:45.

The ledger lives in autosim.json on the live branch, so it carries over from day to day; a summary is put into
live.json (doc["auto"]) every time it is saved, for the Simulator tab.
"""

import datetime

from . import config

START = 100000
AMOUNT = config.PER_TRADE
FILE = "autosim.json"
STATE = {"ledger": None, "sha": None, "saved": None}


def _new(today):
    return {"start": START, "amount": AMOUNT, "started": today, "trades": [], "skipped": [],
            "about": "Auto-trader: takes the tested Board pick every market day with Rs %d, its stop and the 3:15 exit. "
                     "Dummy money only." % AMOUNT}


def load(L, today):
    if STATE["ledger"] is None:
        got, sha = L.read_file(FILE)
        STATE["ledger"], STATE["sha"] = (got or _new(today)), sha
        STATE["saved"] = repr(STATE["ledger"])
    return STATE["ledger"]


def attach(doc, L):
    """Book closed picks into the ledger, put a summary into doc["auto"], save the ledger if it changed."""
    today = doc.get("date") or L.now_ist().date().isoformat()
    led = load(L, today)
    a = str(AMOUNT)
    done = {x["id"] for x in led["trades"]} | {x["id"] for x in led["skipped"]}
    openp = []
    for t in doc.get("trades") or []:
        if t.get("setup") != "board_pick":
            continue
        if t.get("late"):
            if t["id"] not in done:
                led["skipped"].append({"id": t["id"], "date": today, "symbol": t["symbol"],
                                       "why": "the finder started late, so the 9:45 entry was already gone"})
            continue
        m = (t.get("money") or {}).get(a) or {}
        if t.get("status") == "closed" and t["id"] not in done and m.get("net") is not None:
            led["trades"].append({"id": t["id"], "date": today, "symbol": t["symbol"], "side": t["side"],
                                  "entry": t.get("entry"), "exit": t.get("exit"), "entry_time": t.get("entry_time"),
                                  "exit_time": t.get("exit_time"), "reason": t.get("reason"),
                                  "qty": m.get("qty"), "net": m["net"], "charges": m.get("charges")})
        elif t.get("status") == "open":
            openp.append({"id": t["id"], "symbol": t["symbol"], "side": t["side"], "entry": t.get("entry"), "stop": t.get("stop"),
                          "now": t.get("now"), "qty": m.get("qty") or (t.get("qty") or {}).get(a), "net": m.get("net"),
                          "entry_time": t.get("entry_time")})
    realised = sum(x["net"] for x in led["trades"])
    today_real = sum(x["net"] for x in led["trades"] if x["date"] == today)
    unreal = sum(p["net"] or 0 for p in openp)
    wins = sum(1 for x in led["trades"] if x["net"] > 0)
    doc["auto"] = {"start": led["start"], "started": led["started"], "amount": led["amount"],
                   "balance": round(led["start"] + realised, 2), "value": round(led["start"] + realised + unreal, 2),
                   "today": round(today_real + unreal, 2), "open": openp, "in_use": round(sum((p["entry"] or 0) * (p["qty"] or 0) for p in openp) / 5, 2),
                   "trades": led["trades"][-40:], "skipped": led["skipped"][-10:], "n": len(led["trades"]), "wins": wins}
    if repr(led) != STATE["saved"]:
        try:
            STATE["sha"] = L.write_file(FILE, led, STATE["sha"], "auto-trader " + today)
            STATE["saved"] = repr(led)
        except Exception as e:  # noqa: BLE001
            L.log("Auto-trader ledger not saved: %s" % e)
    return doc["auto"]


def stamp(now=None):
    return (now or datetime.datetime.utcnow()).strftime("%Y-%m-%dT%H:%M:%SZ")
