"""Offline checks of tracker.lobbying_ct against a testimony list in the endpoint's exact format (fictional names)."""
import json
from pathlib import Path

import pytest

import tracker.lobbying_ct as ct

FIXTURE = Path(__file__).parent / "fixtures" / "ct_testimony_sample.json"


def rows() -> list[dict]:
    return json.loads(json.loads(FIXTURE.read_text())["d"])


@pytest.mark.parametrize("text,want", [
    ("Abernathy, Rue, Policy Director-Nutmeg Data Coalition-Supports", ("Nutmeg Data Coalition", "support")),
    ("Brisbane, Odette, Vice President, Public Policy-Quinnipiac Widget Guild-Opposes", ("Quinnipiac Widget Guild", "oppose")),
    ("Castellan, Wren-Housatonic Workers AFL-CIO-", ("Housatonic Workers AFL-CIO", "neutral")),  # blank: General Comments
    ("Dunmore, Kelli-Anne, Chief Analyst-Office of Example Strategy-", ("Office of Example Strategy", "neutral")),
    ("Doe, Jan, Chief State-s Attorney-Division of Examples-", ("Division of Examples", "neutral")),
    ("Ellery, Hollis-Supports", None),  # no organization
    ("Anonymous, Anonymous-Mystic Tenants Union-Opposes", ("Mystic Tenants Union", "oppose")),
    ("Anonymous 50, Anonymous 50, HB2551-na-Supports", None),
    ("Fairweather, Sam, State Representative-150th District-Supports", None),
    ("Gale, Pat, Owner-Self-Opposes", None),
    ("Senate Democrats-Supports", None),
    ("Hale, Ari, Analyst-Prairie Group-General Comments", ("Prairie Group", "neutral")),
    ("Hale, Ari-Prairie Group-NA", ("Prairie Group", "lobbied")),
    ("Hale, Ari-Some Group-Maybe", None),  # a stance the form does not offer
    # The rest are entries from the site's 2025 and 2026 lists.
    ("Davis, Christopher, Vice President-Public Policy-CBIA-Opposes", ("CBIA", "oppose")),
    ("January, Brianna, Director-Government Relations-Chamber of Progress-Supports", ("Chamber of Progress", "support")),
    ("Null, Eric, Co-Director-Privacy Program-Center for Democracy-Supports", ("Center for Democracy & Technology", "support")),
    ("Gilrein, Christopher, Executive Director-Northeast-TechNet-", ("TechNet", "neutral")),
    ("Thibodeau, Ed, Uni-Serv Representative-CEA-Supports", ("CEA", "support")),
    ("Lawrence, Jan, President-P-4 Council-CSEA SEIU Local 2001-", ("P-4 Council-CSEA SEIU Local 2001", "neutral")),
    ("Zaccagnino, Jess, Policy Counsel-ACLU-CT-Supports", ("ACLU-CT", "support")),
    ("Cunningham, Dale, Vice President-L-M Hospital RNs-Supports", ("L-M Hospital RNs", "support")),
    ("Fitzsimons, Dermot, Sr Mgr Asset Protection-Macy-s Inc-Supports", ("Macy's Inc", "support")),
    ("Vitale, Rock, Founder - CEO-Easie -soEasie.com--Supports", ("Easie (soEasie.com)", "support")),
    ("Anonymous, Anonymous-Connecticut Children s-Opposes", ("Connecticut Children's", "oppose")),
    ("CHA, CHA-Connecticut Hospital Association-Opposes", ("Connecticut Hospital Association", "oppose")),
    ("CT Police Chiefs Association-Supports", ("CT Police Chiefs Association", "support")),
    ("External Affairs, Judicial Branch-", ("Judicial Branch", "neutral")),
    ("Affairs, External-Judicial Branch-", ("Judicial Branch", "neutral")),
    ("University, Yale-", ("Yale University", "neutral")),
    ("Looney, Martin, Senate President Pro Tem-SDO-Supports", None),
    ("degregorio, marc, MR-NOT APPLICABLE-Supports", None),
    ("Pillai, Seema, DNP RN MBA NEA-BC NPD-BC-Supports", None),  # credentials, not an organization
    ("Markowicz, Daniel, Dr-Stamford Hospital-", None),  # a profession only: speaks for himself
    ("Murphy, John, Professor-University of Connecticut-Supports", None),
    ("Martell, Marta, Former SkyChefs worker in PHX-UNITE HERE Local 11-Supports", None),
    ("Republicans, CT House-CT House Republican Caucus-Supports", None),
])
def test_parse_entry(text, want):
    assert ct.parse_entry(text) == want


