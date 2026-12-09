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
