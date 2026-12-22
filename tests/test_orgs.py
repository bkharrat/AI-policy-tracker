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


def _site(tmp_path, monkeypatch, states: dict, federal: dict | None = None, titles: list[str] = ()):
    """Build from a small data folder: {"CO": [(bill id, row), ...]}. Returns the whole output."""
    import json
    from tracker import orgs
    data = tmp_path / "data"
    (data / "bills").mkdir(parents=True)
    (data / "state_lobbying").mkdir()
    ids = {b for rows in states.values() for b, _ in rows.get("rows", [])} | set(titles)
    for b in ids:
        (data / "bills" / f"{b}.json").write_text(json.dumps({"id": b, "tier": 1, "stage": "introduced", "title": "An AI bill",
                                                              "identifier": b, "jurisdiction": {"code": b[:2].upper()}}))
    for st, d in states.items():
        by_bill: dict = {}
        for b, r in d["rows"]:
            by_bill.setdefault(b, []).append(r)
        (data / "state_lobbying" / f"{st.lower()}.json").write_text(json.dumps({"state": st, "by_bill": by_bill, **({"spending": d["spending"]} if "spending" in d else {})}))
    if federal:
        (data / "lobbying.json").write_text(json.dumps(federal))
    monkeypatch.setattr(orgs, "DATA", data)
    monkeypatch.setattr(orgs, "BILLS", data / "bills")
    return orgs.build()


def _link(out: dict, name: str, st: str) -> str:
    """The page the site opens for a name in a state's records (orgSlug in site/src/lib/data.ts)."""
    return out["state_slugs"].get(st, {}).get(name) or out["slugs"][name]


def _row(name, position="support", date="2026-02-01", **more):
    return {"organization": name, "position": position, "date": date, **more}


def test_initials_of_two_organizations_are_told_apart():
    from tracker.orgs import state_key
    # Illinois HB 1427: "CCIA" on landlords' slips is the Chicago Creative Investors Association.
    assert state_key("CCIA", "IL") == state_key("Chicago Creative Investor's Association", "IL")
    assert state_key("Computer and Communications Industry Association", "IL") == state_key("CCIA", "MD") == "CCIA"
    # A federal client: the brackets say which CCIA it is.
    assert org_key("CCIA (Consumer Credit Industry Association)") == "CONSUMER CREDIT INDUSTRY ASSOCIATION"
    assert org_key("Computer & Communications Industry Association (CCIA)") == "CCIA"
    # Colorado's "EPIC" is Epic Systems of Verona, Wisconsin; Connecticut's is the Electronic Privacy Information Center.
    assert state_key("EPIC", "CO") == org_key("EPIC SYSTEMS CORPORATION") != state_key("EPIC", "CT")


def test_the_client_is_named_not_the_firm_that_filed():
    assert org_key("CJ LAKE, LLC (ON BEHALF OF CALIFORNIA STATE SENATE)") == org_key("California State Senate")
    assert org_key("SIFF & ASSOCIATES, PLLC (OBO THE MECHANICAL CONTRACTORS ASSOCIATION OF AMERICA)") == "MECHANICAL CONTRACTORS ASSOCIATION OF AMERICA"
    assert org_key("FUENTES STRATEGIES, LLC O.B.O GREEN HILLS SOFTWARE, LLC") == "GREEN HILLS SOFTWARE"
    assert org_key("HARTWELL CAPITOL CONSULTING *ON BEHALF OF DRAI HEALTH)") == "DRAI HEALTH"
    assert org_key("X, INC. F/K/A TWITTER, INC.") == org_key("X CORP. (FORMERLY TWITTER, INC.)")
    assert org_key("JOHN WILEY &AMP; SONS") == org_key("John Wiley & Sons")
    assert org_key("ELECTRICITY CUSTOMER NETWORK (FORMERLY REPORTED AS ELECTRICITY CUSTOMER ALLIANCE") == "ELECTRICITY CUSTOMER NETWORK"
    assert org_key("A16Z CAPITAL MANAGEMENT, L.L.C. (D/B/A ANDREESSEN HOROWITZ) FKA AH CAPITAL MGMT") == org_key("Andreessen Horowitz")
    assert display_name(["FUENTES STRATEGIES, LLC O.B.O GREEN HILLS SOFTWARE, LLC"]) == "Green Hills Software, LLC"
    assert display_name(["CJ LAKE, LLC (ON BEHALF OF CALIFORNIA STATE SENATE)"]) == "California State Senate"


