"""Offline checks of tracker.lobbying_mo. The fixture PDFs copy the operators of the real House witness forms (drawn
tick boxes, field order) and the Senate witness report's text layout, with fictional names."""
import io
import json
import re
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

import tracker.lobbying_mo as mo

FIX = Path(__file__).parent / "fixtures"
FORMS = (FIX / "mo_house_witness_forms_sample.pdf").read_bytes()
REPORT = (FIX / "mo_senate_witness_report_sample.pdf").read_bytes()
FORM_URL = "https://documents.house.mo.gov/billtracking/bills261/witnesses/HB1747Testimony3-30.pdf"
SB_FORM_URL = "https://documents.house.mo.gov/billtracking/bills261/witnesses/SB1324Testimony.pdf"  # dead, as on the site
SB_DATED_URL = "https://documents.house.mo.gov/billtracking/bills261/witnesses/SB1324Testimony5-12.pdf"
ERROR_PAGE = b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"><title>Missouri House - Error</title>'
REPORT_URL = "https://www.senate.mo.gov/BillTracking/Reports/Reports?handler=WitnessTestimonyReport&year=2026&minuteId=322"
BILL_XML = ("<ROOT><BillInformation><BillNumber>HB1747</BillNumber><CurrentBillString>HB 1747</CurrentBillString>"
            "<Hearings><CommitteeName>Emerging Issues</CommitteeName><NoticeDate>2026-03-30</NoticeDate></Hearings>"
            f"<Witness><WitnessFormsLink>{FORM_URL}</WitnessFormsLink><WitnessFormLinkDescription>3-30"
            "</WitnessFormLinkDescription></Witness></BillInformation>"
            "<BillInformation><BillNumber>HB1748</BillNumber></BillInformation></ROOT>")
SENATE_ACT_XML = ("<ROOT><SenateBillsWithHouseActions><BillInformation><BillNumber>SB1324</BillNumber>"
                  "<Hearings><CommitteeName>Emerging Issues</CommitteeName><NoticeDate>2026-05-12</NoticeDate></Hearings>"
                  "<Hearings><CommitteeName>Rules</CommitteeName><NoticeDate>2026-05-13</NoticeDate></Hearings>"
                  f"<Witness><WitnessFormsLink>{SB_FORM_URL}</WitnessFormsLink></Witness></BillInformation>"
                  "</SenateBillsWithHouseActions></ROOT>")
BILL_LIST = ('<a href="https://www.senate.mo.gov/BillTracking/Bills/BillInformation?year=2026&amp;billid=307" '
             'target="_blank" class="fs-6">SB 1324</a>')
MINUTES = ("<h3>Bill Witnesses</h3><a href=\"https://www.senate.mo.gov/BillTracking/Reports/Reports?handler="
           "WitnessTestimonyReport&amp;year=2026&amp;minuteId=322\" target=\"_blank\">View</a>")


