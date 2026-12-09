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
    ("Castellan, Wren-Housatonic Workers AFL-CIO-", ("Housatonic Workers AFL-CIO", "lobbied")),
    ("Dunmore, Kelli-Anne, Chief Analyst-Office of Example Strategy-", ("Office of Example Strategy", "lobbied")),
    ("Doe, Jan, Chief State-s Attorney-Division of Examples-", ("Division of Examples", "lobbied")),
    ("Ellery, Hollis-Supports", None),  # no organization
    ("Anonymous, Anonymous-Mystic Tenants Union-Opposes", None),
    ("Fairweather, Sam, State Representative-150th District-Supports", None),
    ("Gale, Pat, Owner-Self-Opposes", None),
    ("Senate Democrats-Supports", None),
    ("Hale, Ari, Analyst-Prairie Group-General Comments", ("Prairie Group", "neutral")),
    ("Hale, Ari-Prairie Group-NA", ("Prairie Group", "lobbied")),
    ("Hale, Ari-Some Group-Maybe", None),  # a stance the form does not offer
])
def test_parse_entry(text, want):
    assert ct.parse_entry(text) == want


def test_parse_keeps_latest_row_per_organization_and_drops_other_bills():
    out = ct.parse(rows(), 2025, "SB-00002")
    assert [(r["organization"], r["position"], r["date"]) for r in out] == [
        ("Housatonic Workers AFL-CIO", "lobbied", "2025-02-26"),
        ("Mystic Robotics -MRC-", "support", "2025-02-26"),
        ("Nutmeg Data Coalition", "oppose", "2025-03-04"),  # the later Judiciary hearing wins
        ("Office of Example Strategy", "lobbied", "2025-02-26"),
        ("Quinnipiac Widget Guild", "oppose", "2025-02-26"),  # a stated stance beats a blank one on the same day
    ]
    assert out[2]["source_url"].startswith("https://www.cga.ct.gov/2025/gldata/TMY/2025SB-00002-R010304-Ives,%20Morgan")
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
    session = FakeSession()
    by_bill = ct.build(bills, session, "unused")
    assert session.posts == [{"billNum": "SB-00002", "SVSessYear": "2025"}]
    assert len(by_bill["ct-2025-sb-00002"]) == 5
    with pytest.raises(ct.SourceError):
        ct.build(bills, FakeSession(robots="User-agent: *\nDisallow: /aspx/\n"), "unused")

    monkeypatch.setattr(ct.requests, "Session", FakeSession)
    out = tmp_path / "ct.json"
    assert ct.main(["--bills", str(bills), "--out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["state"] == "CT" and data["kinds"] == ["positions", "bills"]
    assert set(data["by_bill"]) == {"ct-2025-sb-00002"}
