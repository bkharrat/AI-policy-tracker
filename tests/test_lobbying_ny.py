"""Offline checks of tracker.lobbying_ny against fixtures in data.ny.gov's grouped-row format (fictional names).
The fixtures are what the module's own queries return: string values, and no key where the value is null."""
import json
import re
from pathlib import Path

import pytest
import requests

import tracker.lobbying_ny as ny

FIXTURES = Path(__file__).parent / "fixtures"
REPORTS = json.loads((FIXTURES / "ny_lobbying_reports.json").read_text())
CSA = json.loads((FIXTURES / "ny_lobbying_csa.json").read_text())
SESSION = "2025-2026 General Assembly"
RECORDS = {  # id: (identifier, session, introduced)
    "ny-2025-s-06953": ("S06953", SESSION, "2025-03-27"),
    "ny-2025-a-06453": ("A06453", SESSION, "2025-03-07"),
    "ny-2025-a-03005": ("A03005", SESSION, "2025-01-22"),
    "ny-2025-s-03005": ("S03005", SESSION, "2025-01-22"),
    "ny-2025-s-09001": ("S09001", SESSION, "2026-01-21"),
    "ny-2025-a-01205": ("A01205", SESSION, "2025-01-08"),
    "ny-2025-s-00185": ("S00185", SESSION, "2025-01-08"),
    "ny-2025s1-s-00185": ("S00185", "2025 First Extraordinary Session", "2025-08-01"),
}
UPDATED = 1792632078  # rowsUpdatedAt on 2026-12-09: 2026-10-22T01:21:18Z


def bills_dir(tmp_path: Path, records=RECORDS) -> Path:
    d = tmp_path / "bills"
    d.mkdir(parents=True)
    for rid, (ident, session, introduced) in records.items():
        (d / f"{rid}.json").write_text(json.dumps({"id": rid, "identifier": ident, "session": session,
                                                  "dates": {"introduced": introduced}}))
    (d / "ca-2025-sb-53.json").write_text(json.dumps({"id": "ca-2025-sb-53", "identifier": "SB53",
                                                     "session": "2025-2026 Regular Session"}))
    return d


def row(org, position, date, lobbyist, form, text):
    return {"organization": org, "position": position, "date": date, "lobbyist": lobbyist,
            "source_url": ny.row_url(form, text)}


LUMEN, ORCHARD, ORCHARD_DATA = "LUMEN LEDGER LABS, INC.", "Orchard & Vine Holdings", "Orchard Vine Data Co."
EXPECTED = {
    "ny-2025-a-01205": [row("Saranac Civic Fund", "lobbied", "2025-02-28", "Saranac Civic Fund", "700600", "A1205")],
    "ny-2025-a-03005": [row(ORCHARD, "monitor", "2026-02-28", "Catskill & Main Partners", "700400", "A3005"),
                        row(ORCHARD_DATA, "monitor", "2026-02-28",
                            "Catskill & Main Partners (retained by Orchard & Vine Holdings)", "700400", "A3005")],
    "ny-2025-a-06453": [row(LUMEN, "lobbied", "2025-08-31", "HUDSON QUILL STRATEGIES, LLC", "720300", "S6953-B/A6453B")],
    "ny-2025-s-06953": [row(LUMEN, "lobbied", "2026-04-30",
                            "Lumen Ledger Labs, Inc.; HUDSON QUILL STRATEGIES, LLC; "
                            "PINE RIVER ADVOCACY GROUP (retained by HUDSON QUILL STRATEGIES, LLC)", "700700", "S06953")],
    "ny-2025-s-09001": [row(ORCHARD, "lobbied", "2026-04-30", "Catskill & Main Partners", "700800", "S.9001"),
                        row(ORCHARD_DATA, "lobbied", "2026-04-30",
                            "Catskill & Main Partners (retained by Orchard & Vine Holdings)", "700800", "S.9001")],
}


def parsed(tmp_path, stats=None):
    return ny.parse_reports(REPORTS, ny.index_bills(bills_dir(tmp_path)), stats)


# ------------------------------------------------------------------------------------------- fixture format

def test_fixtures_have_the_real_layout():
    allowed = set(ny.REPORT_GROUP) | set(ny.REPORT_EXPRS) | {"n"}
    for r in REPORTS:
        assert set(r) <= allowed and set(ny.REPORT_GROUP) <= set(r) and all(isinstance(v, str) for v in r.values())
        assert r["beneficial_client_name"].rstrip().endswith(";")
    assert any("&amp;" in r["beneficial_client_name"] for r in REPORTS)  # escaped, as the source has it
    assert not any("&amp;" in r["contractual_client_name"] for r in REPORTS)
    for r in CSA:
        assert set(r) <= set(ny.CSA_COLUMNS) | {"n"} and all(isinstance(v, str) for v in r.values())


