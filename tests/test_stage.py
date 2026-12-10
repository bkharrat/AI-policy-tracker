from datetime import date

from tracker.stage import confirm_enacted, federal_stage, guard_regression, state_stage


def act(d, kinds, chamber="upper", text=""):
    return {"date": d, "classification": kinds, "organization": {"classification": chamber}, "description": text}


INTRO = [act("2026-01-10", ["introduction"]), act("2026-01-12", ["referral-committee"])]


def test_passed_both_is_not_enacted():
    actions = INTRO + [act("2026-03-01", ["passage"], "upper"), act("2026-04-01", ["passage"], "lower")]
    r = state_stage(actions, session_end=date(2026, 6, 1), today=date(2026, 5, 1))
    assert r.stage == "passed_both"


def test_signature_is_enacted():
    actions = INTRO + [
        act("2026-03-01", ["passage"], "upper"),
        act("2026-04-01", ["passage"], "lower"),
        act("2026-05-01", ["executive-signature"], "executive"),
    ]
    assert state_stage(actions, None, date(2026, 5, 2)).stage == "enacted"


def test_unicameral_passage_is_passed_both():
    actions = INTRO + [act("2026-03-01", ["passage"], "legislature")]
    assert state_stage(actions, None, date(2026, 3, 2)).stage == "passed_both"


def test_veto_then_override_is_enacted():
    actions = INTRO + [
        act("2026-03-01", ["passage"], "upper"),
        act("2026-03-05", ["passage"], "lower"),
        act("2026-03-20", ["executive-veto"], "executive"),
        act("2026-04-01", ["veto-override-passage"], "upper"),
    ]
    assert state_stage(actions, None, date(2026, 4, 2)).stage == "vetoed"
    actions.append(act("2026-04-02", ["veto-override-passage"], "lower"))
    assert state_stage(actions, None, date(2026, 4, 3)).stage == "enacted"


def test_dead_only_after_session_end():
    r = state_stage(INTRO, session_end=date(2026, 5, 31), today=date(2026, 5, 30))
    assert r.stage == "in_committee"
    r = state_stage(INTRO, session_end=date(2026, 5, 31), today=date(2026, 6, 1))
    assert r.stage == "dead"


def test_awaiting_governor_waits_90_days():
    actions = INTRO + [act("2026-03-01", ["passage"], "upper"), act("2026-05-01", ["passage"], "lower")]
    assert state_stage(actions, date(2026, 5, 31), date(2026, 7, 1)).stage == "passed_both"
    assert state_stage(actions, date(2026, 5, 31), date(2026, 9, 1)).stage == "dead"


def test_federal_public_law():
    actions = [
        {"actionDate": "2026-01-05", "text": "Introduced in Senate"},
        {"actionDate": "2026-01-05", "text": "Referred to the Committee on Commerce."},
        {"actionDate": "2026-03-01", "text": "Passed/agreed to in Senate: Passed Senate by Unanimous Consent."},
        {"actionDate": "2026-04-01", "text": "Passed/agreed to in House: On passage Passed by recorded vote."},
        {"actionDate": "2026-04-15", "text": "Became Public Law No: 119-99."},
    ]
    assert federal_stage(actions, date(2027, 1, 3), date(2026, 4, 16)).stage == "enacted"


def test_federal_bill_dies_with_congress():
    actions = [{"actionDate": "2025-02-01", "text": "Introduced in House"}]
    assert federal_stage(actions, date(2027, 1, 3), date(2027, 1, 4)).stage == "dead"


def test_enacted_waits_for_confirmation():
    assert confirm_enacted("enacted", False, "2026-05-01", date(2026, 5, 2))[0] == "passed_both"
    assert confirm_enacted("enacted", True, "2026-05-01", date(2026, 5, 2))[0] == "enacted"
    assert confirm_enacted("enacted", None, "2026-05-01", date(2026, 5, 3))[0] == "passed_both"
    assert confirm_enacted("enacted", None, "2026-05-01", date(2026, 5, 9))[0] == "enacted"


def test_backward_move_is_held():
    stage, flags = guard_regression("passed_one_chamber", "in_committee")
    assert stage == "passed_one_chamber" and flags


def test_legiscan_progress():
    from tracker.stage import legiscan_stage

    bill = {
        "progress": [{"date": "2025-02-01", "event": 1}, {"date": "2025-02-03", "event": 9}, {"date": "2025-03-01", "event": 2},
                     {"date": "2025-04-01", "event": 3}, {"date": "2025-05-01", "event": 8}],
        "history": [{"date": "2025-05-01", "action": "Chaptered by Secretary of State", "chamber": "S"}],
        "session": {"sine_die": 1, "year_end": 2025},
    }
    r = legiscan_stage(bill, date(2026, 1, 1))
    assert r.stage == "enacted" and r.cleared_committee
    bill["progress"] = bill["progress"][:2]
    assert legiscan_stage(bill, date(2026, 1, 1)).stage == "dead"
    bill["session"]["sine_die"] = 0
    assert legiscan_stage(bill, date(2026, 1, 1)).stage == "in_committee"


def test_companion_bill_that_became_law_does_not_make_this_bill_enacted():
    from tracker.stage import legiscan_stage
    bill = {"progress": [{"event": 1, "date": "2026-01-10"}, {"event": 2, "date": "2026-03-01"}, {"event": 4, "date": "2026-04-23"}],
            "history": [{"date": "2026-01-10", "action": "Filed"}, {"date": "2026-04-28", "action": "Comp. became Pub. Ch. 781"}],
            "session": {"sine_die": 0}}
    r = legiscan_stage(bill)
    assert r.stage == "dead" and "Public Chapter 781" in r.superseded
    assert not any(h["stage"] == "enacted" for h in r.history)


def test_substituted_bill_is_closed_with_a_note():
    from tracker.stage import legiscan_stage, superseded_note
    r = legiscan_stage({"progress": [{"event": 1, "date": "2025-02-01"}],
                        "history": [{"date": "2025-02-01", "action": "referred"}, {"date": "2025-06-10", "action": "substituted by s7882"}],
                        "session": {"sine_die": 0}})
    assert r.stage == "dead" and r.superseded == "Replaced by its companion bill, S7882"
    assert superseded_note("Signed by Governor") is None
