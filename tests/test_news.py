from datetime import date

from tracker import news


def test_canonical_drops_tracking_and_www():
    assert news.canonical("http://www.example.com/a/b/?utm_source=x&id=3#top") == "https://example.com/a/b?id=3"
    assert news.canonical("https://example.com/story/amp/") == "https://example.com/story"


def test_clean_title_drops_site_suffix_only():
    assert news.clean_title("Newsom signs AI safety bill SB 53 | CalMatters") == "Newsom signs AI safety bill SB 53"
    assert news.clean_title("States weigh AI rules - and pushback") == "States weigh AI rules - and pushback"


def test_relevant_headline():
    assert news.relevant_headline("Texas lawmakers pass AI chatbot bill")
    assert news.relevant_headline("What the RAISE Act means for AI labs")
    assert not news.relevant_headline("Apple unveils new AI features")
    assert not news.relevant_headline("Legislature passes budget")


def test_page_text_reads_paragraphs_and_site_name():
    raw = '<html><head><meta property="og:site_name" content="CalMatters"></head><body><nav>Menu</nav>' \
          '<p>California&#8217;s <b>SB 53</b> passed.</p><script>x()</script></body></html>'
    text, meta = news.page_text(raw)
    assert text == "California’s SB 53 passed."
    assert meta["og:site_name"] == "CalMatters"


def test_bill_query():
    b = {"identifier": "SB53", "jurisdiction": {"code": "CA", "level": "state"}}
    assert news.bill_query(b) == '("Senate Bill 53" OR "S.B 53" OR "SB 53") California'
    ny = {"identifier": "S09408", "jurisdiction": {"code": "NY", "level": "state"}}
    assert news.bill_query(ny) == '("Senate Bill 9408" OR "S.B 9408" OR "SB 9408") "New York"'
    us = {"identifier": "H.R.2347", "jurisdiction": {"code": "US", "level": "federal"}}
    assert news.bill_query(us) == '("H.R 2347" OR "HR 2347" OR "H. R 2347") Congress'


def art(url, title, d, bills=(), dom="example.com"):
    return {"url": url, "title": title, "date": d, "bills": list(bills), "domain": dom}


def test_fold_copies_keeps_known_outlet():
    out = news.fold_copies([art("https://a.com/1", "Governor signs AI bill", "2026-05-02", dom="a.com"),
                            art("https://apnews.com/1", "Governor signs AI bill", "2026-05-02", dom="apnews.com")])
    assert len(out) == 1 and out[0]["domain"] == "apnews.com" and out[0]["copies"] == 1


def test_group_by_bill_and_headline():
    arts = [art("u1", "Colorado delays AI act", "2026-05-01", ["co-2026-sb-4"]),
            art("u2", "Lawmakers push back AI law start date", "2026-05-03", ["co-2026-sb-4"]),
            art("u3", "Unrelated chatbot story", "2026-05-02")]
    stories = news.group(arts)
    assert len(stories) == 1 and set(stories[0]["articles"]) == {"u1", "u2"}


def test_feed_parsing():
    xml = b"""<rss><channel><item><title>States act on AI</title><link>https://stateline.org/x/</link>
    <pubDate>Tue, 08 Dec 2026 10:00:00 +0000</pubDate><description>&lt;p&gt;Lawmakers in Ohio&lt;/p&gt;</description></item></channel></rss>"""

    class R:
        content = xml
        def raise_for_status(self): pass

    class S:
        def get(self, *a, **k): return R()

    items = news.read_feed("u", S())
    assert items[0]["url"] == "https://stateline.org/x/" and items[0]["date"] == "2026-12-08"
    assert "Lawmakers in Ohio" in items[0]["summary"]


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {"articles": []}, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise news.requests.HTTPError(str(self.status_code))

    def json(self):
        return self._body


class FakeQuota:
    def __init__(self):
        self.taken = 0

    def take(self):
        self.taken += 1


def gdelt_with(responses):
    g = news.Gdelt(FakeQuota())
    waits = []
    g.sleep = waits.append
    calls = []

    def get(url, **k):
        calls.append(url)
        r = responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    g.session.get = get
    g.calls = calls
    return g, waits


def test_gdelt_waits_and_retries_after_slow_down():
    ok = FakeResponse(200, {"articles": [{"url": "https://x.com/a", "title": "t", "seendate": "20261211T000000Z",
                                          "language": "English", "sourcecountry": "United States"}]})
    g, waits = gdelt_with([FakeResponse(429, headers={"Retry-After": "30"}), FakeResponse(429), ok])
    out = g.search("q")
    assert [a["date"] for a in out] == ["2026-12-11"]
    assert waits[:2] == [30, 45] and g.quota.taken == 3


def test_gdelt_gives_up_after_repeated_slow_down():
    import pytest
    g, waits = gdelt_with([FakeResponse(429) for _ in range(4)])
    with pytest.raises(news.OverBudget):
        g.search("q")
    assert waits == [15, 45, 90]


def test_page_text_reads_subheadings():
    text, _ = news.page_text("<h3>A 3065: Name, image</h3><p>New Jersey</p>")
    assert "A 3065" in text


def test_gdelt_retries_dropped_connections_then_tries_http():
    g, waits = gdelt_with([news.requests.ConnectionError("closed"), news.requests.ConnectionError("closed"),
                           FakeResponse(200)])
    assert g.search("q") == []
    assert waits == [15, 45] and g.calls[0].startswith("https://") and g.calls[2].startswith("http://")


BING_RSS = b"""<?xml version="1.0" encoding="utf-8" ?><rss version="2.0" xmlns:News="https://www.bing.com:443/news/search?q=x&amp;format=rss"><channel>
<title>x - BingNews</title>
<item><title>California AI auditor bill introduced</title>
<link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;aid=&amp;tid=6b1e&amp;url=https%3a%2f%2fwww.example.com%2f2026%2f12%2fai-auditor&amp;c=123&amp;mkt=en-us</link>
<description>Lawmakers in California filed SB 27.</description><pubDate>Tue, 08 Dec 2026 06:49:36 GMT</pubDate>
<News:Source>Example News</News:Source></item>
</channel></rss>"""


def test_bing_results_unwrap_click_links():
    b = news.BingNews(FakeQuota())
    b.sleep = lambda s: None
    b.session.get = lambda *a, **k: type("R", (), {"status_code": 200, "content": BING_RSS, "raise_for_status": lambda self: None})()
    [a] = b.search('("SB 27") California')
    assert a["url"] == "https://www.example.com/2026/12/ai-auditor"
    assert a["date"] == "2026-12-08" and "SB 27" in a["summary"]


def test_bing_page_instead_of_results_stops_bing():
    import pytest
    b = news.BingNews(FakeQuota())
    b.sleep = lambda s: None
    b.session.get = lambda *a, **k: type("R", (), {"status_code": 200, "content": b"<!DOCTYPE html><html>captcha</html>", "raise_for_status": lambda self: None})()
    with pytest.raises(news.OverBudget):
        b.search("q")


def test_page_text_reads_language():
    assert news.page_text('<html lang="es-AR"><p>California prohíbe</p></html>')[1]["lang"] == "es"
    assert "lang" not in news.page_text("<p>no language given</p>")[1]
