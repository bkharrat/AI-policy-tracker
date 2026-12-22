"""Offline checks of tracker.lobbying_ca against fixtures in the sources' exact layouts (fictional names).

tests/fixtures/ca_lobbying/ holds BILL_ANALYSIS_TBL.dat and BILL_TBL.dat as in the Legislature's pubinfo ZIPs, the
word/document.xml of each analysis (wrapped into a .docx here, as the ZIPs store them in BILL_ANALYSIS_TBL_<n>.lob),
and CVR_LOBBY_DISCLOSURE_CD.TSV and SMRY_CD.TSV as in Cal-Access's dbwebexport.zip. A fake web server serves the
ZIPs with range requests, like downloads.leginfo.legislature.ca.gov and campaignfinance.cdn.sos.ca.gov do."""
import io
import json
import zipfile
from email.utils import format_datetime
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

import tracker.lobbying_ca as ca

FIX = Path(__file__).parent / "fixtures" / "ca_lobbying"
PAGE = "https://leginfo.legislature.ca.gov/faces/billAnalysisClient.xhtml?bill_id={}"
REGULAR = "2025-2026 Regular Session"
TRACKED = {"ca-2025-ab-9001": ("AB9001", REGULAR), "ca-2025-sb-9002": ("SB9002", REGULAR),
           "ca-2025-sb-9003": ("SB9003", REGULAR), "ca-2025-ab-9004": ("AB9004", REGULAR),
           "ca-2025-ab-9005": ("AB9005", REGULAR), "ca-2027-sb-5": ("SB5", "2027-2028 Regular Session")}


# ---------------------------------------------------------------- fixture helpers

