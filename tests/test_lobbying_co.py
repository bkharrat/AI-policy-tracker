"""Offline checks of tracker.lobbying_co against a fixture in the Colorado file's exact layout (fictional names)."""
import json
from pathlib import Path

import pytest
import requests

import tracker.lobbying_co as co

FIXTURE = Path(__file__).parent / "fixtures" / "co_lobbying_sample.txt"
URL = co.URL
REGULAR, SPECIAL = "2025 Regular Session", "2025 First Special Session"
TRACKED = {"co-2025-sb-288": REGULAR, "co-2025s1-sb-004": SPECIAL, "co-2025s1-hb-1008": SPECIAL,
           "co-2026-hb-1139": "2026 Regular Session"}


def bills_dir(tmp_path: Path, records: dict) -> Path:
    d = tmp_path / "bills"
    d.mkdir(parents=True)
    for rid, session in records.items():
        (d / f"{rid}.json").write_text(json.dumps({"id": rid, "session": session}))
    (d / "ca-2025-sb-53.json").write_text(json.dumps({"id": "ca-2025-sb-53", "session": "2025-2026 Regular Session"}))
    return d


def fixture_lines() -> list[str]:
    """The fixture as fetch_lines yields the real file: split on line ends, then decoded."""
    return [b.decode(co.ENCODING) for b in FIXTURE.read_bytes().splitlines() if b]


def parsed(tmp_path, records=TRACKED) -> dict:
    return co.parse(fixture_lines(), co.tracked(bills_dir(tmp_path, records)))


def test_fixture_has_the_real_layout():
    raw = FIXTURE.read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") and b"\xa7" in raw  # CRLF, Windows-1252 section sign
    header = raw.split(b"\r\n")[0].decode().split("\t")
    assert header == ["lobbyistName", "lobbyistLastName", "lobbyistFirstName", "lobbyistFirmName", "lobbyistZip",
                      "primaryLobbyistID", "annualLobbyistRegistrationID", "billNumber", "billInformation", "clientName",
                      "clientZip", "position", "reportMonth", "reportDueDate", "fiscalYear", "runDate"]


@pytest.mark.parametrize("number,want", [
    ("SB25-288", ("co-2025-sb-288", False)), ("HB26-1139", ("co-2026-hb-1139", False)),
    ("SB25-004", ("co-2025-sb-004", False)), ("SB25-B004", ("co-2025s1-sb-004", True)),
    ("HB25-B1008", ("co-2025s1-hb-1008", True)), ("HJR25-1023", ("co-2025-hjr-1023", False)),
    ("SCR24-B001", ("co-2024s1-scr-001", True)), (" sb25-288 ", ("co-2025-sb-288", False)),
    ("OTHER26", None), ("RULES24", None), ("JBC25-001", None), ("HB22", None), ("", None), ("SB25B-004", None),
])
def test_record_id(number, want):
    assert co.record_id(number) == want


@pytest.mark.parametrize("text,want", [
    ("Opposing 03/12/2025 to 05/07/2025", ("oppose", "2025-03-12", "2025-05-07")),
    ("Monitoring 03/10/2025 to 04/01/2025, Supporting 04/01/2025 to 05/07/2025", ("support", "2025-04-01", "2025-05-07")),
    ("Supporting 08/21/2025 to Ongoing", ("support", "2025-08-21", "9999-12-31")),
    ("Amending 08/25/2025 to 08/25/2025, Opposing 08/25/2025 to 08/25/2025", ("oppose", "2025-08-25", "2025-08-25")),
    ("Amending 08/25/2025 to 09/30/2025, Opposing 08/25/2025 to 08/25/2025", ("amend", "2025-08-25", "2025-09-30")),
    ("Neutral 01/01/2026 to 02/01/2026", None), ("", None),
])
def test_latest_span(text, want):
    assert co.latest_span(text) == want


