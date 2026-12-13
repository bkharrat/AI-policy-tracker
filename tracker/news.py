"""Collect news about AI legislation and link each article to the bills it names.

Runs nightly. Costs nothing: Bing News and GDELT searches need no key, outlet RSS feeds are public,
and no AI is called. We keep only what a reader needs to find the article: headline, outlet, date, link.
Article text is read to check which bills an article names and is never stored.

How an article gets in:
  1. A news search for each bill that moved recently ("SB 53" near "California"), and a few general
     searches for AI legislation, on Bing News (its RSS results) and GDELT; plus the RSS feeds of
     outlets that cover state AI policy (FEEDS). GDELT often turns away GitHub's shared runners, so
     either search can drop out for a night without stopping the other.
  2. Each candidate is opened once and its text checked with tracker.news_match: a bill is linked
     only when its number and its state (or Congress) appear close together, in that bill's session.
  3. An article that names no bill is kept only if its headline is about AI policy (an AI term and
     a lawmaking term), it is in English from a US outlet, and its site is not on the BLOCKED list.
  4. Copies of one article (same canonical link, or the same headline on several sites, as with wire
     stories) are folded into one. Articles about the same bill, or with near-identical headlines,
     within a few days are grouped into one story.

Output: data/news.json (newest first, a rolling year). State: data/state/news.json (what was searched
when, and every article already checked, so nothing is opened twice).

Usage: python -m tracker.news [--max-bills 150] [--no-fetch]
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from .news_match import STATE_NAMES, SPELLED, Matcher, split_identifier
from .quota import OverBudget, Quota

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills"
OUT = ROOT / "data" / "news.json"
STATE = ROOT / "data" / "state" / "news.json"
GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
UA = "AIPolicyTrackerBot/1.0 (+https://trackaipolicy.com/about/; nonpartisan open-source tracker)"
KEEP_DAYS = 365
GDELT_PAUSE = 5.5  # GDELT asks for no more than one request every 5 seconds
GDELT_BACKOFF = (15, 45, 90)  # seconds to wait after each "slow down" before trying again
BING = "https://www.bing.com/news/search"
FOREIGN_TLDS = {"uk", "in", "au", "ca", "ie", "nz", "eu", "sg", "za", "ph", "pk", "ng", "ke", "my", "de", "fr",
                "jp", "kr", "cn", "hk", "ae", "il", "br", "mx", "es", "it", "nl", "se", "ch"}
BING_PAUSE = 3.0
BING_GENERAL = [
    '"artificial intelligence" bill legislature',
    '"AI" bill "signed into law"',
    'state lawmakers "artificial intelligence" bill',
    'Congress "artificial intelligence" bill preemption',
]

# Outlet RSS feeds that regularly cover state and federal AI policy. Items are filtered like any other
# article (they must name a bill, or have an AI-policy headline).
FEEDS = {
    "Stateline": "https://stateline.org/feed/",
    "Route Fifty": "https://www.route-fifty.com/rss/all/",
    "StateScoop": "https://statescoop.com/feed/",
    "Tech Policy Press": "https://www.techpolicy.press/rss/",
    "Transparency Coalition": "https://www.transparencycoalition.ai/news?format=rss",
}
# Press-release wires, marketing and content farms: never shown on their own.
BLOCKED = {
    "prnewswire.com", "businesswire.com", "globenewswire.com", "einpresswire.com", "accesswire.com",
    "newswire.com", "openpr.com", "issuewire.com", "medium.com", "substack.com", "linkedin.com",
    "msn.com", "yahoo.com", "flipboard.com", "newsbreak.com", "ground.news", "biztoc.com",
    # Law-firm client alerts, republished: marketing, however useful.
    "jdsupra.com", "natlawreview.com", "lexology.com",
}
# Sites that ask readers to subscribe; their articles are marked so readers know before they click.
PAYWALLED = {"nytimes.com", "washingtonpost.com", "wsj.com", "bloomberg.com", "bgov.com", "bloomberglaw.com",
             "politico.com", "latimes.com", "theinformation.com", "ft.com", "law360.com", "statesman.com", "timesunion.com"}
OUTLETS = {
    "nytimes.com": "The New York Times", "washingtonpost.com": "The Washington Post", "wsj.com": "The Wall Street Journal",
    "apnews.com": "AP", "reuters.com": "Reuters", "politico.com": "Politico", "axios.com": "Axios",
    "bloomberg.com": "Bloomberg", "latimes.com": "Los Angeles Times", "calmatters.org": "CalMatters",
    "stateline.org": "Stateline", "route-fifty.com": "Route Fifty", "statescoop.com": "StateScoop",
    "techpolicy.press": "Tech Policy Press", "theverge.com": "The Verge", "wired.com": "Wired",
    "techcrunch.com": "TechCrunch", "arstechnica.com": "Ars Technica", "npr.org": "NPR", "cnn.com": "CNN",
    "nbcnews.com": "NBC News", "cbsnews.com": "CBS News", "abcnews.go.com": "ABC News", "foxnews.com": "Fox News",
    "thehill.com": "The Hill", "rollcall.com": "Roll Call", "statesman.com": "Austin American-Statesman",
    "texastribune.org": "The Texas Tribune", "coloradosun.com": "The Colorado Sun", "nj.com": "NJ.com",
    "timesunion.com": "Times Union", "cityandstateny.com": "City & State", "iapp.org": "IAPP",
    "transparencycoalition.ai": "Transparency Coalition", "pluribusnews.com": "Pluribus News",
    "govtech.com": "Government Technology", "fedscoop.com": "FedScoop", "nextgov.com": "Nextgov",
    "bgov.com": "Bloomberg Government", "bloomberglaw.com": "Bloomberg Law", "ncsl.org": "NCSL",
    "justthenews.com": "Just the News", "wamc.org": "WAMC", "wcax.com": "WCAX", "fingerlakes1.com": "FingerLakes1.com",
}
AI_WORDS = re.compile(r"\b(AI|A\.I\.|artificial intelligence|chatbots?|deepfakes?|algorithm(?:ic|s)?|machine learning|"
                      r"generative|facial recognition|automated decision)", re.I)
LAW_WORDS = re.compile(r"\b(bills?|laws?|legislat\w*|lawmakers?|senators?|assembly\w*|congress\w*|governor|gov\.|"
                       r"veto\w*|signs?|signed|bans?|banned|banning|regulat\w*|statutes?|ballot|preempt\w*|moratorium|ordinance)\b", re.I)
NAMED_ACT = re.compile(r"\bAct\b")  # "the RAISE Act", but not "act on AI"
GENERAL_QUERIES = [
    '("artificial intelligence" OR chatbot OR deepfake) (legislature OR lawmakers OR "state bill") sourcecountry:US sourcelang:english',
    '("artificial intelligence" OR "AI") ("signed into law" OR veto OR "signs bill") sourcecountry:US sourcelang:english',
    '("artificial intelligence") (Congress OR "Senate bill" OR "House bill") preemption sourcecountry:US sourcelang:english',
]


# ---------------------------------------------------------------- links, outlets, text

def canonical(url: str) -> str:
    """One spelling per article: https, no www, no tracking parameters, no fragment, no AMP suffix."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.").removeprefix("amp.")
    path = re.sub(r"/(amp/?)$", "/", parts.path).rstrip("/") or "/"
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(("utm_", "fbclid", "gclid", "cmp", "ref", "mc_"))])
    return urlunsplit(("https", host, path, query, ""))