def filing(name: str, year=2026, bill="SB-00342", hearing="R000303") -> dict:
    return {"LinkText": name, "LinkURL": f"https://www.cga.ct.gov/{year}/insdata/TMY/{year}{bill}-{hearing}-{name}-TMY.PDF"}


def one(names: list[str], year=2026, bill="SB-00342", hearing="R000303") -> list[tuple[str, str]]:
    return [(r["organization"], r["position"]) for r in
            ct.parse([filing(n, year, bill, hearing) for n in names], year, bill)]


def test_president_counts_over_a_member_on_the_same_day():
    names = ["Carlson MD, Erik, President-CT Orthopaedic Society-Supports", "Larson, Kim-CT Orthopaedic Society-Opposes"]
    assert one(names) == one(names[::-1]) == [("CT Orthopaedic Society", "support")]
    # Stamford Health: the chief executive picked General Comments, a doctor on the staff "Supports".
    out = ct.parse([filing("Silard, Kathleen, President - CEO-Stamford Health-"),
                    filing("Stumacher, Richard, Dr-Stamford Health-Supports")], 2026, "SB-00342")
    assert len(out) == 1 and "Silard" in out[0]["source_url"] and out[0]["position"] == "amend"  # as her letter says


def test_spellings_of_one_name_on_a_bill_are_one_row():
    assert one(["Wallace, Matthew, CEO - President-VRSim Inc.-Supports", "Zboray, David, Operations Manager-VRSim-Inc.-Supports"],
               2025, "SB-00002", "R000226") == [("VRSim Inc.", "support")]
    assert len(one(["Wilson, John, Volunteer State Pres. of AARP CT-AARP Connecticut-Support",
                    "Wilson, John, Volunteer State President-AARP CT-Supports"], 2026, "HB-05563", "R000318")) == 1


@pytest.mark.parametrize("name,year,bill,hearing,want", [
    # letters about other bills, and a letter written for its writer alone
    ("Sosnow, Peter, Principal-Two Paths Investment Partners-Opposes", 2025, "HB-06947", "R000218", []),
    ("Ruggiers, Jessica-Connecticut opportunity-Supports", 2026, "SB-00477", "R000316", []),
    ("Quinn, Arthur-Connecticut State Marshal-Supports", 2026, "HB-05003", "R000303", []),
    # filed under a hospital, signed as president of a medical association; no organization; two organizations
    ("Lorenzoni, Raymond, Physician-Connecticut Children-s-Supports", 2026, "SB-00342", "R000303",
     [("Fairfield County Medical Association", "support")]),
    ("Phelan, Tim, President-", 2026, "SB-00004", "R000304", [("Ct Retail Network", "neutral")]),
    ("Patrice McCarthy, Fran Rabinowitz, Executive Directors-CABE and CAPSS-Opposes", 2026, "HB-05003", "R000303",
     [("CABE", "oppose"), ("CAPSS", "oppose")]),
    # an official letter signed with a profession only
    ("Yoder, Anthony, DO MPH FACP-American College of Physicians-Supports", 2026, "SB-00342", "R000303",
     [("American College of Physicians", "support")]),
    # the letter states a position the form does not
    ("Malara, Toby, VP Government Relations-American Staffing Assoc.-", 2026, "SB-00005", "R000304",
     [("American Staffing Assoc.", "oppose")]),
    ("Gil, Jodie-CCFOI-Opposes", 2026, "SB-00325", "R000303", [("CCFOI", "amend")]),
])
def test_curated_corrections(name, year, bill, hearing, want):
    assert one([name], year, bill, hearing) == want


def test_every_correction_has_a_reason_and_a_quote_and_does_something():
    for key, fix in ct.CURATED.items():
        assert fix["reason"] and fix["quote"] and len(fix["quote"].split()) <= 16, key
        assert set(fix) - {"reason", "quote"} and set(fix) <= {"reason", "quote", "drop", "keep", "organizations", "position"}, key
        assert fix.get("position", "amend") in ("support", "oppose", "amend", "neutral"), key