def test_parse_fixture(tmp_path):
    def e(org, lobbyist, position, date):
        return {"organization": org, "lobbyist": lobbyist, "position": position, "date": date, "source_url": URL}
    assert parsed(tmp_path) == {
        "co-2025s1-hb-1008": [e("Aspen Ledger Software, Inc.", "Larkspur Public Affairs LLC", "monitor", "2025-08-21")],
        "co-2025s1-sb-004": [e("Aspen Ledger Software, Inc.", "Larkspur Public Affairs LLC", "oppose", "2025-08-21"),
                           e("Columbine Data Workers Union", "Okafor, Desmond", "support", "2025-08-21")],
        "co-2025-sb-288": [e("Columbine Data Workers Union", "Okafor, Desmond", "oppose", "2025-03-12"),
                           e("Front Range Widget Guild", "Larkspur Public Affairs LLC", "support", "2025-02-20")],
        "co-2026-hb-1139": [e("Gunnison Valley Clinics", "Quill, Harriet M (Larkspur Public Affairs LLC)", "amend", "2026-01-20")],
    }


def test_saved_copy_parses_the_same(tmp_path):
    with open(FIXTURE, encoding=co.ENCODING, newline="") as f:
        assert co.parse(f, co.tracked(bills_dir(tmp_path, TRACKED))) == parsed(tmp_path / "x")


def test_special_session_rows_go_only_to_special_session_records(tmp_path):
    # SB25-004 (child care fees) is co-2025-sb-004; SB25-B004 (algorithmic systems) is co-2025s1-sb-004.
    special = parsed(tmp_path / "a", {"co-2025s1-sb-004": SPECIAL, "co-2025s1-hb-1008": SPECIAL})
    regular = parsed(tmp_path / "b", {"co-2025-sb-004": REGULAR, "co-2025-hb-1008": REGULAR})
    assert [x["organization"] for x in special["co-2025s1-sb-004"]] == ["Aspen Ledger Software, Inc.", "Columbine Data Workers Union"]
    assert regular["co-2025-sb-004"] == [{"organization": "Pinyon Early Learning Network", "lobbyist": "Quill, Harriet M (Larkspur Public Affairs LLC)",
                                          "position": "support", "date": "2025-02-03", "source_url": URL}]
    assert [(x["organization"], x["position"]) for x in regular["co-2025-hb-1008"]] == [("Pinyon Early Learning Network", "oppose")]


def test_repeats_collapse_to_the_latest_position(tmp_path):
    # Front Range Widget Guild: an exact duplicate row, a monthly repeat, and an earlier "Amending" filed under
    # an upper-case name with a double space. Gunnison Valley Clinics: a no-break space, and two lobbyists.
    lines = fixture_lines()
    assert len(lines) != len(set(lines))
    sb288 = parsed(tmp_path)["co-2025-sb-288"]
    assert [(x["organization"], x["position"], x["date"]) for x in sb288] == [
        ("Columbine Data Workers Union", "oppose", "2025-03-12"), ("Front Range Widget Guild", "support", "2025-02-20")]
    hb1139 = parsed(tmp_path / "x")["co-2026-hb-1139"]
    assert len(hb1139) == 1 and hb1139[0]["organization"] == "Gunnison Valley Clinics" and hb1139[0]["position"] == "amend"


def test_only_tracked_bills_are_kept(tmp_path):
    out = parsed(tmp_path)
    assert set(out) == set(TRACKED)
    assert parsed(tmp_path / "x", {"co-2026-hb-1001": "2026 Regular Session"}) == {
        "co-2026-hb-1001": [{"organization": "Columbine Data Workers Union", "lobbyist": "Okafor, Desmond",
                             "position": "support", "date": "2026-01-14", "source_url": URL}]}
    assert parsed(tmp_path / "y", {}) == {}


def test_changed_layout_is_an_error():
    lines = fixture_lines()
    with pytest.raises(co.SourceError, match="clientName"):
        co.parse([lines[0].replace("clientName", "client")] + lines[1:], {})
    with pytest.raises(co.SourceError, match="billNumber format"):
        co.parse([ln.replace("SB25-", "SB 25-").replace("HB2", "HB 2").replace("SB24-", "SB 24-") for ln in lines], {})
    with pytest.raises(co.SourceError, match="position format"):
        co.parse([ln.replace(" to ", " - ") for ln in lines], {"co-2025-sb-288": False})
    with pytest.raises(co.SourceError, match="not in the header"):
        co.parse(["<!DOCTYPE html>", "<html><body>Not found</body></html>"], {})
    with pytest.raises(co.SourceError, match="billNumber format"):
        co.parse(lines[:1], {})  # header only


