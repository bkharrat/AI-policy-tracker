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


def test_firms_named_for_clients_and_aka_names():
    assert org_key("Aquia Group on behalf of Anthropic") == org_key("Anthropic PBC")
    assert org_key("Consumer Technology Association c/o Multistate Associates") == org_key("Consumer Technology Association")
    assert org_key("TechNet - Technology Network") == org_key("TechNet")
    assert org_key("Applied Intuition") != org_key("Intuit Inc.")


def test_two_federal_spellings_of_one_organization_are_added_up(tmp_path, monkeypatch):
    import json
    from tracker import orgs
    data = tmp_path / "data"
    (data / "bills").mkdir(parents=True)
    (data / "bills" / "us-119-s-1.json").write_text(json.dumps({"id": "us-119-s-1", "tier": 1, "stage": "introduced",
        "title": "An AI bill", "identifier": "S. 1", "jurisdiction": {"code": "US"}}))
    f = lambda name, n: {"name": name, "names": [name], "ai_reports": n, "ai_spend": 100 * n, "ai_spend_by_period": {"2025 Q1": 100 * n},
                         "total_by_year": {"2025": 1000}, "bills": [{"id": "us-119-s-1", "reports": n}], "firms": [], "activities": [], "latest": "2025 Q1"}
    (data / "lobbying.json").write_text(json.dumps({"orgs": {"GOOGLE": f("GOOGLE CLIENT SERVICES LLC", 2),
                                                              "X OBO GOOGLE": f("Cornerstone obo Google Client Services", 1)}}))
    monkeypatch.setattr(orgs, "DATA", data)
    monkeypatch.setattr(orgs, "BILLS", data / "bills")
    out = orgs.build()["orgs"]
    g = [o for o in out if o["key"] == "GOOGLE"][0]
    assert g["federal"]["ai_reports"] == 3 and g["federal"]["bills"] == [{"id": "us-119-s-1", "reports": 3}]
    assert g["federal_total"] == 2000


def test_an_academic_senate_is_an_organization():
    from tracker.orgs import is_org
    assert is_org("Academic Senate for California Community Colleges")
    assert not is_org("California State Senate")
    for n in ["60618", "60618-1604", "19147"]:
        assert not is_org(n), n
    assert is_org("32BJ SEIU") and is_org("1199 SEIU United Healthcare Workers East")
    assert is_org("Faculty Senate of the University of Hawaii") and is_org("Associated Student Senate")
    assert not is_org("Please sponsor SB 3735 instead.") and is_org("Pleasant Valley Group")
    for n in ["Mr", "Mr & Mrs Chris Wells", "home", "Law Firm", "My own practice", "representing my own professional opinion",
              "individuals with disabilities", "Student at Calvert High School", "Myself, and the members owners of X",
              "I am a staff at a provider agency", "CCAN Volunteer", "Ella Zhu, LCSW", "NOT APPLICABLE", "Representing Deaf Community"]:
        assert not is_org(n), n
    for n in ["Mrs. Smith's Bakeries", "Mr. Cooper Group", "Home Builders Association", "Students for Sensible Drug Policy",
              "Law Firm Alliance", "Individual Development Fund"]:
        assert is_org(n), n


def test_same_day_records_keep_the_one_that_takes_a_side(tmp_path, monkeypatch):
    import json
    from tracker import orgs
    data = tmp_path / "data"
    (data / "bills").mkdir(parents=True)
    (data / "state_lobbying").mkdir()
    (data / "bills" / "co-2025-sb-4.json").write_text(json.dumps({"id": "co-2025-sb-4", "tier": 1, "stage": "enacted",
        "title": "An AI bill", "identifier": "SB4", "jurisdiction": {"code": "CO"}}))
    rows = [{"organization": "Security Industry Association", "position": "support", "date": "2025-08-23"},
            {"organization": "Security Industry Association (SIA)", "position": "monitor", "date": "2025-08-23"},
            {"organization": "Acme Corp", "position": "support", "date": "2025-08-01"},
            {"organization": "Acme Corp", "position": "monitor", "date": "2025-08-23"}]
    (data / "state_lobbying" / "co.json").write_text(json.dumps({"state": "CO", "by_bill": {"co-2025-sb-4": rows}}))
    monkeypatch.setattr(orgs, "DATA", data)
    monkeypatch.setattr(orgs, "BILLS", data / "bills")
    out = {o["key"]: o for o in orgs.build()["orgs"]}
    assert out["SECURITY INDUSTRY ASSOCIATION"]["states"]["CO"]["bills"][0]["position"] == "support"
    assert out["ACME"]["states"]["CO"]["bills"][0]["position"] == "monitor"  # a newer record still wins


def test_a_state_afl_cio_keeps_its_name():
    from tracker.orgs import org_key
    assert org_key("Colorado AFL-CIO") == "COLORADO AFL CIO" != org_key("Colorado")
    assert org_key("IL AFL-CIO") == org_key("Illinois AFL-CIO") == "ILLINOIS AFL CIO"
    assert org_key("New York State AFL-CIO") == "NEW YORK STATE AFL CIO"
    assert org_key("California Labor Federation, AFL-CIO") == org_key("California Labor Federation")
    assert org_key("Towards Justice of Colorado (DBA Towards Justice)") == org_key("Towards Justice")


def test_generic_names_are_split_by_state_and_initials_mean_one_body_per_state():
    from tracker.orgs import state_key, GENERIC
    assert state_key("IEA", "IL") == "ILLINOIS EDUCATION ASSOCIATION" and state_key("IEA", "CA") == "IEA"
    assert state_key("SURJ", "MD") == state_key("Showing Up for Racial Justice Baltimore", "MD")
    assert state_key("IAC", "CT") == state_key("Insurance Association of CT", "CT") != state_key("IAC", "NY")
    assert state_key("AARP CT", "CT") == state_key("AARP Connecticut", "CT") and state_key("MD Psychological Association", "MD") == "MARYLAND PSYCHOLOGICAL ASSOCIATION"
    assert state_key("CCIA, IRPOA", "IL") == state_key("I.R.P.O.A.", "IL") == state_key("Illinois Rental Property Owners Association", "IL")
    assert GENERIC.search("OFFICE OF THE GOVERNOR") and GENERIC.search("EL PASO COUNTY") and not GENERIC.search("TECHNET")
