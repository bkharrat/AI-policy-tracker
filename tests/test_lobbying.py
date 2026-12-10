"""Offline checks of tracker.lobbying: bill references, AI flags, amendments, attach(), and full runs
against a fixture shaped like the lda.gov API, with the network replaced by a fake session."""
import copy
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
import requests

import tracker.lobbying as lb
from tracker.build import SCHEMA
from tracker.terms import load_terms

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "lda_filings.json").read_text())
DOC = "https://lda.gov/filings/public/filing/5f0c1d2e-0000-4000-8000-{:012d}/print/"


@pytest.mark.parametrize("text,want", [
    ("H.R. 1234", ["hr-1234"]), ("HR 1234", ["hr-1234"]), ("H. R. 1234", ["hr-1234"]), ("H.R.1234", ["hr-1234"]),
    ("HR1234", ["hr-1234"]), ("H.R 3208", ["hr-3208"]), ("S. 146", ["s-146"]), ("S.146", ["s-146"]),
    ("H.J.Res. 12", ["hjres-12"]), ("H.J. Res. 12", ["hjres-12"]), ("S.J.Res.59", ["sjres-59"]), ("SJRES 4", ["sjres-4"]),
    ("H.Con.Res. 38", ["hconres-38"]), ("H.ConRes.38", ["hconres-38"]), ("S. Con. Res. 7", ["sconres-7"]),
    ("H.Res. 5", ["hres-5"]), ("H. Res. 5", ["hres-5"]), ("H.RES.5", ["hres-5"]), ("S.Res. 9", ["sres-9"]), ("S. Res. 9", ["sres-9"]),
    ("Lobbied in support of S 463/HR 1065, the Protect Our Letter Carriers Act", ["s-463", "hr-1065"]),
    ("HR9062/S470 Respect State Housing Laws Act", ["hr-9062", "s-470"]),
    ("Take It Down Act (S.146, H.R.633); S. 146 again", ["s-146", "hr-633"]),
    ("H.R. 2866No Visas for Anti-Semitic Students Act", ["hr-2866"]),
    ("H.R. 1, the One Big Beautiful Bill Act.", ["hr-1"]),
    ("supported S. 146.", ["s-146"]),
    ("H.R. 5388 and\nS. 2938", ["hr-5388", "s-2938"]),
    ("H.R. 4366 (118th Congress) and H.R. 10", ["hr-10"]),
])
def test_bill_refs_finds_each_spelling(text, want):
    assert lb.bill_refs(text, 2026) == [f"us-119-{w}" for w in want]


@pytest.mark.parametrize("text", [
    "Section 230", "SECTION 230 reform", "Sec. 230", "USTR's s. 301 investigation", "S. Rept. 119-12", "H.R. Rep. 119-45",
    "H. Rept. 119-1", "Pub. L. 119-21", "P.L. 118-5", "$1,000", "$1.5 billion for rural hospitals", "US$ 5 million", "S$100",
    "the U.S. 2026 budget", "U.S.\n12", "15 U.S.C. 1234", "AMERICA'S 2026 farm bill", "the FCC'S 5G fund", "S 5G", "H-1B visas",
    "S. Amdt. 123", "S.J. 28", "lobbied the Senate; see S.", "MEDICAL DEVICES. 2. TAX ISSUES", "S. 1,000 jobs", "H 123",
    "S. 3.5 percent", "S. 119-12", "S 123456",
])
def test_bill_refs_ignores_lookalikes(text):
    assert lb.bill_refs(text, 2026) == []


def test_bill_refs_only_for_119th_congress_years():
    assert lb.bill_refs("H.R. 1234", 2025) == ["us-119-hr-1234"]
    assert lb.bill_refs("H.R. 1234", 2024) == [] and lb.bill_refs("H.R. 1234", 2027) == []