# ------------------------------------------------------------------------------------------- bill numbers

@pytest.mark.parametrize("text,refs", [
    ("S6953", [("S", 6953)]), ("S.6953", [("S", 6953)]), ("S 6953-B", [("S", 6953)]), ("A3411A", [("A", 3411)]),
    ("Senate Bill 6953", [("S", 6953)]), ("S06953", [("S", 6953)]), ("S-6953", [("S", 6953)]),
    ("Assembly Bill No. 3411", [("A", 3411)]), ("Assembly 3411", [("A", 3411)]), ("S.B. 6953", [("S", 6953)]),
    ("Sen. Bill 6953", [("S", 6953)]), ("senate bill s6953", [("S", 6953)]), ("s6953", [("S", 6953)]),
    ("AB 7884/ SB 7604", [("A", 7884), ("S", 7604)]), ("A6635a/S5552a", [("A", 6635), ("S", 5552)]),
    ("A10087-A, S9038-A", [("A", 10087), ("S", 9038)]), ("S6953 and A6453", [("S", 6953), ("A", 6453)]),
    ("S.4351-A / A.3939-A – creation of loved one death guide", [("S", 4351), ("A", 3939)]),
    ("Intervenor funding (S.2477/A.836)", [("S", 2477), ("A", 836)]), ("A01211 &amp; NY Foundling", [("A", 1211)]),
    ("S6953, S6953-B", [("S", 6953)]),
    # not bill numbers
    ("2025 Budget funding request", []), ("A 2026 budget", []), ("a 100 percent", []), ("a 6953", []),
    ("A 1,000 jobs", []), ("Part S 123", []), ("Tier A 300", []), ("SFY27 - AI technology", []),
    ("Chapter 170 of the Laws of 2023", []), ("Access- A- Ride", []), ("S123456", []), ("TEDE Part X & W", []),
    ("A1C testing", []), ("Amazon S3 storage", []), ("U.S. 1234", []), ("CHILDREN'S 100", []),
    ("Senate 2025 session", []), ("", []), (None, []),
])
def test_bill_refs(text, refs):
    assert ny.bill_refs(text)[0] == refs


@pytest.mark.parametrize("text,years", [
    ("Chapter amendment to LOADing Act (S7543-A of 2023)", {2023}),
    ("Discuss reintroduction of A7460/S4791 (2024) with changes", {2024}),
    ("S6953/A6453 (RAISE Act) FY 2024-25", set()), ("SFY2024 budget, A3005", set()), ("S2024", set()),
])
def test_years_outside_bill_numbers(text, years):
    assert ny.bill_refs(text)[1] == years


def test_index_bills(tmp_path):
    index = ny.index_bills(bills_dir(tmp_path))
    assert index[("S", 6953)] == [{"id": "ny-2025-s-06953", "years": {2025, 2026}, "introduced": "2025-03-27"}]
    assert {r["id"] for r in index[("S", 185)]} == {"ny-2025-s-00185", "ny-2025s1-s-00185"}
    assert ("SB", 53) not in index and len({r["id"] for v in index.values() for r in v}) == len(RECORDS)


@pytest.mark.parametrize("year,period,end", [
    ("2025", "Jan/Feb", "2025-02-28"), ("2024", "Jan/Feb", "2024-02-29"), ("2025", "May/June", "2025-06-30"),
    ("2025", "July/Aug", "2025-08-31"), ("2026", "Nov/Dec", "2026-12-31"), ("2026", "Jan/June", "2026-06-30"),
    ("2025", "July/Dec", "2025-12-31"),
])
def test_period_end(year, period, end):
    assert ny.period_end(year, period) == end


@pytest.mark.parametrize("year,period", [("2025", "Q1"), ("", "Jan/Feb"), ("2025", None)])
def test_unknown_period_is_an_error(year, period):
    with pytest.raises(ny.SourceError, match="reporting period"):
        ny.period_end(year, period)


def test_names_unescape_before_splitting():
    assert ny.names("Orchard &amp; Vine Holdings; Orchard Vine Data Co.;", "x") == [ORCHARD, ORCHARD_DATA]
    assert ny.names("M&amp;T BANK  CORPORATION ;", None) == ["M&T BANK CORPORATION"]
    assert ny.names(None, "Fallback Client") == ["Fallback Client"] and ny.names(";", "") == []


