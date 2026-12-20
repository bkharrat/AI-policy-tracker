from datetime import date

from tracker.stage import confirm_enacted, federal_stage, guard_regression, legiscan_stage, state_stage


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


def _ls(state, actions, progress=(), session=None):
    return {"state": state, "bill_number": "HB1", "session": session or {"year_start": 2025, "year_end": 2026, "sine_die": 0},
            "progress": [{"date": d, "event": e} for d, e in progress],
            "history": [{"date": d, "action": a, "chamber": "H"} for d, a in actions]}


def test_referral_in_action_text_counts_as_in_committee():
    r = legiscan_stage(_ls("OH", [("2025-02-01", "Introduced"), ("2025-02-12", "Referred to committee: Technology and Innovation")]), date(2026, 6, 1))
    assert r.stage == "in_committee"


def test_year_round_legislature_bills_live_until_the_term_ends():
    from tracker.stage import session_over

    s = {"year_start": 2025, "year_end": 2026, "sine_die": 1}
    assert not session_over(s, "NY", date(2026, 12, 10))  # New York's term runs through December 31
    assert session_over(s, "NY", date(2027, 1, 1))
    assert session_over({"year_start": 2025, "year_end": 2026, "sine_die": 0}, "CA", date(2026, 12, 1))  # ended November 30
    assert not session_over({"year_start": 2025, "year_end": 2026, "sine_die": 0}, "CA", date(2026, 11, 29))
    assert not session_over(s, "IL", date(2026, 12, 10)) and session_over(s, "IL", date(2027, 1, 14))
    bill = _ls("CA", [("2025-02-01", "Introduced"), ("2025-03-01", "Referred to Com. on P. & C.P.")], [("2025-03-01", 9)])
    assert legiscan_stage(bill, date(2026, 12, 10)).stage == "dead"
    assert legiscan_stage(dict(bill, state="NY"), date(2026, 12, 10)).stage == "in_committee"


def test_recorded_defeat_ends_a_bill_before_its_session_does():
    bill = _ls("CA", [("2025-02-01", "Introduced"), ("2026-02-02", "Returned to Secretary of Senate pursuant to Joint Rule 56.")], [("2025-03-01", 9)])
    assert legiscan_stage(bill, date(2026, 3, 1)).stage == "dead"
    va = _ls("VA", [("2026-01-10", "Referred to Committee on Appropriations"), ("2026-02-17", "Left in Appropriations")], [("2026-01-10", 9)],
             {"year_start": 2026, "year_end": 2026, "sine_die": 0})
    assert legiscan_stage(va, date(2026, 2, 20)).stage == "dead"


def test_enacted_date_is_the_signature_date():
    bill = _ls("SD", [("2025-01-20", "First read in Senate"), ("2025-03-12", "Signed by the Governor on March 12, 2025 S.J. 512"),
                      ("2025-03-18", "Senate Journal entry")], [("2025-01-20", 1), ("2025-02-10", 2), ("2025-03-01", 3), ("2025-03-18", 8)])
    r = legiscan_stage(bill, date(2026, 1, 1))
    assert r.stage == "enacted"
    assert next(h["date"] for h in r.history if h["stage"] == "enacted") == "2025-03-12"


def test_line_item_veto_leaves_the_rest_law():
    bill = _ls("MO", [("2026-01-08", "Read First Time (H)"), ("2026-05-08", "Truly Agreed To and Finally Passed"), ("2026-06-30", "Vetoed in Part by Governor (G)"),
                      ("2026-06-30", "Delivered to Secretary of State (G)")], [("2026-01-08", 1), ("2026-04-01", 2), ("2026-05-08", 3)],
               {"year_start": 2026, "year_end": 2026, "sine_die": 1})
    r = legiscan_stage(bill, date(2026, 12, 10))
    assert r.stage == "enacted" and r.history[-1] == {"stage": "enacted", "date": "2026-06-30"}


def test_veto_overridden_at_a_later_session_is_law():
    acts = [("2025-01-20", "First Reading Finance"), ("2025-05-16", "Vetoed by the Governor (Policy)"),
            ("2025-12-16", "Veto Overridden (45-0)"), ("2025-12-16", "Veto Overridden (127-4)")]
    bill = _ls("MD", acts, [("2025-01-20", 1), ("2025-03-01", 2), ("2025-04-01", 3), ("2025-05-16", 5)], {"year_start": 2025, "year_end": 2025, "sine_die": 1})
    bill["history"][2]["chamber"] = "S"
    r = legiscan_stage(bill, date(2026, 12, 10))
    assert r.stage == "enacted" and r.history[-1]["date"] == "2025-12-16"
    bill["history"][3]["action"] = "Motion to override veto failed (60-70)"
    assert legiscan_stage(bill, date(2026, 12, 10)).stage == "vetoed"
    bill["history"] = bill["history"][:2] + [{"date": "2025-12-16", "action": "Gubernatorial Veto Override - Chapter 17", "chamber": "S"}]
    assert legiscan_stage(bill, date(2026, 12, 10)).stage == "enacted"