def test_ai_snippet():
    terms = load_terms()
    assert "artificial intelligence" in lb.ai_snippet("Issues related to artificial intelligence safety.", terms)
    assert lb.ai_snippet("Use of AI in prior authorization", terms)
    assert lb.ai_snippet("AI/AN health programs at the Indian Health Service", terms) is None
    assert lb.ai_snippet("Artificial insemination programs for dairy herds", terms) is None
    assert lb.ai_snippet("Medicare physician fee schedule", terms) is None
    long = "Appropriations for many agencies and programs. " * 10 + "Chatbot safety for minors. " + "More text. " * 30
    snip = lb.ai_snippet(long, terms)
    assert len(snip) <= 200 and "Chatbot" in snip and not snip.startswith(" ")


def _rec(ftype, posted, client_id=1, bills=(), ai=()):
    return {"type": ftype, "period": "2026 Q3", "posted": posted, "registrant": "R", "registrant_id": 9, "client": f"C{client_id}",
            "client_id": client_id, "url": "https://lda.gov/x", "amount": None, "bills": list(bills), "ai": list(ai)}


def test_latest_amendment_replaces_earlier_reports():
    filings = {
        "orig": _rec("Q3", "2026-10-20T10:00:00-04:00", bills=["us-119-hr-1"]),
        "amend1": _rec("3A", "2026-11-02T09:00:00-05:00", bills=["us-119-hr-2"]),
        "amend2": _rec("3A", "2026-11-20T09:00:00-05:00", bills=["us-119-hr-3"]),
        "other_client": _rec("Q3", "2026-10-19T10:00:00-04:00", client_id=2, ai=["AI policy"]),
    }
    assert set(lb.latest(filings)) == {"amend2", "other_client"}
    # an amendment wins over the original even when the original's timestamp is later
    assert set(lb.latest({"o": _rec("Q3", "2026-12-01T00:00:00-05:00"), "a": _rec("3A", "2026-11-01T00:00:00-04:00")})) == {"a"}
    # a no-activity amendment with no AI text or bills hides the report it replaces
    filings["amend3"] = _rec("3AY", "2026-12-01T09:00:00-05:00")
    out = lb.build_output({"filings": filings, "backfilled": {}})
    assert out["by_bill"] == {} and [e["client"] for e in out["ai_general"]] == ["C2"]


def _bill(rid, **extra):
    rec = json.loads((ROOT / "schema" / "example-bill.json").read_text())
    rec.pop("_note")
    _, congress, kind, num = rid.split("-")
    rec.update(id=rid, jurisdiction={"code": "US", "name": "Congress", "level": "federal"}, session="119th Congress",
               identifier=f"{kind.upper()} {num}", **extra)
    rec["dates"] = {**rec["dates"], "introduced": "2025-01-15"}  # before every fixture filing's quarter
    return rec


def _write_bills(d: Path, rids, **extra):
    d.mkdir(parents=True, exist_ok=True)
    for rid in rids:
        (d / f"{rid}.json").write_text(json.dumps(_bill(rid, **extra), indent=1, ensure_ascii=False))


