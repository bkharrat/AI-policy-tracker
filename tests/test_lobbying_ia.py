import json
from pathlib import Path

import pytest

from tracker import lobbying_ia as ia

FIXTURES = Path(__file__).parent / "fixtures"
PAGE = (FIXTURES / "ia_declarations_page_sample.html").read_text()
LOADALL = (FIXTURES / "ia_declarations_loadall_sample.html").read_text()
EMPTY = '<tr><td colspan="7" class="center">*** No declarations in the system ***</td></tr>'


class Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status


class FakeSession:
    def __init__(self, posts):
        self.posts, self.calls = posts, []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        return Resp(PAGE)

    def post(self, url, data, **kw):
        self.calls.append(("POST", data["ba"], data["ga"], data["loadAll"]))
        return Resp(self.posts.get(data["ba"], EMPTY))


def write_bills(tmp_path, records):
    for rec in records:
        (tmp_path / f"{rec['id']}.json").write_text(json.dumps(rec))
    return tmp_path


def test_parse_rows():
    rows = ia.parse(LOADALL)
    assert len(rows) == 9
    assert rows[0]["bill"] == "HF 2999" and rows[0]["lobbyist"] == "Avery Quill" and rows[0]["declaration"] == "For"
    assert rows[0]["client"] == "Prairie Example Coalition" and rows[0]["when"].isoformat() == "2026-02-10T09:15:00"
    assert rows[3]["when"].isoformat() == "2026-01-29T13:15:00"  # 01:15 PM
    assert ia.parse(EMPTY) == []


def test_parse_rejects_changed_format():
    with pytest.raises(ia.SourceError):
        ia.parse(LOADALL.replace("<td>Against</td>", "<td>Opposed</td>"))
    with pytest.raises(ia.SourceError):
        ia.parse("")  # the site always sends the no-declarations notice
    ia.check_columns(PAGE)
    with pytest.raises(ia.SourceError):
        ia.check_columns(PAGE.replace("<th>Client</th>", "<th>Employer</th>"))


def test_latest_per_client():
    rows = [r for r in ia.parse(LOADALL) if r["bill"] == "HF 2999"]
    got = {r["organization"]: r for r in ia.latest(rows)}
    assert got["Prairie Example Coalition"] == {"organization": "Prairie Example Coalition", "position": "support",
                                                "date": "2026-02-10", "lobbyist": "Avery Quill; Jordan Fenwick"}
    assert got["Example Technology Association"]["position"] == "oppose"  # Undecided, then Against
    assert got["Example Technology Association"]["date"] == "2026-02-05"
    assert "Hawkeye Sample Council" not in got  # its only lobbyist withdrew
    # one lobbyist withdrew, the other's Undecided stands
    assert got["Cedar Example Institute"]["position"] == "neutral" and got["Cedar Example Institute"]["lobbyist"] == "Morgan Thorn"
    assert len(got) == 3


def test_keys():
    assert ia.bill_key("HF 2999") == ia.bill_key("HF2999") == ("HF", 2999)
    assert ia.bill_key("SSB 3011") == ("SSB", 3011) and ia.bill_key("ssb-03011") == ("SSB", 3011)
    assert ia.general_assembly({"session": "91st General Assembly"}) == 91
    assert ia.general_assembly({"session": "", "dates": {"introduced": "2027-01-15"}}) == 92


def test_build_matches_tracked_records(tmp_path):
    bills = write_bills(tmp_path, [
        {"id": "ia-2025-hf-2999", "identifier": "HF2999", "session": "91st General Assembly"},
        {"id": "ia-2025-sf-1", "identifier": "SF1", "session": "91st General Assembly"},
    ])
    session = FakeSession({"HF2999": LOADALL})
    by_bill = ia.build(bills, session, pause=0)
    assert list(by_bill) == ["ia-2025-hf-2999"]  # SF1 has no declarations
    rows = by_bill["ia-2025-hf-2999"]
    assert [r["organization"] for r in rows] == ["Cedar Example Institute", "Example Technology Association",
                                                 "Prairie Example Coalition"]
    prairie = rows[2]
    assert prairie["position"] == "support"  # its SF 2999 Against row belongs to another bill
    assert prairie["source_url"] == "https://www.legis.iowa.gov/lobbyist/reports/declarations?ba=HF2999&ga=91"
    assert ("POST", "HF2999", 91, "true") in session.calls and sum(c[0] == "GET" for c in session.calls) == 1


