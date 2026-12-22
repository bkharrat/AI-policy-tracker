"""Offline checks of tracker.lobbying_md against a witness sign-up page in the site's exact markup (fictional names)."""
import json
import re
from pathlib import Path

import pytest
import requests

import tracker.lobbying_md as md

FIXTURE = Path(__file__).parent / "fixtures" / "md_witness_signup_sample.html"
URL = "https://mgaleg.maryland.gov/mgawebsite/Legislation/WitnessSignup/HB0956?ys=2025RS"
EMPTY_URL = "https://mgaleg.maryland.gov/mgawebsite/Legislation/WitnessSignup/SB0008?ys=2026RS"
TRACKED = {"md-2025-hb-956": ("HB956", "2025 Regular Session"), "md-2026-sb-8": ("SB8", "2026 Regular Session")}


def page() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def without_hearings(html: str, bill: str = "SB0008", ys: str = "2026RS") -> str:
    """The page of a bill that had no hearing: no <h5> under the title and an empty table."""
    html = re.sub(r"\s*<h5>[^<]*</h5>", "", html)
    html = re.sub(r"<tbody>.*</tbody>", "<tbody>\n                    </tbody>", html, flags=re.S)
    return html.replace("HB0956?ys=2025RS", f"{bill}?ys={ys}").replace(">HB0956<", f">{bill}<")


def bills_dir(tmp_path: Path, records: dict = TRACKED) -> Path:
    d = tmp_path / "bills"
    d.mkdir(parents=True)
    for rid, (identifier, session) in records.items():
        (d / f"{rid}.json").write_text(json.dumps({"id": rid, "identifier": identifier, "session": session}))
    (d / "ca-2025-sb-53.json").write_text(json.dumps({"id": "ca-2025-sb-53", "identifier": "SB53",
                                                      "session": "2025-2026 Regular Session"}))
    return d


def e(org, position, date, lobbyist, url=URL):
    return {"organization": org, "position": position, "date": date, "lobbyist": lobbyist, "source_url": url}


EXPECTED = [
    e("Bayside Robotics Council", "amend", "2025-03-20", "Sato, Wren"),
    e("CHESAPEAKE WIDGET GUILD", "oppose", "2025-03-20", "Marsh, Odette"),
    e("Office of the Widget Commissioner", "neutral", "2025-03-20", "Halloway, Brisa"),
    e("Patuxent Data Coalition", "support", "2025-02-18", "Abernathy, Rue"),
    e("Severn Tenants Union", "support", "2025-03-20", "Grieve, Hollis"),
]


def test_fixture_has_the_real_layout():
    html = page()
    assert '<table id="legislationTestimony"' in html and '<meta charset="utf-8" />' in html
    assert re.findall(r"<th>([^<]*)</th>", html) == ["Name", "Organization", "Position", "Testimony", "Committee"]
    assert '<h4><a href="/mgawebsite/Legislation/Details/HB0956?ys=2025RS">HB0956</a>' in html
    assert re.findall(r"<h5>([^<]*)</h5>", html) == ["Economic Matters 2/18/2025 1:00:00 PM", "Finance 3/20/2025 1:30:00 PM"]
    assert set(re.findall(r"<td>(FAV|UNF|FWA|INFO|N/A)</td>", html)) == {"FAV", "UNF", "FWA", "INFO", "N/A"}


@pytest.mark.parametrize("text,want", [
    ("HB0956", ("HB", 956)), ("HB956", ("HB", 956)), ("sb 8", ("SB", 8)), ("HJ0001", ("HJ", 1)),
    (" SB0008 ", ("SB", 8)), ("HB", None), ("956", None), ("", None),
])
def test_bill_key(text, want):
    assert md.bill_key(text) == want


@pytest.mark.parametrize("session,want", [
    ("2025 Regular Session", "2025RS"), ("2026 Regular Session", "2026RS"), ("2026 Special Session 1", "2026S1"),
    ("2021 1st Special Session", "2021S1"), ("2021 First Special Session", "2021S1"),
    ("2026 Special Session", None), ("Regular Session", None), ("", None),
])
def test_session_code(session, want):
    assert md.session_code(session) == want