def test_ragged_rows_do_not_crash():
    lines = fixture_lines()
    out = co.parse(lines[:2] + [lines[1] + "\textra"] + [lines[4].rsplit("\t", 6)[0]], {"co-2025-sb-288": False})
    assert [(x["organization"], x["position"]) for x in out["co-2025-sb-288"]] == [("Front Range Widget Guild", "support")]


class FakeResponse:
    def __init__(self, status=200, chunks=()):
        self.status, self.chunks = status, chunks

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status} Client Error")

    def iter_lines(self):
        return iter(self.chunks)


def test_fetch_lines_decodes_the_download(monkeypatch):
    monkeypatch.setattr(co.requests, "get", lambda *a, **k: FakeResponse(chunks=FIXTURE.read_bytes().splitlines() + [b""]))
    assert list(co.fetch_lines()) == fixture_lines()
    monkeypatch.setattr(co.requests, "get", lambda *a, **k: FakeResponse(status=404))
    with pytest.raises(co.SourceError, match="could not download"):
        co.fetch_lines()


def test_main_writes_output(tmp_path, monkeypatch):
    monkeypatch.setattr(co, "fetch_lines", fixture_lines)
    out = tmp_path / "state_lobbying" / "co.json"
    assert co.main(["--bills", str(bills_dir(tmp_path, TRACKED)), "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    assert doc["source_url"] == URL and doc["state"] == "CO" and doc["retrieved_at"].endswith("Z")
    assert doc["by_bill"] == parsed(tmp_path / "x")


@pytest.mark.parametrize("failure", ["404", "layout", "missing input"])
def test_main_keeps_previous_output_on_failure(tmp_path, monkeypatch, capsys, failure):
    out = tmp_path / "co.json"
    out.write_text('{"previous": true}')
    args = ["--bills", str(bills_dir(tmp_path, TRACKED)), "--out", str(out)]
    if failure == "404":
        monkeypatch.setattr(co.requests, "get", lambda *a, **k: FakeResponse(status=404))
    elif failure == "layout":
        monkeypatch.setattr(co, "fetch_lines", lambda: iter(["a\tb\tc", "1\t2\t3"]))
    else:
        args += ["--input", str(tmp_path / "nope.txt")]
    assert co.main(args) == 1
    assert out.read_text() == '{"previous": true}'
    assert "left as it was" in capsys.readouterr().err


def test_client_name_drops_a_trailing_firm_bracket():
    assert co.client_name("Ibotta Inc. (Political Advocacy Inc).") == "Ibotta Inc"
    assert co.client_name("Jefferson County (Swift Strategies, LLC)") == "Jefferson County"
    assert co.client_name("Consumer Technology Association (c/o MultiState Associates)") == "Consumer Technology Association"
    assert co.client_name("Aspen Ledger Software, Inc.") == "Aspen Ledger Software, Inc."
    assert co.client_name("Counties & Commissioners Acting Together (CCAT)") == "Counties & Commissioners Acting Together (CCAT)"
    assert co.client_key("Ibotta Inc") == co.client_key("Ibotta, Inc.")


def test_embedded_firm_and_later_lobbyist_make_one_row_with_the_first_date(tmp_path):
    head = fixture_lines()[0]
    cols = head.split("\t")

    def line(client, position, lobbyist):
        v = dict.fromkeys(cols, "")
        v.update(lobbyistName=lobbyist, billNumber="SB25-288", clientName=client, position=position)
        return "\t".join(v[c] for c in cols)
    lines = [head, line("Ibotta, Inc", "Supporting 03/01/2025 to 05/07/2025", "A"),
             line("Ibotta Inc. (Political Advocacy Inc).", "Supporting 04/10/2025 to 05/07/2025", "B")]
    got = co.parse(lines, co.tracked(bills_dir(tmp_path, TRACKED)))["co-2025-sb-288"]
    assert [(x["organization"], x["lobbyist"], x["date"]) for x in got] == [("Ibotta Inc", "B", "2025-03-01")]