def rewritten(pdf: bytes, change) -> bytes:
    """The fixture with change() applied to every page's content stream."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    for page in w.pages:
        s = DecodedStreamObject()
        s.set_data(change(page.get_contents().get_data()))
        page[NameObject("/Contents")] = w._add_object(s)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


SB_FORMS = rewritten(FORMS, lambda d: d.replace(b"(HB 1747)", b"(SB 1324)"))  # same length, same layout
# The 2025 session's forms draw the same boxes and ticks but carry no marked-content tags.
UNTAGGED = rewritten(FORMS, lambda d: re.sub(rb"/(P|Figure|Artifact)( <<[^>]*>>)? BDC|EMC", b"", d))


def test_house_forms_reads_ticked_boxes_and_skips_individuals():
    rows, unread = mo.house_forms(FORMS)
    assert [r[:4] for r in rows] == [("OZARK DATA GUILD", "support", None, "2026-03-30"),
                                     ("SHOW-ME WIDGET ASSOCIATION", "oppose", "ODETTE MARSH", "2026-03-30"),
                                     ("GATEWAY ROBOTICS COUNCIL", "neutral", None, "2026-03-30")]
    assert rows[1][4]  # a registered lobbyist speaks for the organization
    assert unread == 1  # MERAMEC TENANTS UNION ticked nothing; INDIVIDUAL and "SELF" forms are dropped silently
    assert mo.house_forms(FORMS, "HB 1747")[0] == rows and mo.house_forms(FORMS, "HB 174") == ([], 0)
    assert mo.house_forms(SB_FORMS, "SB 1324")[0] == rows and mo.house_forms(SB_FORMS, "HB 1747") == ([], 0)
    assert b"BDC" not in PdfReader(io.BytesIO(UNTAGGED)).pages[0].get_contents().get_data()
    assert mo.house_forms(UNTAGGED) == (rows, 1)


def test_a_person_who_represents_only_themselves_is_not_an_organization():
    """HB 2388 (2026): REGISTERED LOBBYIST, WITNESS NAME: KENDRA HEISS, REPRESENTING: KENDRA HEISS."""
    own = rewritten(FORMS, lambda d: d.replace(b"SHOW-ME WIDGET ASSOCIATION", b"ODETTE MARSH"))
    assert [r[0] for r in mo.house_forms(own)[0]] == ["OZARK DATA GUILD", "GATEWAY ROBOTICS COUNCIL"]
    text = "HEARING DATE: 3/4/2026\nWITNESSES FOR:\nPat Roe - Pat Roe\nPat Roe - Roe Guild\nCHAIRMAN"
    assert mo.senate_report(text) == ("2026-03-04", [("Roe Guild", "support")])


def test_same_organization():
    assert mo.same("MO Chamber of Commerce") == mo.same("MISSOURI CHAMBER OF COMMERCE")
    assert mo.same("MO. GAMING ASSOCIATION") == mo.same("Missouri Gaming Assoc.") != mo.same("Missouri Gaming Commission")
    for filed in ("MO Phychological Assocition", "MISSOURI PSYCHOLOGICAL ASSOC.", "MO Psychological Association"):
        assert mo.NAMES[mo.same(filed)] == "Missouri Psychological Association"


def test_merge_keeps_the_latest_position_and_the_earlier_side():
    """Campaign Life Missouri spoke for SB 999 in the Senate, then marked FOR INFORMATIONAL PURPOSES in the House."""
    def row(org, pos, day, head=True, url="u"):
        return {"organization": org, "position": pos, "date": day, "lobbyist": None, "source_url": url, "head": head}
    got = mo.merge([row("CAMPAIGN LIFE MISSOURI", "neutral", "2026-05-11", url="house"),
                    row("Campaign Life Missouri", "support", "2026-01-28", url="senate"),
                    row("Guild", "oppose", "2026-05-11"), row("Guild", "support", "2026-05-11", head=False)])
    assert got == [{"organization": "CAMPAIGN LIFE MISSOURI", "position": "neutral", "date": "2026-05-11", "lobbyist": None,
                    "source_url": "house", "earlier": {"position": "support", "until": "2026-01-28"}},
                   {"organization": "Guild", "position": "oppose", "date": "2026-05-11", "lobbyist": None, "source_url": "u"}]


def test_organizations_splits_clients_and_drops_the_state_public_advocate():
    assert mo.organizations("MISSOURI CHAPTER OF THE AMERICAN ACADEMY OF PEDIATRICS; MISSOURI PSYCHOLOGICAL ASSOCIATION") == [
        "MISSOURI CHAPTER OF THE AMERICAN ACADEMY OF PEDIATRICS", "MISSOURI PSYCHOLOGICAL ASSOCIATION"]
    assert mo.organizations("Ozark Data Guild") == ["Ozark Data Guild"]
    assert mo.organizations("STATE PUBLIC ADVOCACY") == [] and mo.organizations("State Public Advocate") == []
    assert mo.organizations("A Group; STATE PUBLIC ADVOCACY;") == ["A Group"]


def test_senate_report():
    text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(REPORT)).pages)
    assert mo.senate_report(text) == ("2026-03-04", [
        ("Office of Example Affairs", "neutral"), ("Ozark Data Guild", "support"), ("Synergy Widgets- KC MO", "support"),
        ("Show-Me Widget Association", "oppose"), ("Bluff City Coders", "oppose")])


def test_bill_xml():
    assert mo.bill_xml(BILL_XML.encode()) == {"HB1747": ([FORM_URL], ["2026-03-30"]), "HB1748": ([], [])}


def records(tmp_path: Path) -> Path:
    for rid, ident, sess in [("mo-2026-hb-1747", "HB1747", "2026 Regular Session"),
                             ("mo-2026-sb-1324", "SB1324", "2026 Regular Session"),
                             ("mo-2025-hb-1747", "HB1747", "2025 1st Extraordinary Session")]:
        (tmp_path / f"{rid}.json").write_text(json.dumps({"id": rid, "identifier": ident, "session": sess}))
    return tmp_path


def test_index_keeps_regular_sessions(tmp_path):
    assert mo.index(records(tmp_path)) == {(2026, "HB", 1747): "mo-2026-hb-1747", (2026, "SB", 1324): "mo-2026-sb-1324"}


class Resp:
    def __init__(self, content=b"", status=200):
        self.content, self.status_code = content, status
        self.text = content.decode("latin-1")


class FakeFetcher:
    def __init__(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("261/261-HB1747.xml", BILL_XML)
            z.writestr("261/261-SenateActList.xml", SENATE_ACT_XML)
            z.writestr("261/261-MemberList.xml", "<ROOT/>")
        self.pages = {f"{mo.HOUSE}/XMLPastExports.html": b'<a href="https://documents.house.mo.gov/xml/261.zip">',
                      f"{mo.HOUSE}/xml/261.zip": buf.getvalue(), FORM_URL: FORMS, SB_FORM_URL: ERROR_PAGE,
                      SB_DATED_URL: SB_FORMS,
                      f"{mo.SENATE}/BillTracking/Bills/BillList?year=2026&session=R": BILL_LIST.encode(),
                      f"{mo.SENATE}/BillTracking/Bills/BillList?billId=307&year=2026&handler=CommitteeMinutes": MINUTES.encode(),
                      REPORT_URL: REPORT}
        self.urls = []

    def get(self, url, ok404=False):
        self.urls.append(url)
        return Resp(self.pages[url]) if url in self.pages else None  # the 5-13 file does not exist


def test_build(tmp_path, capsys):
    f = FakeFetcher()
    by_bill = mo.build(records(tmp_path), f)
    assert "no PDF" not in capsys.readouterr().err  # the dead link was replaced by the dated file
    assert [(r["organization"], r["position"]) for r in by_bill["mo-2026-hb-1747"]] == [
        ("GATEWAY ROBOTICS COUNCIL", "neutral"), ("OZARK DATA GUILD", "support"), ("SHOW-ME WIDGET ASSOCIATION", "oppose")]
    sb = {r["organization"]: r for r in by_bill["mo-2026-sb-1324"]}
    # The dead link was retried with the House hearing dates; those forms (2026-05-12) are later than the Senate
    # hearing (2026-03-04), so they win for the same organization.
    assert sb["OZARK DATA GUILD"]["source_url"] == SB_DATED_URL and "Ozark Data Guild" not in sb
    assert sb["SHOW-ME WIDGET ASSOCIATION"]["date"] == "2026-03-30"  # the date printed on the form
    assert sb["Bluff City Coders"] == {"organization": "Bluff City Coders", "position": "oppose", "date": "2026-03-04",
                                       "lobbyist": None, "source_url": REPORT_URL}
    assert len(f.urls) == len(set(f.urls))


def test_a_tracked_bill_missing_from_a_list_stops_the_run(tmp_path):
    """On December 10, 2026 the Senate's bill list came back short and 22 positions left the data without an error."""
    f = FakeFetcher()
    f.pages[f"{mo.SENATE}/BillTracking/Bills/BillList?year=2026&session=R"] = BILL_LIST.replace("SB 1324", "SB 9").encode()
    with pytest.raises(mo.SourceError, match="Senate's 2026 bill list .* SB 1324"):
        mo.build(records(tmp_path), f)
    f = FakeFetcher()
    (tmp_path / "mo-2026-hb-99.json").write_text(json.dumps({"id": "mo-2026-hb-99", "identifier": "HB99", "session": "2026 Regular Session"}))
    with pytest.raises(mo.SourceError, match="export: HB99"):
        mo.build(tmp_path, f)
    (tmp_path / "mo-2026-hb-99.json").unlink()
    f = FakeFetcher()
    f.pages[REPORT_URL] = ERROR_PAGE
    with pytest.raises(mo.SourceError, match="no witness report for SB 1324"):
        mo.build(tmp_path, f)


