"""Offline checks of tracker.lobbying_il against fixtures in ilga.gov's exact formats (fictional names)."""
import json
import warnings
from pathlib import Path

import certifi
import pytest
import requests

import tracker.lobbying_il as il

FIX = Path(__file__).parent / "fixtures"
EXPORT = FIX / "il_witness_slips_export.txt"
AMENDMENT = FIX / "il_witness_slips_amendment_export.txt"
PAGE = FIX / "il_witness_slips_page.html"
BILL_LIST = FIX / "il_bill_list_page.html"
GA = "104th General Assembly"
# ilga.gov's robots.txt as served on 2026-12-09 (with its byte order mark).
ROBOTS = """﻿# robots.txt for ILGA.gov v1.00

# Block known bad bots
User-agent: MJ12bot
User-agent: AhrefsBot
Disallow: /

# Block sensitive or irrelevant paths for all bots
User-agent: *
Disallow: /account
Disallow: /admin
Disallow: /search
Disallow: /api

# Allow Googlebot to load assets
User-agent: Googlebot
Allow: /*.css$
Allow: /*.js$

# Crawl-delay to reduce load
User-agent: *
Crawl-delay: 10

# Sitemap location
Sitemap: https://ilga.gov/sitemap.xml
"""
# The heading and first range link of https://www.ilga.gov/Legislation/ (checked 2026-12-09).
LANDING = """<h2>Bills and Resolutions - 104th General Assembly (2025-2026)</h2>
<a href="/Legislation/RegularSession/HB?num1=0001&amp;num2=0100&amp;DocTypeID=HB&amp;GaId=18&amp;SessionId=114"
   class="btn btn-sm btn-light btn-block text-center border p-0 btn-no-wrap ">0001 - 0100</a>"""
TAB = il.tab_url("HB", 1234, 160001, 18, 114)


def bills_dir(tmp_path: Path, records=None) -> Path:
    d = tmp_path / "bills"
    d.mkdir(parents=True)
    for rid, (identifier, session) in (records or {"il-2025-hb-1234": ("HB1234", GA)}).items():
        (d / f"{rid}.json").write_text(json.dumps({"id": rid, "identifier": identifier, "session": session}))
    (d / "co-2025-sb-288.json").write_text(json.dumps({"id": "co-2025-sb-288", "identifier": "SB25-288",
                                                       "session": "2025 Regular Session"}))
    return d


