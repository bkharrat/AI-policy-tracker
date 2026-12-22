"""Hawaii: organizations that testified in support, in opposition or with comments on each tracked AI bill.

Source: the Legislature's measure status pages. They are served from data.capitol.hawaii.gov, the Legislature's
file host, whose robots.txt allows all paths but *.axd (checked 2026-12-09). www.capitol.hawaii.gov sits behind
Cloudflare, which refused every request from a cloud address, robots.txt included. The measure page
  https://data.capitol.hawaii.gov/session/measure_indiv.aspx?billtype=HB&billnumber=1384&year=2025
redirects to session/archives/measure_indiv_Archives.aspx after the session. It links two kinds of record:

1. One testimony PDF per hearing (ids MainContent_RepeaterTestimony_PdfLink_<n>), e.g.
   /sessions/session2026/testimony/HB1782_HD1_TESTIMONY_CPC_02-18-26_.PDF, named for the bill, draft,
   committee(s) and hearing date. Each submission made through the online testimony form starts on a new page
   with a cover block ("Submitted By | Organization | Testifier Position | Testify"). Testifier Position is
   Support, Oppose or Comments. Wrapped cells go onto further lines, so pages are read with pypdf's layout mode
   and each piece of text goes to the column whose heading it sits under. Some organizations come prefixed
   "Testifying for ", which is dropped. Letters sent without the form have no cover block; those writers show
   up in the committee reports instead. Rows are dated by the hearing in the file name.
   PERSONAL lists cover blocks that carry an organization's name over a letter written for the writer alone.
2. Committee reports (ids MainContent_RepeaterCommRpt_CategoryLink_<n>), e.g.
   /sessions/session2026/CommReports/HB1782_HD1_HSCR147-26_.htm, Word-made HTML (windows-1252). Each says
   "Your Committee(s) received testimony in support of this measure from A; B; and two individuals", then the
   same "in opposition to" and "comments on" (also "written comments ...", "testimony with comments").
   House lists use semicolons, Senate lists commas. The report itself is undated and is filed one to three weeks
   after the hearing. The status-table line "Reported from ECD (Stand. Com. Rep. No. 147-26) ..." gives the
   committee and filing date; the rows are dated by that committee's last hearing before it, read from the
   testimony file names. Conference reports list no testimony.
3. lobbying_hi_letters.json, kept by hand: the organizations' letters at hearings that ended without a committee
   report (the bill was held). Such letters are on letterhead with no cover block, often scanned, so their
   position has to be read. The file also corrects a committee report where the letter clearly says something
   else or is left out of the list ("report" gives the report's word): reports file "Oppose Unless Amended" under
   opposition and "supports the intent and offers comments" under support. Each entry quotes the words it rests on.
   A side is recorded only where the letter says "support", "oppose" or "reject". One that opposes unless amended
   or supports if amended, opposes only its own coverage, or asks only for a change is amend; "support with
   amendments" is support; one that only offers comments, or asks for a deferral, is neutral. The program names on
   stderr any later hearing that has no report and no entry there. It cannot tell when a later report is wrong.

The year in a file's path (or its hearing date) picks the record. A bill carried over from the first year of a
legislature to the second has one record, usually the second year's, and that record takes the testimony of both
years. Counts of individuals and legislators are left out, as are cover-block submitters whose organization is
blank, "Individual" or their own name (unless that name looks like an organization's). Rows of all three kinds
are merged under one name per organization (NAMES), keeping its latest position on each bill, with the last date
it was on record for or against if it has since only commented.

Output: data/state_lobbying/hi.json (contract: docs/state-lobbying-module-spec.md).
Usage: python -m tracker.lobbying_hi [--bills data/bills] [--out data/state_lobbying/hi.json]
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills"
OUT = ROOT / "data" / "state_lobbying" / "hi.json"
LETTERS = Path(__file__).with_name("lobbying_hi_letters.json")
SITE = "https://data.capitol.hawaii.gov"
MEASURE = SITE + "/session/measure_indiv.aspx?billtype={kind}&billnumber={number}&year={year}"
HEADERS = {"User-Agent": "ai-policy-tracker (+https://github.com/bkharrat/AI-policy-tracker)"}
INTERVAL = 1.0  # seconds between requests; the site states no rate
SOURCE = "Hawaii State Legislature, committee hearing testimony and committee reports"
NOTE = ("Positions come from testimony at committee hearings: the position marked on the Legislature's testimony form, "
        "committee reports' lists of who testified in support, in opposition or with comments, and organizations' "
        "letters where a hearing led to no report. Dates are hearing dates. Comments are shown as neutral.")
POSITIONS = {"Support": "support", "Oppose": "oppose", "Comments": "neutral"}
COLUMNS = ("Submitted By", "Organization", "Testifier Position", "Testify")
HEADER_RE = re.compile(r"Submitted By\s+Organization\s+Testifier Position\s+Testify")
FILE_RE = re.compile(r"/([A-Z]+)(\d+)_(?:[A-Z]+\d+_)?TESTIMONY_([A-Z0-9-]+)_(\d\d)-(\d\d)-(\d\d)_[^/]*$", re.I)
REPORT_RE = re.compile(r"/sessions/session(\d{4})/CommReports/([A-Z]+)(\d+)_(?:[A-Z]+\d+_)*(HSCR|SSCR|CCR)(\d+(?:-\d+)?)_\.htm$", re.I)
STATUS_RE = re.compile(r"(?:Reported from ([A-Z]{2,4}(?:/[A-Z]{2,4})*) \()?(Stand|Conf)\.? Com\. Rep\. No\. (\d+(?:-\d+)?)")
SENTENCE_RE = re.compile(  # a list ends before the next "Your Committee" (one report drops the period) or at a
    # period before a capital, except one after an initial, "No." or "Inc."
    r"Your Committees? (?:has |have )?received (?:written )?(testimony|comments)( with comments)?"
    r"(?: (in support of|in opposition to|on))?(?: this (?:measure|bill|resolution))? from (.+?)"
    r"(?:\.?(?=\s+(?:Your Committees?|As affirmed)\b)|(?<!\b[A-Z])(?<!\bNo)(?<!\bInc)(?<!\bCo)\.(?=\s+[A-Z]|\s*$))")
# Names whose own commas or "and" must not split a list. All but the last four were seen in 2025-2026 reports.
PROTECTED = ("Business, Economic Development, and Tourism", "Business, Economic Development and Tourism",
             "Commerce and Consumer Affairs", "Planning and Sustainable Development", "Budget and Finance",
             "Computer and Communications", "Health Planning and Development", "Labor and Industrial Relations",
             "Wellness and Resilience", "Law and Economic Justice", "City and County", "Mental Health and the Justice",
             "Children and Screens", "Land and Natural Resources", "Accounting and General Services",
             "Agriculture and Biosecurity", "Corrections and Rehabilitation")
SUFFIX_RE = re.compile(r",(?=\s*(?:Inc|LLC|L\.L\.C|Ltd|LLP|PLLC|Corp|Co|P\.C|N\.A|AFSCME|AFL-CIO)\b)")
COUNT_RE = re.compile(r"(?:[\w-]+ ){0,2}(?:individuals?|persons?|people|residents?|organizations?)", re.I)
LEGISLATOR_RE = re.compile(r"(?:Senator|Representative|Sen\.|Rep\.|Speaker|Council ?(?:member|woman|man))\b", re.I)
NOT_ORGANIZATIONS = {"individual", "self", "myself", "none", "n/a", "na", "citizen", "private citizen"}
PERSON_RE = re.compile(r"[A-Z][A-Za-z'’.-]*(?: [A-Z][A-Za-z'’.-]*){1,3}")
ORG_WORD_RE = re.compile(r"\b(?:Inc|LLC|Alliance|Association|Coalition|Council|Union|Party|Center|Foundation|Network|"
                         r"Institute|Society|Group|Club|Company|Commission|Department|Office|Board|League|Media)\b|Hawai")

# One body, several names. Left, a name as the records print it (as same() reduces it); right, the one name to file
# it under, so that its later testimony replaces its earlier testimony. The letters behind each pair were read.
NAMES = {
    # All sent on the Department's letterhead as "Testimony of the Department of Commerce and Consumer Affairs".
    "Office of Consumer Protection of the Department of Commerce and Consumer Affairs": "Department of Commerce and Consumer Affairs",
    "Insurance Division of the Department of Commerce and Consumer Affairs": "Department of Commerce and Consumer Affairs",
    "Department of Commerce and Consumer Affairs' Insurance Division": "Department of Commerce and Consumer Affairs",
    "City and County of Honolulu Department of Customer Services": "Department of Customer Services of the City and County of Honolulu",
    "Department of the Prosecuting Attorney for the City and County of Honolulu":
        "Department of the Prosecuting Attorney of the City and County of Honolulu",
    "Department of the Prosecuting Attorney, County of Maui": "Department of the Prosecuting Attorney of the County of Maui",
    "Senior Advisor for Mental Health and the Justice System to the Governor": "Office of the Governor",  # Executive Chambers letterhead
    "Mayor of the County of Hawaiʻi": "County of Hawaiʻi",  # "On behalf of the County of Hawaiʻi, I support ..."
    "State Commission on the Status of Women": "Hawaii State Commission on the Status of Women",
    "Enterprise Technology Services": "Office of Enterprise Technology Services",
    "University of Hawaiʻi": "University of Hawaiʻi System",
    "Children and Screens": "Children and Screens: Institute of Digital Media and Child Development",
    "Hawaiʻi Government Employee Association, AFSCME Local 152, AFL-CIO":
        "Hawaii Government Employees Association, AFSCME Local 152, AFL-CIO",
    "Hawaii State Chapter of Childrens Justice Centers": "Children's Justice Center, Hawaiʻi State Chapter",
    "PATH- People for Active Transportation Hawaii": "People for Active Transportation Hawaii",
    "Cares": "CARES Community Advocacy Research Education Services",
    "Health Eating + Active Living Statewide Coalition": "Healthy Eating + Active Living Coalition",  # the report's typing error
    "Ohana Unity Parity": "Ohana Unity Party & Kingdom of The Hawaiian Islands",  # the report's typing error
    "Kingdom of The Hawaiian Islands": "Ohana Unity Party & Kingdom of The Hawaiian Islands",
    "Kingdom of The Hawaiian Islands & Ohana Unity Party": "Ohana Unity Party & Kingdom of The Hawaiian Islands",
}
# Two organizations typed into one Organization box.
JOINED = {"50501 Hawaii and General Strike Hawaii": ("50501 Hawaii", "General Strike Hawaii")}
# Cover blocks that name an organization the letter does not speak for: (file name, organization) -> why.
PERSONAL = {
    ("HB2137_TESTIMONY_ECD_02-06-26_.PDF", "SAG-AFTRA"):
        'a member writing for himself: "I\'m a SAG-AFTRA Stunt Performer and I strongly support HB2137"',
    ("HB1782_TESTIMONY_ECD_01-30-26_.PDF", "Hawaii School for Girls at La Pietra"):
        'an employee writing for himself: "I work as the Educational Technologist at ..."',
}
# Names a committee report gives an organization whose letter carries another: (report file name, report's name) -> its name.
REPORT_NAMES = {
    # The only health letter in the hearing's file (page 7): "SHPDA supports SB3001 with comments". SHPDA is part of the department.
    ("SB3001_SD1_SSCR2388_.htm", "Department of Health"): "State Health Planning and Development Agency",
}
SIDES = ("support", "oppose")

logging.getLogger("pypdf").setLevel(logging.ERROR)  # malformed but readable PDFs log many warnings


class SourceError(Exception):
    pass


def clean(s: str) -> str:
    return " ".join(s.split())


def same(name: str) -> str:
    """A key under which spellings of one name match: ʻokina, macrons, '&' for 'and', a leading 'the'."""
    s = unicodedata.normalize("NFKD", re.sub(r"^the\s+", "", name, flags=re.I).replace("&", " and ")).casefold()
    return re.sub(r"[^a-z0-9]", "", s)


_NAMES = {same(k): v for k, v in NAMES.items()}


def tracked(bills_dir: Path) -> dict[tuple[str, int, int], str | None]:
    """(type letters, number, session year) -> record id; None where two records share the key."""
    out: dict[tuple[str, int, int], str | None] = {}
    for p in sorted(Path(bills_dir).glob("hi-*.json")):
        rec = json.loads(p.read_text())
        m = re.fullmatch(r"([A-Z]+)0*(\d+)", (rec.get("identifier") or "").replace(" ", "").upper())
        y = re.match(r"\d{4}", rec.get("session") or "") or re.match(r"\d{4}", (rec.get("dates") or {}).get("introduced") or "")
        if m and y:
            key = (m.group(1), int(m.group(2)), int(y.group()))
            out[key] = None if key in out else rec["id"]
    return out


def record(bills: dict, kind: str, number: int, year: int) -> str | None:
    """The record for testimony given in a year: that year's, or for the first year of a legislature (odd) the next
    year's, where a bill that was carried over is kept."""
    key = (kind, number, year)
    return bills[key] if key in bills else bills.get((kind, number, year + 1)) if year % 2 else None


