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
