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


TITLES = {"us-119-s-146": "TAKE IT DOWN Act", "us-119-hr-633": "TAKE IT DOWN Act", "us-119-hr-9381": "Chip Security Act",
          "us-119-s-2938": "Artificial Intelligence Risk Evaluation Act of 2025", "us-119-s-1748": "Kids Online Safety Act"}


def _bill(rid, **extra):
    rec = json.loads((ROOT / "schema" / "example-bill.json").read_text())
    rec.pop("_note")
    _, congress, kind, num = rid.split("-")
    rec.update(id=rid, jurisdiction={"code": "US", "name": "Congress", "level": "federal"}, session="119th Congress",
               identifier=f"{kind.upper()} {num}", **{"title": TITLES.get(rid, rec["title"]), **extra})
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


# --- Titles beside bill numbers. Every text below is copied from a filing on lda.gov, unless a comment says otherwise.

def _titles(**names):
    """Titles as load_titles() builds them; keys are written hr_3434 or s_1213, values are the title or (title, tier)."""
    fixes = lb.load_corrections()
    out = lb.Titles()
    for k, t in names.items():
        rid, (title, tier) = "us-119-" + k.replace("_", "-"), t if isinstance(t, tuple) else (t, 1)
        out[rid] = lb.BillTitle(title, tier, fixes["other_names"].get(rid, ()), fixes["wrong_names"].get(rid, ()))
    return out


OURS = _titles(
    hr_3434="Protecting AI and Cloud Competition in Defense Act of 2025", hr_7576="AI Workforce Training Act",
    hr_5584="LIFT AI Act", hr_3775="AI Training Extension Act of 2025", s_2714=("CHAT Act", 2), s_3339="AI Workforce PREPARE Act",
    hr_6879="RESTRICT Act", s_3680="Eliminating Bias in Algorithmic Systems Act of 2026", hr_6371="No Robot Bosses Act",
    s_3410="A bill to establish Federal agency technology and artificial intelligence talent teams to improve competitive service hiring practices, and for other purposes.",
    s_2381="PROACTIV Artificial Intelligence Data Act of 2025", hr_4142="No Adversarial AI Act")


@pytest.mark.parametrize("text,rid", [
    ("H.R. 3434 - The National Defense Authorization Act for Fiscal Year 2026\nS. 2296 - The National Defense Authorization Act", "hr-3434"),
    ("Monitor H.R. 7576 Farm, Food, and National Security Act of 2026 (Farm Bill) and Senate Agricultural Act of 2026", "hr-7576"),
    ("supported the forestry title provisions in the Farm Bill (H.R. 7576); H.R. 4669 the FEMA Reform Act", "hr-7576"),
    ("H.R. 5584 - Medicaid Third Party Liability Act - Rep. Burgess, Michael", "hr-5584"),
    ("H.R. 3775 - Fair Prescription Drug Prices for Americans Act - Rep. Van Drew, Jefferson", "hr-3775"),
    ("Potential legislation similar to H.R. 5077/S. 2714, the Creating Resources for Every American To Experiment with Artificial Intelligence (CREATE AI) Act", "s-2714"),
    ("H.R. 6621/S. 3339 - Workforce of the Future Act of 2025", "s-3339"),
    ("Freedom for Agriculture Repair and Maintenance Act (FARM Act); H.R.6879, Farm Freedom to Repair Act; FY 2026", "hr-6879"),
    ("S. 3680 - Paid Family and Medical Leave (PFML) Tax Credit Extension and Enhancement Act", "s-3680"),
    ("Gene Therapy\nHR 6371 - budget neutrality bill\nS. 1546/H.R. 3152 The Patent Eligibility Restoration Act", "hr-6371"),
    ("that legacy is at risk. REUNITING FAMILIES ACT (S. 3410 / H.R. 6565): Letter to Congress", "s-3410"),
    ("S.2381/H.R.1944, the 10 Percent Credit Card Interest Rate Cap Act - all provisions", "s-2381"),
])
def test_a_number_beside_another_bills_title_is_not_our_bill(text, rid):
    assert f"us-119-{rid}" not in lb.bill_refs(text, 2026, OURS)