def test_attach_writes_only_lobbying_fields(tmp_path):
    _write_bills(tmp_path, ["us-119-hr-633", "us-119-s-5"])
    stale = _bill("us-119-s-5", lobbying=[{"client": "Old", "registrant": "Old", "period": "2025 Q1", "url": "https://lda.gov/old"}])
    stale["signals"]["lobbying_filings"] = 1
    (tmp_path / "us-119-s-5.json").write_text(json.dumps(stale, indent=1, ensure_ascii=False))
    (tmp_path / "ca-2025-sb-1.json").write_text('{"keep": "me"}')
    before = {p.name: json.loads(p.read_text()) for p in tmp_path.glob("*.json")}
    entry = {"client": "Acme", "registrant": "Firm", "period": "2026 Q3", "filing_uuid": "u1", "url": "https://lda.gov/f/u1/print/",
             "amount": 10000.0, "amount_note": lb.AMOUNT_NOTE}
    by_bill = {"us-119-hr-633": [entry, dict(entry, period="2026 Q2", filing_uuid="u2")], "us-119-hr-999": [entry]}

    assert lb.attach(tmp_path, by_bill) == 2
    hr = json.loads((tmp_path / "us-119-hr-633.json").read_text())
    assert hr["lobbying"] == [{"client": "Acme", "registrant": "Firm", "period": "2026 Q3", "url": "https://lda.gov/f/u1/print/"},
                              {"client": "Acme", "registrant": "Firm", "period": "2026 Q2", "url": "https://lda.gov/f/u1/print/"}]
    assert hr["signals"]["lobbying_filings"] == 2
    s5 = json.loads((tmp_path / "us-119-s-5.json").read_text())
    assert s5["lobbying"] == [] and s5["signals"]["lobbying_filings"] == 0
    for name, old in before.items():
        new = json.loads((tmp_path / name).read_text())
        for rec in (old, new):
            rec.pop("lobbying", None)
            rec.get("signals", {}).pop("lobbying_filings", None)
        assert new == old, name  # nothing else changed
    assert not list(SCHEMA.iter_errors(hr))
    assert not (tmp_path / "us-119-hr-999.json").exists()
    assert lb.attach(tmp_path, by_bill) == 0  # unchanged on a second run