def read_measure(html: str, base: str = SITE) -> tuple[list[str], list[str], dict[tuple[str, str, int], tuple[str, frozenset]]]:
    """(testimony PDF URLs, committee report URLs, {(HSCR|SSCR|CCR, number, year): (ISO date reported, committees)})."""
    soup = BeautifulSoup(html, "html.parser")
    if "Measure Status" not in (soup.title.get_text() if soup.title else ""):
        raise SourceError("page is not a measure status page; the site layout may have changed")
    links = [[urljoin(base + "/", a["href"]) for a in soup.find_all("a", id=re.compile(key), href=True)]
             for key in ("RepeaterTestimony_PdfLink", "RepeaterCommRpt_CategoryLink")]
    dates: dict[tuple[str, str, int], tuple[str, frozenset]] = {}
    for tr in soup.find_all("tr"):
        cells = [clean(td.get_text(" ")) for td in tr.find_all("td")]
        d = len(cells) == 3 and re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", cells[0])
        s = d and STATUS_RE.search(cells[2])
        if s:
            kind = "CCR" if s.group(2) == "Conf" else {"H": "HSCR", "S": "SSCR"}.get(cells[1], "")
            iso, key = f"{d.group(3)}-{int(d.group(1)):02d}-{int(d.group(2)):02d}", (kind, s.group(3), int(d.group(3)))
            new = (iso, frozenset((s.group(1) or "").split("/")) - {""})
            dates[key] = min(new, dates.get(key, new), key=lambda x: (x[0], not x[1]))  # a line that names the committee
    return links[0], links[1], dates


