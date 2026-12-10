from tracker.congress import reviewed_tier


OVR = {
    "us-119-hr-1": {"tier": 2, "note": "Reviewed individually: Sec. 5 directs an AI study", "title": "Example Act"},
    "us-119-s-2": {"tier": 0, "note": "Reviewed individually: AI only in findings", "title": "Other Act"},
    "us-119-s-3": {"tier": "unsure", "title": "Third Act"},
}


def test_reviewed_bill_takes_the_reviewers_tier():
    assert reviewed_tier("us-119-hr-1", "Example Act of 2025", OVR) == (2, "Reviewed individually: Sec. 5 directs an AI study")
    assert reviewed_tier("us-119-s-2", "Other Act", OVR)[0] == 0


def test_override_ignored_when_title_no_longer_matches():
    assert reviewed_tier("us-119-hr-1", "A Different Bill", OVR) is None


def test_unsure_or_missing_review_leaves_the_rules_call():
    assert reviewed_tier("us-119-s-3", "Third Act", OVR) is None
    assert reviewed_tier("us-119-hr-99", "Anything", OVR) is None
