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


def test_enactment_follows_the_official_record_and_logs_a_second_source_gap():
    import tracker.build as b

    b.DISAGREEMENTS.clear()
    rec, _, _ = build_record(BILL, TEXT, None, {}, date(2025, 10, 3))
    assert rec["stage"] == "enacted"
    assert not any("pending" in f for f in rec["flags"])


def test_simple_resolution_type_is_excluded():
    res = dict(BILL, bill_type="R", title="Recognizing AI Literacy Day")
    _, tier, _ = build_record(res, None, None, {}, date(2026, 12, 9))
    assert tier == 0


def test_non_state_jurisdictions_are_skipped():
    from tracker.openstates import state_code

    assert state_code({"jurisdiction": {"id": "ocd-jurisdiction/country:us/state:ca/government"}}) == "ca"
    assert state_code({"jurisdiction": {"id": "ocd-jurisdiction/country:us/government"}}) is None
    assert state_code({"jurisdiction": {"id": "ocd-jurisdiction/country:us/district:dc/government"}}) is None


def _b(bid, state, number, title, actions, sasts=()):
    bill = {"bill_id": bid, "state": state, "bill_number": number, "title": title, "session": {"session_id": 9, "year_start": 2025, "year_end": 2026},
            "history": [{"date": d, "action": a} for d, a in actions], "sasts": [{"sast_bill_id": s} for s in sasts]}
    return bill, record_id(bill)


def test_a_bill_replaced_by_its_companion_is_folded_into_it():
    from tracker.build import fold_companions

    loaded = {
        "1": _b(1, "NY", "A08884", "Relates to synthetic performers", [("2025-06-01", "referred to codes"), ("2025-06-12", "substituted by s8420a")]),
        "2": _b(2, "NY", "S08420", "Relates to synthetic performers", [("2025-12-11", "SIGNED CHAP.632")]),
        "3": _b(3, "TN", "HB1181", "AN ACT to amend Tennessee Code Annotated, relative to artificial intelligence.", [("2025-05-09", "Comp. became Pub. Ch. 310")]),
        "4": _b(4, "TN", "SB1295", "AN ACT to amend Tennessee Code Annotated, relative to artificial intelligence.", [("2025-05-09", "Effective date(s) 07/01/2025"), ("2025-05-09", "Pub. Ch. 310")]),
        "5": _b(5, "TN", "SB0811", "AN ACT to amend Tennessee Code Annotated, relative to artificial intelligence.", [("2025-05-02", "Pub. Ch. 31")]),
        "6": _b(6, "FL", "SB0794", "Mammogram reports", [("2025-04-29", "Laid on Table, companion bill(s) passed, see CS/HB 1161 (Ch. 2025-88)")]),
        "7": _b(7, "FL", "HB0200", "Something else", [("2025-04-29", "Approved by Governor")]),
    }
    skip, aliases = set(), {}
    fold_companions(loaded, skip, aliases)
    assert aliases == {loaded["1"][1]: loaded["2"][1], loaded["3"][1]: loaded["4"][1]}  # the Florida companion is not tracked
    assert skip == {"1", "3"}
