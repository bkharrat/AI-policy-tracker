import json
from pathlib import Path

import pytest

from tracker import lobbying_hi as hi

FIXTURES = Path(__file__).parent / "fixtures"
PDF = (FIXTURES / "hi_testimony_sample.pdf").read_bytes()
MEASURE = (FIXTURES / "hi_measure_status_sample.html").read_text()
FIN_2026 = hi.SITE + "/sessions/session2026/testimony/HB1384_HD1_TESTIMONY_FIN_03-04-26_.PDF"
ECD_2026 = hi.SITE + "/sessions/session2026/testimony/HB1384_TESTIMONY_ECD_02-06-26_.PDF"
ECD_2025 = hi.SITE + "/sessions/Session2025/Testimony/HB1384_TESTIMONY_ECD_01-31-25_.PDF"
REPORT_2025 = hi.SITE + "/sessions/session2025/CommReports/HB1384_HD1_HSCR299_.htm"
REPORT_2026 = hi.SITE + "/sessions/session2026/CommReports/HB1384_HD2_SSCR3300_.htm"

# Committee reports in the Legislature's Word-made HTML (windows-1252, the ʻokina in its own span), fictional names.
# The House report uses semicolons and, like one real report, drops the period after its last list.
WORD_HTML = """<html xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
<meta http-equiv=Content-Type content="text/html; charset=windows-1252">
</head>
<body lang=EN-US style='tab-interval:.5in'>
<div class=WordSection1>
<p class=MsoNormal align=center style='text-align:center'>STAND. COM. REP. NO. {number}</p>
<p class=MsoNormal>Honolulu, Hawaii</p>
<p class=MsoNormal><span style='mso-tab-count:1'>\xa0\xa0\xa0\xa0 </span>{body}</p>
<p class=MsoNormal><span style='mso-tab-count:1'>\xa0\xa0\xa0\xa0 </span>Your Committee finds that this
measure is needed.</p>
</div>
</body>
</html>"""
OKINA = "<span style='font-family:\"Times New Roman\",serif'>&#699;</span>"
SENATE = WORD_HTML.format(number="3300", body=f"""Your Committee
received testimony in support of this measure from the Department of Business,
Economic Development, and Tourism, Kona Example Robotics, LLC, Mauka Example
Hawai{OKINA}i, Inc., Senator Kalani Example, and three individuals.  Your Committee received
testimony in opposition to this measure from the Department of Commerce and Consumer Affairs and Mauka
Makai Data Alliance.  Your Committee received comments on this measure from the Rainbow Coast
Workers Union.""").encode("cp1252")
HOUSE = WORD_HTML.format(number="299", body=f"""Your Committee
received testimony in support of this measure from the Office of Enterprise Technology Services;
Hawai{OKINA}i Example Coalition; and one individual.  Your Committee received testimony in opposition
to this measure from the Example Institute of Architects, Hawai{OKINA}i State Council.  Your Committee
received comments on this measure from Representative Ana Example and one individual""").encode("cp1252")


def test_parse_pdf_reads_every_cover_block():
    blocks = hi.parse_pdf(PDF)
    assert [b["page"] for b in blocks] == [2, 3, 4, 5, 6, 7]  # page 1 is a letter with no cover block
    assert blocks[1] == {"submitter": "Keoni Pahia", "organization": "Testifying for Mauka Makai Data Alliance",
                         "position": "Support", "page": 3}
    assert blocks[3]["organization"] == "Pacific Example Tech Council" and blocks[3]["position"] == "Oppose"
    assert blocks[4]["submitter"] == 'Marcus "Kai" Fernandez' and blocks[4]["position"] == "Comments"


def test_organization_drops_individuals():
    assert hi.organization("Alana Kealoha", "Individual") is None
    assert hi.organization("Leilani Ortiz", "leilani  ortiz") is None
    assert hi.organization("Someone", "") is None
    assert hi.organization("Keoni Pahia", "Testifying for Mauka Makai Data Alliance") == "Mauka Makai Data Alliance"
    # an organization filing under its own name is kept
    assert hi.organization("Pride at Work – Hawaiʻi", "Pride at Work – Hawaiʻi") == "Pride at Work – Hawaiʻi"
    assert hi.organization("Kona Example Alliance", "Kona Example Alliance") == "Kona Example Alliance"


def test_hearing_from_file_name():
    assert hi.hearing(FIN_2026) == ("HB", 1384, "2026-03-04")
    assert hi.hearing("/x/HB2033_HD2_TESTIMONY_TRS-EIG-EDU_03-24-26_.PDF") == ("HB", 2033, "2026-03-24")
    assert hi.hearing("/x/SCR184_TESTIMONY_JHA_04-22-26_.PDF") == ("SCR", 184, "2026-04-22")
    assert hi.hearing("/x/HB1384_HD1_HSCR299_.pdf") is None


def test_read_measure():
    testimony, reports, dates = hi.read_measure(MEASURE)
    assert testimony == [FIN_2026, ECD_2026, ECD_2025] and reports == [REPORT_2025, REPORT_2026]
    assert dates == {("SSCR", "3300", 2026): "2026-03-20", ("HSCR", "299", 2025): "2025-02-10"}
    with pytest.raises(hi.SourceError):
        hi.read_measure("<html><title>Attention Required!</title></html>")