def domain(url: str) -> str:
    host = urlsplit(url).netloc.lower().removeprefix("www.")
    parts = host.split(".")
    # keep two labels (or three for e.g. abcnews.go.com style hosts we list)
    for n in (3, 2):
        d = ".".join(parts[-n:])
        if d in OUTLETS or d in BLOCKED:
            return d
    return ".".join(parts[-2:])


def outlet_name(dom: str, site_name: str | None = None) -> str:
    return OUTLETS.get(dom) or (site_name.strip() if site_name and len(site_name) < 60 else dom)


def clean_title(title: str) -> str:
    t = html.unescape(re.sub(r"\s+", " ", title or "")).strip()
    # Drop a trailing " | Outlet" or " - Outlet" that the site added to its own headline, but only when
    # the tail reads like a name ("CalMatters", "The Texas Tribune"), not like the rest of the headline.
    m = re.match(r"^(.{12,}?)\s+([|–—-])\s+([^|–—-]{2,40})$", t)
    if m and (m.group(2) == "|" or re.fullmatch(r"(?:(?:[A-Z0-9][\w.&'’-]*|of|the|and|for|on|at)\s?){1,6}", m.group(3))):
        t = m.group(1)
    return t


def title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", title.lower()).strip()


def shingles(title: str) -> set[str]:
    w = title_key(title).split()
    return {" ".join(w[i:i + 2]) for i in range(len(w) - 1)} or set(w)