def test_a_side_given_at_an_earlier_hearing_is_kept_as_earlier():
    rows_ = [filing("Ives, Morgan-Nutmeg Data Coalition-Opposes", hearing="R000303"),
             filing("Ives, Morgan-Nutmeg Data Coalition-", hearing="R010410")]
    out = ct.parse(rows_, 2026, "SB-00342")
    assert (out[0]["position"], out[0]["date"]) == ("neutral", "2026-04-10")
    assert out[0]["earlier"] == {"position": "oppose", "until": "2026-03-03"}


def test_parse_keeps_latest_row_per_organization_and_drops_other_bills():
    out = ct.parse(rows(), 2025, "SB-00002")
    assert [(r["organization"], r["position"], r["date"]) for r in out] == [
        ("Housatonic Workers AFL-CIO", "neutral", "2025-02-26"),
        ("Mystic Robotics (MRC)", "support", "2025-02-26"),
        ("Mystic Tenants Union", "oppose", "2025-02-26"),  # filed as "Anonymous", but for a named organization
        ("Nutmeg Data Coalition", "oppose", "2025-03-04"),  # the later Judiciary hearing wins
        ("Office of Example Strategy", "neutral", "2025-02-26"),
        ("Quinnipiac Widget Guild", "oppose", "2025-02-26"),  # a stated stance beats a blank one on the same day
    ]
    assert out[3]["source_url"].startswith("https://www.cga.ct.gov/2025/gldata/TMY/2025SB-00002-R010304-Ives,%20Morgan")
    assert all(r["lobbyist"] is None for r in out)


def test_hearing_date():
    url = "https://www.cga.ct.gov/2026/LABdata/Tmy/2026HB-05003-R000303-X, Y-Z-Supports-TMY.PDF"
    assert ct.hearing_date(url, 2026, "HB-05003") == "2026-03-03"
    assert ct.hearing_date(url, 2026, "HB-05030") is None and ct.hearing_date(url, 2025, "HB-05003") is None


def test_index_reads_identifier_and_session(tmp_path):
    for rid, ident, sess in [("ct-2025-sb-00002", "SB00002", "2025 General Assembly"),
                             ("ct-2026-hb-05003", "HB05003", "2026 General Assembly"),
                             ("ct-2026-hb-00099", "HB00099", "2026 Special Session")]:
        (tmp_path / f"{rid}.json").write_text(json.dumps({"id": rid, "identifier": ident, "session": sess}))
    assert ct.index(tmp_path) == [("ct-2025-sb-00002", 2025, "SB-00002"), ("ct-2026-hb-05003", 2026, "HB-05003")]


class FakeResponse:
    def __init__(self, status=200, text="", payload=None):
        self.status_code, self.text, self._payload = status, text, payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, robots="User-agent: *\nDisallow: /asp/menu/\n"):
        self.robots, self.posts = robots, []

    def request(self, method, url, **kw):
        if url.endswith("/robots.txt"):
            return FakeResponse(text=self.robots)
        self.posts.append(kw["json"])
        empty = kw["json"]["billNum"] != "SB-00002"
        return FakeResponse(payload={"d": "[]"} if empty else json.loads(FIXTURE.read_text()))


def test_build_and_main(tmp_path, monkeypatch):
    bills = tmp_path / "bills"
    bills.mkdir()
    (bills / "ct-2025-sb-00002.json").write_text(json.dumps({"id": "ct-2025-sb-00002", "identifier": "SB00002",
                                                             "session": "2025 General Assembly"}))
    monkeypatch.setattr(ct.time, "sleep", lambda s: None)
    with pytest.raises(ct.SourceError):  # none of the corrected SB 2 letters is in the made-up list
        ct.build(bills, FakeSession(), "unused")
    monkeypatch.setattr(ct, "CURATED", {})
    session = FakeSession()
    by_bill = ct.build(bills, session, "unused")
    assert session.posts == [{"billNum": "SB-00002", "SVSessYear": "2025"}]
    assert len(by_bill["ct-2025-sb-00002"]) == 6
    with pytest.raises(ct.SourceError):
        ct.build(bills, FakeSession(robots="User-agent: *\nDisallow: /aspx/\n"), "unused")

    monkeypatch.setattr(ct.requests, "Session", FakeSession)
    out = tmp_path / "ct.json"
    assert ct.main(["--bills", str(bills), "--out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["state"] == "CT" and data["kinds"] == ["positions"]
    assert set(data["by_bill"]) == {"ct-2025-sb-00002"}