def split_row(header: str, lines: list[str]) -> list[str]:
    """Cells of a cover block, by putting each run of text under the nearest column heading."""
    centers = [(m.start() + m.end()) / 2 for m in re.finditer("|".join(COLUMNS), header)]
    cells: list[list[str]] = [[] for _ in centers]
    for line in lines:
        for m in re.finditer(r"\S+(?: \S+)*", line):
            mid = (m.start() + m.end()) / 2
            cells[min(range(len(centers)), key=lambda i: abs(centers[i] - mid))].append(m.group())
    return [clean(" ".join(c)) for c in cells]


def parse_pdf(data: bytes) -> list[dict]:
    """Every cover block in one testimony PDF: submitter, organization, position word and page number."""
    blocks = []
    for n, page in enumerate(PdfReader(io.BytesIO(data)).pages, 1):
        if "Testifier Position" not in (page.extract_text() or ""):
            continue  # a letter or a continuation page; skip the slower layout pass
        lines = page.extract_text(extraction_mode="layout").splitlines()
        for k, line in enumerate(lines):
            if not HEADER_RE.search(line):
                continue
            rows = []
            for row in lines[k + 1:k + 9]:
                if row.strip().startswith("Comments") or (not row.strip() and rows):
                    break
                if row.strip():
                    rows.append(row)
            submitter, org, position, _ = split_row(line, rows)
            blocks.append({"submitter": submitter, "organization": org, "position": position, "page": n})
    return blocks


