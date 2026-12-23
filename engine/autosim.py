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
            "about": "Auto-trader: takes every trade of the skills' strategies with Rs %d each. Dummy money only." % AMOUNT}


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
    wl = (doc.get("league") or {}).get("wallet") or []
    for x in wl:                                    # the skills' strategies 3, 4 and 5 (engine/league.py)
        if x["date"] != today:
            continue
        if not x["open"] and x["id"] not in done and x.get("net") is not None:
            led["trades"].append({"id": x["id"], "date": today, "symbol": x["symbol"], "side": x["side"], "entry": x["entry"],
                                  "exit": x["exit"], "entry_time": x["entry_time"], "exit_time": x["exit_time"], "reason": x["reason"],
                                  "qty": x["qty"], "net": x["net"], "charges": x["charges"], "by": x["lanes"]})
        elif x["open"]:
            openp.append({"id": x["id"], "symbol": x["symbol"], "side": x["side"], "entry": x["entry"], "stop": x["stop"],
                          "target": x.get("target"), "qty": x["qty"], "net": None, "entry_time": x["entry_time"], "by": x["lanes"]})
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