def text(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig")


def slip_url(legdocid, tab):
    return il.tab_url("HB", 1234, 160001, 18, 114, legdocid=legdocid, tabname=tab)


class FakeResponse:
    def __init__(self, status=200, content=b""):
        self.status_code, self.content = status, content


class FakeSession:
    """Answers GETs from a dict of URL -> bytes, FakeResponse, exception or list of those (one per call)."""

    def __init__(self, pages):
        self.pages, self.headers, self.calls = dict(pages), {}, []

    def get(self, url, timeout=None, verify=None):
        self.calls.append((url, verify))
        hit = self.pages.get(url)
        if isinstance(hit, list):
            hit = hit.pop(0)
        if isinstance(hit, Exception):
            raise hit
        if hit is None:
            return FakeResponse(404, b"<html>Not found</html>")
        return hit if isinstance(hit, FakeResponse) else FakeResponse(200, hit)


def site(**changes):
    pages = {il.ROBOTS: ROBOTS.encode("utf-8"), il.index_url("HB", 114): BILL_LIST.read_bytes(), TAB: PAGE.read_bytes(),
             il.export_url(300001, "HB1234"): EXPORT.read_bytes(), il.export_url(300002, "HB1234"): AMENDMENT.read_bytes()}
    pages.update(changes)
    return pages


@pytest.fixture
def clock(monkeypatch):
    """A fake clock: sleeping advances it, and every sleep is recorded."""
    state = {"now": 1000.0, "sleeps": []}

    def sleep(seconds):
        state["sleeps"].append(seconds)
        state["now"] += seconds
    monkeypatch.setattr(il.time, "monotonic", lambda: state["now"])
    monkeypatch.setattr(il.time, "sleep", sleep)
    return state


EXPECTED_ROWS = [
    # One slip for and one against at its last hearing: kept, with no side.
    {"organization": "Glenview Parents for Privacy", "position": "neutral", "date": "2025-04-29", "lobbyist": None,
     "source_url": slip_url(300002, "opp"), "comment": il.TIED},
    {"organization": "Illinois Widget Council", "position": "support", "date": "2025-03-19", "lobbyist": None,
     "source_url": slip_url(300001, "prop")},
    {"organization": "Kankakee Widget Works", "position": "neutral", "date": "2025-03-19", "lobbyist": None,
     "source_url": slip_url(300001, "nopos")},
    {"organization": "Lakeshore Hospital Association", "position": "support", "date": "2025-04-29",
     "lobbyist": "Feld Strategies LLC", "source_url": slip_url(300002, "prop")},
    {"organization": "Prairie Data Coalition", "position": "support", "date": "2025-03-19", "lobbyist": None,
     "source_url": slip_url(300001, "prop")},
]
EXPECTED_INDIVIDUALS = {"support": 3, "oppose": 1, "neutral": 0}


def test_fixtures_have_the_real_layout():
    for path in (EXPORT, AMENDMENT):
        raw = path.read_bytes()
        assert raw.count(b"\r\n") == raw.count(b"\n")
        assert raw.split(b"\r\n")[0] == b"Legislation|Name|Firm|Representation|Position|Committee|ScheduledDateTime"
    assert b"Save Text File" in PAGE.read_bytes() and b"WitnessSlipsStream" in PAGE.read_bytes()


def test_robots_policy_merges_both_star_groups():
    rules, delay = il.robots_policy(ROBOTS.lstrip("﻿"))
    assert delay == 10.0  # it sits in the second "User-agent: *" group, which urllib.robotparser ignores
    assert sorted(rules) == [(False, "/account"), (False, "/admin"), (False, "/api"), (False, "/search")]
    assert il.allowed(rules, "/Legislation/BillStatus/ExportWitnessSlips?legdocid=1&legislationname=HB0001")
    assert il.allowed(rules, "/Legislation/RegularSession/HB?SessionId=114")
    assert not il.allowed(rules, "/search?q=witness")
    assert not il.allowed(rules, "/api/bills")


def test_robots_policy_prefers_a_group_naming_the_agent():
    rules, delay = il.robots_policy("User-agent: *\nDisallow: /\n\nUser-agent: AI-Policy-Tracker\n"
                                    "Disallow: /Legislation/\nAllow: /Legislation/BillStatus\nCrawl-delay: 3\n")
    assert delay == 3.0
    assert il.allowed(rules, "/Legislation/BillStatus/WitnessSlips")
    assert not il.allowed(rules, "/Legislation/RegularSession/HB")
    assert il.allowed(rules, "/Members")
    rules, _ = il.robots_policy("User-agent: *\nDisallow: /*.pdf$\n")
    assert not il.allowed(rules, "/x/y.pdf") and il.allowed(rules, "/x/y.pdf?download=1")


@pytest.mark.parametrize("name,firm,representing,want", [
    ("Avery Quinlan", "Prairie Data Coalition", "Prairie Data Coalition", "Prairie Data Coalition"),
    ("Morgan Feld", "Feld Strategies LLC", "Lakeshore Hospital Association", "Lakeshore Hospital Association"),
    ("Lee Okonkwo", "Kankakee Widget Works", "", "Kankakee Widget Works"),
    ("Lee Okonkwo", "Kankakee Widget Works", "N/A", "Kankakee Widget Works"),
    ("Jo Ellery", "Illinois Widget Council", "Organization", "Illinois Widget Council"),
    ("Tomas Brandt", "Tomas J. Brandt", "Illinois Widget Council", "Illinois Widget Council"),
    ("Kim Patrick", "Patrick Engineering", "", "Patrick Engineering"),
    ("Rosa Delgado", "Self", "Self", None),
    ("Dana Whitfield", "Aurora Unified District 9", "Self", None),  # "Self" wins over the employer
    ("Dana Whitfield", "Aurora Unified District 9", "Educator", None),
    ("Dana Whitfield", "Aurora Unified District 9", "Dana Whitfield", None),
    ("Casey O'Rourke", "N/a", "n/a", None),
    ("Casey O'Rourke", "", "", None),
    ("Casey O'Rourke", "Casey ORourke", "", None),
    ("Tomas Brandt", "Tomas J. Brandt", "", None),
    ("Boris Kharpak", "B. Kharpak", "", None),
    ("Steven Patrick", "Steve Patrick", "", None),
    ("Michelle L Pruim", "Myself", "Myself", None),
    ("Wren Talbot", "Purl & Pine LLC", "Business owner", None),
    ("Wren Talbot", "Self", "self only", None),
    ("Wren Talbot", "Riverbend Local 12", "Sv parent", None),
    ("Wren Talbot", "Riverbend Local 12", "Salf", None),  # a slip of "Self", not an organization
    ("Wren Talbot", "Riverbend Local 12", "SELC", "SELC"),  # an acronym one letter from "self"
    ("Wren Talbot", "LLc", "", None),  # a bare legal suffix names nothing
    ("Wren Talbot", "Self", "Wren Talbot, parent", None),
    ("Masha Ivers LCSW", "Self", "Masha Ivers", None),
    ("Wren Talbot", "Prairie Parents Network", "", "Prairie Parents Network"),
    # Filed in the organization's own name: not mistaken for a person representing themselves.
    ("Prairie Broadcasters Association", "Prairie Broadcasters Association", "", "Prairie Broadcasters Association"),
])
def test_organization(name, firm, representing, want):
    assert il.organization(name, firm, representing) == want


def test_own_name_does_not_match_on_an_initial_alone():
    assert not il.own_name("Lakeshore Hospital Association", "Michelle L Pruim")
    assert not il.own_name("Pruim Consulting", "Michelle L Pruim")
    assert il.own_name("M. Pruim", "Michelle L Pruim")


def test_parse_export():
    slips, bad = il.parse_export(text(EXPORT))
    assert bad == 1  # "Ng | Partners": a pipe inside a field shifts the columns, so the line is skipped
    assert len(slips) == 10
    assert slips[0] == {"name": "Avery Quinlan", "firm": "Prairie Data Coalition",
                        "representing": "Prairie Data Coalition", "position": "support", "when": "2025-03-19 14:00"}
    assert [s["position"] for s in slips if s["name"] == "Lee Okonkwo"] == ["neutral"]  # "No Position On Merits"
    assert il.parse_export(text(EXPORT).split("\r\n", 1)[0] + "\r\n") == ([], 0)  # a version with no slips


def test_parse_export_rejects_a_changed_layout():
    with pytest.raises(il.SourceError, match="Representation"):
        il.parse_export(text(EXPORT).replace("|Representation|", "|Represents|"))
    with pytest.raises(il.SourceError, match="not in the export header"):
        il.parse_export("<!DOCTYPE html><html><body>Something went wrong.</body></html>")
    with pytest.raises(il.SourceError, match="not in the export header"):
        il.parse_export("")
    slips, bad = il.parse_export(text(EXPORT).replace("Proponent", "Supporter").replace("Opponent", "Against")
                                 .replace("No Position On Merits", "Other"))
    assert (slips, bad) == ([], 11)


def test_parse_versions():
    versions, own, name, counts = il.parse_versions(text(PAGE))
    assert versions == [(300001, "HB1234"), (300002, "House Amendment 001")]
    assert (own, name) == (300001, "HB1234")
    assert counts == {"support": 5, "oppose": 5, "neutral": 1}
    with pytest.raises(il.SourceError, match="no export link"):
        il.parse_versions(text(PAGE).replace("ExportWitnessSlips", "SaveSlips"))


def test_parse_bill_lists():
    assert il.parse_leg_ids(text(BILL_LIST), 18, 114) == {("HB", 1233): 159999, ("HB", 1234): 160001,
                                                          ("HB", 1235): 160002}
    assert il.parse_leg_ids(text(BILL_LIST), 17, 112) == {}  # links for another General Assembly
    assert il.parse_ga(LANDING) == (104, 18, 114)
    assert il.parse_ga(text(BILL_LIST)) is None


def test_tracked(tmp_path):
    d = bills_dir(tmp_path, {"il-2025-hb-1234": ("HB1234", GA), "il-2025-sb-0007": ("SB0007", GA),
                             "il-2025-hjr-0050": ("HJR0050", GA),
                             "il-2025s1-hb-0001": ("HB0001", "104th General Assembly, First Special Session"),
                             "il-2025-hb-0099": ("HB0099", GA), "il-2025-hb-99": ("HB 99", GA)})
    assert il.tracked(d) == {"il-2025-hb-1234": (104, "HB", 1234), "il-2025-sb-0007": (104, "SB", 7),
                             "il-2025-hjr-0050": (104, "HJR", 50)}  # special session and the ambiguous pair left out


def test_summarize_keeps_each_organizations_latest_position():
    slips = []
    for legdocid, path in ((300001, EXPORT), (300002, AMENDMENT)):
        for s in il.parse_export(text(path))[0]:
            s.update(on_bill=legdocid == 300001, url=slip_url(legdocid, il.TABS[s["position"]]))
            slips.append(s)
    rows, individuals = il.summarize(slips)
    # Prairie Data Coalition moved from oppose to support; Lakeshore Hospital Association moved to support on the
    # amendment and is spelled as most of its slips spell it; Glenview Parents for Privacy filed both ways at
    # its last hearing and has no side; Rosa Delgado, Tomas Brandt, Dana Whitfield and Casey O'Rourke are people.
    assert rows == EXPECTED_ROWS
    assert individuals == EXPECTED_INDIVIDUALS


def test_spelling_variants_on_one_bill_are_one_organization():
    assert il.org_key("Prairie Civil Liberties Union of IL") == il.org_key("Prairie Civil Liberties Union-IL")
    assert il.org_key("Widget Insurers Association (WIA)") == il.org_key("Widget Insurers Association, Inc.")
    assert il.org_key("Prairie Data Coalition") != il.org_key("Prairie Data Council")
    base = {"name": "Avery Quinlan", "on_bill": True}
    slips = [{**base, "firm": "PCLU IL", "representing": "Prairie Civil Liberties Union of IL", "position": "oppose",
              "when": "2025-03-11 14:00", "url": "a"},
             {**base, "firm": "Lobby & Co", "representing": "Prairie Civil Liberties Union-IL", "position": "support",
              "when": "2025-04-08 10:00", "url": "b"},
             {**base, "firm": "Prairie Civil Liberties Union, IL", "representing": "Prairie Civil Liberties Union-IL",
              "position": "support", "when": "2025-04-08 10:00", "url": "b"}]
    assert il.summarize(slips)[0] == [{"organization": "Prairie Civil Liberties Union-IL", "position": "support",
                                       "date": "2025-04-08", "lobbyist": "Lobby & Co", "source_url": "b"}]


def test_slips_on_the_bill_win_over_an_amendment_heard_at_the_same_time():
    base = {"name": "Avery Quinlan", "firm": "Prairie Data Coalition", "representing": "Prairie Data Coalition",
            "when": "2025-03-19 14:00"}
    slips = [{**base, "position": "oppose", "on_bill": True, "url": "a"},
             {**base, "position": "support", "on_bill": False, "url": "b"},
             {**base, "name": "Jun Park", "position": "support", "on_bill": False, "url": "c"}]
    assert [(r["position"], r["source_url"]) for r in il.summarize(slips)[0]] == [("oppose", "a")]


def test_main_writes_output(tmp_path, monkeypatch, clock, capsys):
    fake = FakeSession(site())
    monkeypatch.setattr(il.requests, "Session", lambda: fake)
    out = tmp_path / "state_lobbying" / "il.json"
    assert il.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    assert list(doc) == ["state", "source", "source_url", "retrieved_at", "kinds", "note", "by_bill", "individuals"]
    assert doc["state"] == "IL" and doc["kinds"] == ["positions"] and doc["retrieved_at"].endswith("Z")
    assert doc["by_bill"] == {"il-2025-hb-1234": EXPECTED_ROWS}
    assert doc["individuals"] == {"il-2025-hb-1234": EXPECTED_INDIVIDUALS}
    assert [u for u, _ in fake.calls] == [il.ROBOTS, il.index_url("HB", 114), TAB,
                                          il.export_url(300001, "HB1234"), il.export_url(300002, "HB1234")]
    # TLS is verified against certifi plus the shipped intermediate, never switched off.
    verify = {v for _, v in fake.calls}
    assert len(verify) == 1 and isinstance(next(iter(verify)), str)
    assert not Path(next(iter(verify))).exists()  # the temporary CA file is removed after the run
    # robots.txt's Crawl-delay of 10 s is kept between requests.
    assert len(clock["sleeps"]) == len(fake.calls) - 1 and all(s >= 10 for s in clock["sleeps"])
    err = capsys.readouterr().err
    assert "the page counts" in err  # the slip with a "|" in its firm is on the page but not readable
    assert "1 unreadable export line(s) skipped" in err


def test_bills_missing_from_the_list_are_skipped(tmp_path, monkeypatch, clock, capsys):
    fake = FakeSession(site())
    monkeypatch.setattr(il.requests, "Session", lambda: fake)
    out = tmp_path / "il.json"
    records = {"il-2025-hb-1234": ("HB1234", GA), "il-2025-hb-1299": ("HB1299", GA)}
    assert il.main(["--bills", str(bills_dir(tmp_path, records)), "--out", str(out), "--quiet"]) == 0
    assert set(json.loads(out.read_text())["by_bill"]) == {"il-2025-hb-1234"}
    assert "HB 1299 is not on the bill list of General Assembly 104" in capsys.readouterr().err


def test_the_current_general_assembly_is_read_from_the_landing_page(tmp_path, monkeypatch, clock):
    monkeypatch.setattr(il, "GA_IDS", {})
    fake = FakeSession(site(**{il.LANDING: LANDING.encode()}))
    monkeypatch.setattr(il.requests, "Session", lambda: fake)
    out = tmp_path / "il.json"
    assert il.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out), "--quiet"]) == 0
    assert fake.calls[1][0] == il.LANDING
    assert json.loads(out.read_text())["by_bill"] == {"il-2025-hb-1234": EXPECTED_ROWS}