def organization(submitter: str, org: str) -> str | None:
    """The organization a cover block names, or None for an individual."""
    org = clean(re.sub(r"^Testifying for\s+", "", org, flags=re.I))
    if not org or org.casefold() in NOT_ORGANIZATIONS:
        return None
    name = org.title() if org == org.lower() else org  # "leilani ortiz" is a person; "Pride at Work" is not
    if org.casefold() == clean(submitter).casefold() and PERSON_RE.fullmatch(name) and not ORG_WORD_RE.search(name):
        return None  # a person who typed their own name
    return org


def split_list(body: str) -> list[str]:
    """Names in a report's list ("A; B; and two individuals" or "A, B, and C"), less counts and legislators."""
    for name in PROTECTED:
        body = body.replace(name, name.replace(",", "\x00").replace(" and ", "\x01"))
    body = SUFFIX_RE.sub("\x00", body + ("." if re.search(r"\b(?:Inc|Co)$", body) else ""))
    pieces = [p.strip() for p in body.split(";" if ";" in body else ",")]
    if len(pieces) > 1 and not pieces[-1].startswith("and ") and " and " not in pieces[-1]:
        pieces = [body]  # no "and" before the last piece: not a list but one name with commas
    last = pieces.pop()
    if pieces and last.startswith("and "):
        pieces.append(last[4:])  # a serial list: the last piece is one name
    else:
        pieces += re.split(r"\s+and\s+", last)  # "A and B", or "A, B and C"
    names = [clean(re.sub(r"^the\s+", "", p.replace("\x00", ",").replace("\x01", " and "))) for p in pieces]
    return [n for n in names if n and not COUNT_RE.fullmatch(n) and not LEGISLATOR_RE.match(n)]