def test_cache_keeps_a_cut_off_run(tmp_path, monkeypatch):
    path, bills = tmp_path / "raw" / "mo.json", tmp_path / "bills"
    bills.mkdir()
    records(bills)
    f = FakeFetcher()
    del f.pages[REPORT_URL]  # the run stops at the Senate, after the House PDFs
    with pytest.raises(mo.SourceError):
        mo.build(bills, f, mo.Cache(str(path)))
    assert FORM_URL in json.loads(path.read_text())["pdfs"]
    f = FakeFetcher()
    again = mo.build(bills, f, mo.Cache(str(path)))
    assert not any("/witnesses/" in u for u in f.urls) and again == mo.build(bills, FakeFetcher())
    # A saved PDF is read again while forms may still be added to it, and when the reader has changed.
    c = mo.Cache(str(path))
    c.pdfs[FORM_URL]["read"] = "2026-04-05"
    assert c.get(FORM_URL, "2026-03-30") is None and c.get(FORM_URL, "2026-02-01") and c.get(FORM_URL, None) is None
    monkeypatch.setattr(mo, "CACHE_FORMAT", mo.CACHE_FORMAT + 1)
    assert mo.Cache(str(path)).pdfs == {}


def test_main_refuses_to_lose_a_bill(tmp_path, monkeypatch, capsys):
    out = tmp_path / "mo.json"
    out.write_text(json.dumps({"by_bill": {"mo-2026-sb-1324": [{}], "mo-2020-hb-1": [{}]}}))
    monkeypatch.setattr(mo, "build", lambda *a: {"mo-2026-hb-1747": []})
    before = out.read_text()
    assert mo.main(["--bills", str(records(tmp_path)), "--out", str(out)]) == 1 and out.read_text() == before
    assert "mo-2026-sb-1324, which" in capsys.readouterr().err  # mo-2020-hb-1 is no longer tracked


def test_fetcher_obeys_robots_and_crawl_delay(monkeypatch):
    class Session:
        def get(self, url, **kw):
            if url.endswith("/robots.txt"):
                return Resp(b"User-agent: *\nDisallow: /secret/\nCrawl-delay: 20\n")
            return Resp(b"ok", 404 if "missing" in url else 200)

    waits = []
    monkeypatch.setattr(mo.time, "sleep", waits.append)
    f = mo.Fetcher(Session())
    assert f.get("https://example.org/a").text == "ok"
    assert f.hosts["example.org"][1] == 20
    assert f.get("https://example.org/missing", ok404=True) is None
    with pytest.raises(mo.SourceError):
        f.get("https://example.org/secret/x")
    with pytest.raises(mo.SourceError):
        f.get("https://example.org/missing")
    assert max(waits) > 19


def test_main_keeps_previous_output_on_failure(tmp_path, monkeypatch):
    out = tmp_path / "mo.json"
    out.write_text("previous")

    def boom(*a, **k):
        raise mo.SourceError("down")
    monkeypatch.setattr(mo, "build", boom)
    assert mo.main(["--bills", str(tmp_path), "--out", str(out)]) == 1
    assert out.read_text() == "previous"
