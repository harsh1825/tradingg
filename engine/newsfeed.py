"""Every market and company headline Tradingg can read for free: NSE's own filings (announcements,
board meetings, results, corporate actions, insider trades) and the business news sites' market feeds,
matched to Nifty 500 companies, tagged, and scored good / bad with plain keyword rules."""

import datetime
import email.utils
import html
import re
import xml.etree.ElementTree as ET

from . import market

NSE = "https://nsearchives.nseindia.com/content/RSS/"
FEEDS = [
    ("NSE announcements", [NSE + "Online_announcements.xml", NSE + "Announcements.xml"], "filing"),
    ("NSE board meetings", [NSE + "Board_Meetings.xml", NSE + "Board_Meeting.xml"], "board"),
    ("NSE financial results", [NSE + "Financial_Results.xml"], "results"),
    ("NSE corporate actions", [NSE + "Corporate_action.xml", NSE + "Corporate_Actions.xml"], "filing"),
    ("NSE insider trading", [NSE + "Insider_Trading.xml"], "filing"),
    ("Economic Times · Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", "news"),
    ("Economic Times · Stocks", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms", "news"),
    ("Economic Times · Economy", "https://economictimes.indiatimes.com/news/economy/rssfeeds/1373380680.cms", "macro"),
    ("Moneycontrol · Latest", "https://www.moneycontrol.com/rss/latestnews.xml", "news"),
    ("Moneycontrol · Markets", "https://www.moneycontrol.com/rss/marketreports.xml", "news"),
    ("Moneycontrol · Business", "https://www.moneycontrol.com/rss/business.xml", "news"),
    ("Mint · Markets", "https://www.livemint.com/rss/markets", "news"),
    ("Mint · Companies", "https://www.livemint.com/rss/companies", "news"),
    ("Business Standard · Markets", "https://www.business-standard.com/rss/markets-106.rss", "news"),
    ("Business Standard · Companies", "https://www.business-standard.com/rss/companies-101.rss", "news"),
    ("BusinessLine · Markets", "https://www.thehindubusinessline.com/markets/feeder/default.rss", "news"),
    ("CNBC-TV18 · Markets", "https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml", "news"),
    ("CNBC · World markets", "https://www.cnbc.com/id/100003114/device/rss/rss.html", "global"),
]

GOOD = [r"\bsurg\w*", r"\bjump\w*", r"\brall(y|ies|ied)\b", r"\bsoar\w*", r"\bzoom\w*", r"\bgain(s|ed)?\b", r"\brecord high\b",
        r"\bupgrad\w*", r"\bbuy rating\b", r"\bbeats?\b", r"\boutperform\w*", r"\bprofit (rises|jumps|up|grows|surges)\b",
        r"\b(bags|wins|secures|bagged|won|secured|gets|bags) (\S+ ){0,4}(order|contract|deal)s?\b", r"\border (win|inflow)\b",
        r"\bapproval\b", r"\bdividend\b", r"\bbonus\b", r"\bbuyback\b", r"\btarget (raised|hiked)\b", r"\braises? target\b",
        r"\bstrong (growth|results|quarter)\b", r"\bexpansion\b", r"\b52-week high\b", r"\bupper circuit\b"]
BAD = [r"\bplung\w*", r"\bfall(s|ing)?\b", r"\bfell\b", r"\bslump\w*", r"\bdrop(s|ped)?\b", r"\btumbl\w*", r"\bcrash\w*",
       r"\bsink\w*", r"\bdowngrad\w*", r"\bsell rating\b", r"\bmiss(es|ed)\b", r"\bunderperform\w*", r"\bloss(es)?\b",
       r"\bprofit (falls|drops|declines|down|slumps)\b", r"\bprobe\b", r"\braid\w*", r"\bpenalt\w*", r"\bfined?\b", r"\bban(s|ned)?\b",
       r"\bresign\w*", r"\bfraud\b", r"\bdefault\w*", r"\bpledg\w*", r"\btarget (cut|lowered)\b", r"\bcuts? target\b",
       r"\bstrike\b", r"\brecall\w*", r"\blawsuit\b", r"\bsebi (order|bars|action)\b", r"\b52-week low\b", r"\blower circuit\b", r"\bweak\b"]
TAGS = [("results", r"\bresults?\b|\bq[1-4]\b|\bquarter\w*\b|\bearnings\b|\bprofit\b|\bfinancial results\b"),
        ("order/deal", r"\border\b|\bcontract\b|\bdeal\b|\bacqui\w*|\bmerger\b|\bstake\b"),
        ("analyst", r"\btarget\b|\brating\b|\bupgrad\w*|\bdowngrad\w*|\bbrokerage\b"),
        ("dividend/bonus", r"\bdividend\b|\bbonus\b|\bsplit\b|\bbuyback\b"),
        ("management", r"\bceo\b|\bmd\b|\bchairman\b|\bresign\w*|\bappoint\w*"),
        ("regulatory", r"\bsebi\b|\brbi\b|\bprobe\b|\bpenalt\w*|\bban\b|\bgovernment\b|\bpolicy\b"),
        ("block deal", r"\bblock deal\b|\bbulk deal\b|\bstake sale\b"),
        ("insider", r"\binsider\b|\bpromoter\b|\bpledge\w*")]
GENERIC = {"india", "indian", "bank", "the", "industries", "limited", "ltd", "company", "corporation", "group", "power",
           "finance", "financial", "services", "life", "general", "national", "new", "energy", "capital", "global", "tata",
           "adani", "bajaj", "hindustan", "state", "steel", "motors", "auto", "infra", "technologies", "pharma", "chemicals",
           "insurance", "housing", "holdings", "international", "enterprises", "systems", "products", "solutions", "and", "of"}


# what the papers call them, when it is not the listed name
NICK = {"RELIANCE": ["Reliance", "RIL"], "LT": ["L&T", "Larsen"], "M&M": ["M&M", "Mahindra & Mahindra"], "SBIN": ["SBI"],
        "HINDUNILVR": ["HUL"], "ETERNAL": ["Zomato"], "BHARTIARTL": ["Airtel"], "MARUTI": ["Maruti"], "ITC": ["ITC"],
        "TCS": ["TCS"], "HDFCBANK": ["HDFC Bank"], "ICICIBANK": ["ICICI Bank"], "KOTAKBANK": ["Kotak Mahindra Bank", "Kotak Bank"],
        "TATAMOTORS": ["Tata Motors"], "TMPV": ["Tata Motors"], "TATASTEEL": ["Tata Steel"], "TATAPOWER": ["Tata Power"],
        "BAJFINANCE": ["Bajaj Finance"], "BAJAJFINSV": ["Bajaj Finserv"], "BAJAJ-AUTO": ["Bajaj Auto"], "ADANIENT": ["Adani Enterprises"],
        "ADANIPORTS": ["Adani Ports"], "ONGC": ["ONGC"], "NTPC": ["NTPC"], "BEL": ["BEL", "Bharat Electronics"], "HAL": ["HAL"],
        "IRCTC": ["IRCTC"], "LICI": ["LIC"], "PAYTM": ["Paytm"], "NYKAA": ["Nykaa"], "POLICYBZR": ["Policybazaar"],
        "SWIGGY": ["Swiggy"], "JIOFIN": ["Jio Financial"], "BPCL": ["BPCL"], "HPCL": ["HPCL"], "IOC": ["IOC", "Indian Oil"],
        "GAIL": ["GAIL"], "SAIL": ["SAIL"], "BHEL": ["BHEL"], "VEDL": ["Vedanta"], "HINDALCO": ["Hindalco"], "WIPRO": ["Wipro"],
        "HCLTECH": ["HCLTech", "HCL Tech"], "TECHM": ["Tech Mahindra"], "SUNPHARMA": ["Sun Pharma"], "DRREDDY": ["Dr Reddy's", "Dr. Reddy's"],
        "INDIGO": ["IndiGo"], "DMART": ["DMart"], "IDEA": ["Vodafone Idea", "Vi"], "PNB": ["PNB"], "BANKBARODA": ["Bank of Baroda"],
        "IRFC": ["IRFC"], "RVNL": ["RVNL"], "MAZDOCK": ["Mazagon Dock"], "COCHINSHIP": ["Cochin Shipyard"], "RELINFRA": ["Reliance Infra"], "RPOWER": ["Reliance Power"]}


NOT_AFTER = {"Reliance": r"\s+(Infra\w*|Power|Capital|Communications|Home|Nippon|General)", "LIC": r"\s+Housing",
             "Kotak": r"\s+Securities", "Bajaj": r"\s+(Auto|Finserv|Housing|Electricals|Consumer|Hindusthan)",
             "SBI": r"[\s-]+(Cap\w*|Mutual|MF|Funds?|Life|Card\w*|General|Securities|Pension|DFHI|Global)"}
# a company name that sits inside a longer, different name ("Reserve Bank of India" is not Bank of India)
NOT_BEFORE = {"BANKINDIA": r"(?<!Reserve\s)(?<!State\s)(?<!Union\s)(?<!Central\s)(?<!Import\s)(?<!Development\s)"}
# phrases removed before matching: fund and index names that carry a company's name
SCRUB = re.compile(r"(?i)\bCRISIL[\s-]+(Liquid|Index|IBX|Composite|Short|Dynamic|Medium|Gilt|Hybrid|Corporate|Money|Overnight|\d)[\w\s-]*|"
                   r"\b(Reserve Bank of India)\b")
# routine fund notices on the NSE feed (new ETFs, NAVs, index funds): not news about a listed company
FUND_NOTICE = re.compile(r"(?i)\b(ETF|Mutual Fund|MF|Fund of Funds?|Index Fund|NFO|FoF|Liquid Fund|Overnight Fund)\b")


def clean_name(name):
    n = re.sub(r"\b(limited|ltd\.?|\(india\)|india ltd)\b", "", name, flags=re.I)
    return re.sub(r"\s+", " ", n.replace(".", " ")).strip()


def aliases(rows):
    """[(regex, symbol)] for matching headlines to stocks: the full company name, and the NSE symbol."""
    out = []
    first = {}
    for r in rows:
        w = clean_name(r.get("name", "")).split()
        if w:
            first[w[0].lower()] = first.get(w[0].lower(), 0) + 1
    for r in rows:
        sym = r["symbol"][:-3]
        nm = clean_name(r.get("name", ""))
        pats = []
        if len(nm) >= 4:
            pats.append(NOT_BEFORE.get(sym, "") + "(?i:" + r"\b" + re.escape(nm).replace(r"\ ", r"\s+") + r"\b)")
            words = nm.split()
            w0 = words[0].lower() if words else ""
            if len(words) >= 2 and w0 not in GENERIC and len(w0) >= 5 and first.get(w0) == 1:
                pats.append("(?i:" + r"\b" + re.escape(words[0]) + r"(?=\W+(shares?|stock|q[1-4]|results?|profit|net profit|order|board)\b))")
        if len(sym) >= 4 and sym.isalpha():
            pats.append(r"(?<![A-Za-z])" + re.escape(sym) + r"(?![A-Za-z])")
        for nick in NICK.get(sym, []):
            if nick == "Vi":
                continue
            pats.append(r"(?<![A-Za-z&])" + re.escape(nick) + r"(?![A-Za-z&])"
                        + ("(?!%s)" % NOT_AFTER[nick] if nick in NOT_AFTER else ""))
        if pats:
            out.append((re.compile("|".join(pats)), r["symbol"]))
    return out


def parse_time(s):
    try:
        t = email.utils.parsedate_to_datetime(s)
        if t.tzinfo:
            t = t.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return t
    except Exception:  # noqa: BLE001
        for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y"):
            try:
                return datetime.datetime.strptime(s.strip(), fmt) - datetime.timedelta(hours=5, minutes=30)
            except Exception:  # noqa: BLE001
                pass
    return None


def text_of(el, tag):
    x = el.find(tag)
    return html.unescape(re.sub(r"<[^>]+>", " ", (x.text or ""))).strip() if x is not None else ""


def score(text):
    t = text.lower()
    g = sum(1 for rx in GOOD if re.search(rx, t))
    b = sum(1 for rx in BAD if re.search(rx, t))
    return (1 if g > b else -1 if b > g else 0), [k for k, rx in TAGS if re.search(rx, t)]


def collect(rows, hours=36, log=print):
    """All feed items from the last `hours`, matched to stocks. Returns (items, feed status)."""
    al = aliases(rows)
    now = datetime.datetime.utcnow()
    items, status = [], []
    for name, urls, kind in FEEDS:
        try:
            root, err = None, None
            for url in ([urls] if isinstance(urls, str) else urls):
                try:
                    data = market.http_get(url, timeout=20, headers={"Referer": "https://www.nseindia.com/"} if "nseindia" in url else None)
                    root = ET.fromstring(data.strip())
                    break
                except Exception as e:  # noqa: BLE001
                    err = e
            if root is None:
                raise err
            got = 0
            for it in root.iter("item"):
                title = text_of(it, "title")
                desc = text_of(it, "description")
                when = parse_time(text_of(it, "pubDate"))
                if when and (now - when).total_seconds() > hours * 3600:
                    continue
                if kind == "filing" and FUND_NOTICE.search(title):
                    continue
                hay = SCRUB.sub(lambda m: "RBI" if m.group(2) else " ", title + " " + desc)
                stocks = sorted({sym for rx, sym in al if rx.search(hay)})
                sent, tags = score(hay)
                if kind in ("board", "results") and "results" not in tags:
                    tags.insert(0, "results")
                items.append({"title": title, "summary": desc[:300], "link": text_of(it, "link"), "source": name,
                              "kind": kind, "time": when.isoformat() + "Z" if when else None, "stocks": stocks,
                              "sentiment": sent if kind not in ("board", "results", "filing") else 0, "tags": tags})
                got += 1
            status.append({"feed": name, "ok": True, "items": got})
        except Exception as e:  # noqa: BLE001 - a dead feed must not stop the run
            status.append({"feed": name, "ok": False, "error": str(e)[:120]})
    log("News: %d items from %d of %d feeds" % (len(items), sum(s["ok"] for s in status), len(FEEDS)))
    for s in status:
        if not s["ok"]:
            log("  feed failed: %s (%s)" % (s["feed"], s["error"]))
    seen, out = set(), []
    for it in sorted(items, key=lambda x: x["time"] or "", reverse=True):
        k = re.sub(r"\W+", " ", it["title"].lower()).strip()[:90]
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
    return out, status


DATE = re.compile(r"(\d{1,2})[-\s]([A-Za-z]{3})[-\s](\d{4})")


def results_on(items, day):
    """Symbols whose board meets on `day` for financial results (from NSE's board-meeting feed)."""
    out = set()
    for it in items:
        if it["kind"] != "board" or not it["stocks"]:
            continue
        hay = it["title"] + " " + it["summary"]
        if not re.search(r"financial results|results", hay, re.I):
            continue
        for d, m, y in DATE.findall(hay):
            try:
                if datetime.datetime.strptime("%s-%s-%s" % (d, m.title(), y), "%d-%b-%Y").date() == day:
                    out.update(it["stocks"])
            except ValueError:
                pass
    return out


def for_stock(items, sym):
    mine = [it for it in items if sym in it["stocks"]]
    return mine, sum(it["sentiment"] for it in mine)


def short(it):
    """The fields the app shows for one item."""
    t = it.get("time")
    when = None
    if t:
        ist = datetime.datetime.fromisoformat(t[:-1]) + datetime.timedelta(hours=5, minutes=30)
        when = ist.strftime("%d %b %H:%M")
    return {"title": it["title"], "link": it["link"], "source": it["source"], "time": when, "tags": it["tags"],
            "sentiment": it["sentiment"], "stocks": [s[:-3] for s in it["stocks"]], "kind": it["kind"]}


def market_doc(items, status, day):
    """data/news.json: the market-wide feed for the app's News tab."""
    company = [it for it in items if it["stocks"]]
    macro = [it for it in items if not it["stocks"] and it["kind"] in ("news", "macro", "global")]
    return {"for": day.isoformat(), "fetched_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "feeds": status, "counts": {"items": len(items), "company": len(company)},
            "results_today": [], "company": [short(x) for x in company[:120]], "market": [short(x) for x in macro[:60]]}
