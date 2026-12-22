import json
from pathlib import Path

import pytest

from tracker import lobbying_wa as wa

FIXTURE = Path(__file__).parent / "fixtures" / "wa_bill_report_sample.htm"

# Cut from the Senate report on HB 1170, 1170-S2.E SBR APS 26: two committees, each with its own list.
SENATE_1170 = """<p>Committee Activity: Environment, Energy &amp; Technology: 2/20/26, 2/24/26 [DPA-WM, w/oRec].</p>
<p>Ways &amp; Means: 2/27/26, 3/02/26 [DPA, w/oRec].</p><p>Brief Summary of Bill</p>
<p>Persons Testifying (Environment, Energy &amp; Technology): PRO: Representative Clyde Shavers, Prime Sponsor; Jai
Jaisimha, Transparency Coalition.ai; Danica Noble; Carissa Larsen, Washington State Labor Council, AFL-CIO.</p>
<p>CON: Amy Harris, Washington Technology Industry Association; Max Martin, Association of Washington Business.</p>
<p>Persons Signed In To Testify But Not Testifying (Environment, Energy &amp; Technology): No one.</p>
<p>Staff Summary of Public Testimony (Ways &amp; Means): PRO: This draft is focused. OTHER: WaTech lacks resources.</p>
<p>Persons Testifying (Ways &amp; Means): PRO: Amy Harris, Washington Technology Industry Association; Rose Feliciano,
TechNet; Artemii Remizov.</p><p>OTHER: Joshua Johnston, WaTech.</p>
<p>Persons Signed In To Testify But Not Testifying (Ways &amp; Means): No one.</p>"""
# Cut from the House reports on HB 1833 (everyone in support, so the list has no label) and HB 1170 (heard in both years).
HOUSE_1833 = """<p>Committee Activity: Appropriations: 2/25/25, 2/27/25 [DPS], 1/26/26, 2/2/26 [DP2S].</p><p>Brief Summary</p>
<p>Staff Summary of Public Testimony:</p><p>(In support) This legislation is in response to the AI Task Force.</p>
<p>(Opposed) None.</p><p>Persons Testifying: Representative Michael Keaton, prime sponsor; Kevin Frazier, The Abundance
Institute; and Crystal Leatherman, Washington Retail Association.</p>
<p>Persons Signed In To Testify But Not Testifying: None.</p>"""
HOUSE_1170 = """<p>Committee Activity: Technology, Economic Development, &amp; Veterans: 1/17/25, 1/28/25 [DPS], 1/14/26,
1/16/26 [DP2S]; Appropriations: 1/26/26, 2/2/26 [DP2S(TEDV)].</p><p>Brief Summary</p>
<p>Persons Testifying (Technology, Economic Development, &amp; Veterans): (In support) Jai Jaisimha, Transparency
Coalition.ai; and Yale Moon. (Opposed) Max Martin, Association of Washington Business; and Amy Harris, WA TECHNOLOGY
INDUSTRY ASSN. (Other) Rose Feliciano, TechNet.</p><p>Persons Testifying (Appropriations): Amy Harris.</p>"""
WTIA = "Washington Technology Industry Association"


def test_parse_bill_report():
    rows = wa.parse(FIXTURE.read_text())
    assert {d for _, _, d in rows} == {"2025-03-17"}  # the hearing, not the vote on 3/31/25
    got = {(o, p) for o, p, _ in rows}
    assert ("Cascade Policy Lab", "support") in got and ("Rainier Tech Alliance", "support") in got
    assert ("Evergreen Liberty Fund", "oppose") in got and ("Association of Example Business", "neutral") in got
    assert len(rows) == 5  # legislators and individuals are left out


def test_senate_lists():
    assert wa.parse(SENATE_1170) == [
        ("Transparency Coalition.ai", "support", "2026-02-20"),
        ("Washington State Labor Council, AFL-CIO", "support", "2026-02-20"),
        (WTIA, "oppose", "2026-02-20"), ("Association of Washington Business", "oppose", "2026-02-20"),
        (WTIA, "support", "2026-02-27"), ("TechNet", "support", "2026-02-27"), ("WaTech", "neutral", "2026-02-27")]