def test_page_url_pads_the_number_to_four_digits():
    # HB956 without padding redirects to the site's not-found page.
    assert md.page_url("HB956", "2025 Regular Session") == URL
    assert md.page_url("SB8", "2026 Regular Session") == EMPTY_URL
    assert md.page_url("HB2100", "2026 Special Session 1").endswith("/WitnessSignup/HB2100?ys=2026S1")
    assert md.page_url("HB956", "2026 Special Session") is None
    assert md.page_url("", "2025 Regular Session") is None


def test_parse_page_reads_every_signup():
    rows = md.parse_page(page(), "HB956")
    assert len(rows) == 16
    assert rows[1] == {"name": "Marsh, Odette", "organization": "Chesapeake Widget Guild", "code": "FWA",
                       "committee": "ECM", "date": "2025-02-18"}
    assert rows[5]["organization"] == "Severn Tenants Union"  # the double space is collapsed
    assert {r["committee"]: r["date"] for r in rows} == {"ECM": "2025-02-18", "FIN": "2025-03-20"}
    assert rows[14] == {"name": "Testimony, All", "organization": "", "code": "N/A", "committee": "FIN",
                        "date": "2025-03-20"}


def test_positions_from_the_fixture():
    stats = md.new_stats()
    assert md.positions(md.parse_page(page(), "HB956"), URL, stats) == EXPECTED
    assert (stats["positions read"], stats["no position"], stats["individuals"]) == (15, 1, 7)


def test_latest_hearing_wins_and_a_side_beats_information():
    out = {x["organization"].casefold(): x for x in md.positions(md.parse_page(page(), "HB956"), URL, md.new_stats())}
    # Guild: FWA at the House hearing, then UNF in the Senate (spelled in capitals there).
    assert (out["chesapeake widget guild"]["position"], out["chesapeake widget guild"]["date"]) == ("oppose", "2025-03-20")
    # Severn Tenants Union: UNF in the House, FAV in the Senate.
    assert out["severn tenants union"]["position"] == "support"
    # Patuxent Data Coalition: INFO and FAV at the same hearing; the side wins.
    assert (out["patuxent data coalition"]["position"], out["patuxent data coalition"]["lobbyist"]) == ("support", "Abernathy, Rue")


@pytest.mark.parametrize("name,org,want", [
    ("Delegate Quill, Delegate Quill", "", True), ("Pell, Corwin", "Corwin Pell", True),
    ("Okonkwo, Bede", "Bede Okonkwo, self", True), ("Dunmore, Ida", "self", True), ("Dunmore, Ida", "SELF.", True),
    ("Ravel, Juno", "N/A", True), ("Ravel, Juno", "None", True), ("Vance, Tamsin", "Retired", True),
    ("Vance, Tamsin", "Concerned Citizen", True), ("Vance, Tamsin", "Year", True), ("Vance, Tamsin", "-", True),
    ("Jordan, Lisae C", "Lisae Jordan", True),
    ("Marsh, Odette", "Chesapeake Widget Guild", False), ("Carrington, Darrell", "Carrington", False),
    ("Carrington, Darrell", "Carrington & Associates, LLC", False), ("Howard County, Staff", "Board of Education of Howard County", False),
    ("Quill, Senator Ames", "Maryland Senate", False), ("Sato, Wren", "1199 Widget Workers East", False),
])
def test_is_individual(name, org, want):
    assert md.is_individual(name, org) is want


@pytest.mark.parametrize("org, want", [
    ("Speaker, Maryland House of Delegates", True), ("Maryland Senate", True), ("Maryland State Senator", True),
    ("Maryland House of Delegates", True), ("Delegate Solomon", True), ("Senator", True), ("State Delegate", True),
    ("Maryland General Assembly", True), ("Office of Delegate Joe Vogel", True), ("Speaker's Staff", True),
    ("House of Ruth Maryland", False), ("Maryland Legislative Coalition", False), ("Senate Park Neighbors", False),
    ("Maryland Department of Health", False)])
def test_is_legislator(org, want):
    assert md.is_legislator(org) is want


def test_legislators_are_not_organizations():
    rows = [{"name": "A B", "organization": o, "code": "FAV", "committee": "JUD", "date": "2026-02-01"}
            for o in ("Maryland Senate", "House of Ruth Maryland")]
    got = md.positions(rows, "u", md.new_stats())
    assert [r["organization"] for r in got] == ["House of Ruth Maryland"]


