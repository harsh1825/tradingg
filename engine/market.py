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
ISIN = {}                      # "RELIANCE.NS" -> "INE002A01018", filled by universe()
INDEX_KEYS = {"^NSEI": "NSE_INDEX|Nifty 50", "^INDIAVIX": "NSE_INDEX|India VIX"}
UPSTOX = "https://api.upstox.com/v3/historical-candle"
PACE = {"next": 0.0, "gap": 0.17}   # Upstox: 500 a minute and 2,000 per 30 minutes; backfill slows to ~1 a second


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
                         "industry": (r.get("Industry") or "").strip(), "isin": (r.get("ISIN Code") or "").strip()})
            ISIN[sym + ".NS"] = (r.get("ISIN Code") or "").strip()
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


def _pace():
    with LOCK:
        now = time.time()
        wait = PACE["next"] - now
        PACE["next"] = max(now, PACE["next"]) + PACE["gap"]
    if wait > 0:
        time.sleep(wait)


def _upstox_get(path, tries=6):
    last = None
    for attempt in range(tries):
        _pace()
        try:
            doc = json.loads(http_get(UPSTOX + path, headers={"Accept": "application/json"}).decode("utf-8"))
            if doc.get("status") == "success":
                return (doc.get("data") or {}).get("candles") or [], None
            last = str(doc.get("errors") or doc)[:160]
            break
        except urllib.error.HTTPError as e:
            last = "HTTP %d" % e.code
            if e.code == 429:                 # everyone waits: the limit is per 30 minutes
                with LOCK:
                    PACE["next"] = max(PACE["next"], time.time() + 30)
                continue
            if e.code in (500, 502, 503, 504):
                time.sleep(4.0 * (attempt + 1))
                continue
            try:
                last += " " + e.read().decode("utf-8", "replace")[:160]
            except Exception:  # noqa: BLE001
                pass
            break
        except Exception as e:  # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
            time.sleep(1.0)
    return None, last


def _ts(stamp):
    import datetime as _d
    return int(_d.datetime.fromisoformat(stamp).timestamp())


def to_chart(sym, candles, granularity):
    rows = sorted({_ts(c[0]): c for c in candles}.items())
    step = 300 if granularity == "5m" else 0
    doc = {"chart": {"result": [{
        "meta": {"symbol": sym, "dataGranularity": granularity, "source": "upstox",
                 "regularMarketTime": (rows[-1][0] + step) if rows else None},
        "timestamp": [t for t, _ in rows],
        "indicators": {"quote": [{"open": [c[1] for _, c in rows], "high": [c[2] for _, c in rows],
                                  "low": [c[3] for _, c in rows], "close": [c[4] for _, c in rows],
                                  "volume": [c[5] for _, c in rows]}]}}], "error": None}}
    return json.dumps(doc, separators=(",", ":"))


def fetch_upstox(sym, rng, interval):
    """5-minute or daily candles from Upstox's public candle API (no login), as Yahoo-shaped chart text."""
    import datetime as _d
    key = INDEX_KEYS.get(sym) or ("NSE_EQ|" + ISIN[sym] if ISIN.get(sym) else None)
    if not key:
        return None, "no ISIN for %s" % sym
    k = urllib.parse.quote(key, safe="")
    today = (_d.datetime.utcnow() + _d.timedelta(hours=5, minutes=30)).date()
    days = int(rng.rstrip("dmo")) * (30 if rng.endswith("mo") else 1)
    candles, err = [], None
    if interval == "1d":
        got, err = _upstox_get("/%s/days/1/%s/%s" % (k, today, today - _d.timedelta(days=days + 5)))
        if got is None:
            return None, err
        return to_chart(sym, got, "1d"), None
    span_end = today
    start = today - _d.timedelta(days=days + 4)
    while span_end > start:                       # 1-15 minute candles: at most one month a request
        span_start = max(start, span_end - _d.timedelta(days=28))
        got, err = _upstox_get("/%s/minutes/5/%s/%s" % (k, span_end, span_start))
        if got is None:
            return None, err
        candles += got
        span_end = span_start - _d.timedelta(days=1)
    got, err2 = _upstox_get("/intraday/%s/minutes/5" % k)
    if got:
        candles += got
    if not candles:
        return None, err or err2 or "no candles"
    return to_chart(sym, candles, "5m"), None


def fetch_any(sym, rng, interval):
    text, err = fetch_upstox(sym, rng, interval)
    if text:
        return text
    text = fetch_chart(sym, rng, interval, tries=1)       # Yahoo as a backup (it refuses most cloud servers)
    if not text:
        with LOCK:
            ERRORS.append((sym, "upstox: %s" % err))
    return text


def fetch_many(symbols, rng, interval, workers=4, pause=0.0, log=print):
    """{sym: text} for the symbols Yahoo answered. Stops early when Yahoo refuses everything."""
    out, failed = {}, []
    t0 = time.time()

    def one(sym):
        time.sleep(pause)
        return sym, fetch_any(sym, rng, interval)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (sym, text) in enumerate(ex.map(one, symbols), 1):
            if text:
                out[sym] = text
            else:
                failed.append(sym)
            if i == 20 and not out:
                for s, err in ERRORS[:5]:
                    log("  failed %s: %s" % (s, err))
                ex.shutdown(wait=False, cancel_futures=True)
                raise SystemExit("No data source answered the first 20 charts; stopping (see the errors above)")
            if i % 50 == 0 or i == len(symbols):
                log("  %d/%d charts (%s %s), %d failed, %.0fs" % (i, len(symbols), rng, interval, len(failed),
                                                                    time.time() - t0))
    for s, err in ERRORS[:5]:
        log("  example failure %s: %s" % (s, err))
    del ERRORS[:]
    return out, failed


# ---------------------------------------------------------------- cache between runs

CACHE_FILE = os.path.join(ROOT, ".cache", "charts.json.gz")


def merge(old_text, new_text, keep_days=100):
    """Two Yahoo-shaped 5-minute charts -> one, newest bars winning, trimmed to keep_days."""
    import datetime as _d
    rows, sym = {}, None
    for text in (old_text, new_text):
        if not text:
            continue
        r = json.loads(text)["chart"]["result"][0]
        sym = sym or (r.get("meta") or {}).get("symbol")
        q = r["indicators"]["quote"][0]
        for i, ts in enumerate(r.get("timestamp") or []):
            rows[ts] = [q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i], 0]
    if not rows:
        return None
    cut = max(rows) - keep_days * 86400
    ist_tz = _d.timezone(_d.timedelta(hours=5, minutes=30))
    cand = [[_d.datetime.fromtimestamp(k, ist_tz).isoformat()] + v for k, v in rows.items() if k >= cut]
    return to_chart(sym, cand, "5m")


def load_cache():
    try:
        with gzip.open(CACHE_FILE, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_cache(charts):
    os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
    with gzip.open(CACHE_FILE, "wt", encoding="utf-8") as fh:
        json.dump(charts, fh)


# ---------------------------------------------------------------- headlines

def headlines(sym, name=""):
    """Google News RSS for the company (same RSS shape the skill's news tool reads)."""
    q = '"%s" OR "%s share" when:2d' % (name or sym[:-3], sym[:-3]) if sym.endswith(".NS") else sym
    url = "https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en" % urllib.parse.quote(q)
    try:
        return http_get(url, timeout=15)
    except Exception:  # noqa: BLE001
        return None
