"""Fetching: the Nifty 500 list, Yahoo charts, Yahoo headlines. Standard library only."""

import concurrent.futures
import csv
import gzip
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
HOSTS = ("query2.finance.yahoo.com", "query1.finance.yahoo.com")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNIVERSE_FILE = os.path.join(ROOT, "data", "universe.csv")


def http_get(url, timeout=25, headers=None):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data


# ---------------------------------------------------------------- universe

def parse_universe(text):
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        sym = (r.get("Symbol") or "").strip()
        if sym and (r.get("Series") or "EQ").strip() == "EQ":
            rows.append({"symbol": sym + ".NS", "name": (r.get("Company Name") or "").strip(),
                         "industry": (r.get("Industry") or "").strip()})
    return rows


def universe(log=print):
    """The Nifty 500 from NSE, saved as data/universe.csv; the saved copy when NSE does not answer."""
    for url in config.UNIVERSE_URLS:
        try:
            text = http_get(url, headers={"Referer": "https://www.nseindia.com/"}).decode("utf-8", "replace")
            rows = parse_universe(text)
            if len(rows) >= 400:
                os.makedirs(os.path.dirname(UNIVERSE_FILE), exist_ok=True)
                with open(UNIVERSE_FILE, "w", encoding="utf-8") as fh:
                    fh.write(text)
                log("Universe: %d stocks from %s" % (len(rows), url))
                return rows, url
        except Exception as e:  # noqa: BLE001 - any failure falls through to the next source
            log("Universe: %s failed (%s)" % (url, e))
    if os.path.exists(UNIVERSE_FILE):
        with open(UNIVERSE_FILE, encoding="utf-8") as fh:
            rows = parse_universe(fh.read())
        log("Universe: %d stocks from the saved copy" % len(rows))
        return rows, "saved copy"
    raise SystemExit("No Nifty 500 list: NSE did not answer and there is no saved copy yet")


# ---------------------------------------------------------------- Yahoo charts

def chart_url(sym, rng, interval, host):
    return "https://%s/v8/finance/chart/%s?range=%s&interval=%s&includePrePost=false" % (
        host, urllib.parse.quote(sym, safe=".-^"), rng, interval)


def fetch_chart(sym, rng="5d", interval="5m", tries=4):
    """Chart JSON text, or None. query2 then query1; backs off on 429 and 5xx."""
    last = None
    for attempt in range(tries):
        host = HOSTS[attempt % 2]
        try:
            text = http_get(chart_url(sym, rng, interval, host)).decode("utf-8")
            doc = json.loads(text)
            if (doc.get("chart") or {}).get("result"):
                return text
            last = "no data"
            if (doc.get("chart") or {}).get("error"):
                return None          # unknown symbol: do not retry
        except urllib.error.HTTPError as e:
            last = "HTTP %d" % e.code
            if e.code == 404:
                return None
            time.sleep(2.0 * (attempt + 1) if e.code in (429, 500, 502, 503, 504) else 0.5)
        except Exception as e:  # noqa: BLE001
            last = str(e)
            time.sleep(1.0)
    return None


def fetch_many(symbols, rng, interval, workers=4, pause=0.15, log=print):
    """{sym: text} for the symbols Yahoo answered."""
    out, failed = {}, []

    def one(sym):
        time.sleep(pause)
        return sym, fetch_chart(sym, rng, interval)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (sym, text) in enumerate(ex.map(one, symbols), 1):
            if text:
                out[sym] = text
            else:
                failed.append(sym)
            if i % 100 == 0:
                log("  %d/%d charts (%s %s)" % (i, len(symbols), rng, interval))
    return out, failed


def save_cache(path, charts):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump(charts, fh)


def load_cache(path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- headlines

def headlines(sym):
    url = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=IN&lang=en-IN" % urllib.parse.quote(sym, safe=".-")
    try:
        return http_get(url, timeout=15)
    except Exception:  # noqa: BLE001
        return None
