"""End-to-end check of one bill shaped like an Open States v3 API result."""
from datetime import date

from jsonschema import Draft202012Validator

from tracker.build import SCHEMA, build_record

BILL = {
    "id": "ocd-bill/00000000-0000-0000-0000-000000000000",
    "session": "2025-2026",
    "jurisdiction": {"id": "ocd-jurisdiction/country:us/state:ca/government", "name": "California", "classification": "state"},
    "from_organization": {"id": "x", "name": "Senate", "classification": "upper"},
    "identifier": "SB 999",
    "title": "Artificial intelligence: companion chatbots: minors.",
    "classification": ["bill"],
    "subject": [],
    "openstates_url": "https://openstates.org/ca/bills/20252026/SB999/",
    "first_action_date": "2025-02-10",
    "latest_action_date": "2025-10-01",
    "latest_action_description": "Chaptered by Secretary of State.",
    "abstracts": [{"abstract": "Requires operators of companion chatbots to disclose that the user is interacting with artificial intelligence.", "note": "digest"}],
    "sponsorships": [
        {"name": "Smith", "entity_type": "person", "primary": True, "classification": "primary", "person": {"id": "p1", "name": "Ann Smith", "party": "Democratic", "current_role": {"district": "11"}}},
        {"name": "Jones", "entity_type": "person", "primary": False, "classification": "cosponsor", "person": {"id": "p2", "name": "Bo Jones", "party": "Republican", "current_role": None}},
    ],
    "actions": [
        {"date": "2025-02-10", "description": "Introduced.", "classification": ["introduction"], "order": 1, "organization": {"classification": "upper"}},
        {"date": "2025-02-20", "description": "Referred to Com. on JUD.", "classification": ["referral-committee"], "order": 2, "organization": {"classification": "upper"}},
        {"date": "2025-05-28", "description": "Read third time. Passed.", "classification": ["passage"], "order": 3, "organization": {"classification": "upper"}},
        {"date": "2025-09-10", "description": "Read third time. Passed.", "classification": ["passage"], "order": 4, "organization": {"classification": "lower"}},
        {"date": "2025-10-01", "description": "Approved by the Governor.", "classification": ["executive-signature"], "order": 5, "organization": {"classification": "executive"}},
    ],
    "versions": [{"note": "Chaptered", "date": "2025-10-01", "classification": "", "links": [{"url": "https://leginfo.example/sb999.html", "media_type": "text/html"}]}],
    "votes": [{"start_date": "2025-05-28T00:00:00", "result": "pass", "motion_text": "Third reading", "organization": {"classification": "upper"}, "counts": [{"option": "yes", "value": 30}, {"option": "no", "value": 6}]}],
}
TEXT = '"Artificial intelligence" means an engineered system. "Companion chatbot" means a system with a natural language interface. An operator of a companion chatbot shall disclose to a minor that the chatbot is artificial intelligence.'
SESSIONS = {"CA": {"2025-2026": {"start": "2024-12-02", "end": "2026-11-30"}}}


def test_full_record_is_valid_and_correct():
    rec, tier, reason = build_record(BILL, TEXT, SESSIONS, None, date(2026, 12, 9))
    assert not list(SCHEMA.iter_errors(rec)), [e.message for e in SCHEMA.iter_errors(rec)]
    assert tier == 1 and rec["tier"] == 1
    assert rec["id"] == "ca-2025-2026-sb-999"
    assert rec["stage"] == "enacted"  # signed in 2025; second source missing for > 7 days
    assert "chatbots-minors" in rec["topics"]
    assert rec["signals"]["bipartisan_share"] == 0.5
    assert rec["votes"][0]["yes"] == 30
    assert rec["sponsors"][0]["party"] == "D"


def test_recent_signature_waits_for_confirmation():
    rec, _, _ = build_record(BILL, TEXT, SESSIONS, None, date(2025, 10, 3))
    assert rec["stage"] == "passed_both"
    assert any("pending" in f for f in rec["flags"])


def test_non_state_jurisdictions_are_skipped():
    from tracker.openstates import state_code

    assert state_code(BILL) == "ca"
    assert state_code({"jurisdiction": {"id": "ocd-jurisdiction/country:us/government"}}) is None
    assert state_code({"jurisdiction": {"id": "ocd-jurisdiction/country:us/district:dc/government"}}) is None
