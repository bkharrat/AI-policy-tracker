from pathlib import Path

from tracker import lobbying_wa as wa

FIXTURE = Path(__file__).parent / "fixtures" / "wa_bill_report_sample.htm"


def test_parse_bill_report():
    date, rows = wa.parse(FIXTURE.read_text())
    assert date == "2025-03-17"
    assert ("Cascade Policy Lab", "support") in rows and ("Rainier Tech Alliance", "support") in rows
    assert ("Evergreen Liberty Fund", "oppose") in rows and ("Association of Example Business", "neutral") in rows
    assert not any(o in ("prime sponsor",) for o, _ in rows)  # legislators and individuals are left out
    assert len(rows) == 5


def test_biennium():
    assert wa.biennium(2025) == "2025-26" and wa.biennium(2026) == "2025-26" and wa.biennium(2027) == "2027-28"


def test_strip_title():
    assert wa.strip_title("Executive Director, The Carson J. Bride Effect") == "The Carson J. Bride Effect"
    assert wa.strip_title("Senior Science Advisor, American Psychological Association") == "American Psychological Association"
    assert wa.strip_title("CEO, Proliance Surgeons") == "Proliance Surgeons"
    assert wa.strip_title("Esq., Black Education Strategy Roundtable") == "Black Education Strategy Roundtable"
    assert wa.strip_title("Center for Digital Youth, University of Washington") == "Center for Digital Youth, University of Washington"
    assert wa.strip_title("Chair") == "Chair"


def test_parse_strips_job_titles():
    html = ("<p>Committee Activity: Example: 3/17/25.</p><p>Persons Testifying: (In support) Alex Doe, Executive "
            "Director, Cascade Policy Lab; Jo Poe, President, Evergreen Fund.</p>")
    assert wa.parse(html)[1] == [("Cascade Policy Lab", "support"), ("Evergreen Fund", "support")]