def test_one_hearing_dates_every_committee_on_the_page():
    # A joint hearing (Appropriations with Ways and Means) has one heading and two committee codes.
    html = page().replace("<h5>Finance 3/20/2025 1:30:00 PM</h5>", "")
    rows = md.parse_page(html, "HB956")
    assert {r["date"] for r in rows} == {"2025-02-18"}
    out = md.positions(rows, URL, md.new_stats())
    assert [(x["organization"], x["position"], x["date"]) for x in out][:2] == [
        ("Bayside Robotics Council", "amend", "2025-02-18"), ("Chesapeake Widget Guild", "amend", "2025-02-18")]


def test_unknown_committee_on_a_bill_with_two_hearings_is_dropped():
    html = page().replace("<td>FIN</td>", "<td>XYZ</td>")
    stats = md.new_stats()
    out = md.positions(md.parse_page(html, "HB956"), URL, stats)
    assert [(x["organization"], x["position"], x["date"]) for x in out] == [
        ("Chesapeake Widget Guild", "amend", "2025-02-18"), ("Patuxent Data Coalition", "support", "2025-02-18"),
        ("Severn Tenants Union", "oppose", "2025-02-18")]
    assert stats["hearing not identified"] == 4 and stats["unknown committees"] == {"XYZ"}


def test_two_hearings_of_one_committee_are_not_guessed_between():
    html = page().replace("<h5>Finance 3/20/2025 1:30:00 PM</h5>", "<h5>Economic Matters 3/20/2025 1:30:00 PM</h5>")
    rows = md.parse_page(html, "HB956")
    assert {r["date"] for r in rows} == {None}


def test_a_bill_without_hearings_has_no_rows():
    assert md.parse_page(without_hearings(page()), "SB8") == []


def test_changed_layout_is_an_error():
    html = page()
    with pytest.raises(md.SourceError, match="no table"):
        md.parse_page(html.replace('id="legislationTestimony"', 'id="testimony"'), "HB956")
    with pytest.raises(md.SourceError, match="Organization"):
        md.parse_page(html.replace("<th>Organization</th>", "<th>Affiliation</th>"), "HB956")
    with pytest.raises(md.SourceError, match="not HB957"):
        md.parse_page(html, "HB957")
    with pytest.raises(md.SourceError, match="no hearing heading"):
        md.parse_page(re.sub(r"<h5>[^<]*</h5>", "", html), "HB956")
    with pytest.raises(md.SourceError, match="not understood"):
        md.parse_page(html.replace("2/18/2025 1:00:00 PM", "February 18, 2025"), "HB956")
    with pytest.raises(md.SourceError, match="Position column"):
        md.collect({"md-2025-hb-956": TRACKED["md-2025-hb-956"]},
                   lambda url: re.sub(r"<td>(FAV|UNF|FWA|INFO|N/A)</td>", "<td>Favorable</td>", html))
    with pytest.raises(md.SourceError, match="the page is for None"):
        md.parse_page("<html><body><table id='legislationTestimony'><tr><th>Name</th><th>Organization</th>"
                      "<th>Position</th><th>Committee</th></tr></table></body></html>", "HB956")


def test_collect_reads_one_page_per_tracked_bill():
    seen = []

    def get(url):
        seen.append(url)
        return page() if url == URL else without_hearings(page())
    records = dict(TRACKED, **{"md-2026s1-hb-2100": ("HB2100", "2026 Special Session")})
    by_bill, stats = md.collect(records, get)
    assert by_bill == {"md-2025-hb-956": EXPECTED}
    assert seen == [URL, EMPTY_URL]
    assert stats["pages"] == 2 and stats["unsupported records"] == ["md-2026s1-hb-2100"]