def test_dropped_numbers_are_kept_for_a_person_to_check():
    refs, titled, dropped = lb.named_bills("H.R. 5584 - Medicaid Third Party Liability Act; H.R. 4142 - No Adversarial AI Act", 2026, OURS)
    assert refs == titled == ["us-119-hr-4142"] and dropped[0][0] == "us-119-hr-5584" and "Medicaid Third Party" in dropped[0][1]


@pytest.mark.parametrize("text,title", [
    ("H.R. 9999, Nurture Originals, Foster Art, and Keep Entertainment Safe Act of 2025", "NO FAKES Act of 2025"),
    ("H.R. 9999 - GUARD Financial Data Act; HR 8413 - SECURE Data Act", "Guidelines for Use, Access, and Responsible Disclosure of Financial Data Act"),
    ("H.R. 9999, FSGG Appropriations Act", "Financial Services and General Government Appropriations Act, 2027"),
    ("the Tax on Wall Street Speculation Act\nOPPOSE- CLARITY Act (H.R. 9999)", "Digital Asset Market Clarity Act"),
    ("H.R. 9999 - Promoting US Standards and Countering Foreign Adversary Influence on Standards Act", "Promoting United States Leadership in Standards Act of 2025"),
    ("H.R. 9999 FRONTEIR Act.", "FRONTIER Act"), ("H.R. 9999 - Chips Security Act;", "Chip Security Act"),
    ("Supporting modernization of the Medicare program and H.R. 9999.", "Health Tech Investment Act"),  # no title: nothing contradicts it
    ("H.R. 9999, S. 3374 SAFE Chips Act of 2025", "GAIN AI Act of 2025"),  # the title belongs to the second number
    ("Safeguarding American Innovation Act (H.R. 9999)", "To prohibit the Secretary of Defense from entering into software source code contracts"),
])
def test_a_bills_title_is_recognized_in_the_ways_reports_write_it(text, title):
    assert "us-119-hr-9999" in lb.bill_refs(text, 2026, _titles(hr_9999=(title, 2)))


def test_other_names_and_broad_bills_keep_their_numbers():
    names = _titles(hr_2347=("Bipartisan American Affordability and Jobs Act of 2026", 2), hr_1=("An act to provide for reconciliation pursuant to title II of H. Con. Res. 14.", 2),
                    hr_3838=("Streamlining Procurement for Effective Execution and Delivery and National Defense Authorization Act for Fiscal Year 2026", 2))
    text = "H.R. 2347 - Survivor Justice Tax Prevention Act\nH.R. 1 - Working Families Tax Cut\nH.R. 3838 - Speed Things Up Act"
    assert lb.bill_refs(text, 2026, names) == ["us-119-hr-2347", "us-119-hr-1", "us-119-hr-3838"]


@pytest.mark.parametrize("text,want", [
    ("118th Congress: S. 1213: the Training America's Workforce Act. 119th Congress: S. 1300", ["s-1300"]),
    ("supported 118th Congress S. 1213", []),
    ("the Recycling Infrastructure and Accessibility Act of 2023 (S.1189, H.R.6159) and the Steward Act (S. 1194)", ["s-1194"]),
    ("BOLD Infrastructure for Alzheimer's Reauthorization Act (S. 3775/ H.R. 7218 - P.L. 118-142); S. 5", ["s-5"]),
    ("H.R. 5885 - GAIN AI Act; CHIPS and Science Act (Public Law 117-167)", ["hr-5885"]),  # a law named further on is another matter
])
def test_an_earlier_congress_named_before_the_number(text, want):
    assert lb.bill_refs(text, 2026) == [f"us-119-{w}" for w in want]


def _filing(texts, income=None, expenses=None, flag=None, client="ACME INC", registrant="FIRM LLC", **extra):
    return {"filing_uuid": "u", "filing_type": "Q3", "filing_year": 2026, "filing_period": "third_quarter", "dt_posted": "2026-10-20T10:00:00-04:00",
            "income": income, "expenses": expenses, "registrant": {"id": 1, "name": registrant}, "client": {"id": 2, "name": client, "client_self_select": flag},
            "lobbying_activities": [{"description": t} for t in texts], **extra}