def test_an_unknown_general_assembly_is_an_error(tmp_path, monkeypatch, clock, capsys):
    monkeypatch.setattr(il.requests, "Session", lambda: FakeSession(site(**{il.LANDING: LANDING.encode()})))
    out = tmp_path / "il.json"
    out.write_text('{"previous": true}')
    records = {"il-2025-hb-1234": ("HB1234", GA), "il-2027-hb-0001": ("HB0001", "105th General Assembly")}
    assert il.main(["--bills", str(bills_dir(tmp_path, records)), "--out", str(out), "--quiet"]) == 1
    assert out.read_text() == '{"previous": true}'
    assert "no GaId/SessionId known for General Assembly [105]" in capsys.readouterr().err


def test_fetcher_waits_and_retries(monkeypatch, clock):
    monkeypatch.setattr(il, "RETRY_WAITS", (30, 90))
    url = "https://www.ilga.gov/Legislation/"
    fake = FakeSession({il.ROBOTS: b"User-agent: *\nDisallow: /api\n",
                        url: [FakeResponse(503), requests.ConnectionError("reset"), b"ok"]})
    f = il.Fetcher(session=fake, verify="ca.pem")
    assert f.delay == il.MIN_DELAY  # no Crawl-delay: one request per second
    assert f.get(url) == "ok"
    assert clock["sleeps"] == [il.MIN_DELAY, 30, 90]
    fake.pages[url] = [FakeResponse(500)] * 3
    with pytest.raises(il.SourceError, match="HTTP 500"):
        f.get(url)
    with pytest.raises(il.SourceError, match="robots.txt disallows"):
        f.get("https://www.ilga.gov/api/bills")
    assert il.Fetcher(session=FakeSession({}), verify="ca.pem").rules == []  # robots.txt 404: no rules