class FakeResponse:
    def __init__(self, status=200, content=b""):
        self.status_code, self.content = status, content


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_fetcher_waits_a_second_between_requests(monkeypatch):
    clock, sleeps = [100.0], []
    monkeypatch.setattr(md.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(md.time, "sleep", lambda s: (sleeps.append(s), clock.__setitem__(0, clock[0] + s)))
    http = FakeSession([FakeResponse(content=page().encode("utf-8"))] * 3)
    get = md.Fetcher(http)
    assert get(URL) == page()
    clock[0] += 0.25
    get(URL)
    clock[0] += 5
    get(URL)
    assert sleeps == [0.75, 0.0]
    assert all(kw["allow_redirects"] is False for _, kw in http.calls)


def test_fetcher_failures(monkeypatch):
    monkeypatch.setattr(md.time, "sleep", lambda s: None)
    # A bill the site does not have answers 302 to /mgawebsite/Error/NotFound.
    get = md.Fetcher(FakeSession([FakeResponse(302), FakeResponse(500), requests.ConnectionError("reset")]))
    for want in ("HTTP 302", "HTTP 500", "reset"):
        with pytest.raises(md.SourceError, match=want):
            get(URL)


def test_fetcher_decodes_utf8(monkeypatch):
    html = page().replace("Bayside Robotics Council", "Bayside Robótica Council")
    get = md.Fetcher(FakeSession([FakeResponse(content=html.encode("utf-8"))]))
    assert "Bayside Robótica Council" in get(URL)


def fake_fetcher(monkeypatch, get):
    monkeypatch.setattr(md, "Fetcher", lambda: get)


def test_main_writes_output(tmp_path, monkeypatch, capsys):
    fake_fetcher(monkeypatch, lambda url: page() if url == URL else without_hearings(page()))
    out = tmp_path / "state_lobbying" / "md.json"
    assert md.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    assert list(doc) == ["state", "source", "source_url", "retrieved_at", "kinds", "note", "by_bill"]
    assert doc["state"] == "MD" and doc["kinds"] == ["positions"] and doc["retrieved_at"].endswith("Z")
    assert doc["source_url"].startswith("https://mgaleg.maryland.gov/")
    assert doc["by_bill"] == {"md-2025-hb-956": EXPECTED}
    assert set(doc["by_bill"]) <= {p.stem for p in (tmp_path / "bills").glob("*.json")}
    assert {x["position"] for rows in doc["by_bill"].values() for x in rows} <= {
        "support", "oppose", "amend", "neutral", "monitor", "lobbied"}
    assert "5 organizations' positions on 1 of 2 tracked bills" in capsys.readouterr().out
    assert not list(out.parent.glob("*.tmp"))


@pytest.mark.parametrize("failure", ["redirect", "layout", "wrong bill"])
def test_main_keeps_previous_output_on_failure(tmp_path, monkeypatch, capsys, failure):
    out = tmp_path / "md.json"
    out.write_text('{"previous": true}')
    if failure == "redirect":  # the first bill reads fine, the second redirects to the not-found page
        monkeypatch.setattr(md.time, "sleep", lambda s: None)
        http, real = FakeSession([FakeResponse(content=page().encode("utf-8")), FakeResponse(302)]), md.Fetcher
        monkeypatch.setattr(md, "Fetcher", lambda: real(http))
    elif failure == "layout":
        fake_fetcher(monkeypatch, lambda url: "<html><body>Service unavailable</body></html>")
    else:
        fake_fetcher(monkeypatch, lambda url: page())  # every address answers with HB0956's page
    assert md.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out)]) == 1
    assert out.read_text() == '{"previous": true}'
    assert "left as it was" in capsys.readouterr().err


def row(name, org, code, date="2026-03-04", committee="FIN"):
    return {"name": name, "organization": org, "code": code, "committee": committee, "date": date}


@pytest.mark.parametrize("codes, want", [
    (["FWA", "FAV"], "amend"),  # SB 797 (2026): the State Dental Association's two witnesses; its letter asks for amendments
    (["UNF", "FWA"], "amend"),  # HB 1250 (2026): the Maryland Bankers Association's two lobbyists
    (["FAV", "FAV", "UNF"], "support"), (["FAV", "UNF"], "neutral"), (["INFO", "UNF"], "oppose"), (["INFO"], "neutral")])
def test_one_hearing_with_two_positions(codes, want):
    rows = [row(f"Witness {i}", "Maryland State Dental Association", c) for i, c in enumerate(codes)]
    assert [r["position"] for r in md.positions(rows, "u", md.new_stats())] == [want]