def docx(xml: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/'
                   'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def lob(name: str) -> bytes:
    return docx((FIX / name).read_bytes())


def lines_of(name: str) -> list[str]:
    return ca.document_lines(lob(name))


def pubinfo_zip(daily: bool = False, table: bytes | None = None) -> bytes:
    prefix = "daily_" if daily else ""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("BILL_ANALYSIS_TBL.dat", table if table is not None else (FIX / f"{prefix}BILL_ANALYSIS_TBL.dat").read_bytes())
        z.writestr("BILL_TBL.dat", (FIX / f"{prefix}BILL_TBL.dat").read_bytes())
        for path in sorted(FIX.glob(f"{prefix}BILL_ANALYSIS_TBL_*.xml")):
            z.writestr(path.stem.removeprefix(prefix) + ".lob", docx(path.read_bytes()))
        if not daily:
            z.writestr("BILL_ANALYSIS_TBL_10.lob", b"%PDF-1.4\n% an analysis that is not a Word file\n")
        z.writestr("LAW_SECTION_TBL.dat", b"")
    return buf.getvalue()


def calaccess_zip(cvr: bytes | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("CalAccess/DATA/CVR_LOBBY_DISCLOSURE_CD.TSV", cvr or (FIX / "CVR_LOBBY_DISCLOSURE_CD.TSV").read_bytes())
        z.writestr("CalAccess/DATA/SMRY_CD.TSV", (FIX / "SMRY_CD.TSV").read_bytes())
        z.writestr("CalAccess/DATA/LPAY_CD.TSV", b"FILING_ID\tAMEND_ID\r\n")
    return buf.getvalue()


def bills_dir(tmp_path: Path, records=TRACKED) -> Path:
    d = tmp_path / "bills"
    d.mkdir(parents=True)
    for rid, (ident, session) in records.items():
        (d / f"{rid}.json").write_text(json.dumps({"id": rid, "identifier": ident, "session": session,
                                                   "dates": {"introduced": "2025-02-20"}}))
    (d / "co-2025-sb-288.json").write_text(json.dumps({"id": "co-2025-sb-288", "identifier": "SB288",
                                                       "session": "2025 Regular Session"}))
    return d


class FakeResponse:
    def __init__(self, status, body=b"", headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    @property
    def content(self):
        return self.body

    def iter_content(self, size):
        for i in range(0, len(self.body), size):
            yield self.body[i:i + size]

    def close(self):
        pass


class FakeServer:
    """Serves {url: bytes} the way the two hosts do: HEAD with Content-Length and Last-Modified, GET with Range."""

    def __init__(self, files: dict, modified: dict | None = None, honour_range=True):
        self.files, self.modified, self.honour_range, self.requests = files, modified or {}, honour_range, []

    def session(self):
        server = self

        class Session:
            headers = {}

            def head(self, url, **kw):
                server.requests.append(("HEAD", url))
                if url not in server.files:
                    return FakeResponse(404)
                when = server.modified.get(url, datetime(2026, 12, 8, 5, 20, tzinfo=timezone.utc))
                return FakeResponse(200, headers={"Content-Length": str(len(server.files[url])),
                                                  "Last-Modified": format_datetime(when, usegmt=True)})

            def get(self, url, headers=None, **kw):
                server.requests.append(("GET", url, (headers or {}).get("Range")))
                if url not in server.files:
                    return FakeResponse(404)
                data = server.files[url]
                if not server.honour_range or not headers or "Range" not in headers:
                    return FakeResponse(200, data)
                start, end = headers["Range"].removeprefix("bytes=").split("-")
                return FakeResponse(206, data[int(start):int(end) + 1])
        return Session


def live_like(monkeypatch, **overrides) -> FakeServer:
    """A fake of today's sources: the Tuesday daily file holds the 2027-28 session, pubinfo_2025.zip the
    2025-26 session, and Cal-Access its export."""
    files = {ca.DAILY_ZIP.format(day="Tue"): pubinfo_zip(daily=True),
             ca.DAILY_ZIP.format(day="Mon"): pubinfo_zip(daily=True),
             ca.SESSION_ZIP.format(year=2025): pubinfo_zip(),
             ca.CALACCESS: calaccess_zip()}
    files.update(overrides)
    server = FakeServer({k: v for k, v in files.items() if v is not None},
                        {ca.DAILY_ZIP.format(day="Mon"): datetime(2026, 12, 7, 5, 20, tzinfo=timezone.utc)})
    monkeypatch.setattr(ca.requests, "Session", server.session())
    monkeypatch.setattr(ca, "MIN_INTERVAL", 0)
    return server


def row(org, position, date, bill_id, lobbyist=None):
    return {"organization": org, "position": position, "date": date, "lobbyist": lobbyist,
            "source_url": PAGE.format(bill_id)}


# SB 9002 has no rows: its newest lists, of the Senate floor, say "None received".
EXPECTED = {
    "ca-2025-ab-9001": [row("Coastal Families for Safe Tech", "support", "2025-09-02", "202520260AB9001"),
                        row("Golden Poppy Tech Council", "support", "2025-09-02", "202520260AB9001"),
                        row("Harbor Light Workers Union", "support", "2025-09-02", "202520260AB9001"),
                        row("Redwood Analytics Group", "support", "2025-09-02", "202520260AB9001"),
                        row("Sierra Data Brokers Association", "oppose", "2025-09-02", "202520260AB9001"),
                        row("Valley Retail Federation", "oppose", "2025-09-02", "202520260AB9001")],
    "ca-2025-ab-9004": [row("Harbor Light Workers Union", "support", "2026-04-18", "202520260AB9004"),
                        row("Redwood Analytics Group (RAG)", "amend", "2026-04-18", "202520260AB9004"),
                        row("Tidewater Credit Union League", "support", "2026-04-18", "202520260AB9004"),
                        row("Valley Retail Federation", "oppose", "2026-04-18", "202520260AB9004")],
    "ca-2025-sb-9003": [row("Cascade Insurance Group", "amend", "2025-07-14", "202520260SB9003"),
                        row("Golden Poppy Tech Council", "support", "2025-07-14", "202520260SB9003"),
                        row("Northbay Pediatric Society", "support", "2025-07-14", "202520260SB9003"),
                        row("Pacific Health Plans Association", "amend", "2025-07-14", "202520260SB9003"),
                        row("Sierra Data Brokers Association", "oppose", "2025-07-14", "202520260SB9003")],
    "ca-2027-sb-5": [row("Golden Poppy Tech Council", "support", "2027-03-10", "202720280SB5"),
                     row("The Pacific Tidewater Alliance", "support", "2027-03-10", "202720280SB5"),
                     row("Valley Retail Federation", "oppose", "2027-03-10", "202720280SB5")],
}
BASIS = ("Form 635 Summary of Payments, the filed total of lines A-D (payments to in-house employee lobbyists, "
         "payments to lobbying firms, activity expenses, other payments to influence) or the lines added up where that "
         "total was left at zero, over quarterly reports for January 2025 through September 2026, latest amendment of "
         "each; all issues")
SPENDING = {"Golden Poppy Tech Council": 155750.5, "Harbor Light Workers Union": 20000.0,
            "Sierra Data Brokers Association": 5234.56, "The Pacific Tidewater Alliance": 9000.0}


# ---------------------------------------------------------------- the fixture is in the real layouts

def test_fixture_has_the_real_layouts():
    for name in ("BILL_ANALYSIS_TBL.dat", "daily_BILL_ANALYSIS_TBL.dat"):
        raw = (FIX / name).read_bytes()
        assert b"\r" not in raw and raw.endswith(b"\n")
        for line in raw.decode("utf-8").splitlines():
            f = line.split("\t")
            assert len(f) == len(ca.ANALYSIS_COLUMNS) == 15
            assert f[1].startswith("`20") and f[10].endswith(".lob") and f[9] == "NULL"
    assert "`Pérez`".encode() in (FIX / "BILL_ANALYSIS_TBL.dat").read_bytes()  # UTF-8
    for name in ("CVR_LOBBY_DISCLOSURE_CD.TSV", "SMRY_CD.TSV"):
        raw = (FIX / name).read_bytes()
        assert raw.count(b"\r\n") == raw.count(b"\n")
    cvr = (FIX / "CVR_LOBBY_DISCLOSURE_CD.TSV").read_bytes().split(b"\r\n")
    assert cvr[0].decode().split("\t")[:16] == ["FILING_ID", "AMEND_ID", "REC_TYPE", "FORM_TYPE", "SENDER_ID", "FILER_ID",
                                                "ENTITY_CD", "FILER_NAML", "FILER_NAMF", "FILER_NAMT", "FILER_NAMS",
                                                "REPORT_NUM", "RPT_DATE", "FROM_DATE", "THRU_DATE", "CUM_BEG_DT"]
    assert len(cvr[0].split(b"\t")) == 52 and any(len(x.split(b"\t")) == 53 for x in cvr)  # a free-text tab
    smry = (FIX / "SMRY_CD.TSV").read_bytes().split(b"\r\n")[0].decode().split("\t")
    assert smry == ["FILING_ID", "AMEND_ID", "LINE_ITEM", "REC_TYPE", "FORM_TYPE", "AMOUNT_A", "AMOUNT_B", "AMOUNT_C",
                    "ELEC_DT"]


# ---------------------------------------------------------------- reading analyses

def test_docx_lines_reads_runs_breaks_and_tabs_but_not_tab_stops():
    lines = lines_of("BILL_ANALYSIS_TBL_3.xml")
    assert "SUPPORT:\t(Verified\t9/2/25)" in lines  # paragraph has tab stops; they add nothing
    i = lines.index("Golden Poppy Tech Council (source)")
    assert lines[i + 1:i + 4] == ["Harbor Light Workers Union", "Redwood Analytics Group", "Coastal Families for Safe Tech"]


def test_html_and_unknown_documents():
    html = b"<html><body><p>REGISTERED SUPPORT / OPPOSITION:</p><p>Support</p><p>Mesa &amp; Bay Council<br>Ridge Fund</p></body></html>"
    assert ca.parse_positions(ca.document_lines(html)) == [("Mesa & Bay Council", "support"), ("Ridge Fund", "support")]
    with pytest.raises(ValueError, match="not a Word or HTML"):
        ca.document_lines(b"%PDF-1.4")
    with pytest.raises(ValueError, match="unreadable Word file"):
        ca.document_lines(b"PK\x03\x04 broken")


@pytest.mark.parametrize("line,want", [
    ("Support", ("support", "")), ("SUPPORT:", ("support", "")), ("Opposition", ("oppose", "")),
    ("Oppose", ("oppose", "")), ("Opposed:", ("oppose", "")), ("REGISTERED SUPPORT:", ("support", "")),
    ("SUPPORT:\t(Verified\t9/9/2025)", ("support", "")), ("OPPOSITION: (Verified 9/9/25)", ("oppose", "")),
    ("SUPPORT:\t(6/18/2026)", ("support", "")), ("Oppose Unless Amended", ("amend", "")),
    ("Opposition (Unless Amended)", ("amend", "")), ("Support if amended (to prior version)", ("amend", "")),
    ("Support:\tCalifornia Nurses Group (sponsor)", ("support", "California Nurses Group (sponsor)")),
    ("Opposition: None received.", ("oppose", "None received.")), ("Neutral", ("neutral", "")),
    ("Concerns", (None, "")), ("Concern: Conflict with Assembly Bill 1898", (None, "Conflict with Assembly Bill 1898")),
    ("REGISTERED SUPPORT / OPPOSITION:", None), ("Supports a 2.3% COLA;", None), ("Support for the bill", None),
    ("ARGUMENTS IN SUPPORT: Anthropic writes", None), ("Opposition arguments", None),
])
def test_heading(line, want):
    assert ca.heading(line) == want


@pytest.mark.parametrize("item,want", [
    ("Golden Poppy Tech Council (sponsor)", ("Golden Poppy Tech Council", True, False)),
    ("Encode (Co-source)", ("Encode", True, False)), ("ACCE (co-sponsor)", ("ACCE", True, False)),
    ("Mesa Verde Defenders (Sponsor)", ("Mesa Verde Defenders", True, False)),
    ("California Federation of Labor Unions – Sponsor", ("California Federation of Labor Unions", True, False)),
    ("Los Angeles County Business Federation (BIZFED) (UNREG)", ("Los Angeles County Business Federation (BIZFED)", False, False)),
    ("Cascade Insurance Group (unless amended)", ("Cascade Insurance Group", False, True)),
    ("Southern Gas Company, unless amended", ("Southern Gas Company", False, True)),
    ("Chamber of Progress (prior version)", ("Chamber of Progress", False, False)),
    ("Association for Long Term Existence and Resilience (ALTER)", ("Association for Long Term Existence and Resilience (ALTER)", False, False)),
    ("Valley Police Chiefs Association.", ("Valley Police Chiefs Association", False, False)),
    ("Alchemy Scientific, INC.", ("Alchemy Scientific, INC.", False, False)),
    ("  Transparency Coalition.ai ", ("Transparency Coalition.ai", False, False)),
    ("• Bullet Point Org", ("Bullet Point Org", False, False)),
    ("Individual Rights Foundation", ("Individual Rights Foundation", False, False)),
    ("None received", None), ("None on file.", None), ("None known", None), ("None receive", None),
    ("None submitted", None), ("There is no opposition on file.", None), ("Several Individuals", None),
    ("142 individuals", None), ("An Individual", None), ("3 Individuals", None), ("Individuals - 12", None),
    ("Over 2,000 individuals", None), ("(sponsor)", None),
])
def test_clean_item(item, want):
    assert ca.clean_item(item) == want


@pytest.mark.parametrize("name,want", [
    ("BILL_ANALYSIS_TBL_1.xml", [  # Assembly committee; the stray "Support" before the banner is prose
        ("Golden Poppy Tech Council", "support"), ("Harbor Light Workers Union", "support"),
        ("Coastal Families for Safe Tech", "support"), ("The Pacific Tidewater Alliance", "support"),
        ("Sierra Data Brokers Association", "oppose"), ("Valley Retail Federation", "oppose"),
        ("Cascade Insurance Group", "amend"), ("Mariposa Civil Liberties Project", "amend")]),
    ("BILL_ANALYSIS_TBL_2.xml", [  # Senate committee
        ("Golden Poppy Tech Council", "support"), ("Harbor Light Workers Union", "support"),
        ("Redwood Analytics Group", "support"), ("Sierra Data Brokers Association", "oppose")]),
    ("BILL_ANALYSIS_TBL_3.xml", [  # Senate floor; the vote tally after the lists is not a name
        ("Golden Poppy Tech Council", "support"), ("Harbor Light Workers Union", "support"),
        ("Redwood Analytics Group", "support"), ("Coastal Families for Safe Tech", "support"),
        ("Sierra Data Brokers Association", "oppose"), ("Valley Retail Federation", "oppose")]),
    ("BILL_ANALYSIS_TBL_4.xml", []),  # Assembly floor: no lists
    ("BILL_ANALYSIS_TBL_5.xml", [  # Senate Public Safety: names on one line, split at semicolons
        ("Coastal Families for Safe Tech", "support"), ("Harbor Light Workers Union", "support"),
        ("Mesa Verde Public Defenders Association", "support"), ("Sierra County Sheriffs’ Association", "oppose"),
        ("Valley Police Chiefs Association", "oppose")]),
    ("BILL_ANALYSIS_TBL_6.xml", []),  # lists that say "None received"
    ("BILL_ANALYSIS_TBL_7.xml", [  # Senate Health: "Support:<tab>name", markers inline
        ("Northbay Pediatric Society", "support"), ("Golden Poppy Tech Council", "support"),
        ("Cascade Insurance Group", "amend"), ("Pacific Health Plans Association", "amend"),
        ("Sierra Data Brokers Association", "oppose")]),
    ("BILL_ANALYSIS_TBL_8.xml", []),  # Appropriations
    ("BILL_ANALYSIS_TBL_9.xml", [  # heading run into a name; "Concerns" has no position
        ("Harbor Light Workers Union", "support"), ("Tidewater Credit Union League", "support"),
        ("Redwood Analytics Group (RAG)", "amend"), ("Valley Retail Federation", "oppose")]),
    ("daily_BILL_ANALYSIS_TBL_1.xml", [
        ("Golden Poppy Tech Council", "support"), ("The Pacific Tidewater Alliance", "support"),
        ("Valley Retail Federation", "oppose")]),
])
def test_parse_positions(name, want):
    assert ca.parse_positions(lines_of(name)) == want


def test_an_organization_is_listed_once():
    lines = ["SUPPORT:", "Ridge Fund", "RIDGE FUND (sponsor)", "OPPOSITION:", "Ridge Fund", "-- END --"]
    assert ca.parse_positions(lines) == [("Ridge Fund", "support")]


def test_prose_ends_a_list():
    lines = ["Support", "Ridge Fund", "The committee may wish to consider whether the definition of a covered "
             "developer should exclude small firms that do not train their own models at all.", "Mesa Council"]
    assert ca.parse_positions(lines) == [("Ridge Fund", "support")]


# The lines below are copied from the analyses named, tabs included.
SB1217 = ["Source:\tCalifornia Survivor Coalition", "", "Prior Legislation:\tSB 926 (Wahab), Ch. 289, Stats. of 2024", "",
          "Support:\t3Strands Global Foundation; California District Attorneys Association; Multiple Individuals", "",
          "Opposition:\tNone known \t ", "", "PURPOSE", "The purpose of this bill is to establish a Nonconsensual Intimate "
          "Image Clearinghouse within the Department of Justice (DOJ)"]
SB1276 = ["SUPPORT:\t(Verified 8/25/26)", "Hydee Feldstein Soto, Los Angeles City Attorney (source)",
          "California Teachers Association", "Child Abuse Prevention Center and its Affiliates Safe Kids California, Prevent "
          "Child Abuse California and the California Family Resource Association", "City of Sunnyvale", "Strength United",
          "OPPOSITION:\t(Verified\t8/25/26)", "California Attorneys for Criminal Justice", "", "ASSEMBLY FLOOR:  78-0, 8/25/26"]


def test_a_section_title_after_none_is_not_an_organization():
    want = [("3Strands Global Foundation", "support"), ("California District Attorneys Association", "support")]
    assert ca.parse_positions(SB1217) == want
    # Either rule is enough: "None known" ends the list, and PURPOSE on its own line does.
    assert ca.parse_positions(["Opposition:", "None known", "Somebody Else"]) == []
    assert ca.parse_positions(["Support:", "Ridge Fund", "PURPOSE", "Mesa Council"]) == [("Ridge Fund", "support")]
    assert ca.parse_positions(["Support:", "Purpose", "Ridge Fund"])[0] == ("Purpose", "support")


def test_a_long_name_does_not_end_the_list():
    assert ca.parse_positions(SB1276) == [
        ("California Teachers Association", "support"), ("Child Abuse Prevention Center and its Affiliates", "support"),
        ("City of Sunnyvale", "support"), ("Strength United", "support"),
        ("California Attorneys for Criminal Justice", "oppose")]


@pytest.mark.parametrize("line,want", [
    ("San Diego; County of", ["County of San Diego"]), ("Brea; City of", ["City of Brea"]),
    ("West Hollywood, City of", ["City of West Hollywood"]), ("Children's Partnership, the", ["The Children's Partnership"]),
    ("Ridge Fund; Oakland; City of; Mesa Council", ["Ridge Fund", "City of Oakland", "Mesa Council"]),
    ("City of McFarland; County of Tulare", ["City of McFarland", "County of Tulare"]),
])
def test_names_turned_around_are_one_organization(line, want):
    assert ca.parse_positions(["Support", line]) == [(n, "support") for n in want]


@pytest.mark.parametrize("printed,want", [
    ("Asian Pacific Islander American Public Affairs Association (", "Asian Pacific Islander American Public Affairs Association"),
    ("California Chamber of Commerce Local Health Plans of California ", "California Chamber of Commerce"),
    ("California Association of Sheet Metal & Air Conditioning Contractors National",
     "California Association of Sheet Metal & Air Conditioning Contractors National Association"),
    ("Kohn Law Office of California ", "Kohn Law Group of California"),
    ("Associaiton of California School Administrators", "Association of California School Administrators"),
    ("SEIU Califonia", "SEIU California"),
])
def test_misprinted_names_are_corrected(printed, want):
    assert ca.parse_positions(["OPPOSITION:\t(Verified\t9/5/25)", printed]) == [(want, "oppose")]


@pytest.mark.parametrize("name,person", [
    ("Attorney General Rob Bonta", True), ("Lieutenant Governor Eleni Kounalakis", True),
    ("David Chiu, San Francisco City Attorney", True), ("Los Angeles City Attorney Hydee Feldstein Soto", True),
    ("California State Treasurer, Fiona Ma", True), ("California State Treasurer", False),
    ("Riverside County District Attorney", False), ("Merced County District Attorney Office", False),
    ("San Francisco City Attorney's Office", False), ("Association of Orange County Deputy Sheriff's", False),
    ("Sheriff's Employee Benefits Association", False), ("Asian Americans Advancing Justice Southern California", False),
])
def test_officeholders_are_not_organizations(name, person):
    assert ca.is_officeholder(name) is person
    assert ca.parse_positions(["Support", name, "Ridge Fund"])[-1:] == [("Ridge Fund", "support")]
    assert len(ca.parse_positions(["Support", name, "Ridge Fund"])) == (1 if person else 2)


def test_parse_lists_reports_dates_conditions_and_empty_lists():
    got = ca.parse_lists(["SUPPORT:\t(Verified\t9/9/2025)", "Encode (co-source)", "OPPOSITION:\t(Verified\t9/9/25)", "Chamber of Progress"])
    assert got == {"rows": [["Encode", "support", None], ["Chamber of Progress", "oppose", None]], "read": True,
                   "verified": "2025-09-09", "void": False}
    got = ca.parse_lists(["REGISTERED SUPPORT / OPPOSITION:", "Support if Amended", "Parent Collective", "Oppose Unless Amended", "TechNet",
                          "Oppose", "America's Physician Groups (unless amended) "])
    assert got["rows"] == [["Parent Collective", "amend", "if amended"], ["TechNet", "amend", "unless amended"],
                           ["America's Physician Groups", "amend", "unless amended"]] and got["verified"] is None
    empty = ["SUPPORT:\t(Verified\t6/17/26)", "None received", "", "OPPOSITION:\t(Verified\t6/17/26)", "None received", ""]
    assert ca.parse_lists(empty) == {"rows": [], "read": True, "verified": "2026-06-17", "void": False}
    assert not ca.parse_lists(["Support:", "", "Opposed:", "", "-- END --"])["read"]  # headings with nothing under them
    assert not ca.parse_lists(["Arguments in Support", "The author writes."])["read"]


@pytest.mark.parametrize("sentence,void", [
    ("Because the bill will be amended in its entirety, registered support and opposition are no longer applicable. The prior "
     "version of the bill was heard by the Labor and Employment Committee, where it passed 5-0.", True),  # AB 2653
    ("Their opposition arguments, which may no longer apply to the current version of the bill, included: ", False),  # AB 1331
    ("In opposition to the prior version of the bill, California Civil Liberties Advocacy argues:", False),  # AB 392
])
def test_an_analysis_can_say_its_lists_no_longer_apply(sentence, void):
    assert ca.parse_lists([sentence, "REGISTERED SUPPORT / OPPOSITION:", "Support", "Ridge Fund"])["void"] is void


# ---------------------------------------------------------------- matching bills

@pytest.mark.parametrize("session,introduced,want", [
    ("2025-2026 Regular Session", None, "202520260"), ("2027-2028 Regular Session", "2026-12-07", "202720280"),
    ("2025-2026 First Extraordinary Session", None, "202520261"), ("2023-2024 2nd Extraordinary Session", None, "202320242"),
    ("", "2026-02-01", "202520260"), ("", "2026-12-07", "202720280"), ("", "2025-01-08", "202520260"),
    ("2025-2026 Extraordinary Session", None, None), ("Weird", None, None), ("", None, None),
])
def test_session_key(session, introduced, want):
    assert ca.session_key(session, introduced) == want


def test_bill_key():
    assert ca.bill_key("202520260SB53") == ("202520260", "SB", 53)
    assert ca.bill_key("202720280ACA1") == ("202720280", "ACA", 1)
    assert ca.bill_key("202520261AB0007") == ("202520261", "AB", 7)
    assert ca.bill_key("SB53") is None and ca.bill_key("") is None


def test_tracked(tmp_path):
    records = dict(TRACKED, **{"ca-2025-sb-9003-dup": ("SB 9003", REGULAR), "ca-2025-x-1": ("", REGULAR),
                               "ca-2025sx1-ab-1": ("AB1", "2025-2026 First Extraordinary Session")})
    got = ca.tracked(bills_dir(tmp_path, records))
    assert got == {("202520260", "AB", 9001): "ca-2025-ab-9001", ("202520260", "SB", 9002): "ca-2025-sb-9002",
                   ("202520260", "AB", 9004): "ca-2025-ab-9004", ("202520260", "AB", 9005): "ca-2025-ab-9005",
                   ("202720280", "SB", 5): "ca-2027-sb-5", ("202520261", "AB", 1): "ca-2025sx1-ab-1"}  # SB 9003 twice: dropped


# ---------------------------------------------------------------- the analysis table and choosing analyses

def test_read_analysis_table():
    rows = ca.read_analysis_table((FIX / "BILL_ANALYSIS_TBL.dat").read_bytes())
    assert len(rows) == 12
    assert rows[0] == {"ANALYSIS_ID": "390001", "BILL_ID": "202520260AB9001", "HOUSE": "A", "ANALYSIS_TYPE": "ABPCA",
                       "COMMITTEE_CODE": "CX32", "COMMITTEE_NAME": "Assembly Privacy and Consumer Protection",
                       "AMENDMENT_AUTHOR": "Okonkwo", "ANALYSIS_DATE": "2025-04-19 01:30:48",
                       "AMENDMENT_DATE": "2025-04-10 00:00:00", "PAGE_NUM": None, "SOURCE_DOC": "BILL_ANALYSIS_TBL_1.lob",
                       "RELEASED_FLOOR": "Y", "ACTIVE_FLG": "Y", "TRANS_UID": "holtkami",
                       "TRANS_UPDATE": "2025-04-19 01:30:48"}
    assert rows[-1]["AMENDMENT_AUTHOR"] is None and rows[8]["AMENDMENT_AUTHOR"] == "Pérez"


def test_changed_analysis_table_is_an_error():
    raw = (FIX / "BILL_ANALYSIS_TBL.dat").read_bytes()
    with pytest.raises(ca.SourceError, match="layout may have changed"):
        ca.read_analysis_table(b"\n".join(line.rsplit(b"\t", 1)[0] for line in raw.split(b"\n") * 2))
    with pytest.raises(ca.SourceError, match="layout may have changed"):
        ca.read_analysis_table(b"<html><body>Maintenance</body></html>\n" * 11)
    assert len(ca.read_analysis_table(raw + b"one ragged row\n")) == 12  # a stray bad row is skipped


def test_pick_positions_uses_each_bills_newest_lists(tmp_path):
    rows = ca.read_analysis_table((FIX / "BILL_ANALYSIS_TBL.dat").read_bytes())
    docs = {f"BILL_ANALYSIS_TBL_{n}.lob": lob(f"BILL_ANALYSIS_TBL_{n}.xml") for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12)}
    docs["BILL_ANALYSIS_TBL_10.lob"] = b"%PDF-1.4"
    read = []

    def read_doc(r):
        read.append(r["SOURCE_DOC"])
        return docs[r["SOURCE_DOC"]]
    cache, tracked = {}, ca.tracked(bills_dir(tmp_path))
    by_bill, stats = ca.pick_positions(rows, tracked, read_doc, cache)
    # Each bill takes its rows from its newest lists. Older analyses are read for the date and for conditions, except
    # where the newest lists say "None received" (SB 9002, analysis 6). The special-session and untracked analyses
    # are never read.
    assert by_bill == {k: v for k, v in EXPECTED.items() if k != "ca-2027-sb-5"}
    assert read[:4] == [f"BILL_ANALYSIS_TBL_{n}.lob" for n in (4, 3, 2, 1)] and "BILL_ANALYSIS_TBL_5.lob" not in read
    assert len(read) == len(set(read)) == 9
    assert stats == {"analyses": 10, "read": 9, "unreadable": 1, "cached": 0, "bills_with_analyses": 4}
    # A second night reads nothing it has already parsed.
    read.clear()
    again, stats2 = ca.pick_positions(rows, tracked, read_doc, cache)
    assert again == by_bill and read == ["BILL_ANALYSIS_TBL_10.lob"] and stats2["cached"] == 8


# One bill's analyses, written as (house, committee, analysis date, lines), through pick_positions.
FLOOR, PRIVACY = ("S", "Sen. Floor Analyses"), ("A", "Assembly Privacy and Consumer Protection")


def from_lines(lines: list[str]) -> bytes:
    text = "".join("<w:p><w:r><w:t xml:space='preserve'>" + x.replace("&", "&amp;").replace("\t", "</w:t><w:tab/><w:t xml:space='preserve'>")
                   + "</w:t></w:r></w:p>" for x in lines)
    return docx(('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + text
                 + "</w:body></w:document>").encode())


def pick(*analyses, bill_id="202520260AB9001"):
    rows = [{"ANALYSIS_ID": str(i), "BILL_ID": bill_id, "HOUSE": house, "COMMITTEE_NAME": committee, "ACTIVE_FLG": "Y",
             "ANALYSIS_DATE": day + " 00:00:00", "TRANS_UPDATE": day + " 10:00:00", "SOURCE_DOC": str(i)}
            for i, ((house, committee), day, _) in enumerate(analyses)]
    docs = {str(i): from_lines(lines) for i, (_, _, lines) in enumerate(analyses)}
    by_bill, _ = ca.pick_positions(rows, {ca.bill_key(bill_id): "b"}, lambda r: docs[r["SOURCE_DOC"]])
    return {r["organization"]: {k: r[k] for k in ("position", "date", "condition", "earlier") if k in r} for r in by_bill.get("b", [])}


def floor(checked: str, support=(), oppose=()) -> list[str]:
    return [f"SUPPORT:\t(Verified\t{checked})", *(support or ["None received"]), "",
            f"OPPOSITION:\t(Verified\t{checked})", *(oppose or ["None received"]), "", "-- END --"]


def test_a_row_is_dated_when_the_list_was_checked_not_when_it_was_republished():
    # SB 53: signed September 29, 2025; its floor analysis was published again on July 21, 2026.
    assert pick((FLOOR, "2026-07-21", floor("9/9/2025", ["Encode"]))) == {"Encode": {"position": "support", "date": "2025-09-09"}}
    assert pick((FLOOR, "2026-07-21", floor("9/9/2026", ["Encode"])))["Encode"]["date"] == "2026-07-21"  # misprinted year
    assert pick((PRIVACY, "2026-04-18", ["Support", "Encode"]))["Encode"]["date"] == "2026-04-18"


def test_an_unchanged_list_keeps_its_first_date():
    # AB 1331: the same names in the floor analyses of September 8, 2025 and August 24 and 28, 2026.
    first = (FLOOR, "2025-09-08", floor("9/4/25", ["AFSCME California"], ["Airlines for America"]))
    again = (FLOOR, "2026-08-28", floor("8/27/26", ["Afscme California"], ["Airlines for America"]))
    assert {x["date"] for x in pick(again, first).values()} == {"2025-09-04"}
    # A name added, or on the other side, makes it a new list; an analysis without lists in between does not.
    longer = (FLOOR, "2026-08-28", floor("8/27/26", ["AFSCME California", "Encode"], ["Airlines for America"]))
    assert {x["date"] for x in pick(longer, first).values()} == {"2026-08-27"}
    between = (("S", "Senate Appropriations"), "2026-08-01", ["Staff notes that the bill has costs."])
    assert {x["date"] for x in pick(again, between, first).values()} == {"2025-09-04"}


def test_the_newest_list_is_the_one_checked_last():
    # SB 53 again: the Assembly committee's list of September 10, 2025 is newer than the republished floor list.
    got = pick((FLOOR, "2026-07-21", floor("9/9/2025", ["Encode"], ["Technet"])),
               (PRIVACY, "2025-09-10", ["REGISTERED SUPPORT / OPPOSITION:", "Support", "Encode", "Elicit", "Oppose Unless Amended", "Technet"]))
    assert got == {"Encode": {"position": "support", "date": "2025-09-10"}, "Elicit": {"position": "support", "date": "2025-09-10"},
                   "Technet": {"position": "amend", "date": "2025-09-10"}}


def test_newer_lists_that_name_nobody_leave_no_rows():
    old = (PRIVACY, "2026-04-04", ["Support", "California Civil Liberties Advocacy", "Opposition", "None on file."])
    assert pick(old) != {}
    assert pick((FLOOR, "2026-06-18", floor("6/17/26")), old) == {}  # AB 1651
    # A heading with nothing under it is not a statement that nobody has a position.
    assert pick((FLOOR, "2026-06-18", ["Support:", "", "Opposed:", "", "-- END --"]), old) != {}


def test_lists_declared_void_leave_no_rows():
    old = (("A", "Assembly Labor and Employment"), "2026-04-06", ["Support", "TechEquity Action"])
    void = (PRIVACY, "2026-04-19", ["Because the bill will be amended in its entirety, registered support and opposition are no "
                                    "longer applicable.", "REGISTERED SUPPORT / OPPOSITION:", "Support", "TechEquity Action"])
    assert pick(void, old) == {} and pick(old) != {}
    # Lists made after that one count again.
    assert list(pick((FLOOR, "2026-06-18", floor("6/17/26", ["Encode"])), void, old)) == ["Encode"]


def test_condition_from_the_last_analysis_that_lists_it_apart():
    # SB 1119, September 22, August 13 and June 13, 2026.
    new = (FLOOR, "2026-09-22", floor("8/31/26", ["Children Now"], ["American Innovators Network", "Parent Collective", "Technet"]))
    august = (PRIVACY, "2026-08-13", ["REGISTERED SUPPORT / OPPOSITION:", "Support", "Children Now", "Opposition", "American Innovators Network",
                                      "Oppose Unless Amended", "TechNet"])
    june = (("A", "Assembly Judiciary"), "2026-06-13", ["REGISTERED SUPPORT / OPPOSITION:", "Support if Amended", "Parent Collective", "Children Now",
                                                       "Oppose Unless Amended", "American Innovators Network (AIN)", "Technet"])
    may = (FLOOR, "2026-05-14", floor("5/14/26", [], ["Technet"]))
    day = "2026-08-31"
    assert pick(new, august, june, may) == {
        "American Innovators Network": {"position": "oppose", "date": day},  # plain opposition in August
        "Children Now": {"position": "support", "date": day},
        "Parent Collective": {"position": "oppose", "date": day, "condition": {"text": "had supported it if amended", "as_of": "2026-06-13"}},
        "Technet": {"position": "oppose", "date": day, "condition": {"text": "unless amended", "as_of": "2026-08-13"}}}
    # An undivided list says nothing about conditions, and an opponent whose amendment was made is a supporter.
    assert "condition" not in pick(new, may)["Technet"]
    won = (FLOOR, "2026-09-22", floor("8/31/26", ["Technet"]))
    assert pick(won, august)["Technet"] == {"position": "support", "date": day}
    # Senate committees mark the names themselves (AB 512, Senate Health, July 7, 2025).
    health = (("S", "Senate Health"), "2026-07-07", ["Oppose:\tTechnet (unless amended)"])
    assert pick(new, health)["Technet"]["condition"] == {"text": "unless amended", "as_of": "2026-07-07"}


def test_condition_given_only_in_the_text():
    # SB 1119, August 13, 2026: under plain Opposition, with the condition in the text.
    said = ("American Innovators Network, which represents startups and developers, has an oppose-unless-amended position. They "
            "argue that annual risk assessments and independent audit requirements impose disproportionate costs on startups.")
    new = (FLOOR, "2026-09-22", floor("8/31/26", [], ["American Innovators Network"]))
    lists = ["REGISTERED SUPPORT / OPPOSITION:", "Support", "Children Now", "Opposition", "American Innovators Network"]
    want = {"text": "unless amended", "as_of": "2026-08-13"}
    assert pick(new, (PRIVACY, "2026-08-13", [said] + lists), bill_id="202520260SB1119")["American Innovators Network"]["condition"] == want
    assert "condition" not in pick(new, (PRIVACY, "2026-08-13", lists), bill_id="202520260SB1119")["American Innovators Network"]
    # SB 1142, April 3, 2026: a Senate committee with undivided lists.
    said = "The Motion Picture Association writes in an oppose-unless-amended position. They argue for a definition of “generative AI tool”"
    senate = ("S", "Senate Privacy, Digital Technologies, and Consumer Protection")
    got = pick((("S", "Senate Judiciary"), "2026-04-18", ["SUPPORT", "None received", "OPPOSITION", "Motion Picture Association", "TechNet"]),
               (senate, "2026-04-03", [said, "SUPPORT", "None received", "OPPOSITION", "Motion Picture Association", "TechNet", "Internet Works"]),
               bill_id="202520260SB1142")
    assert got["Motion Picture Association"]["condition"] == {"text": "unless amended", "as_of": "2026-04-03"}
    assert "condition" not in got["TechNet"]


@pytest.mark.parametrize("then,now", [
    ("National Motorists Assoc", "National Motorists Association"),  # AB 289
    ("American Telemedicine Association (unless amended)", "American Telemedicine Association, Ata Action"),  # AB 1979
])
def test_condition_is_found_under_another_form_of_the_name(then, now):
    got = pick((FLOOR, "2025-09-08", floor("9/4/25", [], [now])), (PRIVACY, "2025-04-30", ["Oppose Unless Amended", then]))
    assert got[now]["condition"] == {"text": "unless amended", "as_of": "2025-04-30"}


def test_a_condition_that_was_met_is_not_shown():
    # SB 813: Encode's "support if amended" of June 30, 2026 asked for appointments the text of July 2 has.
    new = (FLOOR, "2026-09-22", floor("8/30/26", ["Encode"], ["Business Software Alliance"]))
    june = (PRIVACY, "2026-06-30", ["Support If Amended", "Encode Ai Corporation", "Oppose Unless Amended", "Business Software Alliance"])
    got = pick(new, june, bill_id="202520260SB813")
    assert "condition" not in got["Encode"] and got["Business Software Alliance"]["condition"]["text"] == "unless amended"
    assert pick(new, june)["Encode"]["condition"] == {"text": "if amended", "as_of": "2026-06-30"}  # any other bill


def test_amend_rows_keep_the_side_they_came_from():
    # SB 295: RealPage opposed in Assembly Judiciary on June 27, 2025 and "unless amended" on July 14.
    june = (("A", "Assembly Judiciary"), "2025-06-27", ["Support", "Consumer Watchdog", "Opposition", "Realpage, INC."])
    july = (PRIVACY, "2025-07-14", ["Support", "Consumer Watchdog", "Oppose Unless Amended", "Realpage, INC.", "Insurance Services Office, INC."])
    got = pick(july, june)
    assert got["Realpage, INC."] == {"position": "amend", "date": "2025-07-14", "earlier": {"position": "oppose", "until": "2025-06-27"}}
    assert got["Insurance Services Office, INC."] == {"position": "amend", "date": "2025-07-14"}


def test_positions_stated_only_in_the_text(capsys):
    lists = ["REGISTERED SUPPORT / OPPOSITION:", "Support", "Didi Hirsch Mental Health Services (Sponsor)", "Opposition", "None on file"]
    said = ["OPPOSE UNLESS AMENDED. California Broadband & Video Association (CalBroadband) opposes this bill unless amended stating "
            "the current language risks capturing a broad range of lower-risk technologies"]
    health = ("A", "Assembly Health")
    got = pick((health, "2026-04-18", said + lists), bill_id="202520260AB1988")
    assert got["California Broadband & Video Association"] == {"position": "amend", "date": "2026-04-18"} and len(got) == 2
    assert capsys.readouterr().err == ""
    # A newer analysis without the sentence: not used, and the log says so. Other bills are unaffected.
    assert len(pick((health, "2026-04-18", lists), bill_id="202520260AB1988")) == 1
    assert "FROM_TEXT" in capsys.readouterr().err
    assert len(pick((health, "2026-04-18", said + lists))) == 1
    # A listed opponent whose condition is in the text changes to "amend" (AB 723).
    text = ["ARGUMENTS IN OPPOSITION:\tThe California Association of Realtors opposed this bill unless amended, writing, “The bill’s"]
    assert pick((FLOOR, "2025-09-08", floor("9/4/25", [], ["California Association of Realtors"]) + text), bill_id="202520260AB723") == {
        "California Association of Realtors": {"position": "amend", "date": "2025-09-04"}}


def test_every_curated_entry_has_its_source():
    for bill_id, items in ca.FROM_TEXT.items():
        assert ca.bill_key(bill_id)
        for e in items:
            assert e["read"].isdigit() and e["position"] in ("support", "oppose", "amend") and len(e["quote"].split()) <= 30
    for bill_id, items in ca.TEXT_CONDITIONS.items():
        assert ca.bill_key(bill_id)
        assert all(e["read"].isdigit() and e["condition"] in ("unless amended", "if amended") for e in items)


def test_cache_of_older_reading_rules_is_not_used(tmp_path, monkeypatch):
    path = tmp_path / "raw" / "ca.json"
    monkeypatch.setenv("CA_ANALYSIS_CACHE", str(path))
    ca._save_cache({"400001|2026-04-04 16:06:00": [["Old Name", "support"]], f"{ca._READER}|1|x": {"rows": []}})
    assert ca._load_cache() == {f"{ca._READER}|1|x": {"rows": []}}


def test_a_stopped_run_keeps_what_it_read(tmp_path, monkeypatch):
    monkeypatch.setenv("CA_ANALYSIS_CACHE", str(tmp_path / "ca.json"))
    live_like(monkeypatch)
    real, reads = ca.RemoteZip.read, []

    def read(self, name):
        if name.endswith(".lob"):
            reads.append(name)
            if len(reads) == 4:
                raise ca.SourceError("cut off")
        return real(self, name)
    monkeypatch.setattr(ca.RemoteZip, "read", read)
    with pytest.raises(ca.SourceError, match="cut off"):
        ca.collect_positions(ca.tracked(bills_dir(tmp_path)), ca.Fetcher())
    assert len(ca._load_cache()) == 3


def test_tidy_names():
    def r(n):
        return {"organization": n, "position": "support", "date": "2025-01-01", "lobbyist": None, "source_url": "u"}
    names = ["California Public Defenders Association (CPDA)", "California Public Defenders Association",
             "Merek Chang (hacienda LA Puente Unified)", "Jeff Share (UCLA)", "Art Directors Guild (ADG IATSE Local 800)",
             "California Environmental Voters (formerly Clcv)", "Oakland Privacy (OP)", "Lone Org (LO)"]
    got = [x["organization"] for x in ca.tidy_names([r(n) for n in names])]
    assert got == ["California Public Defenders Association (CPDA)", "Art Directors Guild (ADG IATSE Local 800)",
                   "California Environmental Voters (formerly Clcv)", "Oakland Privacy (OP)", "Lone Org (LO)"]


def test_pick_positions_ignores_inactive_rows(tmp_path):
    rows = ca.read_analysis_table((FIX / "BILL_ANALYSIS_TBL.dat").read_bytes())
    for r in rows:
        if r["SOURCE_DOC"] == "BILL_ANALYSIS_TBL_3.lob":
            r["ACTIVE_FLG"] = "N"
    def read_doc(r):
        return b"%PDF-1.4" if r["SOURCE_DOC"] == "BILL_ANALYSIS_TBL_10.lob" else lob(r["SOURCE_DOC"].replace(".lob", ".xml"))
    by_bill, _ = ca.pick_positions(rows, ca.tracked(bills_dir(tmp_path)), read_doc)
    assert {x["date"] for x in by_bill["ca-2025-ab-9001"]} == {"2025-06-20"}  # the inactive analysis is skipped


def test_pick_positions_errors_when_nothing_parses(tmp_path):
    rows = [dict(r, ANALYSIS_ID=str(i), BILL_ID="202520260AB9001")
            for i, r in enumerate(ca.read_analysis_table((FIX / "BILL_ANALYSIS_TBL.dat").read_bytes()) * 2)]
    bills = ca.tracked(bills_dir(tmp_path))
    with pytest.raises(ca.SourceError, match="no support or opposition list"):
        ca.pick_positions(rows, bills, lambda r: lob("BILL_ANALYSIS_TBL_4.xml"))
    with pytest.raises(ca.SourceError, match="could not be read"):
        ca.pick_positions(rows, bills, lambda r: b"%PDF-1.4")


# ---------------------------------------------------------------- spending

def cvr_lines():
    return (FIX / "CVR_LOBBY_DISCLOSURE_CD.TSV").read_bytes().split(b"\r\n")


def smry_lines():
    return (FIX / "SMRY_CD.TSV").read_bytes().split(b"\r\n")


def test_read_reports_keeps_latest_amendments_of_2025_26_form_635s():
    reports = ca.read_reports(cvr_lines())
    assert sorted(reports) == ["3900001", "3900002", "3900003", "3900004", "3900005", "3900006", "3900007", "3900101",
                               "3900102", "3900201", "3900202", "3900301", "3900302", "3900501"]
    assert reports["3900002"]["amend"] == 1 and reports["3900002"]["quarter"] == (2025, 2)
    assert reports["3900301"]["name"] == "Sierra Data Brokers Association"  # the row with a tab in LBY_ACTVTY
    assert reports["3900302"]["quarter"] == (2025, 4)  # mistyped FROM_DATE; THRU_DATE decides
    assert reports["3900201"]["filer"] == "1500003" and str(reports["3900201"]["filed"]) == "2026-04-20"


def test_one_report_per_filer_and_quarter():
    kept = ca.one_per_quarter(ca.read_reports(cvr_lines()))
    assert "3900202" in kept and "3900201" not in kept  # the later of two 2026 Q1 reports
    assert len(kept) == 13


def test_read_payments_prefers_the_filed_total():
    # Public Risk Innovation, 2026 Q3 (filing 3216549): line B includes the 204,920 of line D. NetChoice, 2025 Q1
    # (3039369): no total filed. Los Angeles Unified, 2026 Q3 (3220439): a line is missing from the report.
    def line(fid, item, amount):
        return "\t".join([fid, "0", item, "SMRY", "F635", str(amount), "", "", ""]).encode()
    lines = [smry_lines()[0], line("1", "B", 236747), line("1", "D", 204920), line("1", "ABCD", 236747),
             line("2", "B", 30000), line("2", "ABCD", 0), line("3", "A", 53416.5), line("3", "D", 12477.06), line("3", "ABCD", 110893.56),
             line("3", "E", 500)]
    assert ca.read_payments(lines, {f: {"amend": 0} for f in "123"}) == {"1": 236747, "2": 30000, "3": 110893.56}


def test_read_payments_adds_lines_a_to_d_without_one():
    kept = ca.one_per_quarter(ca.read_reports(cvr_lines()))
    pay = ca.read_payments(smry_lines(), kept)
    assert pay["3900002"] == 36000  # amendment 1, not 0
    assert pay["3900101"] == 17000  # filed ABCD is 0; A+B; E (PUC) left out
    assert pay["3900004"] == 0 and "3900201" not in pay
    assert ca.last_quarter(kept) == (2026, 3)


@pytest.mark.parametrize("a,b", [
    ("PACIFIC TIDEWATER ALLIANCE; THE", "The Pacific Tidewater Alliance"), ("Anthropic, PBC", "Anthropic Pbc"),
    ("COMPUTER & COMMUNICATIONS INDUSTRY ASSOCIATION", "Computer and Communications Industry Association"),
    ("CHILDREN¿S ADVOCACY INSTITUTE", "Children’s Advocacy Institute"), ("TechNet", "TECHNET"),
])
def test_norm_name(a, b):
    assert ca.norm_name(a) == ca.norm_name(b)


def test_norm_name_is_not_fuzzy():
    assert ca.norm_name("TechNet - Technology Network") != ca.norm_name("TechNet")
    assert ca.norm_name("Golden Poppy Tech Council Inc.") != ca.norm_name("Golden Poppy Tech Council")


def test_spending_matches_by_bill_names_only():
    kept = ca.one_per_quarter(ca.read_reports(cvr_lines()))
    totals = ca.employer_totals(kept, ca.read_payments(smry_lines(), kept))
    assert totals["harbor light workers union"] == 20000  # two filer ids, one name
    assert totals["unrelated widget makers"] == 777 and "cascade insurance group" not in totals  # only 2024
    spending = ca.match_spending(EXPECTED, totals, ca.spending_basis(ca.last_quarter(kept)))
    assert spending == {k: {"amount": v, "period": "2025-2026", "basis": BASIS} for k, v in SPENDING.items()}


def test_a_filer_filed_under_its_first_letter_matches():
    reports = {"1": {"filer": "E1", "name": "WEST HOLLYWOOD, CITY OF", "quarter": (2025, 1), "filed": 1}}
    totals = ca.employer_totals(reports, {"1": 5000.0})
    assert ca.match_spending({"b": [row("City of West Hollywood", "support", "2026-07-20", "x")]}, totals, "")[
        "City of West Hollywood"]["amount"] == 5000


def test_changed_calaccess_layout_is_an_error():
    lines = cvr_lines()
    with pytest.raises(ca.SourceError, match="FILER_NAML"):
        ca.read_reports([lines[0].replace(b"FILER_NAML", b"FILER_NAME_L")] + lines[1:])
    with pytest.raises(ca.SourceError, match="no Form 635"):
        ca.read_reports([lines[0]] + [x.replace(b"F635", b"F636") for x in lines[1:]])
    with pytest.raises(ca.SourceError, match="AMOUNT_A"):
        ca.read_payments([smry_lines()[0].replace(b"AMOUNT_A", b"AMOUNT")], {})


# ---------------------------------------------------------------- remote ZIPs

def test_remote_zip_reads_members_with_range_requests(monkeypatch):
    data = calaccess_zip()
    server = FakeServer({"https://example.test/x.zip": data})
    monkeypatch.setattr(ca.requests, "Session", server.session())
    monkeypatch.setattr(ca, "MIN_INTERVAL", 0)
    z = ca.RemoteZip("https://example.test/x.zip", ca.Fetcher())
    assert ca.CVR_MEMBER in z and "nope" not in z
    assert list(z.lines(ca.CVR_MEMBER)) == [x for x in cvr_lines() if x] and z.read(ca.SMRY_MEMBER) == (FIX / "SMRY_CD.TSV").read_bytes()
    assert all(r[0] == "HEAD" or r[2] for r in server.requests)  # every GET was a range request
    assert sum(r[0] == "GET" for r in server.requests) <= 6


def test_remote_zip_refuses_a_server_that_ignores_ranges(monkeypatch):
    server = FakeServer({"https://example.test/x.zip": calaccess_zip()}, honour_range=False)
    monkeypatch.setattr(ca.requests, "Session", server.session())
    with pytest.raises(ca.SourceError, match="HTTP 200 to a range request"):
        ca.RemoteZip("https://example.test/x.zip", ca.Fetcher())


def test_remote_zip_checks_crc(monkeypatch):
    data = bytearray(calaccess_zip())
    info = zipfile.ZipFile(io.BytesIO(bytes(data))).getinfo(ca.SMRY_MEMBER)
    start = info.header_offset + 30 + len(info.filename) + len(info.extra)
    data[start + 40] ^= 0xFF  # corrupt the compressed data
    server = FakeServer({"https://example.test/x.zip": bytes(data)})
    monkeypatch.setattr(ca.requests, "Session", server.session())
    monkeypatch.setattr(ca, "MIN_INTERVAL", 0)
    z = ca.RemoteZip("https://example.test/x.zip", ca.Fetcher())
    with pytest.raises(ca.SourceError, match="checksum|decompress"):
        z.read(ca.SMRY_MEMBER)


def test_fetcher_waits_between_requests(monkeypatch):
    clock, slept = [100.0], []
    monkeypatch.setattr(ca.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ca.time, "sleep", lambda s: (slept.append(round(s, 3)), clock.__setitem__(0, clock[0] + s)))
    monkeypatch.setattr(ca.requests, "Session", FakeServer({"https://a.test/f": b"x", "https://b.test/f": b"x"}).session())
    f = ca.Fetcher()
    f.head("https://a.test/f")
    clock[0] += 0.25
    f.head("https://a.test/f")
    f.head("https://b.test/f")
    assert slept == [0.75]


# ---------------------------------------------------------------- end to end

def test_main_writes_the_contract_shape(tmp_path, monkeypatch, capsys):
    server = live_like(monkeypatch)
    out = tmp_path / "state_lobbying" / "ca.json"
    assert ca.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    assert set(doc) == {"state", "source", "source_url", "retrieved_at", "kinds", "note", "by_bill", "spending"}
    assert doc["state"] == "CA" and doc["kinds"] == ["positions", "spending"]
    assert doc["source_url"] == "https://downloads.leginfo.legislature.ca.gov/" and doc["retrieved_at"].endswith("Z")
    assert ca.CALACCESS in doc["source"] and doc["note"].endswith(".") and doc["note"].count(". ") == 0
    assert doc["by_bill"] == EXPECTED
    assert doc["spending"] == {k: {"amount": v, "period": "2025-2026", "basis": BASIS} for k, v in SPENDING.items()}
    assert set(doc["spending"]) <= {r["organization"] for rows in doc["by_bill"].values() for r in rows}
    assert all(r["position"] in {"support", "oppose", "amend", "neutral", "monitor", "lobbied"}
               for rows in doc["by_bill"].values() for r in rows)
    assert all((tmp_path / "bills" / f"{rid}.json").exists() for rid in doc["by_bill"])
    # the Tuesday file is newer than Monday's; the 2027 session comes from it, so pubinfo_2027.zip is never asked for
    urls = {r[1] for r in server.requests}
    assert ca.SESSION_ZIP.format(year=2027) not in urls
    assert not any(r[0] == "GET" and r[1] == ca.DAILY_ZIP.format(day="Mon") for r in server.requests)
    assert "18 organizations' positions on 4 of 6 tracked bills" in capsys.readouterr().out


def test_main_without_spending(tmp_path, monkeypatch):
    server = live_like(monkeypatch)
    out = tmp_path / "ca.json"
    assert ca.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out), "--no-spending"]) == 0
    doc = json.loads(out.read_text())
    assert doc["kinds"] == ["positions"] and "spending" not in doc and doc["by_bill"] == EXPECTED
    assert ca.CALACCESS not in {r[1] for r in server.requests}