@pytest.mark.parametrize("failure", ["export 404", "export layout", "tls", "robots 503", "robots forbids",
                                     "no bill lists"])
def test_main_keeps_previous_output_on_failure(tmp_path, monkeypatch, clock, capsys, failure):
    monkeypatch.setattr(il, "RETRY_WAITS", (1, 1))
    changes = {
        "export 404": {il.export_url(300002, "HB1234"): FakeResponse(404)},
        "export layout": {il.export_url(300001, "HB1234"): b"Bill|Who|Stance\r\nHB1234|A|Yes\r\n"},
        "tls": {TAB: requests.exceptions.SSLError("certificate verify failed: unable to get local issuer certificate")},
        "robots 503": {il.ROBOTS: FakeResponse(503)},
        "robots forbids": {il.ROBOTS: b"User-agent: *\nDisallow: /Legislation/\n"},
        "no bill lists": {il.index_url("HB", 114): b"<html><body>Maintenance</body></html>"},
    }[failure]
    monkeypatch.setattr(il.requests, "Session", lambda: FakeSession(site(**changes)))
    out = tmp_path / "il.json"
    out.write_text('{"previous": true}')
    assert il.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out), "--quiet"]) == 1
    assert out.read_text() == '{"previous": true}'
    err = capsys.readouterr().err
    assert "left as it was" in err
    if failure == "tls":
        assert "Authority Information Access" in err