@pytest.mark.parametrize("body, names", [
    ("the Department of Business, Economic Development, and Tourism, Kona Example Robotics, LLC, Mauka Example "
     "Hawai‘i, Inc., Senator Kalani Example, and three individuals",
     ["Department of Business, Economic Development, and Tourism", "Kona Example Robotics, LLC",
      "Mauka Example Hawai‘i, Inc."]),
    ("the Office of Example Services; Kona Example Robotics, Inc.; Department of Business, Economic Development, "
     "and Tourism; and numerous individuals",
     ["Office of Example Services", "Kona Example Robotics, Inc.", "Department of Business, Economic Development, and Tourism"]),
    ("the Department of Commerce and Consumer Affairs and Mauka Makai Data Alliance",
     ["Department of Commerce and Consumer Affairs", "Mauka Makai Data Alliance"]),
    ("the Office of Planning and Sustainable Development", ["Office of Planning and Sustainable Development"]),
    ("the Example Institute of Architects, Hawaiʻi State Council", ["Example Institute of Architects, Hawaiʻi State Council"]),
    ("the Judiciary and one individual", ["Judiciary"]),
    ("Kona Example Robotics, Inc", ["Kona Example Robotics, Inc."]),  # the list's period ended the sentence
])
def test_split_list(body, names):
    assert hi.split_list(body) == names


def test_parse_report():
    assert hi.parse_report(SENATE) == [
        ("support", ["Department of Business, Economic Development, and Tourism", "Kona Example Robotics, LLC",
                     "Mauka Example Hawaiʻi, Inc."]),
        ("oppose", ["Department of Commerce and Consumer Affairs", "Mauka Makai Data Alliance"]),
        ("neutral", ["Rainbow Coast Workers Union"])]
    assert hi.parse_report(HOUSE) == [
        ("support", ["Office of Enterprise Technology Services", "Hawaiʻi Example Coalition"]),
        ("oppose", ["Example Institute of Architects, Hawaiʻi State Council"]),
        ("neutral", [])]  # a legislator and a count


class FakeFetcher:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url):
        self.calls.append(url)
        body = self.pages["measure"] if "measure_indiv.aspx" in url else self.pages[url]
        status = body if isinstance(body, int) else 200
        resp = type("Resp", (), {"status_code": status, "url": url, "raise_for_status": lambda self: None})()
        resp.text, resp.content = (body, body.encode()) if isinstance(body, str) else ("", body)
        return resp


def run(tmp_path, monkeypatch, pages):
    bills = tmp_path / "bills"
    bills.mkdir()
    for year in (2025, 2026):
        (bills / f"hi-{year}-hb-1384.json").write_text(json.dumps(
            {"id": f"hi-{year}-hb-1384", "identifier": "HB1384", "session": f"{year} Regular Session"}))
    fake = FakeFetcher({REPORT_2025: HOUSE, REPORT_2026: SENATE, **pages})
    monkeypatch.setattr(hi, "Fetcher", lambda: fake)
    out = tmp_path / "hi.json"
    return hi.main(["--bills", str(bills), "--out", str(out)]), out, fake


def test_main_merges_cover_blocks_and_reports(tmp_path, monkeypatch):
    code, out, fake = run(tmp_path, monkeypatch, {"measure": MEASURE, FIN_2026: PDF, ECD_2026: PDF, ECD_2025: PDF})
    assert code == 0 and oct(out.stat().st_mode & 0o777) == "0o644"
    assert fake.calls.count(ECD_2025) == 1  # linked from both years' pages, fetched once
    doc = json.loads(out.read_text())
    assert doc["state"] == "HI" and doc["kinds"] == ["positions"]
    rows = {r["organization"]: r for r in doc["by_bill"]["hi-2026-hb-1384"]}
    assert {o: (r["position"], r["date"]) for o, r in rows.items()} == {
        "Department of Business, Economic Development, and Tourism": ("support", "2026-03-20"),
        "Department of Commerce and Consumer Affairs": ("oppose", "2026-03-20"),
        "Kona Example Alliance": ("support", "2026-03-04"),
        "Kona Example Robotics, LLC": ("support", "2026-03-20"),
        "Mauka Example Hawaiʻi, Inc.": ("support", "2026-03-20"),
        "Mauka Makai Data Alliance": ("oppose", "2026-03-20"),  # the later report replaces the hearing's support
        "Pacific Example Tech Council": ("oppose", "2026-03-04"),
        "Rainbow Coast Workers Union": ("neutral", "2026-03-20"),
    }
    assert rows["Mauka Makai Data Alliance"]["source_url"] == REPORT_2026 and rows["Mauka Makai Data Alliance"]["lobbyist"] is None
    assert rows["Pacific Example Tech Council"] == {"organization": "Pacific Example Tech Council", "position": "oppose",
                                                    "date": "2026-03-04", "lobbyist": "Dana Whitfield",
                                                    "source_url": FIN_2026 + "#page=5"}
    old = {r["organization"]: (r["position"], r["date"]) for r in doc["by_bill"]["hi-2025-hb-1384"]}
    assert old["Mauka Makai Data Alliance"] == ("support", "2025-01-31")  # a 2025 hearing goes to the 2025 record
    assert old["Example Institute of Architects, Hawaiʻi State Council"] == ("oppose", "2025-02-10")


def test_unreadable_pdf_is_skipped(tmp_path, monkeypatch, capsys):
    code, out, _ = run(tmp_path, monkeypatch, {"measure": MEASURE, FIN_2026: PDF, ECD_2026: b"not a pdf",
                                               ECD_2025: PDF})
    assert code == 0 and "could not read" in capsys.readouterr().err
    assert len(json.loads(out.read_text())["by_bill"]["hi-2026-hb-1384"]) == 8


def test_failed_download_keeps_previous_output(tmp_path, monkeypatch):
    (tmp_path / "hi.json").write_text("previous")
    code, out, _ = run(tmp_path, monkeypatch, {"measure": 503})
    assert code == 1 and out.read_text() == "previous"