# ------------------------------------------------------------------------------------------- by_bill

def test_parse_fixture(tmp_path):
    stats = {}
    assert parsed(tmp_path, stats) == EXPECTED
    assert stats == {"rows": sum(int(r["n"]) for r in REPORTS), "filings": 10, "filings_used": 9,
                     "bill_entries": 17, "entries_with_number": 14, "matched": 12, "untracked": 1, "ambiguous": 1,
                     "before_introduced": 1, "earlier_session": 1, "superseded_entries": 2, "monitoring_only": 2}


def test_amendment_replaces_the_original(tmp_path):
    # Form 700200 (Original, July/Aug 2025) listed A3005; its amendment 720300 does not, so Lumen is not on A3005.
    out = parsed(tmp_path)
    assert all(x["organization"] != LUMEN for x in out["ny-2025-a-03005"])
    without_amendment = [r for r in REPORTS if r["form_submission_id"] != "720300"]
    out = ny.parse_reports(without_amendment, ny.index_bills(bills_dir(tmp_path / "x")))
    assert [x["organization"] for x in out["ny-2025-a-03005"]] == [LUMEN, ORCHARD, ORCHARD_DATA]


def test_rows_for_untracked_or_ambiguous_bills_are_dropped(tmp_path):
    out = parsed(tmp_path)
    assert set(out) == set(EXPECTED) and set(out) <= set(RECORDS)
    assert not any(k.endswith("00185") for k in out)  # S185 matches a regular and a special-session record
    assert ny.parse_reports(REPORTS, {}) == {}


def test_one_row_per_organization_with_the_latest_position(tmp_path):
    for rid, rows in parsed(tmp_path).items():
        orgs = [x["organization"].casefold() for x in rows]
        assert len(orgs) == len(set(orgs)), rid
        assert all(x["position"] in ny.POSITIONS for x in rows)
    # S9001: monitoring only in one entry, lobbied in another, same period -> lobbied.
    assert {x["position"] for x in parsed(tmp_path / "x")["ny-2025-s-09001"]} == {"lobbied"}


def test_prose_only_is_an_error():
    rows = [dict(r, bill="Housing policy") for r in REPORTS if "bill" in r]
    with pytest.raises(ny.SourceError, match="no bill numbers"):
        ny.parse_reports(rows, {})


def test_bad_layout_is_an_error():
    with pytest.raises(ny.SourceError, match="layout"):
        ny.parse_reports([{"error": True, "message": "x"}], {})
    with pytest.raises(ny.SourceError, match="reporting period"):
        ny.parse_reports([dict(REPORTS[0], reporting_period="Q2")], ny.index_bills(Path("/nonexistent")))


# ------------------------------------------------------------------------------------------- spending

def test_spending():
    orgs = [LUMEN, ORCHARD, ORCHARD_DATA, "Saranac Civic Fund"]
    out = ny.parse_spending(CSA, orgs)
    assert list(out) == [LUMEN, ORCHARD]
    # Jan/June 2025 from the amendment (36,000 + 250 + 12,000.50), July/Dec 2025 (36,000), Jan/June 2026 (36,000).
    assert out[LUMEN]["amount"] == 120250.5 and out[LUMEN]["period"] == "2025-2026"
    assert "(Jan/June 2025, July/Dec 2025, Jan/June 2026; latest amendment of each)" in out[LUMEN]["basis"]
    assert out[ORCHARD]["amount"] == 8120.75 and "(Jan/June 2026;" in out[ORCHARD]["basis"]
    assert out[ORCHARD]["basis"].startswith("Current Period Compensation plus Current Period Reimbursement")


def test_spending_counts_only_what_the_organization_paid():
    # HUDSON QUILL's payment to its sub-lobbyist for Lumen is not Lumen's spending, and 2024 is out of range.
    out = ny.parse_spending(CSA, [LUMEN, "HUDSON QUILL STRATEGIES, LLC"])
    assert out[LUMEN]["amount"] == 120250.5 and out["HUDSON QUILL STRATEGIES, LLC"]["amount"] == 5000.0
    assert ny.parse_spending(CSA, ["Nobody"]) == {}


def test_bad_amount_is_an_error():
    with pytest.raises(ny.SourceError, match="not a number"):
        ny.parse_spending([dict(CSA[1], current_period_compensation="n/a")], [LUMEN])