def test_ca_bundle_adds_the_intermediate_to_certifi():
    path = il.ca_bundle()
    try:
        bundle = Path(path).read_text()
    finally:
        Path(path).unlink()
    assert bundle.startswith(Path(certifi.where()).read_text())
    assert bundle.count("-----BEGIN CERTIFICATE-----") == Path(certifi.where()).read_text().count(
        "-----BEGIN CERTIFICATE-----") + 1


def test_shipped_intermediate_is_issued_by_a_certifi_root():
    x509 = pytest.importorskip("cryptography.x509")
    [pem] = sorted(il.CERTS.glob("*.pem"))
    cert = x509.load_pem_x509_certificate(pem.read_bytes())
    assert "Sectigo Public Server Authentication CA OV R40" in cert.subject.rfc4514_string()
    issuers = []
    for part in Path(certifi.where()).read_bytes().split(b"-----BEGIN CERTIFICATE-----")[1:]:
        with warnings.catch_warnings():  # one certifi root has a serial newer cryptography releases refuse
            warnings.simplefilter("ignore")
            try:
                root = x509.load_pem_x509_certificate(b"-----BEGIN CERTIFICATE-----" + part)
            except ValueError:
                continue
        if root.subject == cert.issuer:
            issuers.append(root)
    assert issuers, "the intermediate's issuer is not in certifi"
    cert.verify_directly_issued_by(issuers[0])  # raises if the signature is not the root's


