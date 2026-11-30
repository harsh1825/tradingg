"""Fetching: the Nifty 500 list, Yahoo charts, Yahoo headlines. Standard library only."""

import concurrent.futures
import csv
import gzip
import http.cookiejar
import io
import json
import os
import threading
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

# One cookie jar for the whole run: Yahoo answers some servers only after its cookie + crumb handshake.
JAR = http.cookiejar.CookieJar()
OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(JAR))
CRUMB = {"value": None, "tried": False}
LOCK = threading.Lock()
ERRORS = []


def http_get(url, timeout=25, headers=None):
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with OPENER.open(req, timeout=timeout) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data


def crumb(log=print):
    """Yahoo's cookie + crumb, fetched once (fc.yahoo.com sets the cookie, getcrumb returns the crumb)."""
    with LOCK:
        if CRUMB["tried"]:
            return CRUMB["value"]
        CRUMB["tried"] = True
        for url in ("https://fc.yahoo.com", "https://finance.yahoo.com/"):
            try:
                http_get(url, timeout=15, headers={"Accept": "text/html"})
            except urllib.error.HTTPError:
                pass                     # fc.yahoo.com answers 404 but still sets the cookie
            except Exception as e:  # noqa: BLE001
                log("Yahoo cookie from %s failed: %s" % (url, e))
        for host in HOSTS:
            try:
                c = http_get("https://%s/v1/test/getcrumb" % host, timeout=15).decode("utf-8").strip()
                if c and "<" not in c and len(c) < 40:
                    CRUMB["value"] = c
                    log("Yahoo crumb ok")
                    return c
            except Exception as e:  # noqa: BLE001
                log("Yahoo crumb from %s failed: %s" % (host, e))
        return None


# ---------------------------------------------------------------- universe

def parse_universe(text):
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        sym = (r.get("Symbol") or "").strip()
        if sym:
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

def chart_url(sym, rng, interval, host, with_crumb=None):
    u = "https://%s/v8/finance/chart/%s?range=%s&interval=%s&includePrePost=false" % (
        host, urllib.parse.quote(sym, safe=".-^"), rng, interval)
    return u + ("&crumb=" + urllib.parse.quote(with_crumb) if with_crumb else "")


def fetch_chart(sym, rng="5d", interval="5m", tries=3, timeout=20):
    """Chart JSON text, or None. query2 then query1; on 401/403/429 switches to Yahoo's cookie + crumb."""
    last = None
    for attempt in range(tries):
        host = HOSTS[attempt % 2]
        c = CRUMB["value"]
        try:
            text = http_get(chart_url(sym, rng, interval, host, c), timeout=timeout).decode("utf-8")
            doc = json.loads(text)
            if (doc.get("chart") or {}).get("result"):
                return text
            last = "no data: %s" % ((doc.get("chart") or {}).get("error") or "")[:120]
            if (doc.get("chart") or {}).get("error"):
                break
        except urllib.error.HTTPError as e:
            last = "HTTP %d" % e.code
            if e.code == 404:
                break
            if e.code in (401, 403, 429) and not CRUMB["tried"]:
                crumb()
                continue
            time.sleep(1.5 * (attempt + 1))
        except Exception as e:  # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
            time.sleep(1.0)
    with LOCK:
        ERRORS.append((sym, last))
    return None


def fetch_many(symbols, rng, interval, workers=6, pause=0.05, log=print):
    """{sym: text} for the symbols Yahoo answered. Stops early when Yahoo refuses everything."""
    out, failed = {}, []
    t0 = time.time()

    def one(sym):
        time.sleep(pause)
        return sym, fetch_chart(sym, rng, interval)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (sym, text) in enumerate(ex.map(one, symbols), 1):
            if text:
                out[sym] = text
            else:
                failed.append(sym)
            if i == 20 and not out:
                for s, err in ERRORS[:5]:
                    log("  Yahoo failed for %s: %s" % (s, err))
                ex.shutdown(wait=False, cancel_futures=True)
                raise SystemExit("Yahoo refused the first 20 charts; stopping (see the errors above)")
            if i % 50 == 0 or i == len(symbols):
                log("  %d/%d charts (%s %s), %d failed, %.0fs" % (i, len(symbols), rng, interval, len(failed),
                                                                    time.time() - t0))
    for s, err in ERRORS[:5]:
        log("  example failure %s: %s" % (s, err))
    del ERRORS[:]
    return out, failed


# ---------------------------------------------------------------- headlines

def headlines(sym):
    url = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=IN&lang=en-IN" % urllib.parse.quote(sym, safe=".-")
    try:
        return http_get(url, timeout=15)
    except Exception:  # noqa: BLE001
        return None