def test_a_number_alone_does_not_make_a_report_about_ai(tmp_path, monkeypatch):
    monkeypatch.setattr(lb, "BILLS", tmp_path)
    _write_bills(tmp_path, ["us-119-hr-4640"], title="Stop AI Price Gouging and Wage Fixing Act of 2025", tier=1)
    titles, terms = lb.load_titles(tmp_path), load_terms()

    def orgs(text):
        rec = lb.parse_filing(_filing([text], income="10000.00"), set(titles), terms, titles)
        out = lb.build_output({"filings": {"u": rec} if rec else {}, "backfilled": {}})
        return out["orgs"], out["by_bill"]
    assert orgs("Basel III and liquidity rules; H.R. 4640") == ({}, {})  # no title, nothing about AI
    found, by_bill = orgs("H.R. 4640, Stop AI Price Gouging and Wage Fixing Act")
    assert found["ACME"]["ai_reports"] == 1 and "us-119-hr-4640" in by_bill
    found, by_bill = orgs("Artificial intelligence policy; H.R. 4640")
    assert found["ACME"]["bills"] == [{"id": "us-119-hr-4640", "reports": 1}]


def test_only_firms_whose_own_report_is_about_ai_are_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(lb, "BILLS", tmp_path)
    _write_bills(tmp_path, ["us-119-hr-1"], title="An act to provide for reconciliation pursuant to title II of H. Con. Res. 14.", tier=2)

    def rec(firm, n, bills=(), ai=(), client="AMAZON.COM"):
        return {**_rec("Q3", "2026-10-20T10:00:00-04:00", bills=bills, ai=ai), "registrant": firm, "registrant_id": n, "client": client, "self": False}
    out = lb.build_output({"backfilled": {}, "filings": {
        "tax": rec("CAPITOL TAX PARTNERS, LLP", 1, bills=["us-119-hr-1"]), "ai": rec("MINDSET ADVOCACY, LLC", 2, ai=["AI policy"], bills=["us-119-hr-1"]),
        "own": rec("AMAZON.COM", 3, ai=["AI policy"])}})  # its own expenses typed into the income box
    assert out["orgs"]["AMAZON"]["firms"] == ["MINDSET ADVOCACY, LLC"]


def test_in_house_is_decided_by_the_amount_given():
    assert lb.is_self(_filing([], expenses="90000.00", flag=False))  # Shanda Asset Management, flagged as a firm's client
    assert not lb.is_self(_filing([], income="40000.00", flag=True))  # Loper Consulting for the American Medical Association
    assert lb.is_self(_filing([], flag=True)) and not lb.is_self(_filing([], flag=False)) and not lb.is_self(_filing([]))
    assert lb.is_self(_filing([], flag=False, expenses_method="A"))  # under $5,000: no amount, but a method for expenses


def test_expense_method_is_kept_for_in_house_reports():
    own = _filing(["AI policy"], expenses="16480000.00", flag=True, client="CHAMBER", registrant="CHAMBER", expenses_method="C")
    assert lb.parse_filing(own, set(), load_terms())["method"] == "C" and lb.total_row(own)[1][-1] == "C"
    assert "method" not in lb.parse_filing(_filing(["AI policy"], income="10000.00"), set(), load_terms())
    filings = {"a": {**_rec("Q3", "2026-10-20T10:00:00-04:00", ai=["AI policy"]), "client": "CHAMBER", "registrant": "CHAMBER", "self": True, "method": "C"}}
    assert lb.build_output({"filings": filings, "backfilled": {}})["orgs"]["CHAMBER"]["method"] == "C"
    old_row, new_row = [0, "", 5000.0, 1, "CHAMBER", "2026 Q2"], [0, "", 5000.0, 1, "CHAMBER", "2026 Q4", "A"]  # rows saved before and after
    out = lb.build_output({"filings": filings, "backfilled": {}, "totals": {"1|2|2026 Q2": old_row, "1|2|2026 Q4": new_row}})
    assert out["orgs"]["CHAMBER"]["method"] == "A" and out["orgs"]["CHAMBER"]["total_by_year"] == {"2026": 10000}