def test_collect_reuses_cached_bills_until_they_are_stale():
    from datetime import datetime, timezone
    from tracker import lobbying_il as il

    class NoFetch:
        def get(self, url):
            raise AssertionError(f"fetched {url}")

    slips, _ = il.parse_export((Path(__file__).parent / "fixtures" / "il_witness_slips_export.txt").read_text())
    for s in slips:
        s["on_bill"], s["url"] = True, "https://www.ilga.gov/x"
    cache = {"il-2025-hb-1": {"at": datetime.now(timezone.utc).isoformat(), "slips": slips}}
    by_bill, _ = il.collect(NoFetch(), {"il-2025-hb-1": (104, "HB", 1)}, cache=cache)  # nothing is fetched
    assert by_bill.get("il-2025-hb-1") == il.summarize(slips)[0] or not il.summarize(slips)[0]


# --- Slips as filed on tracked bills, with the filers' names changed ------------------------------------------------

def slip(name, firm, representing, position, when="2026-03-19 14:00", legdocid=207722, on_bill=True):
    return {"name": name, "firm": firm, "representing": representing, "position": position, "when": when, "on_bill": on_bill,
            "url": il.tab_url("HB", 4980, 166376, 18, 114, legdocid=legdocid, tabname=il.TABS[position])}


