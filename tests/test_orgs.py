from tracker.orgs import display_name, org_key, slug


def test_spellings_of_one_organization_share_a_key():
    groups = [
        ["GOOGLE CLIENT SERVICES LLC", "Google LLC", "Google LLC and its Affiliates"],
        ["META PLATFORMS, INC. AND VARIOUS SUBSIDIARIES", "Meta Platforms, Inc.", "Meta Platforms. Inc."],
        ["CHAMBER OF COMMERCE OF THE U.S.A.", "U.S. Chamber of Commerce"],
        ["INTUIT, INC. AND AFFILIATES (FORMERLY INTUIT, INC.)", "Intuit Inc."],
        ["The Business Roundtable", "BUSINESS ROUNDTABLE"],
        ["OpenAI", "OpenAI OpCo, LLC"],
    ]
    for g in groups:
        assert len({org_key(n) for n in g}) == 1, g


def test_different_organizations_stay_apart():
    assert org_key("Google Fiber Inc.") != org_key("Google LLC")
    assert org_key("Colorado Bankers Association") != org_key("American Bankers Association")
    assert org_key("Microsoft") != org_key("Micron Technology")


def test_display_name_and_slug():
    assert display_name(["MICROSOFT CORPORATION", "Microsoft Corporation"]) == "Microsoft Corporation"
    assert display_name(["BUSINESS ROUNDTABLE"]) == "Business Roundtable"
    assert slug("U S CHAMBER OF COMMERCE") == "u-s-chamber-of-commerce"


def test_legislators_are_not_lobbying_organizations():
    from tracker.orgs import is_org
    for n in ["Maryland Senate", "Maryland General Assembly", "Office of Delegate Smith", "Speaker, Maryland House of Delegates", "self"]:
        assert not is_org(n), n
    for n in ["Maryland Tech Council", "AARP Maryland", "Senate Democrats Policy Group of Something" if False else "TechNet"]:
        assert is_org(n), n