def test_missing_document_of_an_untracked_bill_is_ignored(tmp_path, monkeypatch):
    table = (FIX / "BILL_ANALYSIS_TBL.dat").read_bytes().replace(b"BILL_ANALYSIS_TBL_12.lob", b"BILL_ANALYSIS_TBL_99.lob")
    live_like(monkeypatch, **{ca.SESSION_ZIP.format(year=2025): pubinfo_zip(table=table)})
    out = tmp_path / "ca.json"
    assert ca.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out), "--no-spending"]) == 0
    assert json.loads(out.read_text())["by_bill"] == EXPECTED


def test_daily_file_with_bills_but_no_analyses_yet(tmp_path, monkeypatch):
    young = io.BytesIO()
    with zipfile.ZipFile(young, "w") as z:
        z.writestr("BILL_TBL.dat", (FIX / "daily_BILL_TBL.dat").read_bytes())
    live_like(monkeypatch, **{ca.DAILY_ZIP.format(day="Tue"): young.getvalue()})
    out = tmp_path / "ca.json"
    assert ca.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out), "--no-spending"]) == 0
    assert json.loads(out.read_text())["by_bill"] == {k: v for k, v in EXPECTED.items() if k != "ca-2027-sb-5"}


def test_session_zip_without_bills_yet_is_not_an_error(tmp_path, monkeypatch):
    # Before its first bills, pubinfo_<year>.zip has only the code tables (as pubinfo_2027.zip did on 2026-12-06).
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("LAW_SECTION_TBL.dat", b"")
    live_like(monkeypatch, **{ca.DAILY_ZIP.format(day="Tue"): None, ca.DAILY_ZIP.format(day="Mon"): None,
                              ca.SESSION_ZIP.format(year=2027): empty.getvalue()})
    out = tmp_path / "ca.json"
    assert ca.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out), "--no-spending"]) == 0
    assert json.loads(out.read_text())["by_bill"] == {k: v for k, v in EXPECTED.items() if k != "ca-2027-sb-5"}