def rows(slips, entries=None, employers=()):
    known = {**il.who_is_named(slips), "employers": {il.group_key(e) for e in employers}}
    return {r["organization"]: r for r in il.summarize(slips, known, entries)[0]}


@pytest.mark.parametrize("firm", ["DHS", "IL Dept. Human Services", "DCFS", "Village of Downers Grove", "DuPage County", "University of Illinois",
                                  "Carbondale high school", "Rochester CUSD 3A", "RUSH University Medical Center", "Brown University", "D97"])
def test_a_workplace_with_nobody_represented_is_not_an_organizations_position(firm):
    assert il.organization("Avery Quinlan", firm, "") is None  # HB 4980: "IL Dept. Human Services||Proponent", from an employee
    assert il.organization("Avery Quinlan", firm, "N/A") is None


@pytest.mark.parametrize("firm", ["TechNet", "Illinois Academy of Family Physicians", "MVCC Adjunct Faculty Union", "HOPE of Ogle County", "Ekö",
                                  "Illinois Digital Educators Alliance", "Village Church of Wheaton", "Forest Hills Village MHC Resident Associatioin",
                                  "Family Resources", "Keepataw Homes LLC"])
def test_a_firm_that_is_an_organization_speaks_for_itself(firm):
    assert il.organization("Avery Quinlan", firm, "") == firm


def test_a_public_body_counts_when_some_slip_names_it():
    slips = [slip("Avery Quinlan", "Central Management Services", "", "oppose"), slip("Jun Park", "CMS", "CMS", "oppose"),
             slip("Rosa Delgado", "DHS", "", "support")]
    assert list(rows(slips)) == ["Central Management Services"]
    assert il.organization("Avery Quinlan-- Mayor of Macomb", "City of Macomb", "") == "City of Macomb"


def test_a_companys_employee_is_not_the_company():
    slips = [slip("Avery Quinlan", "Caterpillar", "", "neutral")]
    assert rows(slips, employers=["Caterpillar"]) == {}


def test_organizations_that_read_like_people():
    assert il.organization("Avery Quinlan", "Public Citizen", "Public Citizen") == "Public Citizen"  # SB 150
    assert il.organization("Apart Research", "Ashgro Inc.", "Apart Research") == "Apart Research"  # HB 3506
    # HB 4248: the lobbyist typed his own name, misspelled; on HB 3506 he named the Chamber.
    slips = [slip("Avery Quinlan", "Chamber of Progress", "Avery Quinlann", "oppose"),
             slip("Avery Quinlan", "Chamber of Progress", "Chamber of Progress", "oppose", "2025-03-20 10:00")]
    assert rows(slips[:1]) == {} and rows(slips)["Chamber of Progress"]["date"] == "2026-03-19"


@pytest.mark.parametrize("representing", [
    "self, students and teachers", "Selfu", "sefl", "Quentin Reul, Ph.D.", "Nina Corwin, MA, LCSW", "60618-1604", "home", "Consultant",
    "Please sponsor SB 3735 instead. Biometric data is the most unique kind of data", "Sangamon Valley Parent", "Educator, NEA"])
def test_people_descriptions_and_placeholders_are_not_organizations(representing):
    assert il.organization("Avery Quinlan", "Self", representing) is None


def test_self_typed_next_to_an_organization():
    assert il.organization("Avery Quinlan", "", "Self, Carmenta Education") == "Carmenta Education"
    assert il.organization("Avery Quinlan", "", "Love is Key Counseling PLLC; Self") == "Love is Key Counseling PLLC"


