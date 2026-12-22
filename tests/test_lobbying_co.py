"""Offline checks of tracker.lobbying_co against a fixture in the Colorado file's exact layout (fictional names)."""
import json
from pathlib import Path

import pytest
import requests

import tracker.lobbying_co as co

FIXTURE = Path(__file__).parent / "fixtures" / "co_lobbying_sample.txt"
REAL = Path(__file__).parent / "fixtures" / "co_lobbying_real_rows.txt"  # rows copied from the file on 2026-12-21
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
    ("Opposing 03/12/2025 to 05/07/2025", [("2025-03-12", "2025-05-07", "oppose")]),
    ("Monitoring 03/10/2025 to 04/01/2025, Supporting 04/01/2025 to Ongoing",
     [("2025-03-10", "2025-04-01", "monitor"), ("2025-04-01", "9999-12-31", "support")]),
    ("Neutral 01/01/2026 to 02/01/2026", []), ("", []),
])
def test_spans(text, want):
    assert co.spans(text) == want


def test_parse_fixture(tmp_path):
    def e(org, lobbyist, position, date):
        return {"organization": org, "lobbyist": lobbyist, "position": position, "date": date, "source_url": URL}
    assert parsed(tmp_path) == {
        "co-2025s1-hb-1008": [e("Aspen Ledger Software, Inc.", "Larkspur Public Affairs LLC", "monitor", "2025-08-21")],
        "co-2025s1-sb-004": [e("Aspen Ledger Software, Inc.", "Larkspur Public Affairs LLC", "oppose", "2025-08-25"),
                           e("Columbine Data Workers Union", "Okafor, Desmond", "support", "2025-08-21")],
        "co-2025-sb-288": [e("Columbine Data Workers Union", "Okafor, Desmond", "oppose", "2025-03-12"),
                           e("Front Range Widget Guild", "Larkspur Public Affairs LLC", "support", "2025-04-01")],
        "co-2026-hb-1139": [e("Gunnison Valley Clinics", "Quill, Harriet M (Larkspur Public Affairs LLC)", "amend", "2026-02-04")],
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
        ("Columbine Data Workers Union", "oppose", "2025-03-12"), ("Front Range Widget Guild", "support", "2025-04-01")]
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


def test_client_name_drops_a_firm_typed_around_it():
    assert co.client_name("JLH Consulting & Public Affairs, LLC - Pikes Peak School District Alliance") == "Pikes Peak School District Alliance"
    assert co.client_name("JLH Consulting and Public Affairs LLC (Douglas County School District)") == "Douglas County School District"
    assert co.client_name("COLORADO CHIROPRATIC ASSOCIATION -- 5280 Strategies") == "COLORADO CHIROPRATIC ASSOCIATION"
    assert co.client_name("National Association of Theatre Owners - NATO") == "National Association of Theatre Owners - NATO"


def row(client, position, lobbyist, bill="SB25-288", due="06/16/2025"):
    cols = fixture_lines()[0].split("\t")
    v = dict.fromkeys(cols, "")
    v.update(lobbyistName=lobbyist, billNumber=bill, clientName=client, position=position, reportDueDate=due)
    return "\t".join(v[c] for c in cols)


def one(tmp_path, *rows, closed=None):
    """The single entry the given (client, position, lobbyist) rows make on SB25-288."""
    got = co.parse([fixture_lines()[0]] + [row(*r) for r in rows], co.tracked(bills_dir(tmp_path, TRACKED)), closed=closed)
    assert len(got["co-2025-sb-288"]) == 1
    return got["co-2025-sb-288"][0]


def test_embedded_firm_and_later_lobbyist_make_one_row_with_the_first_date(tmp_path):
    x = one(tmp_path, ("Ibotta, Inc", "Supporting 03/01/2025 to 05/07/2025", "A"),
            ("Ibotta Inc. (Political Advocacy Inc).", "Supporting 04/10/2025 to 05/07/2025", "B"))
    assert (x["organization"], x["position"], x["date"]) == ("Ibotta Inc", "support", "2025-03-01") and "earlier" not in x


def test_the_newest_report_has_the_right_end_date(tmp_path):
    # Instacart on HB26-1210: April's report ended the span on 03/31, May's corrected it to 04/24.
    rows = [("Aspen", "Opposing 03/02/2025 to 04/24/2025", "A", "SB25-288", "05/15/2025"),
            ("Aspen", "Opposing 03/02/2025 to 03/31/2025", "A", "SB25-288", "04/15/2025"),
            ("Aspen", "Monitoring 03/20/2025 to 04/24/2025", "B", "SB25-288", "05/15/2025")]
    assert one(tmp_path, *rows)["position"] == "oppose"