@pytest.mark.parametrize("failure", ["404", "layout", "no ranges", "calaccess layout", "missing lob", "bills but no table"])
def test_main_keeps_previous_output_on_failure(tmp_path, monkeypatch, capsys, failure):
    out = tmp_path / "ca.json"
    out.write_text('{"previous": true}')
    if failure == "404":
        live_like(monkeypatch, **{ca.SESSION_ZIP.format(year=2025): None})
    elif failure == "layout":
        live_like(monkeypatch, **{ca.SESSION_ZIP.format(year=2025): pubinfo_zip(table=b"a\tb\tc\n" * 20)})
    elif failure == "no ranges":
        server = live_like(monkeypatch)
        server.honour_range = False
    elif failure == "calaccess layout":
        cvr = (FIX / "CVR_LOBBY_DISCLOSURE_CD.TSV").read_bytes().replace(b"THRU_DATE", b"TO_DATE", 1)
        live_like(monkeypatch, **{ca.CALACCESS: calaccess_zip(cvr)})
    elif failure == "missing lob":
        table = (FIX / "BILL_ANALYSIS_TBL.dat").read_bytes().replace(b"BILL_ANALYSIS_TBL_3.lob", b"BILL_ANALYSIS_TBL_99.lob")
        live_like(monkeypatch, **{ca.SESSION_ZIP.format(year=2025): pubinfo_zip(table=table)})
    else:  # a whole session's bills and no analysis table
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("BILL_TBL.dat", (FIX / "BILL_TBL.dat").read_bytes() * 300)
        live_like(monkeypatch, **{ca.SESSION_ZIP.format(year=2025): buf.getvalue()})
    assert ca.main(["--bills", str(bills_dir(tmp_path)), "--out", str(out)]) == 1
    assert out.read_text() == '{"previous": true}'
    assert "left as it was" in capsys.readouterr().err