def test_two_days_of_one_senate_committee():
    html = ("<p>Committee Activity: Labor &amp; Commerce: 3/28/25, 3/31/25, 4/01/25 [DPA-WM, DNP].</p><p>Brief Summary</p>"
            "<p>Persons Testifying (March 28, 2025): PRO: Christine Reid, IBEW 77.</p>"
            "<p>Persons Testifying (March 31, 2025): CON: Eric ffitch, Washington Public Ports Association.</p>")
    assert wa.parse(html) == [("IBEW 77", "support", "2025-03-28"),
                              ("Washington Public Ports Association", "oppose", "2025-03-31")]


def test_unlabelled_house_list_takes_the_only_side_in_the_summary():
    assert wa.parse(HOUSE_1833) == [("The Abundance Institute", "support", "2026-01-26"),
                                    ("Washington Retail Association", "support", "2026-01-26")]


def test_unlabelled_list_without_one_clear_side_is_left_out(capsys):
    assert wa.parse(HOUSE_1833.replace("(Opposed) None.", "(Opposed) It costs too much.")) == []
    assert "no side given" in capsys.readouterr().err
    # SB 5105: people who only signed in, with no label, took no recorded side
    html = ("<p>Committee Activity: Community Safety: 2/19/26.</p><p>Persons Signed In To Testify But Not Testifying: "
            "Kai Bjordahl, Legislative Youth Advisory Council; and Leah Hong.</p>")
    assert wa.parse(html) == []


def test_each_committee_has_its_own_hearing_date():
    rows = wa.parse(HOUSE_1170)
    assert {d for _, _, d in rows} == {"2026-01-14"}  # testimony given in 2026, not at the first hearing in 2025
    assert [(o, p) for o, p, _ in rows] == [
        ("Transparency Coalition.ai", "support"), ("Association of Washington Business", "oppose"),
        (WTIA, "oppose"), ("TechNet", "neutral")]


def test_changed_layout_is_an_error():
    with pytest.raises(wa.SourceError, match="unknown label"):
        wa.parse(SENATE_1170.replace("OTHER: Joshua", "CONCERNS: Joshua"))
    with pytest.raises(wa.SourceError, match="unknown label"):
        wa.parse(HOUSE_1170.replace("(Other) Rose", "(With concerns) Rose"))
    with pytest.raises(wa.SourceError, match="no hearing date"):
        wa.parse(HOUSE_1833.replace("Committee Activity", "Activity"))
    # a later Senate report can leave out an earlier committee's dates; another report on the bill has them
    short = SENATE_1170.replace("Environment, Energy &amp; Technology: 2/20/26, 2/24/26 [DPA-WM, w/oRec].", "")
    assert wa.parse(short, {"Environment, Energy & Technology": ["2026-02-20"]}) == wa.parse(SENATE_1170)


def test_biennium():
    assert wa.biennium(2025) == "2025-26" and wa.biennium(2026) == "2025-26" and wa.biennium(2027) == "2027-28"


def test_strip_title():
    assert wa.strip_title("Executive Director, The Carson J. Bride Effect") == "The Carson J. Bride Effect"
    assert wa.strip_title("Senior Science Advisor, American Psychological Association") == "American Psychological Association"
    assert wa.strip_title("CEO, Proliance Surgeons") == "Proliance Surgeons"
    assert wa.strip_title("Esq., Black Education Strategy Roundtable") == "Black Education Strategy Roundtable"
    assert wa.strip_title("Center for Digital Youth, University of Washington") == "Center for Digital Youth, University of Washington"
    assert wa.strip_title("DO, WA State Medical Assn") == "WA State Medical Assn"
    assert wa.strip_title("Mayor, City of Kenmore") == "City of Kenmore"
    assert wa.strip_title("City of Port Orchard, Mayor") == "City of Port Orchard"


