from tracker.classify import classify

DEF = '"Artificial intelligence" means a machine-based system that infers from input how to generate outputs. '


def test_title_and_definition_is_tier_1():
    d = classify("An act relating to artificial intelligence chatbots", text=DEF + "A chatbot operator shall disclose...")
    assert d.tier == 1


def test_ai_abbreviation_in_title_counts():
    d = classify("Relating to AI companions and minors", text=DEF + "An AI companion shall verify age.")
    assert d.tier == 1


def test_title_only_without_text_is_tier_1():
    assert classify("Artificial Intelligence Task Force Act").tier == 1


def test_artificial_insemination_is_excluded():
    d = classify("Relating to livestock artificial insemination programs", text="artificial insemination technicians")
    assert d.tier == 0


def test_license_plate_readers_are_not_ai():
    d = classify("Automated license plate reader data retention", text="automated license plate reader systems " * 5)
    assert d.tier == 0


def test_autonomous_vehicle_title_is_excluded():
    d = classify("Autonomous vehicle testing on public roads", text="automated driving system " * 3)
    assert d.tier == 0


def test_algorithm_in_tax_formula_is_not_ai():
    d = classify("School funding formula", text="The department shall apply the following algorithm to compute aid.")
    assert d.tier == 0


def test_buried_ai_section_is_tier_2():
    filler = "The agency shall maintain records. " * 200
    ai_section = (
        "Sec. 41. The department shall inventory each automated decision system it uses. "
        "Any artificial intelligence system used for benefits decisions shall be audited. "
        "Machine learning models used by the department shall be documented. "
    )
    d = classify("Omnibus state government operations act", text=filler + ai_section + filler)
    assert d.tier == 2


def test_privacy_law_defining_ai_term_is_tier_2():
    text = 'Sec. 1. "Automated decision-making technology" means any system that processes personal data. ' + "x " * 50
    d = classify("Consumer data privacy act", text=text)
    assert d.tier == 2


def test_whereas_only_mentions_do_not_count():
    text = "WHEREAS, artificial intelligence is transforming the economy; and\nWHEREAS, machine learning matters;\nNOW, THEREFORE, the Week of Innovation is proclaimed."
    d = classify("Innovation Week", text=text)
    assert d.tier == 0


def test_passing_mention_goes_to_review():
    text = "Funds may be used for cybersecurity, cloud services, and artificial intelligence pilots. " + "Other provisions. " * 100
    d = classify("General appropriations act", text=text)
    assert d.tier == "review"


def test_simple_resolution_is_excluded():
    assert classify("Honoring the AI research team", bill_type="resolution").tier == 0


def test_deepfake_election_bill():
    text = '"Deepfake" or "deep fake" means synthetic media depicting a candidate. A person may not distribute a deepfake within 90 days of an election.'
    assert classify("Elections; deceptive media", summary="Regulates deepfakes in political ads.", text=text).tier == 1


def test_whole_bill_about_ai_without_summary_is_tier_1():
    text = (
        '"Synthetic media" means content created with generative artificial intelligence. '
        "A political committee that distributes synthetic media shall label it. "
        "The label shall state that the content was created with artificial intelligence."
    )
    assert classify("Elections; disclosures", text=text).tier == 1


def test_intimate_digital_depiction_counts():
    text = '"Intimate digital depiction" means a realistic digitally fabricated image. A person commits an offense by disclosing an intimate digital depiction.'
    assert classify("Creates the offense of disclosure of intimate digital depictions", text=text).tier == 1


def test_federal_register_routine_notice_is_dropped():
    from tracker.federal_register import is_ai_action

    meeting = {"type": "Notice", "title": "Notice of Public Meetings of the Maryland Advisory Committee", "abstract": "The committee will discuss artificial intelligence and machine learning in civil rights."}
    rfi = {"type": "Notice", "title": "Request for Information on Security Considerations for Artificial Intelligence Agents", "abstract": ""}
    export = {"type": "Rule", "title": "Enhanced Favorable Treatment for the United Arab Emirates", "abstract": "Revises controls on advanced computing items used to train artificial intelligence models, including frontier models."}
    assert not is_ai_action(meeting) and is_ai_action(rfi) and is_ai_action(export)


def test_pdf_ligatures_line_numbers_and_hyphenation_still_match():
    from tracker.terms import clean, load_terms
    t = load_terms()
    for s in ("training of an artiﬁcial intelligence system", "uses of artificial 12 intelligence tools",
              "an arti-\nficial intelligence system"):
        assert t.core.search(clean(s, t)), s


def test_ai_in_title_with_one_text_mention_is_tier_1():
    d = classify("Provides a civil cause of action for individuals injured by artificial intelligence.", None,
                 "A developer that trains an artificial intelligence system is liable. " + "filler " * 3000, None)
    assert d.tier == 1


def test_definition_relying_on_ai_with_deepfake_title_is_tier_1():
    filler = " filler words." * 400
    text = filler + ' "Computer-generated image" means an image created through the use of artificial intelligence. ' + filler
    d = classify("A prohibition on possessing certain computer-generated images", None, text, None)
    assert d.tier == 1


def test_ai_in_a_list_inside_a_definition_is_not_enough():
    filler = " filler words." * 400
    text = filler + ' "Educational technology" includes software, hardware, artificial intelligence tools and devices. ' + filler
    assert classify("Revises school technology grants", None, text, None).tier == "review"


def test_code_revision_bills_are_out():
    text = " ".join(["artificial intelligence system means a machine-based system."] * 20)
    assert classify("FIRST 2025 GENERAL REVISORY", None, text, None).tier == 0
    assert classify("Technical corrections.", None, text, None).tier == 0


def test_topics_of_a_broad_bill_come_only_from_its_ai_passages():
    from tracker.topics import assign
    text = ("TITLE VII. Military health care: patients, medical readiness and insurance. " * 40
            + "SEC. 1532. Reports on depot maintenance schedules and spare parts inventories shall be submitted annually. " * 4
            + "SEC. 1533. The Secretary shall issue procurement guidance for artificial intelligence systems used by a federal agency. "
            + "SEC. 1534. Reports on depot maintenance schedules and spare parts inventories shall be submitted annually. " * 4
            + "TITLE IX. Employment of workers at depots. " * 40)
    assert assign("National Defense Authorization Act", None, text, 2) == ["government-use"]
    assert "health-care" in assign("Use of artificial intelligence in health care", None, "An insurer may not deny care using artificial intelligence.", 1)