def parse_report(data: bytes) -> list[tuple[str, list[str]]]:
    """[(position, names)] for each testimony sentence of one committee report."""
    text = clean(BeautifulSoup(data, "html.parser").get_text(""))
    out = []
    for kind, with_comments, stance, body in SENTENCE_RE.findall(text):
        position = {"in support of": "support", "in opposition to": "oppose"}.get(stance)
        position = position or ("neutral" if "comments" in kind + with_comments else None)
        if position:
            out.append((position, split_list(body)))
    return out


def hearing(url: str) -> tuple[str, int, str, frozenset] | None:
    """(type letters, number, ISO hearing date, committees) from a testimony file name."""
    m = FILE_RE.search(url)
    return (m.group(1).upper(), int(m.group(2)), f"20{m.group(6)}-{m.group(4)}-{m.group(5)}",
            frozenset(m.group(3).upper().split("-"))) if m else None


def heard(hearings: set, kind: str, number: int, reported: str, committees: frozenset) -> tuple | None:
    """The hearing a committee report is about: the committee's last one on this bill in the year of the report, up
    to the day it was filed. A bill heard by two committees together can be reported by one of them."""
    found = [h for h in hearings if h[:2] == (kind, number) and h[2][:4] == reported[:4] and h[2] <= reported
             and h[3] & committees]
    return max(found, key=lambda h: h[2], default=None)


