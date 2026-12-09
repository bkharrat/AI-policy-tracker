"""End-to-end check of one bill shaped like a LegiScan getBill / dataset record."""
from datetime import date

from tracker.build import SCHEMA, build_record, record_id

BILL = {
    "bill_id": 1900001, "change_hash": "abc", "state": "CA", "bill_number": "SB999", "bill_type": "B",
    "title": "Artificial intelligence: companion chatbots: minors.",
    "description": "Requires operators of companion chatbots to disclose to minors that they are interacting with artificial intelligence.",
    "url": "https://legiscan.com/CA/bill/SB999/2025", "status": 4, "status_date": "2025-10-01",
    "session": {"session_id": 2172, "year_start": 2025, "year_end": 2026, "sine_die": 0, "session_name": "2025-2026 Regular Session"},
    "progress": [{"date": "2025-02-10", "event": 1}, {"date": "2025-02-20", "event": 9}, {"date": "2025-05-28", "event": 2},
                 {"date": "2025-09-10", "event": 3}, {"date": "2025-10-01", "event": 8}],
    "history": [{"date": "2025-02-10", "action": "Introduced.", "chamber": "S"}, {"date": "2025-10-01", "action": "Chaptered by Secretary of State.", "chamber": "S"}],
    "sponsors": [
        {"name": "Ann Smith", "party": "D", "sponsor_type_id": 1, "sponsor_order": 1, "district": "SD-011", "committee_sponsor": 0},
        {"name": "Bo Jones", "party": "R", "sponsor_type_id": 2, "sponsor_order": 2, "district": "AD-004", "committee_sponsor": 0},
    ],
    "votes": [{"date": "2025-05-28", "desc": "Senate Floor: Third Reading", "yea": 30, "nay": 6, "passed": 1, "chamber": "S", "url": "u", "state_link": "s"}],
    "texts": [{"doc_id": 5, "date": "2025-10-01", "type": "Chaptered", "mime": "text/html", "mime_id": 1, "url": "u", "state_link": "https://leginfo.example/sb999"}],
}
TEXT = ('"Artificial intelligence" means an engineered system. "Companion chatbot" means a system with a natural language '
        "interface. An operator of a companion chatbot shall disclose to a minor that the chatbot is artificial intelligence.")


def test_full_record_is_valid_and_correct():
    rec, tier, reason = build_record(BILL, TEXT, None, {}, date(2026, 12, 9))
    assert not list(SCHEMA.iter_errors(rec)), [e.message for e in SCHEMA.iter_errors(rec)]
    assert tier == 1 and rec["tier"] == 1
    assert rec["id"] == record_id(BILL) == "ca-2025-sb-999"
    assert rec["stage"] == "enacted"  # chaptered in 2025; second source absent for more than 7 days
    assert "chatbots-minors" in rec["topics"]
    assert rec["signals"]["bipartisan_share"] == 0.5
    assert rec["votes"][0]["yes"] == 30 and rec["votes"][0]["chamber"] == "upper"
    assert rec["sponsors"][0]["role"] == "primary" and rec["sponsors"][1]["role"] == "cosponsor"


def test_recent_enactment_waits_for_confirmation():
    rec, _, _ = build_record(BILL, TEXT, None, {}, date(2025, 10, 3))
    assert rec["stage"] == "passed_both"
    assert any("pending" in f for f in rec["flags"])


def test_simple_resolution_type_is_excluded():
    res = dict(BILL, bill_type="R", title="Recognizing AI Literacy Day")
    _, tier, _ = build_record(res, None, None, {}, date(2026, 12, 9))
    assert tier == 0


def test_non_state_jurisdictions_are_skipped():
    from tracker.openstates import state_code

    assert state_code({"jurisdiction": {"id": "ocd-jurisdiction/country:us/state:ca/government"}}) == "ca"
    assert state_code({"jurisdiction": {"id": "ocd-jurisdiction/country:us/government"}}) is None
    assert state_code({"jurisdiction": {"id": "ocd-jurisdiction/country:us/district:dc/government"}}) is None