def test_accents_and_the_okina_do_not_split_a_name():
    from tracker.orgs import state_key
    for n in ["Hawaiʻi Public Health Institute", "Hawai‘i Public Health Institute", "Hawai'i Public Health Institute"]:
        assert state_key(n, "HI") == state_key("Hawaii Public Health Institute", "HI") == "HAWAII PUBLIC HEALTH INSTITUTE"
    assert state_key("LA Cañada Flintridge Chamber of Commerce", "CA") == "LA CANADA FLINTRIDGE CHAMBER OF COMMERCE"


def test_families_join_one_body_and_keep_chapters_apart():
    from tracker.orgs import state_key
    for g in [["CTIA - THE WIRELESS ASSOCIATION", "CTIA The Wireless Assn."], ["DELTA AIR LINES, INC.", "DELTA AIRLINES, INC."],
              ["ADVANCED MEDICAL TECHNOLOGY ASSN", "Advanced Medical Technology Association (AdvaMed)", "AdvaMed"],
              ["AHIP", "AMERICA'S HEALTH INSURANCE PLANS INC (AHIP)"], ["ACLI", "AMERICAN COUNCIL OF LIFE INSURERS"],
              ["Verizon", "Verizon Corporation and Affiliated Companies"], ["MPAA (Motion Picture Association of America)", "MOTION PICTURE ASSOCIATION INC"],
              ["AIR TRANSPORT ASSOCIATION OF AMERICA, INC. (D/B/A AIRLINES FOR AMERICA)", "Airlines for America"],
              ["COMPTEL DBA INCOMPAS", "INCOMPAS"], ["DISNEY WORLDWIDE SERVICES INC", "THE WALT DISNEY COMPANY"]]:
        assert len({org_key(n) for n in g}) == 1, g
    assert state_key("American Civil Liberties Union of Maryland", "MD") == state_key("ACLU MD", "MD") != state_key("American Civil Liberties Union", "MD")
    assert state_key("AFSCME", "IL") != state_key("AFSCME", "CO") == org_key("AMERICAN FEDERATION OF STATE COUNTY AND MUNICIPAL EMPLOYEES")
    assert state_key("Associated General Contractors", "CA") != state_key("Associated General Contractors (AGC)", "WA")
    for a, b in [("ORACLE CORPORATION", "ORACLE AMERICA, INC."), ("DUKE ENERGY CORPORATION", "DUKE ENERGY BUSINESS SERVICES LLC")]:
        assert org_key(a) != org_key(b)
    assert state_key("District 1199 NE", "CT") != state_key("CHCA District 1199 NUHHCE", "CT")  # SEIU and AFSCME


def test_an_alias_never_leads_to_another_alias():
    from tracker.orgs import ALIASES, STATE_ALIASES
    assert not [k for k, v in ALIASES.items() if ALIASES.get(v, v) != v]
    assert not [k for k, v in STATE_ALIASES.items() if ALIASES.get(v, v) != v or STATE_ALIASES.get((k[0], v), v) != v]


def test_a_chapter_that_filed_under_the_national_name_is_shown_with_its_state(tmp_path, monkeypatch):
    out = _site(tmp_path, monkeypatch, {"CO": {"rows": [("co-2026-hb-1", _row("National Alliance on Mental Illness"))]},
                                        "CT": {"rows": [("ct-2026-sb-1", _row("American College of Physicians"))]}},
                {"orgs": {"NATIONAL ALLIANCE ON MENTAL ILLNESS": {"name": "NATIONAL ALLIANCE ON MENTAL ILLNESS", "names": [], "ai_reports": 1, "ai_spend": 5,
                          "ai_spend_by_period": {"2025 Q1": 5}, "total_by_year": {"2025": 5}, "bills": [], "firms": [], "activities": [], "latest": "2025 Q1"}}})
    by = {o["name"]: o for o in out["orgs"]}
    assert set(by) == {"National Alliance on Mental Illness", "National Alliance on Mental Illness (Colorado)", "American College of Physicians (Connecticut)"}
    assert not by["National Alliance on Mental Illness"]["states"] and not by["National Alliance on Mental Illness (Colorado)"]["federal"]
    assert _link(out, "National Alliance on Mental Illness", "CO") == "nami-colorado"