STOP = {"a", "an", "the", "of", "to", "in", "on", "for", "and", "or", "with", "new", "says", "after", "over", "by", "as", "at"}


def trigrams(title: str) -> set[str]:
    """Three-word phrases of content words (no stop words), for spotting headlines about one event."""
    w = [x for x in title_key(title).split() if x not in STOP]
    return {" ".join(w[i:i + 3]) for i in range(len(w) - 2)}


def page_text(raw: str) -> tuple[str, dict]:
    """Paragraph text and a few meta tags from an article page. Not stored; used to check bill numbers."""
    meta = {}
    for prop in ("og:site_name", "article:published_time", "og:title"):
        m = re.search(rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]*content=["\']([^"\']+)', raw, re.I) \
            or re.search(rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']{re.escape(prop)}["\']', raw, re.I)
        if m:
            meta[prop] = html.unescape(m.group(1))
    body = re.sub(r"(?is)<(script|style|noscript|nav|footer|aside)\b.*?</\1>", " ", raw)
    lang = re.search(r'(?i)<html\b[^>]*\blang=["\']?([A-Za-z]{2,3})', raw)
    if lang:
        meta["lang"] = lang.group(1).lower()
    meta["links"] = [html.unescape(h) for h in re.findall(r'(?i)<a\b[^>]*href=["\']([^"\']*(?:legiscan\.com|congress\.gov)/[^"\']+)', body)]
    paras = re.findall(r"(?is)<(p|h[1-4]|li|blockquote)\b[^>]*>(.*?)</\1>", body)
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", p)) for _, p in paras)
    return re.sub(r"\s+", " ", text).strip(), meta


# ---------------------------------------------------------------- sources