def test_a_bills_own_title_and_year_win_over_a_mention_of_the_last_congress():
    titles = _titles(hr_3514=("Improving Seniors’ Timely Access to Care Act of 2025", 2), s_1816=("Improving Seniors’ Timely Access to Care Act of 2025", 2))
    text = ("(SUSTAIN) 340B Act draft legislation from 118th Congress - all provisions. "
            "H.R. 3514 & S. 1816 - Improving Seniors' Timely Access to Care Act of 2025 H.R.1 - One Big Beautiful Bill Act")
    assert lb.bill_refs(text, 2025, titles) == ["us-119-hr-3514", "us-119-s-1816", "us-119-hr-1"]


def test_other_names_of_a_bill_stand_beside_its_number():
    titles = _titles(hr_3633=("Digital Asset Market Clarity Act", 2), hr_2347=("Survivor Justice Tax Prevention Act", 2))
    text = "Cryptocurrency Regulatory Structures Clarity Act -- HR 3633 Securing Innovation in Financial Regulations Act -- HR 3690"
    assert "us-119-hr-3633" in lb.bill_refs(text, 2025, titles)
    assert lb.bill_refs("H.R. 2347, Survivor Justice Tax Act", 2025, titles) == ["us-119-hr-2347"]


@pytest.mark.parametrize("text, want", [
    # the year belongs to the next item, not to our bill
    ("H.R. 2794 / S. 1367 - NO FAKES Act S. XXXX - Generative AI Copyright Disclosure Act of 2024", ["hr-2794", "s-1367"]),
    ("the Protecting AI and Cloud Competition in Defense Act of 2025 (H.R. 3434 / S. 1775), the Multi-Cloud Innovation and "
     "Advancement Act of 2023 (S. 2871)", ["hr-3434", "s-1775"]),
    ("(\"AI OVERWATCH Act\") (H.R. 6875 - 119th Congress) App Store Freedom Act (H.R. 3209 - 118th Congress)", ["hr-6875"]),
    ("AI Whistleblower Protection Act(S.1792H.R.3460), TEST AI Act(S. 1633)", ["s-1792", "hr-3460", "s-1633"]),
    ("S. 2750SANDBOX Act - AI regulation", ["s-2750"]),
    # and here it is the title of every number in the parentheses
    ("Affordable Connectivity Program Extension Act of 2024 (H.R.6929/H.Res. 1119/S. 3565)", []),
    ("Links to Expand Tailored and Effective (COMPLETE) Care Act (S. 1378/ H.R. 5819)", ["hr-5819"]),
    ('"HR 1 Lower Energy Costs Act (Scalise)', []),
    # made up for the rule: no filing has these yet
    ("H.R. 6875, H.R. 2474 (118th Congress)", []),
    ("S. 2750; H.R. 2474 (118th Congress)", ["s-2750"]),
    ("S. 2750, Artificial Intelligence Act (AI SANDBOX Act of 2023)", []),
    ("S. 2750 and the Kids Online Safety Act", ["s-2750"]),
    ("S. 2750 SANDBOX Act, amending the Export Control Reform Act of 2018", ["s-2750"]),
    ("HR 6875AI OVERWATCH Act", ["hr-6875"]),
])
def test_which_title_and_year_go_with_a_number(text, want):
    titles = _titles(hr_1=("To provide for reconciliation pursuant to title II of H. Con. Res. 14.", 2), s_3565=("SUCCESS for BEAD Act", 2),
                     s_1378=("TAME Extreme Weather and Wildfires Act", 2), hr_2794="NO FAKES Act of 2025", s_1367="NO FAKES Act of 2025",
                     hr_3434="Protecting AI and Cloud Competition in Defense Act of 2025", s_1775="Protecting AI and Cloud Competition in Defense Act of 2025",
                     hr_6875="AI OVERWATCH Act", s_1792="AI Whistleblower Protection Act", hr_3460="AI Whistleblower Protection Act", s_2750="SANDBOX Act")
    assert lb.bill_refs(text, 2026, titles) == [f"us-119-{w}" for w in want]


