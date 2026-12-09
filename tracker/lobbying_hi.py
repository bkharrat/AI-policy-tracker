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
2. Committee reports (ids MainContent_RepeaterCommRpt_CategoryLink_<n>), e.g.
   /sessions/session2026/CommReports/HB1782_HD1_HSCR147-26_.htm, Word-made HTML (windows-1252). Each says
   "Your Committee(s) received testimony in support of this measure from A; B; and two individuals", then the
   same "in opposition to" and "comments on" (also "written comments ...", "testimony with comments").
   House lists use semicolons, Senate lists commas. The report itself is undated; its date is the status-table
   line "Reported from ECD (Stand. Com. Rep. No. 147-26) ...". Conference reports list no testimony.

The year in a file's path (or its hearing date) picks the record: the 2026 page of a carried-over bill also links
its 2025 files. Counts of individuals and legislators are left out, as are cover-block submitters whose
organization is blank, "Individual" or their own name (unless that name looks like an organization's).
Rows from both kinds are merged, keeping each organization's latest position per bill.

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
SITE = "https://data.capitol.hawaii.gov"
MEASURE = SITE + "/session/measure_indiv.aspx?billtype={kind}&billnumber={number}&year={year}"
HEADERS = {"User-Agent": "ai-policy-tracker (+https://github.com/bkharrat/AI-policy-tracker)"}
INTERVAL = 1.0  # seconds between requests; the site states no rate
SOURCE = "Hawaii State Legislature, committee hearing testimony (online testimony form) and committee reports"
NOTE = ("Positions come from the Testifier Position on the Legislature's online testimony form and from committee "
        "reports' lists of who testified in support, in opposition or with comments (comments are shown as neutral).")
POSITIONS = {"Support": "support", "Oppose": "oppose", "Comments": "neutral"}
COLUMNS = ("Submitted By", "Organization", "Testifier Position", "Testify")
HEADER_RE = re.compile(r"Submitted By\s+Organization\s+Testifier Position\s+Testify")
FILE_RE = re.compile(r"/([A-Z]+)(\d+)_(?:[A-Z]+\d+_)?TESTIMONY_[A-Z0-9-]+_(\d\d)-(\d\d)-(\d\d)_[^/]*$", re.I)
REPORT_RE = re.compile(r"/sessions/session(\d{4})/CommReports/([A-Z]+)(\d+)_(?:[A-Z]+\d+_)*(HSCR|SSCR|CCR)(\d+(?:-\d+)?)_\.htm$", re.I)
STATUS_RE = re.compile(r"(Stand|Conf)\.? Com\. Rep\. No\. (\d+(?:-\d+)?)")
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

logging.getLogger("pypdf").setLevel(logging.ERROR)  # malformed but readable PDFs log many warnings


class SourceError(Exception):
    pass


def clean(s: str) -> str:
    return " ".join(s.split())


def same(name: str) -> str:
    """A key under which spellings of one name match: ʻokina, macrons, '&' for 'and', a leading 'the'."""
    s = unicodedata.normalize("NFKD", re.sub(r"^the\s+", "", name, flags=re.I).replace("&", " and ")).casefold()
    return re.sub(r"[^a-z0-9]", "", s)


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


def read_measure(html: str, base: str = SITE) -> tuple[list[str], list[str], dict[tuple[str, str, int], str]]:
    """(testimony PDF URLs, committee report URLs, {(HSCR|SSCR|CCR, number, year): ISO date reported})."""
    soup = BeautifulSoup(html, "html.parser")
    if "Measure Status" not in (soup.title.get_text() if soup.title else ""):
        raise SourceError("page is not a measure status page; the site layout may have changed")
    links = [[urljoin(base + "/", a["href"]) for a in soup.find_all("a", id=re.compile(key), href=True)]
             for key in ("RepeaterTestimony_PdfLink", "RepeaterCommRpt_CategoryLink")]
    dates: dict[tuple[str, str, int], str] = {}
    for tr in soup.find_all("tr"):
        cells = [clean(td.get_text(" ")) for td in tr.find_all("td")]
        d = len(cells) == 3 and re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", cells[0])
        s = d and STATUS_RE.search(cells[2])
        if s:
            kind = "CCR" if s.group(1) == "Conf" else {"H": "HSCR", "S": "SSCR"}.get(cells[1], "")
            iso, key = f"{d.group(3)}-{int(d.group(1)):02d}-{int(d.group(2)):02d}", (kind, s.group(2), int(d.group(3)))
            dates[key] = min(iso, dates.get(key, iso))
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


def hearing(url: str) -> tuple[str, int, str] | None:
    """(type letters, number, ISO hearing date) from a testimony file name."""
    m = FILE_RE.search(url)
    return (m.group(1).upper(), int(m.group(2)), f"20{m.group(5)}-{m.group(3)}-{m.group(4)}") if m else None


class Fetcher:
    """GETs at most one request per INTERVAL seconds."""

    def __init__(self) -> None:
        self.session, self.last = requests.Session(), 0.0

    def get(self, url: str) -> requests.Response:
        time.sleep(max(0.0, self.last + INTERVAL - time.monotonic()))
        try:
            return self.session.get(url, headers=HEADERS, timeout=(30, 300))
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
        rid = h and bills.get((h[0], h[1], int(h[2][:4])))  # the year of the hearing picks the record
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
            if org and position:
                rows.append((rid, {"organization": org, "position": position, "date": h[2],
                                   "lobbyist": b["submitter"] or None, "source_url": f"{url}#page={b['page']}"}))
    if read and not seen:
        raise SourceError("no testimony cover blocks found in any PDF; the cover sheet layout may have changed")
    return rows


def report_rows(reports: list[str], dates: dict, bills: dict, fetch: Fetcher) -> list[tuple[str, dict]]:
    rows, read, seen = [], 0, 0
    for url in reports:
        m = REPORT_RE.search(url)
        year = int(m.group(1)) if m else 0
        rid = m and bills.get((m.group(2).upper(), int(m.group(3)), year))  # the year in the path picks the record
        date = m and dates.get((m.group(4).upper(), m.group(5), year))
        if rid and not date:
            print(f"warning: no date for {url} on the measure page; skipped", file=sys.stderr)
        data = download(fetch, url) if rid and date else None
        if not data:
            continue
        sentences = parse_report(data)
        read, seen = read + 1, seen + len(sentences)
        for position, names in sentences:
            rows += [(rid, {"organization": n, "position": position, "date": date, "lobbyist": None,
                            "source_url": url}) for n in names]
    if read and not seen:
        raise SourceError("no testimony lists found in any committee report; the wording may have changed")
    return sorted(rows, key=lambda r: r[1]["date"])


def build(bills: dict[tuple[str, int, int], str | None], fetch: Fetcher) -> dict[str, list[dict]]:
    pdfs: dict[str, str] = {}  # lowercased URL -> URL; 2025 and 2026 pages link the same 2025 files
    reports: dict[str, str] = {}
    dates: dict[tuple[str, str, int], str] = {}
    for kind, number, year in sorted(bills):
        url = MEASURE.format(kind=kind, number=number, year=year)
        r = fetch.get(url)
        if r.status_code != 200:
            raise SourceError(f"{url} returned HTTP {r.status_code}")
        testimony, reps, ds = read_measure(r.text)
        pdfs.update({u.lower(): u for u in testimony})
        reports.update({u.lower(): u for u in reps})
        dates.update({k: min(v, dates.get(k, v)) for k, v in ds.items()})
    latest: dict[tuple[str, str], dict] = {}
    for rid, row in cover_rows(list(pdfs.values()), bills, fetch) + report_rows(list(reports.values()), dates, bills, fetch):
        key = (rid, same(row["organization"]))
        if key not in latest or row["date"] >= latest[key]["date"]:
            latest[key] = row
    by_bill: dict[str, list[dict]] = {}
    for (rid, _), row in sorted(latest.items(), key=lambda x: (x[0][0], x[1]["organization"].casefold())):
        by_bill.setdefault(rid, []).append(row)
    return by_bill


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