class Gdelt:
    def __init__(self, quota: Quota):
        self.quota, self.session, self.last = quota, requests.Session(), 0.0
        self.sleep = time.sleep
        self.session.headers["User-Agent"] = UA

    def search(self, query: str, timespan: str = "3months", n: int = 75) -> list[dict]:
        wait = GDELT_PAUSE - (time.monotonic() - self.last)
        if wait > 0:
            self.sleep(wait)
        # GitHub's runners share addresses, so GDELT sometimes says "slow down" to a first request, or drops
        # the connection when it is busy. Wait and try again a few times (the last tries over plain http,
        # which GDELT also serves) before giving up on GDELT for the night.
        params = {"query": query, "mode": "ArtList", "format": "json", "maxrecords": n, "timespan": timespan, "sort": "DateDesc"}
        r = None
        for attempt in range(len(GDELT_BACKOFF) + 1):
            self.quota.take()
            self.last = time.monotonic()
            endpoint = GDELT if attempt < 2 else GDELT.replace("https://", "http://")
            try:
                r = self.session.get(endpoint, params=params, timeout=60)
                problem = None if r.status_code != 429 and r.status_code < 500 else f"HTTP {r.status_code}"
            except (requests.ConnectionError, requests.Timeout) as e:
                problem = type(e).__name__
            if problem is None:
                break
            print(f"GDELT try {attempt + 1}: {problem}")
            if attempt == len(GDELT_BACKOFF):
                raise OverBudget(f"GDELT kept refusing ({problem})")
            pause = 0
            if r is not None and problem.startswith("HTTP"):
                try:
                    pause = min(int(r.headers.get("Retry-After") or 0), 120)
                except ValueError:
                    pause = 0
            self.sleep(max(pause, GDELT_BACKOFF[attempt]))
            self.last = time.monotonic()
        r.raise_for_status()
        try:
            arts = r.json().get("articles", [])
        except ValueError:  # GDELT answers a bad query with a plain-text message
            return []
        out = []
        for a in arts:
            if a.get("language", "English") != "English":
                continue
            seen = a.get("seendate", "")
            day = f"{seen[:4]}-{seen[4:6]}-{seen[6:8]}" if len(seen) >= 8 else None
            out.append({"url": a.get("url", ""), "title": a.get("title", ""), "date": day, "country": a.get("sourcecountry")})
        return out


class BingNews:
    """Bing News search results as RSS (no key). Each result links through Bing's click counter;
    the article's own address is in its url parameter."""

    def __init__(self, quota: Quota):
        self.quota, self.session, self.last = quota, requests.Session(), 0.0
        self.session.headers["User-Agent"] = UA
        self.sleep = time.sleep

    def search(self, query: str) -> list[dict]:
        wait = BING_PAUSE - (time.monotonic() - self.last)
        if wait > 0:
            self.sleep(wait)
        self.quota.take()
        self.last = time.monotonic()
        r = self.session.get(BING, params={"q": query, "format": "rss", "mkt": "en-US", "setlang": "en-US"}, timeout=30)
        if r.status_code == 429:
            raise OverBudget("Bing asked us to slow down")
        r.raise_for_status()
        if not r.content.lstrip().startswith(b"<?xml") and b"<rss" not in r.content[:500]:
            raise OverBudget("Bing answered with a page instead of results")
        out = []
        for c in parse_feed(r.content):
            c["url"] = unwrap_bing(c["url"])
            if c["url"]:
                out.append(c)
        return out


def unwrap_bing(link: str) -> str:
    parts = urlsplit(link.strip())
    if parts.netloc.endswith("bing.com"):
        return dict(parse_qsl(parts.query)).get("url", "")
    return link.strip()


def bill_query(b: dict) -> str | None:
    parts = split_identifier(b["identifier"])
    if not parts or parts[0] not in SPELLED:
        return None
    prefix, n = parts
    forms = [f for f in SPELLED[prefix] if len(f.replace(".", "")) >= 2]  # GDELT ignores one-letter phrases
    if len(forms) == 0:
        forms = SPELLED[prefix][:1]
    phrases = " OR ".join(f'"{f.rstrip(".")} {n}"' for f in forms[:3])
    if b["jurisdiction"]["level"] == "federal":
        return f"({phrases}) Congress"
    name = STATE_NAMES[b["jurisdiction"]["code"]]
    return f'({phrases}) "{name}"' if " " in name else f"({phrases}) {name}"


def read_feed(url: str, session: requests.Session) -> list[dict]:
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return parse_feed(r.content)


def parse_feed(content: bytes) -> list[dict]:
    root = ET.fromstring(content)
    items = []
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        get = lambda name: next((c for c in it if c.tag.split("}")[-1] == name), None)
        link = get("link")
        href = (link.get("href") if link is not None and link.get("href") else (link.text if link is not None else "")) or ""
        first = lambda *names: next((e for e in map(get, names) if e is not None), None)
        when = first("pubDate", "published", "updated")
        day = None
        if when is not None and when.text:
            for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z", "%Y-%m-%dT%H:%M:%S%z"):
                try:
                    day = datetime.strptime(when.text.strip().replace("Z", "+0000"), fmt).date().isoformat()
                    break
                except ValueError:
                    continue
        title = get("title")
        desc = first("description", "summary")
        items.append({"url": href.strip(), "title": title.text if title is not None else "", "date": day,
                      "summary": re.sub(r"<[^>]+>", " ", desc.text or "") if desc is not None else "", "country": "United States"})
    return items