def test_ai_and_data_centers_as_two_issues_or_a_tracked_bills_title(tmp_path):
    _write_bills(tmp_path, ["us-119-s-4214"], title="Artificial Intelligence Data Center Moratorium Act", tier=2)
    _write_bills(tmp_path, ["us-119-hr-6529"], title="Protecting Families from AI Data Center Energy Costs Act", tier=0)  # reviewed: out of scope
    terms, ours = load_terms(), lb.load_titles(tmp_path).data_centers
    for text in ("-Privacy\n-Online advertising and platform transparency\n-Artificial Intelligence\n-Data Centers", "-Artificial Intelligence -Data Centers",
                 "-- Lobbied against the Artificial Intelligence Data Center Moratorium Act (S.4214 and H.R. 9442)"):
        assert lb.ai_snippet(text, terms, ours), text
    for text in ("Permitting for AI data centers", "Power for artificial intelligence\ndata centers", "HR 6529 Protecting Families from AI Data Center Energy Costs Act"):
        assert lb.ai_snippet(text, terms, ours) is None, text


def test_corrections_file_and_how_it_is_applied():
    fixes = lb.load_corrections()
    assert fixes["filings"] and all(len(u) == 36 for u in fixes["filings"])
    filings = {"x": {**_rec("Q3", "", bills=["us-119-hr-1", "us-119-hr-3434"], ai=["According to AI COPIOLIT AND GOOGLE", "AI policy"]), "self": False}}
    why = {"reason": "r", "quote": "According to AI COPIOLIT"}
    small = {"filings": {"x": {"drop_bills": {"us-119-hr-3434": why}, "not_ai": [why]}, "gone": {"drop_bills": {}}}, "self": {"9|1": {"self": True, **why}}}
    out = lb.apply_corrections(filings, small)["x"]
    assert out["bills"] == ["us-119-hr-1"] and out["ai"] == ["AI policy"] and out["self"] is True
    assert filings["x"]["bills"] == ["us-119-hr-1", "us-119-hr-3434"]  # the stored report is left as it was read
    assert lb.correct_totals({"9|1|2026 Q3": [0, "", 5.0, 0, "C1", "2026 Q3"], "9|2|2026 Q3": [0, "", 5.0, 0, "C2", "2026 Q3"]}, small) == {
        "9|1|2026 Q3": [0, "", 5.0, 1, "C1", "2026 Q3"], "9|2|2026 Q3": [0, "", 5.0, 0, "C2", "2026 Q3"]}


def test_a_correction_without_a_quote_is_refused(tmp_path, monkeypatch):
    bad = {"other_names": {}, "wrong_names": {}, "self": {}, "filings": {"u": {"drop_bills": {"us-119-hr-1": {"reason": "typed wrong"}}}}}
    (tmp_path / "c.json").write_text(json.dumps(bad))
    monkeypatch.setattr(lb, "CORRECTIONS_FILE", tmp_path / "c.json")
    with pytest.raises(ValueError, match="needs a reason and a quote"):
        lb.load_corrections()


def test_rebuild_keeps_the_retrieval_date_and_can_leave_bill_records_alone(env):
    env()
    out = _load(env.dir / "lobbying.json")
    out["retrieved_at"] = "2026-12-01T00:00:00Z"
    (env.dir / "lobbying.json").write_text(json.dumps(out))
    stale = _load(env.dir / "bills" / "us-119-s-146.json")
    stale["lobbying"] = []
    (env.dir / "bills" / "us-119-s-146.json").write_text(json.dumps(stale))
    env("--rebuild", "--no-attach")
    assert _load(env.dir / "lobbying.json") == out and _load(env.dir / "bills" / "us-119-s-146.json")["lobbying"] == []


def test_catch_up_searches_numbers_joined_by_a_slash(env):
    """The LDA text search reads "3514/S.1816" as one word, so "S.1816" alone does not find it."""
    env()
    _write_bills(env.dir / "bills", ["us-119-s-1816", "us-119-hr-3514"], title="Improving Seniors' Timely Access to Care Act of 2025")
    queries = [q["filing_specific_lobbying_issues"] for q, _ in env().calls if "filing_specific_lobbying_issues" in q]
    assert len(queries) == 4 and all('"3514/S.1816"' in q and '"1816/H.R. 3514"' in q for q in queries)