def test_main_keeps_previous_output_on_failure(tmp_path, monkeypatch):
    (tmp_path / "bills").mkdir()
    bills = write_bills(tmp_path / "bills",
                        [{"id": "ia-2025-hf-2999", "identifier": "HF2999", "session": "91st General Assembly"}])
    out = tmp_path / "ia.json"
    out.write_text('{"previous": true}')
    monkeypatch.setattr(ia.time, "sleep", lambda s: None)
    monkeypatch.setattr(ia.requests, "Session", lambda: FakeSession({"HF2999": "<html>maintenance</html>"}))
    assert ia.main(["--bills", str(bills), "--out", str(out)]) == 1
    assert json.loads(out.read_text()) == {"previous": True}
    monkeypatch.setattr(ia.requests, "Session", lambda: FakeSession({"HF2999": LOADALL}))
    assert ia.main(["--bills", str(bills), "--out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["state"] == "IA" and data["kinds"] == ["positions"] and len(data["by_bill"]["ia-2025-hf-2999"]) == 3


def rows(*items):
    """Declarations as the page lists them: (lobbyist, declaration, client, date), newest first."""
    tr = "".join(f'<tr class="decRow"><td>HF 2635</td><td>5772HV</td><td>{who}</td><td>{what}</td><td>{client}</td><td>{when}</td><td></td></tr>'
                 for who, what, client, when in items)
    return ia.latest(ia.parse(tr))


def test_person_on_their_own_behalf_is_left_out():
    # SF 2166, https://www.legis.iowa.gov/lobbyist/reports/declarations?ba=SF2166&ga=91
    got = rows(("Katherine Bogaards", "For", "Katherine Bogaards", "02/03/2026 09:01 AM"),
               ("Amy Campbell", "Undecided", "League of Women Voters of Iowa", "01/30/2026 08:53 AM"))
    assert [r["organization"] for r in got] == ["League of Women Voters of Iowa"]


def test_earlier_side_is_kept_when_now_undecided():
    # HF 2635 (Molina) and the same bill's Easterseals, which went the other way.
    got = {r["organization"]: r for r in rows(
        ("Matt McKinney", "Undecided", "Molina Healthcare, Inc.", "03/09/2026 02:21 PM"),
        ("Threase Harms", "For", "Easterseals Iowa", "02/27/2026 04:13 PM"),
        ("Matt McKinney", "Against", "Molina Healthcare, Inc.", "02/20/2026 12:15 PM"),
        ("Threase Harms", "Undecided", "Easterseals Iowa", "02/20/2026 08:15 AM"))}
    assert got["Molina Healthcare, Inc."] == {"organization": "Molina Healthcare, Inc.", "position": "neutral", "date": "2026-03-09",
                                              "lobbyist": "Matt McKinney", "earlier": {"position": "oppose", "until": "2026-03-09"}}
    assert got["Easterseals Iowa"]["position"] == "support" and "earlier" not in got["Easterseals Iowa"]


def test_date_is_when_the_client_took_the_position():
    # SSB 3014: one lobbyist withdrew and filed again "For" two days after his colleague had filed "For".
    got = rows(("Larry Murphy", "For", "Iowa Catholic Conference", "02/02/2026 10:25 AM"),
               ("Larry Murphy", "Withdrawn", "Iowa Catholic Conference", "02/02/2026 10:22 AM"),
               ("Tom Chapman", "For", "Iowa Catholic Conference", "01/31/2026 11:34 AM"),
               ("Larry Murphy", "Undecided", "Iowa Catholic Conference", "01/23/2026 11:30 AM"),
               ("Tom Chapman", "Undecided", "Iowa Catholic Conference", "01/23/2026 10:52 AM"))
    assert [(r["position"], r["date"], r["lobbyist"]) for r in got] == [("support", "2026-01-31", "Larry Murphy")]


def test_a_standing_side_counts_over_a_colleagues_undecided():
    got = rows(("Dan Example", "Undecided", "Prairie Example Coalition", "02/10/2026 09:00 AM"),
               ("Ann Example", "Against", "Prairie Example Coalition", "02/03/2026 09:00 AM"))
    assert [(r["position"], r["date"], r["lobbyist"]) for r in got] == [("oppose", "2026-02-03", "Ann Example")]
    assert "earlier" not in got[0]