def test_a_filers_spending_is_counted_once_however_its_name_is_spelled(tmp_path, monkeypatch):
    paid = lambda n: {"amount": n, "period": "2025-2026", "basis": "Form 635"}
    rows = [("ca-2025-sb-7", _row(n)) for n in ["Unite Here Local 11", "UNITE HERE! Local 11", "Unite Here, Local 11", "SEIU California", "SEIU California State Council",
                                                "California Labor Federation", "California Federation of Labor Unions"]]
    out = _site(tmp_path, monkeypatch, {"CA": {"rows": rows, "spending": {
        "Unite Here Local 11": paid(72000.0), "UNITE HERE! Local 11": paid(72000.0), "Unite Here, Local 11": paid(72000.0),
        "SEIU California State Council": paid(7093128.58), "California Labor Federation": paid(100.0), "California Federation of Labor Unions": paid(50.0)}}})
    spend = {o["key"]: o["state_spend"] for o in out["orgs"]}
    assert spend["UNITE HERE LOCAL 11"] == 72000.0 and spend["SEIU CALIFORNIA"] == 7093128.58
    assert spend["CALIFORNIA FEDERATION OF LABOR UNIONS"] == 150.0  # two different totals are two filers


def test_joined_federal_records_do_not_count_a_firms_fee_twice(tmp_path, monkeypatch):
    rec = lambda name, q: {"name": name, "names": [name], "ai_reports": 1, "ai_spend": sum(q.values()), "ai_spend_by_period": q,
                           "total_by_year": {"2025": sum(q.values())}, "bills": [], "firms": [], "activities": [], "latest": "2025 Q1"}
    entry = lambda client, registrant, q: {"client": client, "registrant": registrant, "period": q}
    fed = {"orgs": {"A": rec("DISNEY WORLDWIDE SERVICES INC", {"2025 Q1": 1000}), "B": rec("THE WALT DISNEY COMPANY", {"2025 Q1": 60, "2026 Q1": 70})},
           "ai_general": [entry("DISNEY WORLDWIDE SERVICES INC", "DISNEY WORLDWIDE SERVICES INC", "2025 Q1"),
                          entry("THE WALT DISNEY COMPANY", "ALPINE ADVISORS", "2025 Q1"), entry("THE WALT DISNEY COMPANY", "ALPINE ADVISORS", "2026 Q1")]}
    d = _site(tmp_path, monkeypatch, {}, fed)["orgs"]
    assert [o["name"] for o in d] == ["The Walt Disney Company"]
    # Its own report for 2025 Q1 already includes the firm's fee; for 2026 Q1 only the firm reported.
    assert d[0]["federal"]["ai_spend_by_period"] == {"2025 Q1": 1000, "2026 Q1": 70} and d[0]["federal_ai_spend"] == 1070


def test_people_titles_and_cut_off_names_are_not_organizations():
    from tracker.orgs import is_org
    for n in ["Quentin Reul, Ph.D.", "Mary Korbel Chiappetta MSW", "CASA intern", "Montgomery County Councilmember", "Councilwoman At-Large, Glenarden",
              "XAVIER PHILLIPS FOR CONGRESS", "City of", "County of"]:
        assert not is_org(n), n
    assert not is_org("MGA", "MD") and is_org("MGA", "CO") and not is_org("Domestic Violence", "IL")
    for n in ["Law Office of E. L. Reid, Esq.", "Marcia S Gibson, PsyD and Associates, P. C.", "Amber J Barger, PsyD, PLLC", "City of Oakland",
              "Montgomery County Council", "Council on State Taxation", "Citizens for Governor Accountability", "AARP MD"]:
        assert is_org(n), n


def test_a_joint_filing_counts_for_each_organization_in_it(tmp_path, monkeypatch):
    out = _site(tmp_path, monkeypatch, {"MD": {"rows": [
        ("md-2025-sb-704", _row("MSDE and State Board of Education")), ("md-2025-sb-704", _row("Maryland State Board of Education", "oppose", "2026-03-01"))]}})
    got = {o["name"]: o["states"]["MD"]["bills"][0]["position"] for o in out["orgs"]}
    assert got == {"Maryland State Department of Education": "support", "Maryland State Board of Education": "oppose"}
    assert _link(out, "MSDE and State Board of Education", "MD") == "maryland-state-department-of-education"