# ------------------------------------------------------------------------------------------- fetching

class FakeResponse:
    def __init__(self, data=None, status=200):
        self.data, self.status_code = data, status
        self.text = json.dumps(data)

    def json(self):
        if isinstance(self.data, str):
            raise ValueError("not JSON")
        return self.data


class FakeSession:
    """Answers the module's queries from the fixtures the way Socrata does."""

    def __init__(self, timeout_wider_than=None, status=200, columns=None):
        self.calls, self.timeout_wider_than, self.status = [], timeout_wider_than, status
        self.columns = columns

    def get(self, url, params=None, timeout=None, headers=None):
        params = params or {}
        self.calls.append((url, dict(params)))
        if "/api/views/" in url:
            cols = self.columns or (ny.REPORT_COLUMNS if ny.REPORTS_ID in url else ny.CSA_COLUMNS)
            return FakeResponse({"columns": [{"fieldName": c} for c in cols], "rowsUpdatedAt": UPDATED})
        where = params.get("$where", "")
        if url == ny.REPORTS_URL and params.get("$order") == "form_submission_id DESC":
            return FakeResponse([{"form_submission_id": max(r["form_submission_id"] for r in REPORTS)}])
        if self.status != 200:
            return FakeResponse({"message": "query.soql.no-such-column"}, self.status)
        if url == ny.REPORTS_URL:
            a, b = map(int, re.search(r"between (\d+) and (\d+)", where).groups())
            if self.timeout_wider_than is not None and b - a + 1 > self.timeout_wider_than:
                raise requests.Timeout("read timed out")
            rows = [r for r in REPORTS if a <= int(r["form_submission_id"]) <= b]
        elif url == ny.CSA_URL:
            wanted = {n.replace("''", "'") for n in re.findall(r"'((?:[^']|'')*)'", where.split(" in (", 2)[-1])}
            rows = [r for r in CSA if r["contractual_client_name"].upper() in wanted and r["reporting_year"] in ("2025", "2026")]
        else:
            return FakeResponse({"message": "not found"}, 404)
        offset, limit = int(params.get("$offset", 0)), int(params.get("$limit", 1000))
        return FakeResponse(rows[offset:offset + limit])


def api(**kw):
    return ny.Api(FakeSession(**kw), pause=0)


def by_form(rows):
    return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))


def test_fetch_reports_reads_every_window():
    session = FakeSession()
    rows = ny.fetch_reports(ny.Api(session, pause=0), log=lambda *a: None)
    assert by_form(rows) == by_form(REPORTS)
    windows = [p["$where"] for u, p in session.calls if "between" in p.get("$where", "")]
    assert windows[0].startswith(f"form_submission_id between {ny.FIRST_FORM_ID} and {ny.FIRST_FORM_ID + ny.WINDOW - 1}")
    assert all("reporting_year in (2025, 2026)" in w for w in windows)
    p = session.calls[-1][1]
    assert "case(lobbying_focus_type = 'State Bill', focus_identifying_number) as bill" in p["$select"]
    assert p["$group"].startswith("form_submission_id,reporting_year,reporting_period,filing_type")


def test_slow_windows_are_split():
    logged, session = [], FakeSession(timeout_wider_than=3000)
    rows = ny.fetch_reports(ny.Api(session, pause=0), first=700000, window=10000, log=logged.append)
    assert by_form(rows) == by_form(REPORTS)
    assert logged[0] == "  form ids 700000-709999 timed out (read timed out); trying 5000 ids"
    assert logged[1] == "  form ids 700000-704999 timed out (read timed out); trying 2500 ids"
    spans = [tuple(map(int, re.search(r"between (\d+) and (\d+)", p["$where"]).groups()))
             for u, p in session.calls if "between" in p.get("$where", "")]
    answered = [(a, b) for a, b in spans if b - a + 1 <= 3000]
    assert answered[0][0] == 700000 and answered[-1][1] == 720300  # contiguous cover, no gaps or overlaps
    assert all(answered[i][1] + 1 == answered[i + 1][0] for i in range(len(answered) - 1))


def test_window_that_keeps_timing_out_is_an_error():
    with pytest.raises(ny.SourceError, match="kept timing out"):
        ny.fetch_reports(api(timeout_wider_than=0), first=700000, window=50, log=lambda *a: None)


