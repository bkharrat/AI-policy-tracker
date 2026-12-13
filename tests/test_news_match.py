from datetime import date

from tracker.news_match import Matcher, split_identifier


def bill(id, code, identifier, introduced="2025-01-10", last="2025-09-30", level="state", stage="dead"):
    return {"id": id, "identifier": identifier, "jurisdiction": {"code": code, "level": level}, "stage": stage,
            "dates": {"introduced": introduced, "last_action": last}, "stage_history": []}


BILLS = [
    bill("ca-2025-sb-53", "CA", "SB53"),
    bill("ca-2025-sb-530", "CA", "SB530"),
    bill("tx-2025-sb-53", "TX", "SB53"),
    bill("ny-2025-s-9408", "NY", "S09408", "2025-05-01", "2026-11-24"),
    bill("us-119-hr-2347", "US", "H.R.2347", "2025-03-25", "2026-12-03", level="federal"),
    bill("va-2025-hb-2094", "VA", "HB2094", "2025-01-08", "2025-03-24"),
    bill("va-2026-hb-2094", "VA", "HB2094", "2026-01-14", "2026-03-10"),
    bill("wv-2025-hb-2094", "WV", "HB2094", "2025-01-08", "2025-04-12"),
]
M = Matcher(BILLS)
D = date(2025, 9, 30)


def test_split():
    assert split_identifier("S09408") == ("S", 9408)
    assert split_identifier("H.R.2347") == ("H.R.", 2347)
    assert split_identifier("SB 53") == ("SB", 53)


def test_needs_the_state_near_the_number():
    assert M.match("Gov. Newsom signed SB 53, California's frontier AI law.", D) == ["ca-2025-sb-53"]
    assert M.match("Senate Bill 53 passed. Lawmakers in California cheered.", D) == ["ca-2025-sb-53"]
    assert M.match("SB 53 passed the Senate today.", D) == []  # no state: could be any state


def test_spellings():
    for t in ["California's S.B. 53", "California SB53", "California Senate Bill 53", "California's SB-53"]:
        assert M.match(t, D) == ["ca-2025-sb-53"], t


def test_number_does_not_run_on():
    assert M.match("California's SB 530 would ...", D) == ["ca-2025-sb-530"]
    assert M.match("California's SB 5300 would ...", D) == []


def test_other_state_same_number():
    assert M.match("Texas lawmakers passed SB 53 on Friday.", D) == ["tx-2025-sb-53"]


def test_new_york_single_letter():
    assert M.match("New York's S9408 bans AI chatbot toys.", date(2026, 11, 25)) == ["ny-2025-s-9408"]
    assert M.match("New York's S.9408 bans AI chatbot toys.", date(2026, 11, 25)) == ["ny-2025-s-9408"]


def test_federal_needs_congress():
    assert M.match("H.R. 2347 cleared Congress on Wednesday.", date(2026, 12, 4)) == ["us-119-hr-2347"]
    assert M.match("The House passed H.R. 2347.", date(2026, 12, 4)) == []


def test_session_picked_by_date_and_west_virginia_not_virginia():
    assert M.match("Virginia's HB 2094 was vetoed.", date(2025, 3, 25)) == ["va-2025-hb-2094"]
    assert M.match("Virginia's HB 2094 returns.", date(2026, 2, 1)) == ["va-2026-hb-2094"]
    assert M.match("West Virginia's HB 2094 passed.", date(2025, 3, 1)) == ["wv-2025-hb-2094"]


def test_date_overlap_is_uncertain():
    # Two sessions close together, and a date inside both windows: dropped rather than guessed.
    m = Matcher([bill("md-2025-hb-1", "MD", "HB1", "2025-01-08", "2025-12-01"), bill("md-2026-hb-1", "MD", "HB1", "2026-01-10", "2026-04-01")])
    assert m.match("Maryland's HB 1 again.", date(2026, 2, 1)) == []
    assert m.match("Maryland's HB 1 again.", date(2025, 6, 1)) == ["md-2025-hb-1"]


def test_out_of_window():
    assert M.match("California's SB 53 from 2019", date(2019, 5, 1)) == []


def test_bill_name_links_without_a_number():
    m = Matcher([bill("us-119-s-5171", "US", "S.5171", "2026-07-29", "2026-12-10", level="federal") | {"title": "Children's Artificial Intelligence Toy Safety Act of 2026"},
                 bill("ny-2025-a-1", "NY", "A1", "2025-01-08", "2026-06-01") | {"title": 'Enacts the "options for search listing act"'}])
    assert m.match("The Senate passed the Children\u2019s Artificial Intelligence Toy Safety Act on Thursday.", date(2026, 12, 11)) == ["us-119-s-5171"]
    assert m.match("New York's options for search listing act", date(2026, 1, 5)) == ["ny-2025-a-1"]
    assert m.match("An options for search listing act, says a think tank", date(2026, 1, 5)) == []  # no state near


def test_generic_names_are_not_used():
    from tracker.news_match import act_name
    assert act_name("Artificial Intelligence Act") is None
    assert act_name("Children's Artificial Intelligence Toy Safety Act of 2026") == "Children's Artificial Intelligence Toy Safety Act"
    assert act_name("Relating to artificial intelligence") is None


def test_pending_bill_stays_matchable_through_its_session():
    # New Jersey's A 3065 was filed in January 2026 and has not moved since; it is still alive in October.
    m = Matcher([bill("nj-2026-a-3065", "NJ", "A3065", "2026-01-13", "2026-01-13", stage="in_committee")])
    assert m.match("New Jersey lawmakers take up four AI bills. A 3065: Name, image, likeness.", date(2026, 10, 26)) == ["nj-2026-a-3065"]
    dead = Matcher([bill("nj-2026-a-3065", "NJ", "A3065", "2026-01-13", "2026-01-13")])
    assert dead.match("New Jersey lawmakers take up four AI bills. A 3065: Name, image, likeness.", date(2026, 10, 26)) == []


def test_shared_name_means_the_one_that_became_law():
    law = {**bill("us-119-s-146", "US", "S. 146", "2025-01-16", "2025-05-19", level="federal", stage="enacted"), "title": "TAKE IT DOWN Act"}
    twin = {**bill("us-119-hr-633", "US", "H.R. 633", "2025-01-22", "2025-01-22", level="federal", stage="in_committee"), "title": "TAKE IT DOWN Act"}
    m = Matcher([law, twin])
    assert m.match("States are building on the federal Take It Down Act.", date(2026, 12, 11)) == ["us-119-s-146"]


def test_links_to_legiscan_and_congress_name_the_bill():
    m = Matcher([bill("nj-2026-a-3065", "NJ", "A3065", "2026-01-13", "2026-01-13", stage="in_committee"),
                 bill("nj-2024-a-3065", "NJ", "A3065", "2024-01-09", "2025-06-30"),
                 bill("us-119-hr-633", "US", "H.R. 633", "2025-01-22", "2025-01-22", level="federal")])
    assert m.match_links(["https://legiscan.com/NJ/bill/A3065/2026", "https://www.congress.gov/bill/119th-congress/house-bill/633/text",
                          "https://legiscan.com/NJ/bill/A9999/2026"]) == ["nj-2026-a-3065", "us-119-hr-633"]