def merge(rows: list[tuple[str, dict]]) -> dict[str, list[dict]]:
    """One row per organization and bill: its latest position. Of two from one hearing the later in the list wins.
    An organization that has since only commented keeps the last date it was on record for or against."""
    history: dict[tuple[str, str], list[dict]] = {}
    for rid, row in rows:
        row = {**row, "organization": _NAMES.get(same(row["organization"]), row["organization"])}
        history.setdefault((rid, same(row["organization"])), []).append(row)
    by_bill: dict[str, list[dict]] = {}
    for (rid, _), seen in history.items():
        seen = list({r["date"]: r for r in sorted(seen, key=lambda r: r["date"])}.values())  # one row per hearing
        row = seen[-1]
        sides = [r for r in seen[:-1] if r["position"] in SIDES]
        if row["position"] not in SIDES and sides:
            row["earlier"] = {"position": sides[-1]["position"], "until": sides[-1]["date"]}
        by_bill.setdefault(rid, []).append(row)
    return {rid: sorted(by_bill[rid], key=lambda r: r["organization"].casefold()) for rid in sorted(by_bill)}


class Fetcher:
    """GETs at most one request per INTERVAL seconds."""

    def __init__(self) -> None:
        self.session, self.last = requests.Session(), 0.0

    def get(self, url: str) -> requests.Response:
        for wait in (5, 20, None):  # the host sometimes drops a connection partway through a large PDF
            time.sleep(max(0.0, self.last + INTERVAL - time.monotonic()))
            try:
                return self.session.get(url, headers=HEADERS, timeout=(30, 300))
            except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
                if wait is None:
                    raise
                time.sleep(wait)
            finally:
                self.last = time.monotonic()


def download(fetch: Fetcher, url: str) -> bytes | None:
    r = fetch.get(url)
    if r.status_code == 404:
        print(f"warning: {url} not found; skipped", file=sys.stderr)
        return None
    r.raise_for_status()
    return r.content


def cover_rows(pdfs: list[str], bills: dict, fetch: Fetcher) -> list[tuple[str, dict]]:
    rows, read, seen = [], 0, 0
    named = sorted(((u, hearing(u)) for u in pdfs), key=lambda x: x[1][2] if x[1] else "")
    for url, h in named:
        rid = h and record(bills, h[0], h[1], int(h[2][:4]))  # the year of the hearing picks the record
        data = download(fetch, url) if rid else None
        if not data:
            continue
        try:
            blocks = parse_pdf(data)
        except Exception as e:  # pypdf raises many kinds of errors on damaged files
            print(f"warning: could not read {url} ({e.__class__.__name__}: {e}); skipped", file=sys.stderr)
            continue
        read, seen = read + 1, seen + len(blocks)
        for b in blocks:
            org, position = organization(b["submitter"], b["organization"]), POSITIONS.get(b["position"])
            if org and position and (url.rsplit("/", 1)[-1], org) not in PERSONAL:
                rows += [(rid, {"organization": o, "position": position, "date": h[2],
                                "lobbyist": b["submitter"] or None, "source_url": f"{url}#page={b['page']}"})
                         for o in JOINED.get(org, (org,))]
    if read and not seen:
        raise SourceError("no testimony cover blocks found in any PDF; the cover sheet layout may have changed")
    return rows


def letter_rows(path: Path, bills: dict) -> list[tuple[str, dict]]:
    """The hand-kept letters on tracked bills, as rows."""
    ids = set(bills.values())
    return [(x["bill"], {"organization": x["organization"], "position": x["position"], "date": x["date"],
                         "lobbyist": None, "source_url": x["source_url"]})
            for x in json.loads(path.read_text()) if x["bill"] in ids]