def test_pages_are_followed(monkeypatch):
    monkeypatch.setattr(ny, "PAGE", 4)
    session = FakeSession()
    assert by_form(ny.fetch_reports(ny.Api(session, pause=0), first=700000, window=100000, log=lambda *a: None)) == \
        by_form(REPORTS)
    assert [p["$offset"] for u, p in session.calls if "$offset" in p] == [0, 4, 8, 12, 16]  # 19 rows


def test_query_errors_are_reported():
    with pytest.raises(ny.SourceError, match="HTTP 400"):
        ny.fetch_reports(api(status=400), log=lambda *a: None)
    with pytest.raises(ny.SourceError, match="no longer has column.*focus_identifying_number"):
        ny.check_columns(api(columns=[c for c in ny.REPORT_COLUMNS if c != "focus_identifying_number"]),
                         ny.REPORTS_ID, ny.REPORT_COLUMNS)


def test_fetch_csa_in_batches(monkeypatch):
    monkeypatch.setattr(ny, "BATCH_CHARS", 30)
    session = FakeSession()
    rows = ny.fetch_csa(ny.Api(session, pause=0), [LUMEN, ORCHARD, ORCHARD_DATA, "O'Brien Fund"])
    assert by_form(rows) == by_form([r for r in CSA if r["reporting_year"] != "2024" and
                                     r["contractual_client_name"].upper() in {LUMEN, ORCHARD.upper()}])
    wheres = [p["$where"] for u, p in session.calls if u == ny.CSA_URL]
    assert len(wheres) == 4 and any("'O''BRIEN FUND'" in w for w in wheres)
    assert all(w.startswith("reporting_year in (2025, 2026) AND upper(contractual_client_name) in (") for w in wheres)


# ------------------------------------------------------------------------------------------- main

def run_main(tmp_path, *extra, session=None):
    out = tmp_path / "state_lobbying" / "ny.json"
    code = ny.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out), *extra],
                   api=ny.Api(session or FakeSession(), pause=0))
    return code, out


def test_main_writes_the_contract_shape(tmp_path, capsys):
    code, out = run_main(tmp_path)
    assert code == 0
    doc = json.loads(out.read_text())
    assert list(doc) == ["state", "source", "source_url", "retrieved_at", "kinds", "note", "by_bill", "spending"]
    assert doc["state"] == "NY" and doc["kinds"] == ["bills", "spending"] and doc["retrieved_at"].endswith("Z")
    assert doc["source_url"] == ny.REPORTS_PAGE and ny.REPORTS_ID in doc["source"] and ny.CSA_ID in doc["source"]
    assert "2026-10-22" in doc["note"] and "Mar/Apr 2026" in doc["note"]
    assert doc["by_bill"] == EXPECTED
    for rid, rows in doc["by_bill"].items():
        assert (tmp_path / "bills" / f"{rid}.json").exists()
        assert all(list(x) == ["organization", "position", "date", "lobbyist", "source_url"] for x in rows)
    orgs = {x["organization"] for rows in doc["by_bill"].values() for x in rows}
    assert set(doc["spending"]) == {LUMEN, ORCHARD} and set(doc["spending"]) <= orgs
    assert doc["spending"][LUMEN]["amount"] == 120250.5
    printed = capsys.readouterr().out
    assert "12 naming a tracked bill" in printed and "on 5 of 8 tracked bills" in printed


def test_saved_copy_gives_the_same_output(tmp_path):
    saved = tmp_path / "saved.json"
    assert run_main(tmp_path / "a", "--save", str(saved))[0] == 0
    code, out = run_main(tmp_path / "b", "--input", str(saved), session=FakeSession(status=500))
    assert code == 0
    first = json.loads((tmp_path / "a" / "state_lobbying" / "ny.json").read_text())
    second = json.loads(out.read_text())
    assert {k: v for k, v in first.items() if k != "retrieved_at"} == \
        {k: v for k, v in second.items() if k != "retrieved_at"}


@pytest.mark.parametrize("failure", ["http", "columns", "missing input"])
def test_main_keeps_previous_output_on_failure(tmp_path, capsys, failure):
    out = tmp_path / "ny.json"
    out.write_text('{"previous": true}')
    args = ["--bills", str(bills_dir(tmp_path)), "--out", str(out)]
    session = FakeSession()
    if failure == "http":
        session = FakeSession(status=400)
    elif failure == "columns":
        session = FakeSession(columns=["form_submission_id"])
    else:
        args += ["--input", str(tmp_path / "nope.json")]
    assert ny.main(args, api=ny.Api(session, pause=0)) == 1
    assert out.read_text() == '{"previous": true}'
    assert "left as it was" in capsys.readouterr().err