class FakeResponse:
    def __init__(self, status, body=None, headers=None, url=""):
        self.status_code, self._body, self.headers, self.url = status, body, headers or {}, url

    def json(self):
        return copy.deepcopy(self._body)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    """Answers /filings/ like the API: filing_year, ordering, page, filing_dt_posted_after and the text search."""

    def __init__(self, throttle_once=False):
        self.headers, self.calls, self.throttle = {}, [], throttle_once

    def get(self, url, params=None, timeout=None):
        parts = urlsplit(url)
        assert url.startswith("https://lda.gov/api/v1/filings/")
        q = {**dict(parse_qsl(parts.query)), **{k: str(v) for k, v in (params or {}).items()}}
        self.calls.append((q, dict(self.headers)))
        if self.throttle:
            self.throttle = False
            return FakeResponse(429, {"detail": "Request was throttled."}, {"Retry-After": "3"})
        year_pages = FIXTURE["pages"][q["filing_year"]]
        if "filing_specific_lobbying_issues" in q:
            phrases = re.findall(r'"([^"]+)"', q["filing_specific_lobbying_issues"])
            hits = [f for p in year_pages for f in p["results"]
                    if any(ph in (a["description"] or "") for a in f["lobbying_activities"] for ph in phrases)]
            return FakeResponse(200, {"count": len(hits), "next": None, "previous": None, "results": hits})
        n = int(q.get("page", 1))
        body = copy.deepcopy(year_pages[n - 1])
        if "filing_dt_posted_after" in q:
            body["results"] = [f for f in body["results"] if f["dt_posted"][:10] >= q["filing_dt_posted_after"]]
        body["next"] = "https://lda.gov/api/v1/filings/?" + urlencode({**q, "page": n + 1}) if n < len(year_pages) else None
        return FakeResponse(200, body, url=url)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Paths in a temp dir, a fake API session and no real sleeping. Returns run(*args) -> FakeSession."""
    monkeypatch.setattr(lb, "BILLS", tmp_path / "bills")
    monkeypatch.setattr(lb, "OUT", tmp_path / "lobbying.json")
    monkeypatch.setattr(lb, "STATE_FILE", tmp_path / "state" / "lobbying.json")
    monkeypatch.setattr(lb, "TOTALS_FILE", tmp_path / "state" / "lobbying_totals.json")
    monkeypatch.setenv("LDA_API_KEY", "test-key")
    slept = []
    monkeypatch.setattr(lb.time, "sleep", slept.append)
    _write_bills(tmp_path / "bills", ["us-119-s-146", "us-119-hr-633", "us-119-hr-9381", "us-119-s-2938"])
    _write_bills(tmp_path / "bills", ["us-119-hr-1234"],
                 lobbying=[{"client": "Stale", "registrant": "Stale", "period": "2024 Q4", "url": "https://lda.gov/stale"}])

    def run(*args, throttle_once=False):
        session = FakeSession(throttle_once)
        monkeypatch.setattr(lb.requests, "Session", lambda: session)
        monkeypatch.setattr(sys, "argv", ["tracker.lobbying", *args])
        lb.main()
        return session

    run.dir, run.slept = tmp_path, slept
    return run


def _load(path):
    return json.loads(Path(path).read_text())


def test_end_to_end_on_fixture(env):
    api = env(throttle_once=True)
    assert all(h.get("Authorization") == "Token test-key" for _, h in api.calls)
    first = api.calls[0][0]
    assert first["filing_year"] == "2026" and first["ordering"] == "dt_posted" and first["page_size"] == "25"
    assert "filing_dt_posted_after" not in first
    assert any(s >= 3 for s in env.slept)  # waited out the 429's Retry-After, then retried
    assert len(api.calls) == 4  # 429 + two pages of 2026 + one page of 2025

    out = _load(env.dir / "lobbying.json")
    assert out["complete"] is True and "cannot vouch" in out["disclaimer"]
    # The Q1 2025 report named H.R. 1234; its amendment (1A) replaced it and names S. 146 and H.J.Res. 12 instead.
    # The Q2 2026 report naming H.R. 9381 was replaced by an amendment with no AI text or bills. H.R. 1 is named
    # only in a tax activity with no AI text and isn't a tracked bill; H.R. 2 sits next to "artificial insemination".
    # Only bills the tracker publishes are kept in the output (the fixture tracks three of the five named).
    assert set(out["by_bill"]) <= {"us-119-hjres-12", "us-119-hr-5388", "us-119-hr-633", "us-119-s-146", "us-119-s-2938"}
    assert set(out["by_bill"]) == set(out["by_bill_counts"]) and "us-119-s-2938" in out["by_bill"]
    assert out["by_bill"]["us-119-s-146"] == [{
        "client": "NOVA MODELS INC", "registrant": "BLUE RIDGE POLICY GROUP LLC", "period": "2025 Q1",
        "filing_uuid": "5f0c1d2e-0000-4000-8000-000000000003", "url": DOC.format(3), "amount": 90000.0}]
    assert out["by_bill"]["us-119-s-2938"][0]["amount"] == 1250000.0  # self-filer: expenses
    assert [(e["client"], e["period"]) for e in out["ai_general"]] == [
        ("MIDWEST HOSPITAL ASSOCIATION", "2026 Q3"), ("Nova Models Inc", "2026 Q3"), ("NOVA MODELS INC", "2025 Q1")]
    assert all(0 < len(e["snippet"]) <= 200 for e in out["ai_general"])
    assert out["by_client"] == {
        "COALITION FOR SAFE KIDS ONLINE": {"filings": 1, "periods": ["2026 Q3"], "bills": ["us-119-hr-633"]},
        "MIDWEST HOSPITAL ASSOCIATION": {"filings": 1, "periods": ["2026 Q3"], "bills": []},
        "NOVA MODELS INC": {"filings": 2, "periods": ["2026 Q3", "2025 Q1"],
                            "bills": ["us-119-hjres-12", "us-119-hr-5388", "us-119-s-146", "us-119-s-2938"]},
    }

    bills = {p.stem: _load(p) for p in (env.dir / "bills").glob("*.json")}
    assert bills["us-119-s-146"]["lobbying"] == [{"client": "NOVA MODELS INC", "registrant": "BLUE RIDGE POLICY GROUP LLC",
                                                   "period": "2025 Q1", "url": DOC.format(3)}]
    assert {k: v["signals"]["lobbying_filings"] for k, v in bills.items()} == {
        "us-119-s-146": 1, "us-119-hr-633": 1, "us-119-s-2938": 1, "us-119-hr-9381": 0, "us-119-hr-1234": 0}
    assert bills["us-119-hr-1234"]["lobbying"] == []  # the stale entry is gone
    assert all(not list(SCHEMA.iter_errors(b)) for b in bills.values())

    state = _load(env.dir / "state" / "lobbying.json")
    assert state["cursor"] == {"2025": "2025-07-21T16:44:09-04:00", "2026": "2026-10-21T10:02:00-04:00"}
    assert "5f0c1d2e-0000-4000-8000-000000000002" not in state["filings"]  # RR registration: not an LD-2

    # Next night: a bill joined data/bills, so older filings are searched for it; the scan starts at the cursor's day.
    _write_bills(env.dir / "bills", ["us-119-s-1748"])
    api = env()
    search = [q for q, _ in api.calls if "filing_specific_lobbying_issues" in q]
    assert len(search) == 2 and '"S.1748"' in search[0]["filing_specific_lobbying_issues"]
    scans = [q for q, _ in api.calls if "filing_specific_lobbying_issues" not in q]
    assert [(q["filing_year"], q["filing_dt_posted_after"]) for q in scans] == [("2026", "2026-10-21"), ("2026", "2026-10-21"), ("2025", "2025-07-21")]
    out2 = _load(env.dir / "lobbying.json")
    assert out2["by_bill"]["us-119-s-1748"][0]["client"] == "COALITION FOR SAFE KIDS ONLINE"
    assert {k: v for k, v in out2["by_bill"].items() if k != "us-119-s-1748"} == out["by_bill"]
    assert _load(env.dir / "bills" / "us-119-s-1748.json")["signals"]["lobbying_filings"] == 1


def test_backfill_stops_at_page_budget_and_resumes(env):
    env("--max-pages", "1")
    state = _load(env.dir / "state" / "lobbying.json")
    assert state["cursor"] == {"2026": "2026-08-03T11:20:00-04:00"} and state["backfilled"] == {}
    assert _load(env.dir / "lobbying.json")["complete"] is False

    api = env()
    assert api.calls[0][0]["filing_dt_posted_after"] == "2026-08-03"
    assert _load(env.dir / "lobbying.json")["complete"] is True
    assert "us-119-s-2938" in _load(env.dir / "lobbying.json")["by_bill"]


@pytest.mark.parametrize("text", ["H.R. 4366 (118th Congress)", "S.2714, CREATE AI Act of 2023", "H.R. 6655 (Previous Congress)",
                                  "H.R. 7 (prior Congress)"])
def test_bill_refs_skips_bills_of_an_earlier_congress(text):
    assert lb.bill_refs(text, 2026) == []
    assert lb.bill_refs(text + "; H.R. 1 One Big Beautiful Bill Act", 2026) == ["us-119-hr-1"]


def test_a_report_is_not_attached_to_a_bill_introduced_after_its_quarter():
    filings = {"a": {"period": "2025 Q3", "posted": "2025-10-10T09:00:00-04:00", "bills": ["us-119-hr-10515", "us-119-hr-1"]},
               "b": {"period": "2026 Q3", "posted": "2026-10-19T09:00:00-04:00", "bills": ["us-119-hr-10515"]},
               "c": {"period": "2025 Q2", "posted": "2025-07-18T09:00:00-04:00", "bills": ["us-119-s-2296"]}}  # numbered July 15, named in the Q2 report
    out = lb.drop_later_bills(filings, {"us-119-hr-10515": "2026-09-21", "us-119-hr-1": "2025-05-20", "us-119-s-2296": "2025-07-15"})
    assert out["a"]["bills"] == ["us-119-hr-1"] and out["b"]["bills"] == ["us-119-hr-10515"] and out["c"]["bills"] == ["us-119-s-2296"]