@pytest.mark.parametrize("entry, orgs", [
    ("Danica Noble", ()),
    ("Stephanie Hansen, DO", ()),  # HB 1566: a degree
    ("State Policy Manager, West", ()),  # HB 2157: the rest of the title of the witness before
    ("Zachary McKay, Lake Washington High School", ()),  # HB 1168: a single witness's school
    ("Kimiko Low, Lake Washington High School, Capitol Classroom", ()),
    ("LaDon Linde, Yakima County Commissioner", ()), ("Jared Nieuwenhuis, City of Bellevue Councilmember", ()),
    ("Mandy Zylstra, Elementary School Teacher", ()),
    ("Sonja Hardenbrook, WDA and WACDL", (wa.WDA, wa.WACDL)),
    ("Ramona Brandes, Washington Defender Association/Washington Association of Criminal Defense Lawyers", (wa.WDA, wa.WACDL)),
    ("Rowland Thompson, Allied Daily Newspapers and WSABroadcasters",
     ("Allied Daily Newspapers", "Washington State Association of Broadcasters")),
    ("Morgan Irwin, AWB", ("Association of Washington Business",)),
    ("James McMahan, WA Assoc Sheriffs & Police Chiefs", ("Washington Association of Sheriffs and Police Chiefs",)),
    ("Jessica Vittorio, VusionGroup Inc..", ("VusionGroup Inc",)),
    ("John Marshall, UFCW 3000", ("UFCW 3000",)),
])
def test_organizations(entry, orgs):
    assert wa.organizations(entry) == orgs


class FakeSession:
    """Serves reports by chamber: {"House": {"1170 HBR TEDV 26.htm": html}, "Senate": {...}}."""

    def __init__(self, reports):
        self.reports = reports

    def get(self, url, **_):
        chamber, name = wa.unquote(url).rsplit("/", 2)[-2:]
        text = self.reports[chamber].get(name) if name else "".join(f'<A HREF="/x/{chamber}/{n}">' for n in self.reports[chamber])

        def check():
            if text is None:
                raise wa.requests.HTTPError("404")
        return type("R", (), {"status_code": 200, "text": text, "content": (text or "").encode(), "raise_for_status": staticmethod(check)})()


def run(tmp_path, monkeypatch, reports):
    (tmp_path / "wa-2025-hb-1170.json").write_text(json.dumps({"id": "wa-2025-hb-1170"}))
    monkeypatch.setattr(wa.time, "sleep", lambda s: None)
    return wa.build(tmp_path, FakeSession(reports))


def test_build_keeps_the_latest_position_from_either_chamber(tmp_path, monkeypatch):
    got = run(tmp_path, monkeypatch, {"House": {"1170-S2.E HBR SA 26.htm": HOUSE_1170}, "Senate": {"1170-S2.E SBR APS 26.htm": SENATE_1170}})
    rows = {r["organization"]: r for r in got["wa-2025-hb-1170"]}
    assert (rows["TechNet"]["position"], rows["TechNet"]["date"]) == ("support", "2026-02-27")
    assert (rows[WTIA]["position"], rows[WTIA]["date"]) == ("support", "2026-02-27")
    assert "/Senate/" in rows[WTIA]["source_url"] and "earlier" not in rows[WTIA]
    assert rows["Association of Washington Business"]["date"] == "2026-02-20"


def test_earlier_side_is_kept_when_the_latest_is_other():
    row = {"organization": "Premera Blue Cross", "lobbyist": None, "source_url": "u"}  # SB 5395
    got = wa.merge([{**row, "position": "neutral", "date": "2026-02-18"}, {**row, "position": "oppose", "date": "2025-02-07"}])
    assert got == [{**row, "position": "neutral", "date": "2026-02-18", "earlier": {"position": "oppose", "until": "2025-02-07"}}]


def test_build_stops_when_a_chamber_cannot_be_read(tmp_path, monkeypatch):
    unreadable = SENATE_1170.replace("PRO:", "For -").replace("CON:", "Against -").replace("OTHER:", "Else -")
    with pytest.raises(wa.SourceError, match="Senate"):
        run(tmp_path, monkeypatch, {"House": {"1170 HBR.htm": HOUSE_1170}, "Senate": {"1170 SBR.htm": unreadable}})
    with pytest.raises(wa.SourceError, match="no testimony"):
        run(tmp_path, monkeypatch, {"House": {}, "Senate": {}})