# ---------------------------------------------------------------- the run

def load_bills() -> list[dict]:
    bills = []
    for f in sorted(BILLS.glob("*.json")):
        b = json.loads(f.read_text())
        if b.get("tier") in (1, 2):
            bills.append(b)
    return bills


def bills_to_search(bills: list[dict], state: dict, today: date, limit: int) -> list[dict]:
    """Bills that moved in the last 120 days, most important first, each searched at most every 3 days
    (every day if it moved this fortnight)."""
    rank = {"enacted": 0, "vetoed": 1, "passed_both": 2, "passed_one_chamber": 3}
    cands = []
    for b in bills:
        moves = [h for h in b.get("stage_history", []) if h["stage"] in rank]
        if not moves:
            continue
        last_move = max(h["date"] for h in moves)
        age = (today - date.fromisoformat(last_move[:10])).days
        if age > 120:
            continue
        searched = state.get("searched", {}).get(b["id"])
        gap = 1 if age <= 14 else 3
        if searched and (today - date.fromisoformat(searched)).days < gap:
            continue
        cands.append((rank[b["stage"]] if b["stage"] in rank else 4, age, b))
    cands.sort(key=lambda x: (x[0], x[1]))
    return [b for _, _, b in cands[:limit]]


def relevant_headline(title: str) -> bool:
    return bool(AI_WORDS.search(title) and (LAW_WORDS.search(title) or NAMED_ACT.search(title)))