def test_an_earlier_side_is_kept_when_the_latest_position_is_not_one():
    # SB 387 (2026): opposed in the Senate, then asked for amendments in the House.
    got = md.positions([row("locklair, cailey", "Maryland Retailers Association", "UNF", "2026-02-17"),
                        row("locklair, cailey", "Maryland Retailers Association", "FWA", "2026-03-31", "ECM")], "u", md.new_stats())
    assert got == [{"organization": "Maryland Retailers Association", "position": "amend", "date": "2026-03-31", "lobbyist": "locklair, cailey",
                    "source_url": "u", "earlier": {"position": "oppose", "until": "2026-02-17"}}]
    # HB 1563 (2026): opposed in the House, for it in the Senate: the latest side stands alone.
    got = md.positions([row("Taylor, Allison", "Kaiser Permanente", "UNF", "2026-03-04"),
                        row("Taylor, Allison", "Kaiser Permanente", "FAV", "2026-03-25")], "u", md.new_stats())
    assert got[0]["position"] == "support" and "earlier" not in got[0]


def test_two_spellings_of_one_organization_are_one():
    got = md.positions([row("Kinnally, Kevin", "Maryland Association of Counties (MACo)", "UNF", "2026-02-05"),
                        row("White, Virginia", "Maryland Association of Counties", "INFO", "2026-04-07")], "u", md.new_stats())
    assert [(r["position"], r["earlier"]) for r in got] == [("neutral", {"position": "oppose", "until": "2026-02-05"})]


@pytest.mark.parametrize("org", ["CASA intern", "CCAN Volunteer", "Student at Calvert High School", "MGA", "HCAS", "Montgomery County Councilmember"])
def test_people_and_job_titles_are_not_organizations(org):
    assert md.positions([row("bobrowski, anya", org, "FAV")], "u", md.new_stats()) == []


def test_testimony_says_whom_a_witness_spoke_for():
    t, stats = md.load_testimony(), md.new_stats()
    rows = [row("durkin, margaret", "", "UNF", "2026-03-03", "ECM"),  # TechNet's letterhead
            row("Garagiola, Rob", "Compass Advocacy", "UNF", "2026-02-10", "ECM"),  # a lobbying firm: the letter is Uber's
            row("Guzzone, Pam", "MGA", "FAV", "2026-03-05", "HLT")]  # a delegate
    got = [md.name_speakers([r], rid, "2026RS", t, stats) for r, rid in zip(rows, ("md-2026-hb-1250", "md-2026-hb-148", "md-2026-hb-1153"))]
    assert [[r["organization"] for r in g] for g in got] == [["TechNet"], ["Uber Technologies, Inc."], []]
    assert not stats["to read"] and len(stats["testimony used"]) == 3
    # A joint letter gives each organization it names.
    joint = md.name_speakers([row("Kauffman, Danna", "", "FAV", "2026-03-04")], "md-2026-sb-797", "2026RS", t, stats)
    assert len(joint) == 4 and joint[0]["organization"] == "MedChi"


def test_a_blank_signup_is_not_guessed():
    t, stats = md.load_testimony(), md.new_stats()
    # Filed no letter, but she always speaks for TechNet.
    assert md.name_speakers([row("durkin, margaret", "", "UNF", "2026-03-26")], "md-2026-hb-952", "2026RS", t, stats)[0]["organization"] == "TechNet"
    # A lobbyist with several clients on a bill the file does not cover: left blank and reported.
    assert md.name_speakers([row("Kauffman, Danna", "", "FAV", "2026-03-04")], "md-2026-sb-1", "2026RS", t, stats)[0]["organization"] == ""
    # TechNet's lobbyist in a later session: people change jobs.
    assert md.name_speakers([row("durkin, margaret", "", "UNF", "2027-02-01")], "md-2027-hb-1", "2027RS", t, stats)[0]["organization"] == ""
    assert stats["to read"] == ["md-2026-sb-1 2026-03-04 Kauffman, Danna", "md-2027-hb-1 2027-02-01 durkin, margaret"]


def test_every_testimony_entry_has_its_evidence():
    doc = json.loads(md.TESTIMONY.read_text(encoding="utf-8"))
    for e in doc["signups"]:
        assert re.fullmatch(r"md-\d{4}-[a-z]+-\d+", e["bill"]) and re.fullmatch(r"\d{4}-\d\d-\d\d", e["date"]), e
        assert e.get("why") if not e["organizations"] or "quote" not in e else e["url"].startswith("https://mgaleg.maryland.gov/cmte_testimony/"), e


def test_a_broken_testimony_file_is_an_error(tmp_path):
    bad = tmp_path / "t.json"
    for text in ("{", '{"signups": [{"bill": "md-2025-hb-1"}], "regulars": []}'):
        bad.write_text(text)
        with pytest.raises(md.SourceError):
            md.load_testimony(bad)