def report_rows(reports: list[str], dates: dict, hearings: set, bills: dict, fetch: Fetcher) -> tuple[list[tuple[str, dict]], set]:
    """(rows from the committee reports, the hearings those reports are about)."""
    rows, read, seen, covered = [], 0, 0, set()
    for url in reports:
        m = REPORT_RE.search(url)
        year = int(m.group(1)) if m else 0
        rid = m and record(bills, m.group(2).upper(), int(m.group(3)), year)  # the year in the path picks the record
        reported = m and dates.get((m.group(4).upper(), m.group(5), year))
        if rid and not reported:
            print(f"warning: no date for {url} on the measure page; skipped", file=sys.stderr)
        data = download(fetch, url) if rid and reported else None
        if not data:
            continue
        sentences = parse_report(data)
        read, seen = read + 1, seen + len(sentences)
        h = heard(hearings, m.group(2).upper(), int(m.group(3)), *reported)
        if h:
            covered.add(h)
        elif any(names for _, names in sentences):
            raise SourceError(f"no hearing found for {url}, so its testimony cannot be dated")
        for position, names in sentences:
            rows += [(rid, {"organization": REPORT_NAMES.get((url.rsplit("/", 1)[-1], n), n), "position": position, "date": h[2], "lobbyist": None,
                            "source_url": url}) for n in names]
    if read and not seen:
        raise SourceError("no testimony lists found in any committee report; the wording may have changed")
    return rows, covered


def build(bills: dict[tuple[str, int, int], str | None], fetch: Fetcher, letters: Path = LETTERS) -> dict[str, list[dict]]:
    pdfs: dict[str, str] = {}  # lowercased URL -> URL; 2025 and 2026 pages link the same 2025 files
    reports: dict[str, str] = {}
    dates: dict[tuple[str, str, int], tuple[str, frozenset]] = {}
    for kind, number, year in sorted(bills):
        url = MEASURE.format(kind=kind, number=number, year=year)
        r = fetch.get(url)
        if r.status_code != 200:
            raise SourceError(f"{url} returned HTTP {r.status_code}")
        testimony, reps, ds = read_measure(r.text)
        pdfs.update({u.lower(): u for u in testimony})
        reports.update({u.lower(): u for u in reps})
        dates.update({k: min(v, dates.get(k, v), key=lambda x: x[0]) for k, v in ds.items()})
    hearings = {h: u for u in pdfs.values() if (h := hearing(u)) and record(bills, h[0], h[1], int(h[2][:4]))}
    listed, covered = report_rows(list(reports.values()), dates, set(hearings), bills, fetch)
    by_hand = letter_rows(letters, bills)
    known = {x["source_url"].split("#")[0].lower() for _, x in by_hand}
    for h, u in hearings.items():
        if h not in covered and u.lower() not in known and h[2] < datetime.now(timezone.utc).date().isoformat():
            print(f"note: no committee report yet for the hearing in {u}; if none comes, its letters need reading "
                  f"into {letters.name}", file=sys.stderr)
    # Of two rows from one hearing the letter read by hand wins over the committee report's, and that over the form's.
    return merge(cover_rows(list(pdfs.values()), bills, fetch) + listed + by_hand)


def write(out: Path, by_bill: dict) -> None:
    doc = {"state": "HI", "source": SOURCE, "source_url": MEASURE.split("?")[0],
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"], "note": NOTE, "by_bill": by_bill}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")  # written whole, then swapped in, so a failed run leaves no half file
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    tmp.chmod(0o644)
    tmp.replace(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Hawaii organizations' committee testimony positions on tracked bills.")
    ap.add_argument("--bills", type=Path, default=BILLS, help="directory of bill records (default data/bills)")
    ap.add_argument("--out", type=Path, default=OUT, help="output file (default data/state_lobbying/hi.json)")
    args = ap.parse_args(argv)
    try:
        by_bill = build(tracked(args.bills), Fetcher())
    except (requests.RequestException, SourceError) as e:
        print(f"Hawaii testimony unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    write(args.out, by_bill)
    print(f"Hawaii: {sum(len(v) for v in by_bill.values())} organization positions on {len(by_bill)} tracked bills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