def test_enacted_date_follows_a_later_signature_too():
    bill = _ls("ME", [("2025-04-01", "Referred to the Committee on Judiciary"), ("2025-06-16", "PASSED TO BE ENACTED"), ("2025-06-20", "Signed by the Governor")],
               [("2025-04-01", 9), ("2025-06-10", 2), ("2025-06-16", 3), ("2025-06-16", 4)], {"year_start": 2025, "year_end": 2026, "sine_die": 0})
    r = legiscan_stage(bill, date(2026, 1, 1))
    assert next(h["date"] for h in r.history if h["stage"] == "enacted") == "2025-06-20"


def test_delaware_bills_die_with_the_general_assembly():
    bill = _ls("DE", [("2026-03-01", "Introduced and Assigned to Technology Committee in House"), ("2026-05-05", "Assigned to Banking Committee in Senate")],
               [("2026-03-01", 9), ("2026-04-20", 2)])
    assert legiscan_stage(bill, date(2026, 12, 10)).stage == "dead"


def test_senate_referral_and_original_measures_count_as_in_committee():
    acts = [{"actionDate": "2025-05-15", "text": "Introduced in Senate"},
            {"actionDate": "2025-05-15", "text": "Read twice and referred to the Committee on Commerce, Science, and Transportation."}]
    assert federal_stage(acts, date(2027, 1, 3), date(2026, 12, 10)).stage == "in_committee"
    acts = [{"actionDate": "2025-07-17", "text": "Committee on Intelligence. Original measure reported to Senate by Senator Cotton. Without written report."},
            {"actionDate": "2025-07-17", "text": "Placed on Senate Legislative Calendar under General Orders. Calendar No. 123."}]
    assert federal_stage(acts, date(2027, 1, 3), date(2026, 12, 10)).stage == "in_committee"
    held = [{"actionDate": "2026-07-13", "text": "Introduced in Senate"},
            {"actionDate": "2026-07-14", "text": "Read the second time. Placed on Senate Legislative Calendar under General Orders. Calendar No. 452."}]
    assert federal_stage(held, date(2027, 1, 3), date(2026, 12, 10)).stage == "introduced"


def _passed_both(r):
    return next(h["date"] for h in r.history if h["stage"] == "passed_both")


def test_new_york_passed_both_is_dated_from_the_floor_votes_not_delivery_to_the_governor():
    # The RAISE Act (S 6953-B): both chambers passed it June 12, 2025; it reached the governor Dec. 9.
    acts = [("2025-03-27", "REFERRED TO INTERNET AND TECHNOLOGY"), ("2025-06-12", "PASSED SENATE"),
            ("2025-06-12", "DELIVERED TO ASSEMBLY"), ("2025-06-12", "SUBSTITUTED FOR A6453B"),
            ("2025-06-12", "PASSED ASSEMBLY"), ("2025-06-12", "RETURNED TO SENATE"),
            ("2025-12-09", "DELIVERED TO GOVERNOR"), ("2025-12-19", "APPROVAL MEMO.76"),
            ("2025-12-19", "SIGNED CHAP.699")]
    prog = [("2025-03-27", 1), ("2025-03-27", 9), ("2025-06-12", 2), ("2025-12-09", 3), ("2025-12-19", 8)]
    r = legiscan_stage(_ls("NY", acts, prog), date(2026, 12, 20))
    assert r.stage == "enacted" and _passed_both(r) == "2025-06-12"
    assert next(h["date"] for h in r.history if h["stage"] == "enacted") == "2025-12-19"
    # Another state's enrollment date is left as its record has it.
    assert _passed_both(legiscan_stage(_ls("CA", acts, prog), date(2026, 12, 20))) == "2025-12-09"


def test_new_york_bill_passed_again_counts_from_its_last_passage():
    acts = [("2025-06-02", "PASSED SENATE"), ("2025-06-05", "RECALLED FROM ASSEMBLY"),
            ("2025-06-05", "AMENDED ON THIRD READING 1234A"), ("2025-06-09", "PASSED SENATE"),
            ("2025-06-16", "PASSED ASSEMBLY"), ("2025-11-21", "DELIVERED TO GOVERNOR")]
    r = legiscan_stage(_ls("NY", acts, [("2025-06-02", 2), ("2025-11-21", 3)]), date(2025, 11, 30))
    assert r.stage == "passed_both" and _passed_both(r) == "2025-06-16"


def test_new_york_without_both_passages_keeps_the_record_date():
    acts = [("2025-06-12", "PASSED SENATE"), ("2025-12-09", "DELIVERED TO GOVERNOR")]
    r = legiscan_stage(_ls("NY", acts, [("2025-06-12", 2), ("2025-12-09", 3)]), date(2025, 12, 10))
    assert _passed_both(r) == "2025-12-09"