def test_a_firm_with_no_client_named_is_marked_and_not_counted(tmp_path, monkeypatch):
    out = _site(tmp_path, monkeypatch, {"MD": {"rows": [("md-2026-hb-148", _row("Venable", "oppose")), ("md-2026-hb-148", _row("TechNet", "oppose"))]}})
    by = {o["name"]: o for o in out["orgs"]}
    assert by["Venable"]["states"]["MD"]["bills"] == [{"id": "md-2026-hb-148", "position": "oppose", "date": "2026-02-01", "for_client": True}]
    assert by["Venable"]["opposes"] == 0 and by["TechNet"]["opposes"] == 1 and "for_client" not in by["TechNet"]["states"]["MD"]["bills"][0]


def test_optional_fields_of_a_row_are_carried(tmp_path, monkeypatch):
    earlier, condition = {"position": "oppose", "until": "2025-08-26"}, {"text": "unless amended", "as_of": "2026-04-01"}
    out = _site(tmp_path, monkeypatch, {"CO": {"rows": [("co-2025-sb-4", _row("Google LLC", "monitor", "2025-08-27", earlier=earlier)),
                                                        ("co-2025-sb-4", _row("TechNet", "amend", condition=condition))]}})
    got = {o["name"]: o["states"]["CO"]["bills"][0] for o in out["orgs"]}
    assert got["Google LLC"]["earlier"] == earlier and "condition" not in got["Google LLC"] and got["TechNet"]["condition"] == condition


def test_a_name_that_depends_on_the_bill(tmp_path, monkeypatch):
    out = _site(tmp_path, monkeypatch, {"CA": {"rows": [("ca-2025-ab-1979", _row("Epic", "oppose")), ("ca-2025-ab-2169", _row("Epic"))]}})
    by = {o["key"]: o for o in out["orgs"]}
    assert [b["id"] for b in by["EPIC SYSTEMS"]["states"]["CA"]["bills"]] == ["ca-2025-ab-1979"]
    assert [b["id"] for b in by["EPIC"]["states"]["CA"]["bills"]] == ["ca-2025-ab-2169"]
    assert out["bill_slugs"] == {"ca-2025-ab-1979": {"Epic": "epic-systems"}} and _link(out, "Epic", "CA") == "epic"


def test_initials_stay_in_capitals(tmp_path, monkeypatch):
    out = _site(tmp_path, monkeypatch, {"CT": {"rows": [("ct-2026-sb-1", _row(n)) for n in ["COST", "DEEP", "CT Bankers Association", "Yale New Haven Health", "Town of Harwinton"]]},
                                        "MO": {"rows": [("mo-2026-sb-1", _row(n)) for n in ["KIDS WIN MISSOURI", "TORCH"]]}})
    names = {o["name"] for o in out["orgs"]}
    assert {"COST", "DEEP", "Kids Win Missouri", "Torch"} <= names  # Missouri's forms are all in capitals
    assert display_name(["KPMG LLP"]) == "KPMG LLP" and display_name(["INT'L PAPER COMPANY"]) == "Int'l Paper Company"
    assert display_name(["NATO (National Association of Theatre Owners)", "National Association of Theatre Owners (NATO)"]) == "National Association of Theatre Owners (NATO)"


def test_a_changed_address_redirects_to_where_its_names_lead():
    from tracker.orgs import redirects
    org = lambda slug, *names, st=("CO",): {"slug": slug, "name": names[0], "aka": list(names), "states": {s: {} for s in st}}  # noqa: E731
    new = {"orgs": [org("colorado-afl-cio", "Colorado AFL-CIO"), org("kept", "Kept")],
           "slugs": {"Colorado AFL-CIO": "colorado-afl-cio", "Kept": "kept"}, "state_slugs": {}}
    old = {"orgs": [org("colorado", "Colorado AFL-CIO"), org("kept", "Kept"), org("a-person", "A Person")]}
    assert redirects(old, new, {}) == {"colorado": "colorado-afl-cio"}
    # An older move follows the newer one, and an address in use again is never redirected.
    assert redirects(old, new, {"co-afl": "colorado", "kept": "colorado-afl-cio"}) == {"co-afl": "colorado-afl-cio", "colorado": "colorado-afl-cio"}