def test_both_sides_open_the_later_wins(tmp_path):
    x = one(tmp_path, ("Aspen", "Supporting 03/01/2025 to 05/07/2025", "A"), ("Aspen", "Opposing 04/01/2025 to 05/07/2025", "B"))
    assert (x["position"], x["date"]) == ("oppose", "2025-04-01") and "earlier" not in x


def test_going_back_to_a_position_dates_from_the_return(tmp_path):
    x = one(tmp_path, ("Aspen", "Monitoring 03/01/2025 to 03/10/2025, Opposing 03/10/2025 to 04/01/2025, Monitoring 04/01/2025 to 05/07/2025", "A"))
    assert (x["position"], x["date"], x["earlier"]) == ("monitor", "2025-04-01", {"position": "oppose", "until": "2025-04-01"})


REAL_BILLS = {"co-2025s1-sb-004": ("2025-08-28", True), "co-2025s1-hb-1008": ("2025-08-25", True), "co-2026-hb-1263": ("2026-05-29", False),
              "co-2025-hb-1004": ("2025-05-29", False), "co-2025-sb-143": ("2025-04-18", False), "co-2026-hb-1139": ("2026-06-02", False)}


@pytest.fixture(scope="module")
def real():
    lines = REAL.read_bytes().decode(co.ENCODING).split("\r\n")[:-1]
    got = co.parse(lines, {k: v[1] for k, v in REAL_BILLS.items()}, closed={k: v[0] for k, v in REAL_BILLS.items()})
    return {(rid, x["organization"]): x for rid, rows in got.items() for x in rows}


def pick(x):
    return x["position"], x["date"], x.get("earlier")


def test_date_is_the_start_of_the_position_shown(real):
    # "Supporting 08/21/2025 to 08/25/2025, Opposing 08/25/2025 to 08/28/2025": it did not oppose the bill on August 21.
    assert pick(real["co-2025s1-sb-004", "Colorado AFL-CIO"]) == ("oppose", "2025-08-25", None)
    # Two lobbyists five days apart, both supporting: the first one's date.
    assert pick(real["co-2025-sb-143", "AFT Colorado"]) == ("support", "2025-02-23", None)


def test_an_open_side_counts_over_colleagues_who_monitor(real):
    # Four of five lobbyists still opposing, one of them to 06/30/2026; the fifth monitoring from 08/26.
    assert pick(real["co-2025s1-sb-004", "Colorado Concern"]) == ("oppose", "2025-08-22", None)
    assert pick(real["co-2026-hb-1263", "Cobalt"]) == ("oppose", "2026-04-22", None)


def test_registrations_that_lapse_after_the_bill_finished_do_not_decide(real):
    # HB25B-1008 died on August 25. Two lobbyists opposed "to 12/31/2025"; one sought amendments "to 06/30/2026".
    assert pick(real["co-2025s1-hb-1008", "Colorado Concern"]) == ("oppose", "2025-08-25", None)


def test_spellings_of_one_organization_are_judged_together(real):
    # Filed with and without "(APCIA)": one lobbyist moved to monitoring, three kept opposing.
    assert pick(real["co-2025s1-sb-004", "American Property Casualty Insurance Association"]) == ("oppose", "2025-08-25", None)
    assert pick(real["co-2025s1-sb-004", "Colorado Organization for Latina Opportunity and Reproductive Rights"]) == ("oppose", "2025-08-25", None)


def test_earlier_side_is_kept_when_it_moved_to_monitoring(real):
    # A replaced position left running to the same end date: "Opposing 08/25/2025 to 06/30/2026, Monitoring 08/26/2025 to 06/30/2026".
    assert pick(real["co-2025s1-sb-004", "Cigna Group"]) == ("monitor", "2025-08-26", {"position": "oppose", "until": "2025-08-26"})
    # One of three lobbyists stopped reporting on 03/31, still opposed, after the others had moved on.
    assert pick(real["co-2025-hb-1004", "Colorado Association of Realtors"]) == ("monitor", "2025-03-26", {"position": "oppose", "until": "2025-03-31"})


def test_real_names(real):
    assert real["co-2025-sb-143", "Pikes Peak School District Alliance"]["position"] == "oppose"
    assert ("co-2026-hb-1139", "COLORADO CHIROPRATIC ASSOCIATION") in real


def test_closing_dates(tmp_path):
    (tmp_path / "co-2025-sb-1.json").write_text(json.dumps({"stage_history": [
        {"stage": "introduced", "date": "2025-01-08"}, {"stage": "passed_both", "date": "2025-05-01"}, {"stage": "vetoed", "date": "2025-05-29"}]}))
    (tmp_path / "co-2025-sb-2.json").write_text(json.dumps({"stage_history": [{"stage": "introduced", "date": "2025-01-08"}]}))
    assert co.closing_dates(tmp_path) == {"co-2025-sb-1": "2025-05-29"}