def run(max_bills: int, fetch_pages: bool = True, today: date | None = None) -> dict:
    today = today or datetime.now(timezone.utc).date()
    bills = load_bills()
    by_id = {b["id"]: b for b in bills}
    matcher = Matcher(bills)
    state = json.loads(STATE.read_text()) if STATE.exists() else {"searched": {}, "checked": {}}
    old = json.loads(OUT.read_text()) if OUT.exists() else {"articles": []}
    articles = {a["url"]: a for a in old.get("articles", [])}

    quotas = {k: Quota(k) for k in ("bingnews", "gdelt", "newspages")}
    pq = quotas["newspages"]
    searchers = {"Bing News": BingNews(quotas["bingnews"]), "GDELT": Gdelt(quotas["gdelt"])}
    session = requests.Session()
    session.headers["User-Agent"] = UA
    found: list[tuple[dict, str | None]] = []  # (candidate, bill id it was searched for)

    def search(name: str, *args, **kw) -> list[dict]:
        """One search; a source that fails is dropped for the rest of the night."""
        client = searchers.get(name)
        if client is None:
            return []
        try:
            return client.search(*args, **kw)
        except (OverBudget, requests.RequestException, ET.ParseError) as e:
            print(f"{name} stopped early: {e}")
            del searchers[name]
            return []

    for b in bills_to_search(bills, state, today, max_bills):
        q = bill_query(b)
        if not q or not searchers:
            continue
        for c in search("Bing News", q) + search("GDELT", q, n=30):
            found.append((c, b["id"]))
        if searchers:
            state.setdefault("searched", {})[b["id"]] = today.isoformat()
    for q in BING_GENERAL:
        found.extend((c, None) for c in search("Bing News", q))
    for q in GENERAL_QUERIES:
        found.extend((c, None) for c in search("GDELT", q, timespan="7days", n=150))
    for name, url in FEEDS.items():
        try:
            for c in read_feed(url, session):
                found.append((c, None))
        except (requests.RequestException, ET.ParseError) as e:
            print(f"Feed {name} skipped: {e}")

    checked = state.setdefault("checked", {})
    # One look per link: searches for different bills often return the same article.
    cands: dict[str, dict] = {}
    for c, searched_for in found:
        if not c.get("url") or not c.get("date"):
            continue
        url = canonical(c["url"])
        if url in cands:
            cands[url]["searched_for"] = cands[url]["searched_for"] or searched_for
            continue
        cands[url] = {**c, "searched_for": searched_for}
    # Bill searches first: those are the articles whose text has to be read to link them.
    order = sorted(cands.items(), key=lambda kv: (kv[1]["searched_for"] is None, kv[1]["date"]), reverse=False)
    added = 0
    for url, c in order:
        dom = domain(url)
        # Government sites publish press releases, which the news page leaves out.
        if dom in BLOCKED or dom.endswith(".gov") or (c.get("country") and c["country"] != "United States"):
            continue
        when = date.fromisoformat(c["date"])
        if (today - when).days > KEEP_DAYS:
            continue
        title = clean_title(c["title"])
        # An article that came from a general search or a feed is only worth reading if its headline
        # is about AI policy; an article found by a bill search is read whatever its headline says.
        if c["searched_for"] is None and not relevant_headline(title) and url not in articles:
            continue
        prior = checked.get(url)
        if prior is None:
            text, meta = "", {}
            if fetch_pages:
                try:
                    pq.take()
                    r = session.get(c["url"], timeout=20)
                    if r.ok and "html" in r.headers.get("content-type", ""):
                        text, meta = page_text(r.text)
                    time.sleep(0.5)
                except OverBudget:
                    fetch_pages = False
                except requests.RequestException:
                    pass
            if not fetch_pages and not text and c["searched_for"] is not None:
                continue  # out of page reads: leave it for tomorrow rather than judge it on the headline
            bill_ids = sorted(set(matcher.match(" ".join([title, c.get("summary", ""), text]), when))
                              | set(matcher.match_links(meta.get("links", []))))
            prior = {"bills": bill_ids, "site": meta.get("og:site_name"), "read": bool(text), "on": today.isoformat()}
            if meta.get("lang"):
                prior["lang"] = meta["lang"]
            checked[url] = prior
        if not prior.get("lang", "en").lower().startswith("en"):
            continue  # the page says it is not in English
        bill_ids = prior["bills"]
        # An article that names no bill stays only if its headline is about AI policy and its site is
        # not plainly foreign (Bing, unlike GDELT, can't be limited to US outlets).
        if not bill_ids and (not relevant_headline(title) or dom.rsplit(".", 1)[-1] in FOREIGN_TLDS):
            continue
        a = articles.get(url) or {"url": url, "title": title, "date": c["date"], "domain": dom}
        a["outlet"] = outlet_name(dom, prior.get("site"))
        a["paywall"] = dom in PAYWALLED
        a["bills"] = sorted(set(a.get("bills", [])) | set(bill_ids))
        if url not in articles:
            added += 1
        articles[url] = a
    for a in articles.values():
        a.pop("story", None)
        a["states"] = sorted({by_id[i]["jurisdiction"]["code"] for i in a["bills"] if i in by_id and by_id[i]["jurisdiction"]["level"] == "state"}
                             | {code for code, nm in STATE_NAMES.items() if re.search(rf"(?<!West )\b{nm}\b", a["title"])})
        a["federal"] = any(by_id[i]["jurisdiction"]["level"] == "federal" for i in a["bills"] if i in by_id) \
            or bool(re.search(r"\bCongress|\bfederal\b|\bWhite House\b|\bTrump\b", a["title"]))
        a["topics"] = sorted({t for i in a["bills"] if i in by_id for t in by_id[i].get("topics", [])})

    def allowed(a: dict) -> bool:  # rules can tighten after an article was kept; apply them to the old ones too
        lang = checked.get(a["url"], {}).get("lang", "en")
        return a["domain"] not in BLOCKED and not a["domain"].endswith(".gov") and lang.startswith("en")
    kept = fold_copies([a for a in articles.values()
                        if (today - date.fromisoformat(a["date"])).days <= KEEP_DAYS and allowed(a)])
    stories = group(kept)
    out = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "articles": sorted(kept, key=lambda a: (a["date"], a["url"]), reverse=True), "stories": stories}
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    # Forget checks older than the window, so the state file stays small.
    state["checked"] = {u: v for u, v in checked.items() if (today - date.fromisoformat(v["on"])).days <= KEEP_DAYS}
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=0, sort_keys=True) + "\n")
    for q in quotas.values():
        q.save()
    print(f"News: {len(kept)} articles ({added} new), {len(stories)} stories, "
          f"{sum(1 for a in kept if a['bills'])} linked to bills.")
    return out