def test_a_tie_goes_to_the_position_most_slips_give():
    # SB 317: TechNet filed against it three times, and once for it by mistake at the last hearing.
    slips = [slip("Jun Park", "Anderson Legislative Consulting Ltd.", "TechNet", "oppose", "2026-05-13 14:00", 210930, False),
             slip("Avery Quinlan", "TechNet", "", "oppose", "2026-05-20 14:30", 211135, False),
             slip("Avery Quinlan", "TechNet", "", "support", "2026-05-27 10:00", 197589),
             slip("Avery Quinlan", "TechNet", "", "oppose", "2026-05-27 10:00", 197589)]
    r = rows(slips)["TechNet"]
    assert (r["position"], r["date"]) == ("oppose", "2026-05-27") and "comment" not in r and r["source_url"].endswith("tabname=opp")
    # HB 3021: against and no position at one hearing, and nothing else to go by.
    r = rows([slip("Jun Park", "Illinois Broadband & Cable Association", "Illinois Broadband & Cable Association", p) for p in ("oppose", "neutral")])
    assert r["Illinois Broadband & Cable Association"]["position"] == "neutral" and r["Illinois Broadband & Cable Association"]["comment"] == il.TIED


def test_an_earlier_side_is_kept_when_the_latest_position_is_neutral():
    # HB 4248: the insurers' council under two spellings.
    slips = [slip("Avery Quinlan", "", "ILLINOIS LIFE & HEALTH INSURANCE COUNCIL", "oppose", "2026-03-24 16:00"),
             slip("Avery Quinlan", "", "ILLINOIS LIFE & HEALTH INSURANCE COUNCIL", "oppose", "2026-05-21 10:00", 211000, False),
             slip("Avery Quinlan", "IL Life and Health Insurance Council", "", "neutral", "2026-05-22 08:00", 211050, False)]
    [r] = rows(slips).values()
    assert (r["position"], r["date"], r["earlier"]) == ("neutral", "2026-05-22", {"position": "oppose", "until": "2026-05-21"})
    [r] = rows(slips[:2]).values()
    assert "earlier" not in r


def test_curated_entries_name_the_organization_or_nobody():
    slips = [slip("Avery Quinlan", "Sarah's Inn", "Domestic Violence", "support"), slip("Jun Park", "Brady and Peck LLC", "", "oppose")]
    assert list(rows(slips, {("sarah's inn", "domestic violence"): "Sarah's Inn", ("brady and peck llc", ""): None})) == ["Sarah's Inn"]


def test_the_curated_file(tmp_path):
    c = il.load_curated()
    assert c["since"]["il-2025-sb-1920"] == "2025-05-08" and 211419 in c["skip"]
    assert c["entries"][("il-2025-hb-1806", "iarf", "community mental health providers")] == "Illinois Association of Rehabilitation Facilities"
    doc = json.loads(il.CURATED.read_text(encoding="utf-8"))
    assert all(e["why"] for e in doc["entries"] + doc["dropped_amendments"] + list(doc["became_ai_bills"].values())) and all(doc["employers"].values())
    bad = tmp_path / "c.json"
    for text_ in ("{", "{}", '{"became_ai_bills": {}, "dropped_amendments": [{}], "entries": [], "employers": {}}'):
        bad.write_text(text_)
        with pytest.raises(il.SourceError):
            il.load_curated(bad)


def test_slips_from_before_a_bill_was_about_ai_and_on_tabled_amendments_are_left_out():
    from datetime import datetime, timezone

    class NoFetch:
        def get(self, url):
            raise AssertionError(f"fetched {url}")

    now = datetime.now(timezone.utc).isoformat()
    cache = {"il-2025-sb-1920": {"at": now, "slips": [  # an American Sign Language bill until May 8, 2025
                 slip("Jun Park", "Illinois Network of Centers for Independent Living", "Illinois Network of Centers for Independent Living", "oppose", "2025-04-30 14:00"),
                 slip("Avery Quinlan", "OpenAI", "OpenAI", "support", "2025-05-14 15:00", 205000, False)]},
             "il-2025-hb-2949": {"at": now, "slips": [slip("Jun Park", "IARF", "Community I/DD and BH Providers", "support", "2026-05-31 10:00", 211419, False)]}}
    by_bill, _ = il.collect(NoFetch(), {"il-2025-sb-1920": (104, "SB", 1920), "il-2025-hb-2949": (104, "HB", 2949)}, cache=cache)
    assert {b: [r["organization"] for r in v] for b, v in by_bill.items()} == {"il-2025-sb-1920": ["OpenAI"]}