def fold_copies(arts: list[dict]) -> list[dict]:
    """One entry per article: the same headline on several sites (wire copy) keeps the best-known outlet."""
    best: dict[str, dict] = {}
    for a in sorted(arts, key=lambda a: (a["domain"] not in OUTLETS, a["date"])):
        k = title_key(a["title"])
        if k in best:
            keep = best[k]
            keep["bills"] = sorted(set(keep["bills"]) | set(a["bills"]))
            keep.setdefault("copies", 0)
            keep["copies"] += 1
            continue
        best[k] = a
    return list(best.values())


def group(arts: list[dict]) -> list[dict]:
    """Stories: articles naming the same bill within 5 days, or with near-identical headlines within 3."""
    arts = sorted(arts, key=lambda a: a["date"])
    parent = list(range(len(arts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    sh = [shingles(a["title"]) for a in arts]
    tri = [trigrams(a["title"]) for a in arts]
    for i, a in enumerate(arts):
        di = date.fromisoformat(a["date"])
        for j in range(i + 1, len(arts)):
            dj = date.fromisoformat(arts[j]["date"])
            if (dj - di).days > 5:
                break
            same_bill = set(a["bills"]) & set(arts[j]["bills"])
            near = (dj - di).days <= 3
            similar = len(sh[i] & sh[j]) / max(1, len(sh[i] | sh[j])) >= 0.5
            # The same three-word phrase ("AI chatbot toys") in both headlines, about the same state or
            # with no state named in one of them.
            si, sj = set(a.get("states", [])), set(arts[j].get("states", []))
            phrase = bool(tri[i] & tri[j]) and (si == sj or not si or not sj)
            if same_bill or (near and (similar or phrase)):
                parent[find(j)] = find(i)
    groups: dict[int, list[dict]] = {}
    for i, a in enumerate(arts):
        groups.setdefault(find(i), []).append(a)
    stories = []
    for members in groups.values():
        if len(members) < 2:
            continue
        story_bills = {i for a in members for i in a["bills"]}
        # Lead with an article that names the story's bill, so the bill tag shown with it is its own.
        lead = sorted(members, key=lambda a: (not (set(a["bills"]) & story_bills), a["domain"] not in OUTLETS, a["date"]))[0]
        sid = "s-" + re.sub(r"[^a-z0-9]+", "-", title_key(lead["title"]))[:48].strip("-") + "-" + lead["date"].replace("-", "")
        for a in members:
            a["story"] = sid
        stories.append({"id": sid, "lead": lead["url"], "date": max(a["date"] for a in members),
                        "articles": [a["url"] for a in sorted(members, key=lambda a: a["date"], reverse=True)],
                        "bills": sorted({i for a in members for i in a["bills"]})})
    return sorted(stories, key=lambda s: s["date"], reverse=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-bills", type=int, default=150, help="bills to search the news for this run (Bing every 3 s, GDELT every 5.5 s)")
    ap.add_argument("--no-fetch", action="store_true", help="Do not open article pages; match on headline and summary only")
    args = ap.parse_args()
    run(args.max_bills, fetch_pages=not args.no_fetch)
