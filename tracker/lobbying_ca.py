"""California: organizations' registered support and opposition on each tracked bill, from the Legislature's
committee and floor bill analyses, plus each organization's reported lobbying payments from Cal-Access.

Positions. The Legislature publishes its database at https://downloads.leginfo.legislature.ca.gov/ (no
robots.txt, no stated use limits; leginfo.legislature.ca.gov itself sits behind a Cloudflare check, this host
does not). pubinfo_<year>.zip holds a whole session (pubinfo_2025.zip, 1.29 GB, final copy of 2025-26 written
2026-11-29), pubinfo_daily_<Day>.zip holds the current session as of that night. Both list
BILL_ANALYSIS_TBL.dat, whose columns are given by pubinfo_load.zip/bill_analysis_tbl.sql (checked 2026-12-09):
ANALYSIS_ID, BILL_ID, HOUSE, ANALYSIS_TYPE, COMMITTEE_CODE, COMMITTEE_NAME, AMENDMENT_AUTHOR, ANALYSIS_DATE,
AMENDMENT_DATE, PAGE_NUM, SOURCE_DOC, RELEASED_FLOOR, ACTIVE_FLG, TRANS_UID, TRANS_UPDATE. Tab-delimited, UTF-8,
LF, strings in backticks, nulls as NULL. BILL_ID is session years + session number + measure, e.g.
202520260SB53 (0 = regular session, 1 = first extraordinary session). SOURCE_DOC names a member of the same ZIP,
e.g. BILL_ANALYSIS_TBL_1685.lob, which is the analysis as a Word (.docx) file; every one checked was .docx.
The ZIP serves HTTP range requests, so only the central directory (about 20 MB for a full session), the table
(0.6 MB) and the analyses actually read (about 50 KB each) are downloaded. The newest daily file (by Last-Modified)
is read for the session its BILL_TBL.dat covers; every other tracked session comes from pubinfo_<start year>.zip.

Each analysis ends with lists of organizations under headings that vary by house and committee:
"REGISTERED SUPPORT / OPPOSITION:" then "Support", "Opposition" or "Oppose", "Oppose Unless Amended",
"Support if Amended" (Assembly); "SUPPORT:" / "OPPOSITION:" (Senate committees); "SUPPORT: (Verified 9/9/2025)"
(Senate floor); "Support: <first name>" or "Support: name; name" (some Senate committees). Assembly floor and
Appropriations analyses have no lists, and a "Concerns" list has no position. For each bill the newest analysis
whose lists name at least one organization is used, newest by ANALYSIS_DATE then TRANS_UPDATE then ANALYSIS_ID.
Support is "support", Opposition "oppose", and "Support if amended" or "Oppose unless amended" "amend". Markers
such as "(sponsor)", "(co-source)" or "(UNREG)" are dropped from names, and a sponsor marker always means "support".
Organizations named in earlier analyses but not in that one are not kept.
Each row is dated by its analysis's ANALYSIS_DATE. Individual analyses have no public address of their own, so
source_url is the bill's analysis page on leginfo.

Spending. Cal-Access (https://www.sos.ca.gov/campaign-lobbying/cal-access-resources/raw-data-campaign-finance-
and-lobbying-activity) exports its database nightly as https://campaignfinance.cdn.sos.ca.gov/dbwebexport.zip
(1.6 GB, range requests served). Two members are streamed: CalAccess/DATA/CVR_LOBBY_DISCLOSURE_CD.TSV (report
covers: FILING_ID, AMEND_ID, FORM_TYPE, FILER_ID, FILER_NAML, RPT_DATE, FROM_DATE, THRU_DATE; 53 MB compressed)
and CalAccess/DATA/SMRY_CD.TSV (summary lines: FILING_ID, AMEND_ID, LINE_ITEM, FORM_TYPE, AMOUNT_A; 64 MB
compressed). Tab-delimited, UTF-8, CRLF, header row; dates like "4/16/2025 12:00:00 AM". A Form 635 (lobbyist
employer or lobbying coalition, quarterly) codes its "Summary of Payments This Period" as F635 lines A
(in-house employee lobbyists), B (lobbying firms), C (activity expenses), D (other payments to influence),
ABCD (grand total) and E (PUC activities), per the Cal-Access CAL format 2.01. The filed ABCD line is zero or
differs from A+B+C+D on about 2% of 2025-26 reports, so the total here adds A to D. Each report counts once, at
its latest amendment; where an employer filed more than one report for a quarter (by THRU_DATE), the one filed
last counts. Totals are kept only for organizations in by_bill whose name matches a filer's exactly after
normalizing case, punctuation, "&" and a trailing "; The".

Output: data/state_lobbying/ca.json in the shape set by docs/state-lobbying-module-spec.md.
Usage: python -m tracker.lobbying_ca [--bills DIR] [--out FILE] [--no-spending]
"""
from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import struct
import sys
import time
import zipfile
import zlib
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills"
OUT = ROOT / "data" / "state_lobbying" / "ca.json"

PUBINFO = "https://downloads.leginfo.legislature.ca.gov/"
SESSION_ZIP = PUBINFO + "pubinfo_{year}.zip"
DAILY_ZIP = PUBINFO + "pubinfo_daily_{day}.zip"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
ANALYSIS_TABLE = "BILL_ANALYSIS_TBL.dat"
BILL_TABLE = "BILL_TBL.dat"
ANALYSIS_COLUMNS = ("ANALYSIS_ID", "BILL_ID", "HOUSE", "ANALYSIS_TYPE", "COMMITTEE_CODE", "COMMITTEE_NAME",
                    "AMENDMENT_AUTHOR", "ANALYSIS_DATE", "AMENDMENT_DATE", "PAGE_NUM", "SOURCE_DOC",
                    "RELEASED_FLOOR", "ACTIVE_FLG", "TRANS_UID", "TRANS_UPDATE")
ANALYSIS_PAGE = "https://leginfo.legislature.ca.gov/faces/billAnalysisClient.xhtml?bill_id={bill_id}"
YOUNG_SESSION = 500  # a ZIP with fewer bills may have no analyses yet; the export leaves out empty tables

CALACCESS = "https://campaignfinance.cdn.sos.ca.gov/dbwebexport.zip"
CVR_MEMBER = "CalAccess/DATA/CVR_LOBBY_DISCLOSURE_CD.TSV"
SMRY_MEMBER = "CalAccess/DATA/SMRY_CD.TSV"
CVR_COLUMNS = ("FILING_ID", "AMEND_ID", "FORM_TYPE", "FILER_ID", "FILER_NAML", "RPT_DATE", "FROM_DATE", "THRU_DATE")
SMRY_COLUMNS = ("FILING_ID", "AMEND_ID", "LINE_ITEM", "FORM_TYPE", "AMOUNT_A")
PAYMENT_LINES = ("A", "B", "C", "D")
SPENDING_YEARS = (2025, 2026)
SPENDING_PERIOD = "2025-2026"

SOURCE = ("California Legislature, registered support and opposition in committee and floor bill analyses "
          f"(BILL_ANALYSIS_TBL, {PUBINFO})")
SPENDING_SOURCE = f"California Secretary of State, Cal-Access Form 635 reports ({CALACCESS})"
NOTE = ("Positions are the registered support and opposition lists in each bill's newest committee or floor "
        "analysis that has them, dated by that analysis")
SPENDING_NOTE = (", and spending is each organization's reported Form 635 lobbying payments for all issues, never "
                 "a figure for one bill")
USER_AGENT = "ai-policy-tracker"
MIN_INTERVAL = 1.0  # seconds between requests to one host; neither host documents a rate
TIMEOUT = (30, 300)


class SourceError(Exception):
    pass


# ---------------------------------------------------------------- downloads

class Fetcher:
    """HTTP with at most one request per MIN_INTERVAL to each host."""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._last: dict[str, float] = {}
        self.requests = 0

    def _wait(self, url: str) -> None:
        host = urlsplit(url).netloc
        delay = self._last.get(host, float("-inf")) + MIN_INTERVAL - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._last[host] = time.monotonic()
        self.requests += 1

    def head(self, url: str):
        """(size, last-modified) of url, or None if it does not exist."""
        self._wait(url)
        try:
            r = self.session.head(url, timeout=TIMEOUT, allow_redirects=True)
        except requests.RequestException as e:
            raise SourceError(f"could not reach {url}: {e}") from e
        if r.status_code == 404:
            return None
        if r.status_code != 200 or "Content-Length" not in r.headers:
            raise SourceError(f"{url} answered HTTP {r.status_code}")
        try:
            modified = parsedate_to_datetime(r.headers["Last-Modified"])
        except (KeyError, TypeError, ValueError):
            modified = None
        return int(r.headers["Content-Length"]), modified

    def ranged(self, url: str, start: int, end: int):
        """The open response for bytes [start, end) of url. Refuses a server that ignores the range."""
        self._wait(url)
        try:
            r = self.session.get(url, headers={"Range": f"bytes={start}-{end - 1}"}, stream=True, timeout=TIMEOUT)
        except requests.RequestException as e:
            raise SourceError(f"could not download {url}: {e}") from e
        if r.status_code != 206:
            r.close()
            raise SourceError(f"{url} answered HTTP {r.status_code} to a range request")
        return r

    def range(self, url: str, start: int, end: int) -> bytes:
        r = self.ranged(url, start, end)
        try:
            data = r.content
        except requests.RequestException as e:
            raise SourceError(f"download of {url} was cut off: {e}") from e
        if len(data) != end - start:
            raise SourceError(f"{url} returned {len(data)} bytes for a {end - start}-byte range")
        return data


class _RangeReader(io.RawIOBase):
    """Seekable read-only view of a remote file, enough for zipfile to read the central directory. Reads in the
    last TAIL bytes come from one cached request (end-of-directory records); any other read is one request."""
    TAIL = 1 << 16

    def __init__(self, fetch, size: int):
        self._fetch, self.size, self.pos, self._tail = fetch, size, 0, None

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=io.SEEK_SET):
        self.pos = max(0, {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence] + offset)
        return self.pos

    def read(self, n=-1):
        end = self.size if n is None or n < 0 else min(self.size, self.pos + n)
        if end <= self.pos:
            return b""
        tail = max(0, self.size - self.TAIL)
        if self.pos >= tail:
            if self._tail is None:
                self._tail = self._fetch(tail, self.size)
            data = self._tail[self.pos - tail:end - tail]
        else:
            data = self._fetch(self.pos, end)
        self.pos += len(data)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


class RemoteZip:
    """A ZIP file on a web server that honours range requests: the directory is read once, then each member
    costs one request (or one streamed request for large members)."""

    def __init__(self, url: str, fetcher: Fetcher, head=None):
        self.url, self.fetcher = url, fetcher
        head = head or fetcher.head(url)
        if head is None:
            raise SourceError(f"{url} does not exist")
        self.size, self.modified = head
        try:
            zf = zipfile.ZipFile(_RangeReader(lambda a, b: fetcher.range(url, a, b), self.size))
        except (zipfile.BadZipFile, struct.error, ValueError) as e:
            raise SourceError(f"{url} is not a readable ZIP file: {e}") from e
        self.members = {i.filename: i for i in zf.infolist()}

    def __contains__(self, name: str) -> bool:
        return name in self.members

    def _start(self, info: zipfile.ZipInfo, head: bytes) -> int:
        if len(head) < 30 or head[:4] != b"PK\x03\x04":
            raise SourceError(f"{info.filename} in {self.url} has no local header where the directory says")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise SourceError(f"{info.filename} in {self.url} uses unsupported compression {info.compress_type}")
        n, m = struct.unpack("<HH", head[26:30])
        return info.header_offset + 30 + n + m

    def read(self, name: str) -> bytes:
        info = self.members[name]
        guess = 30 + 4 * len(info.filename) + len(info.extra) + 1024  # local header, generously
        end = min(self.size, info.header_offset + guess + info.compress_size)
        blob = self.fetcher.range(self.url, info.header_offset, end)
        start = self._start(info, blob) - info.header_offset
        if start + info.compress_size > len(blob):
            blob += self.fetcher.range(self.url, end, info.header_offset + start + info.compress_size)
        raw = blob[start:start + info.compress_size]
        try:
            data = zlib.decompress(raw, -15) if info.compress_type == zipfile.ZIP_DEFLATED else raw
        except zlib.error as e:
            raise SourceError(f"{name} in {self.url} did not decompress: {e}") from e
        if zlib.crc32(data) != info.CRC:
            raise SourceError(f"{name} in {self.url} failed its checksum")
        return data

    def lines(self, name: str):
        """The member's lines (bytes, without line ends) as they download."""
        info = self.members[name]
        head = self.fetcher.range(self.url, info.header_offset, min(self.size, info.header_offset + 30))
        start = self._start(info, head)
        r = self.fetcher.ranged(self.url, start, start + info.compress_size) if info.compress_size else None
        inflate = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
        crc, rest = 0, b""
        try:
            for chunk in (r.iter_content(1 << 20) if r is not None else ()):
                data = inflate.decompress(chunk) if inflate else chunk
                crc = zlib.crc32(data, crc)
                *done, rest = (rest + data).split(b"\n")
                for line in done:
                    yield line.rstrip(b"\r")
            if inflate:
                data = inflate.flush()
                crc = zlib.crc32(data, crc)
                *done, rest = (rest + data).split(b"\n")
                for line in done:
                    yield line.rstrip(b"\r")
        except (requests.RequestException, zlib.error) as e:
            raise SourceError(f"download of {name} from {self.url} failed: {e}") from e
        finally:
            if r is not None:
                r.close()
        if rest:
            yield rest.rstrip(b"\r")
        if crc != info.CRC:
            raise SourceError(f"{name} in {self.url} failed its checksum (download cut short?)")


# ---------------------------------------------------------------- analysis documents

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_RUN_TEXT = {_W + "t": None, _W + "tab": "\t", _W + "br": "\n", _W + "cr": "\n", _W + "noBreakHyphen": "-"}


def docx_lines(data: bytes) -> list[str]:
    """The lines of a .docx file: one per paragraph, split again at manual line breaks. Text comes from runs only,
    so the tab stops defined in a paragraph's properties (<w:pPr><w:tabs><w:tab .../>) add nothing."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as e:
        raise ValueError(f"unreadable Word file: {e}") from e
    lines = []
    for p in root.iter(_W + "p"):
        parts = []
        for run in p.iter(_W + "r"):
            for el in run:
                if el.tag in _RUN_TEXT:
                    parts.append(el.text or "" if _RUN_TEXT[el.tag] is None else _RUN_TEXT[el.tag])
        lines.extend("".join(parts).split("\n"))
    return lines


def html_lines(data: bytes) -> list[str]:
    """The lines of an HTML analysis (older sessions), breaking at block tags and <br>."""
    text = data.decode("utf-8", errors="replace")
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</?(p|div|tr|li|h\d|pre|table)\b[^>]*>", "\n", text)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).split("\n")


def document_lines(data: bytes) -> list[str]:
    if data[:4] == b"PK\x03\x04":
        return docx_lines(data)
    if re.match(rb"\s*(<!doctype|<html|<\?xml|<head|<body|<pre|<p\b)", data[:200], re.I):
        return html_lines(data)
    raise ValueError(f"not a Word or HTML document (starts {data[:8]!r})")


# Headings that open a list. "Support:", "SUPPORT: (Verified 9/9/2025)", "Opposition (Unless Amended)", "Support if
# amended (to prior version)", "Oppose:<tab>First Org". Lists of "Concerns" have no position and are skipped.
_HEADING = re.compile(r"""^(?:registered\s+)?
    (?P<word>support|opposition|oppose|opposed|neutral|concerns?)
    (?:\s*\(?\s*(?P<cond>if|unless)\s+amended\s*\)?)?
    (?:\s*\((?P<note>[^()]*)\))?
    \s*(?:[:\t]|$)(?P<rest>.*)$""", re.I | re.X)
# Headings that only announce the lists: "REGISTERED SUPPORT / OPPOSITION:", "SUPPORT AND OPPOSITION:".
_BANNER = re.compile(r"^(?:registered\s+)?support\s*(?:/|and)\s*opposition\s*:?\s*(?:\([^()]*\))?$", re.I)
# Whatever follows the lists in the layouts seen.
_AFTER = re.compile(r"""^(?:-+\s*end\s*-+|\*{3,}|(?:analysis\s+)?prepared\s+by\b|consultant\s*:|fn\s*:
    |related\s+legislation|prior\s+legislation|pending\s+legislation|related/prior
    |arguments?\s+in\s+(?:support|opposition)
    |dual[\s-]+referral|double[\s-]+referral|fiscal\s+effect|comments?\s*:|staff\s+comments|votes?\s*:
    |(?:assembly|senate|floor)\s+votes?\b|(?:assembly|senate)\s+floor\s+votes?\b|ayes\s*:|noes\s*:
    |no\s+vote\s+recorded|source\s*:|sponsor\s*:
    |amendments?\s*:|note\s*:|this\s+bill\b|existing\s+law\b|digest\b|purpose\s+of)""", re.I | re.X)
_LABEL = re.compile(r"^[A-Z][A-Z0-9 .,&'/()-]{2,}:(?:\s|$)")  # "ASSEMBLY FLOOR: 50-17, 9/8/25", "AYES:", "SUBJECT:"
_VERIFIED = re.compile(r"^\(\s*(?:verified\s*)?[\d/\s]+\)\s*", re.I)
_NONE = re.compile(r"""^(?:none
    |none\s+(?:received?|submitted|on\s+file|known|registered|at\s+this\s+time)(?:\s+at\s+this\s+time)?
    |no\s+(?:registered\s+)?(?:support|opposition|position)s?(?:\s+(?:received|on\s+file))?
    |there\s+is\s+no\s+(?:registered\s+)?(?:support|opposition)\s+on\s+file)\W*$""", re.I | re.X)
_COUNT = (r"(?:\d[\d,]*|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
          r"|several|numerous|many|multiple|various|hundreds|thousands|dozens)")
_PEOPLE = r"(?:private\s+|concerned\s+)?(?:individuals?|citizens|residents|persons|people|constituents)"
_INDIVIDUALS = re.compile(rf"""
    ^(?:(?:over|about|approximately|more\s+than|a\s+number\s+of)\s+)?{_COUNT}(?:\s+of)?\s+{_PEOPLE}\b.*$
    |^{_PEOPLE}\s*[-\u2013:(]?\s*{_COUNT}?\s*\)?\s*$""", re.I | re.X)
_PAREN = re.compile(r"\s*\(([^()]*)\)")
_SPONSOR = re.compile(r"^\s*(?:co-?\s*)?(?:sponsor|source)s?\b", re.I)
_AMENDED = re.compile(r"^\s*(?:if|unless)\s+amended\b", re.I)
# The same markers written after a dash or comma: "California Federation of Labor Unions - Sponsor", "Southern
# California Gas Company, unless amended".
_TRAILING = re.compile(r"""\s*[,\u2013\u2014-]\s*
    (?:(?P<sponsor>(?:co-?\s*)?(?:sponsor|source)s?)|(?P<amend>(?:if|unless)\s+amended))\s*$""", re.I | re.X)
# A heading run into the last name of the list before it: "Center for Ai and Digital Policy (CAIDP)Opposition".
_GLUED = re.compile(r"""^(?P<item>.*[)\].a-z])
    (?P<heading>(?:Support|Oppose|Opposition)(?:\s+(?:if|unless)\s+amended)?)\s*:?$""", re.X)
_DROPPED_NOTE = re.compile(r"^\s*(?:unreg(?:istered)?\.?|(?:to\s+|on\s+)?(?:a\s+)?(?:prior|previous)\s+version\b.*"
                           r"|verified\b.*)\s*$", re.I)
POSITION = {"support": "support", "opposition": "oppose", "oppose": "oppose", "opposed": "oppose", "neutral": "neutral"}
MAX_WORDS = 18  # longer items are prose, which ends a list


def _squash(s: str) -> str:
    return re.sub(r"[ \u00a0\u2000-\u200b\u202f\u205f\u3000]+", " ", s).strip(" \t")


def heading(line: str):
    """(position or None for "Concerns", inline text after the heading) if line opens a list, else None."""
    m = _HEADING.match(line)
    if not m:
        return None
    word = m["word"].lower()
    position = None if word.startswith("concern") else "amend" if m["cond"] else POSITION[word]
    return position, _VERIFIED.sub("", m["rest"].strip())


def clean_item(item: str):
    """(name, is_sponsor, amend_marker) for one list entry, or None for a non-entry ("None received", "Several
    Individuals"). Markers in parentheses are removed: sponsor/source, unless/if amended, UNREG, prior version."""
    item = re.sub(r"\s+", " ", item).strip()
    item = re.sub(r"^(?:[\u2022\u25cf\u25aa\u25e6\u2013\u2014*\u00b7-]+\s*|\d{1,3}[.)]\s+)", "", item)
    item = item.strip(" ;,:")
    sponsor = amend = False

    def note(m):
        nonlocal sponsor, amend
        text = m.group(1)
        if _SPONSOR.match(text):
            sponsor = True
        elif _AMENDED.match(text):
            amend = True
        elif not _DROPPED_NOTE.match(text):
            return m.group(0)
        return ""
    item = _PAREN.sub(note, item).strip(" ;,:")
    m = _TRAILING.search(item)
    if m:
        sponsor, amend = sponsor or bool(m["sponsor"]), amend or bool(m["amend"])
        item = item[:m.start()].strip(" ;,:")
    last = item.rsplit(" ", 1)[-1].rstrip(".")
    if item.endswith(".") and len(last) >= 5:
        item = item[:-1].rstrip()
    if not item or _NONE.match(item) or _INDIVIDUALS.match(item):
        return None
    return item, sponsor, amend


def parse_positions(lines: list[str]) -> list[tuple[str, str]]:
    """(organization, position) for each entry of the support and opposition lists, in document order, each
    organization once (its first entry). An empty list means the document has no lists, or only empty ones."""
    lines = [_squash(x) for x in lines]
    banners = [i for i, x in enumerate(lines) if _BANNER.match(x)]
    start = banners[-1] + 1 if banners else 0  # with a banner, a heading before it is prose
    found, seen, position = [], set(), False  # position False: not inside a list
    expanded = []
    for line in lines[start:]:
        m = _GLUED.match(line)
        expanded += [m["item"], m["heading"]] if m else [line]
    for line in expanded:
        if not line:
            continue
        head = heading(line)
        if head:
            position, line = head
            if not line:
                continue
        elif _BANNER.match(line) or _AFTER.match(line) or _LABEL.match(line) or line.endswith(":"):
            position = False
            continue
        if position is False:
            continue
        pieces = line.split(";") if ";" in line else [line]
        if any(len(p.split()) > MAX_WORDS for p in pieces):
            position = False
            continue
        for piece in pieces:
            entry = clean_item(piece)
            if position is None or entry is None:
                continue
            name, sponsor, amend = entry
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                found.append((name, "support" if sponsor else "amend" if amend else position))
    return found


# ---------------------------------------------------------------- bills and analyses

_BILL_ID = re.compile(r"^(\d{4})(\d{4})(\d)([A-Z]+)(\d+)$")
_IDENTIFIER = re.compile(r"^([A-Z]+)\s*0*(\d+)$")
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8}


def session_key(session: str, introduced: str | None) -> str | None:
    """"202520260" for "2025-2026 Regular Session"; "202520261" for its First Extraordinary Session. None if the
    session's kind can't be told. Without years in the name, the two-year session holding `introduced` (bills
    filed in December of an even year belong to the session that opens that month)."""
    years = re.search(r"\b(20\d\d)\s*-\s*(20\d\d)\b", session or "")
    if years:
        start, end = years.groups()
    elif introduced and re.match(r"\d{4}-", introduced):
        year, month = int(introduced[:4]), int(introduced[5:7] or 1)
        start = year if year % 2 else year + 1 if month == 12 else year - 1
        start, end = str(start), str(start + 1)
    else:
        return None
    text = (session or "").lower()
    if "extraordinary" in text or "special" in text:
        m = re.search(r"\b(\d+)(?:st|nd|rd|th)\b|\b(" + "|".join(_ORDINALS) + r")\b", text)
        if not m:
            return None
        return f"{start}{end}{m[1] or _ORDINALS[m[2]]}"
    return f"{start}{end}0" if "regular" in text or not text.strip() or years else None


def tracked(bills_dir: Path) -> dict[tuple[str, str, int], str]:
    """{(session key, measure type, number): record id} for the California records in bills_dir. A key that two
    records share is dropped rather than guessed."""
    found: dict[tuple[str, str, int], list[str]] = {}
    for path in sorted(Path(bills_dir).glob("ca-*.json")):
        rec = json.loads(path.read_text())
        m = _IDENTIFIER.match((rec.get("identifier") or "").replace(" ", "").upper())
        key = session_key(rec.get("session") or "", (rec.get("dates") or {}).get("introduced"))
        if m and key:
            found.setdefault((key, m[1], int(m[2])), []).append(path.stem)
    return {k: v[0] for k, v in found.items() if len(v) == 1}


def bill_key(bill_id: str):
    """("202520260", "SB", 53) for 202520260SB53, or None."""
    m = _BILL_ID.match(bill_id)
    return (m[1] + m[2] + m[3], m[4], int(m[5])) if m else None


def _unquote(field: str):
    if field == "NULL":
        return None
    return field[1:-1] if len(field) >= 2 and field[0] == field[-1] == "`" else field


def read_analysis_table(data: bytes) -> list[dict]:
    """The rows of BILL_ANALYSIS_TBL.dat. Raises SourceError if the layout has changed."""
    rows, ragged = [], 0
    for line in data.decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        fields = line.rstrip("\r").split("\t")
        if len(fields) != len(ANALYSIS_COLUMNS):
            ragged += 1
            continue
        row = dict(zip(ANALYSIS_COLUMNS, map(_unquote, fields)))
        if not bill_key(row["BILL_ID"] or "") or not re.match(r"\d{4}-\d\d-\d\d", row["ANALYSIS_DATE"] or "") \
                or not (row["SOURCE_DOC"] or "").endswith(".lob"):
            ragged += 1
            continue
        rows.append(row)
    if ragged > max(10, len(rows) // 100):
        raise SourceError(f"{ragged} rows of {ANALYSIS_TABLE} do not have the expected {len(ANALYSIS_COLUMNS)} "
                          f"columns (BILL_ID, ANALYSIS_DATE, SOURCE_DOC); the layout may have changed")
    return rows


def _newest_first(row: dict):
    return row["ANALYSIS_DATE"] or "", row["TRANS_UPDATE"] or "", int(row["ANALYSIS_ID"] or 0)


def _cache_path() -> Path | None:
    """Parsed lists by analysis, so a night reads only new analyses. Set CA_ANALYSIS_CACHE to use one (the
    nightly run keeps it in raw/, which is cached between runs); without it every analysis is read."""
    p = os.environ.get("CA_ANALYSIS_CACHE")
    return Path(p) if p else None


def _load_cache() -> dict:
    p = _cache_path()
    try:
        return json.loads(p.read_text()) if p and p.exists() else {}
    except ValueError:
        return {}


_ORG_WORDS = re.compile(r"\b(?:guild|association|voters|institute|coalition|council|union|alliance|society|foundation|"
                        r"center|network|league|project|action|fund|chamber|federation|inc|llc)\b", re.I)
_PERSON = re.compile(r"^[A-Z][a-z]+(?: [A-Z][a-z.'-]+){1,2}$")
_BRACKET = re.compile(r"^(.*?)[\s,]*\(([^()]*)\)$")


def _is_acronym_of(short: str, name: str) -> bool:
    """True if short starts with the name's first letter and its letters occur in order in the name."""
    letters = re.sub(r"[^a-z]", "", short.lower())
    rest = re.sub(r"[^a-z]", "", name.lower())
    if not letters or not rest or letters[0] != rest[0]:
        return False
    it = iter(rest)
    return all(ch in it for ch in letters)


def tidy_names(rows: list[dict]) -> list[dict]:
    """Drop a person named with an outside affiliation in brackets, and keep one row (the longer name) when two
    names differ only by a trailing bracketed acronym."""
    longer = set()
    for r in rows:
        m = _BRACKET.match(r["organization"])
        if m and m[1] and m[2] == m[2].upper() and any(c.isalpha() for c in m[2]):
            longer.add(m[1].casefold())
    kept = []
    for r in rows:
        name = r["organization"]
        m = _BRACKET.match(name)
        if m and m[1]:
            base, inner = m[1], m[2]
            if _PERSON.match(base) and not _ORG_WORDS.search(name) and not _is_acronym_of(inner, base):
                continue
        if name.casefold() in longer:
            continue
        kept.append(r)
    return kept


def pick_positions(rows: list[dict], bills: dict, read_doc, cache: dict | None = None) -> tuple[dict, dict]:
    """by_bill from analysis rows: a bill's rows come only from its newest analysis that has support or
    opposition lists (analyses are tried newest first, and the first with a non-empty list is used). An
    organization an earlier analysis named and the newest list dropped is therefore not shown. read_doc(row)
    returns the document's bytes; cache maps analysis id and update time to already parsed lists."""
    cache = {} if cache is None else cache
    per_bill: dict[str, list[dict]] = {}
    for row in rows:
        key = bill_key(row["BILL_ID"])
        if key in bills and (row["ACTIVE_FLG"] or "Y") != "N":
            per_bill.setdefault(bills[key], []).append(row)
    by_bill, stats = {}, {"analyses": sum(map(len, per_bill.values())), "read": 0, "unreadable": 0, "cached": 0,
                          "bills_with_analyses": len(per_bill)}
    for rid in sorted(per_bill):
        merged: dict[str, dict] = {}
        url = None
        for row in sorted(per_bill[rid], key=_newest_first, reverse=True):
            ck = f"{row['ANALYSIS_ID']}|{row.get('TRANS_UPDATE') or ''}"
            if ck in cache:
                found = [tuple(x) for x in cache[ck]]
                stats["cached"] += 1
            else:
                stats["read"] += 1
                try:
                    found = parse_positions(document_lines(read_doc(row)))
                except ValueError as e:
                    stats["unreadable"] += 1
                    print(f"California lobbying: skipped {row['SOURCE_DOC']} ({row['BILL_ID']}): {e}", file=sys.stderr)
                    continue
                cache[ck] = [list(x) for x in found]
            if not found:
                continue
            url = ANALYSIS_PAGE.format(bill_id=row["BILL_ID"])
            for org, pos in found:
                merged.setdefault(org.casefold(), {"organization": org, "position": pos,
                                                   "date": row["ANALYSIS_DATE"][:10], "lobbyist": None,
                                                   "source_url": url})
            break
        rows_out = tidy_names(list(merged.values()))
        if rows_out:
            by_bill[rid] = sorted(rows_out, key=lambda x: (x["organization"].casefold(), x["organization"]))
    if stats["unreadable"] > max(3, (stats["read"] + stats["cached"]) // 10):
        raise SourceError(f"{stats['unreadable']} of {stats['read']} analyses could not be read as Word or HTML")
    if stats["read"] + stats["cached"] >= 20 and not by_bill:
        raise SourceError(f"no support or opposition list found in {stats['read']} analyses; their layout may "
                          f"have changed")
    return by_bill, stats


def newest_daily(fetcher: Fetcher):
    """(url, head) of the most recently written pubinfo_daily_<Day>.zip, or None if none exists."""
    best = None
    for day in DAYS:
        url = DAILY_ZIP.format(day=day)
        head = fetcher.head(url)
        if head and head[1] and (best is None or head[1] > best[1][1]):
            best = (url, head)
    return best


def analysis_sources(bills: dict, fetcher: Fetcher) -> list[RemoteZip]:
    """The ZIPs to read: the newest daily file for the session it covers, and pubinfo_<year>.zip for any other
    tracked session."""
    sessions = sorted({key[0][:8] for key in bills})
    daily, daily_sessions = newest_daily(fetcher), set()
    zips = []
    if daily:
        z = RemoteZip(daily[0], fetcher, daily[1])
        if BILL_TABLE in z:
            daily_sessions = {(_unquote(line.split("\t", 1)[0]) or "")[:8]
                              for line in z.read(BILL_TABLE).decode("utf-8", "replace").split("\n") if line.strip()}
        if daily_sessions & set(sessions):
            zips.append(z)
    for years in sessions:
        if years not in daily_sessions:
            zips.append(RemoteZip(SESSION_ZIP.format(year=years[:4]), fetcher))
    return zips


def collect_positions(bills: dict, fetcher: Fetcher) -> tuple[dict, dict]:
    rows, origin = [], {}
    for z in analysis_sources(bills, fetcher):
        if ANALYSIS_TABLE not in z:
            count = z.read(BILL_TABLE).count(b"\n") if BILL_TABLE in z else 0
            if count >= YOUNG_SESSION:
                raise SourceError(f"{z.url} lists {count} bills but has no {ANALYSIS_TABLE}")
            continue  # a session with no bills, or no analyses, yet
        for row in read_analysis_table(z.read(ANALYSIS_TABLE)):
            if row["SOURCE_DOC"] not in z:
                if bill_key(row["BILL_ID"]) in bills:
                    raise SourceError(f"{row['SOURCE_DOC']}, named in {ANALYSIS_TABLE}, is missing from {z.url}")
                continue
            origin[row["ANALYSIS_ID"]] = z
            rows.append(row)
    rows = list({r["ANALYSIS_ID"]: r for r in rows}.values())  # sources cover different sessions; just in case
    cache = _load_cache()
    result = pick_positions(rows, bills, lambda row: origin[row["ANALYSIS_ID"]].read(row["SOURCE_DOC"]), cache)
    if _cache_path():
        _cache_path().parent.mkdir(parents=True, exist_ok=True)
        _cache_path().write_text(json.dumps(cache))
    return result


# ---------------------------------------------------------------- spending (Cal-Access Form 635)

_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})\b")


def _date(text: str):
    m = _DATE.match(text.strip())
    if not m:
        return None
    try:
        return date(int(m[3]), int(m[1]), int(m[2]))
    except ValueError:
        return None


def _columns(header: bytes, wanted: tuple[str, ...], table: str) -> dict[str, int]:
    names = header.decode("utf-8", errors="replace").lstrip("\ufeff").rstrip("\r").split("\t")
    missing = [c for c in wanted if c not in names]
    if missing:
        raise SourceError(f"column(s) {', '.join(missing)} not in the header of {table}: {str(names)[:300]}")
    return {c: names.index(c) for c in wanted}


def read_reports(lines) -> dict[str, dict]:
    """Form 635 reports for quarters ending in SPENDING_YEARS, from CVR_LOBBY_DISCLOSURE_CD lines (header first):
    {filing id: latest amendment}. Rows with extra tabs in later free-text fields still read correctly, since every
    column used comes before them."""
    lines = iter(lines)
    col = _columns(next(lines, b""), CVR_COLUMNS, "CVR_LOBBY_DISCLOSURE_CD")
    width = max(col.values()) + 1
    reports, seen = {}, 0
    for line in lines:
        if b"F635" not in line:
            continue
        f = line.decode("utf-8", errors="replace").split("\t")
        if len(f) < width or f[col["FORM_TYPE"]] != "F635":
            continue
        seen += 1
        thru = _date(f[col["THRU_DATE"]])
        if not thru or thru.year not in SPENDING_YEARS or not f[col["AMEND_ID"]].isdigit():
            continue
        fid, amend = f[col["FILING_ID"]].strip(), int(f[col["AMEND_ID"]])
        if fid not in reports or amend > reports[fid]["amend"]:
            reports[fid] = {"amend": amend, "filer": f[col["FILER_ID"]].strip(), "name": f[col["FILER_NAML"]].strip(),
                            "filed": _date(f[col["RPT_DATE"]]) or date.min,
                            "quarter": (thru.year, (thru.month + 2) // 3)}
    if not seen:
        raise SourceError("no Form 635 (F635) rows in CVR_LOBBY_DISCLOSURE_CD; its layout may have changed")
    return reports


def one_per_quarter(reports: dict[str, dict]) -> dict[str, dict]:
    """Keep one report per filer per quarter: the one filed last (then the higher filing id)."""
    best = {}
    for fid, r in reports.items():
        k = (r["filer"], r["quarter"])
        if k not in best or (r["filed"], int(fid) if fid.isdigit() else 0) > (
                reports[best[k]]["filed"], int(best[k]) if best[k].isdigit() else 0):
            best[k] = fid
    return {fid: reports[fid] for fid in best.values()}


def read_payments(lines, reports: dict[str, dict]) -> dict[str, float]:
    """{filing id: lines A+B+C+D} from SMRY_CD lines (header first), for the given reports' amendments."""
    lines = iter(lines)
    col = _columns(next(lines, b""), SMRY_COLUMNS, "SMRY_CD")
    width = max(col.values()) + 1
    wanted = {(fid, str(r["amend"])) for fid, r in reports.items()}
    totals: dict[str, float] = {}
    for line in lines:
        if b"\tF635\t" not in line:
            continue
        f = line.split(b"\t")
        if len(f) < width or f[col["FORM_TYPE"]] != b"F635" or f[col["LINE_ITEM"]].decode() not in PAYMENT_LINES:
            continue
        f = [x.decode("utf-8", errors="replace") for x in f]
        key = (f[col["FILING_ID"]].strip(), f[col["AMEND_ID"]].strip())
        if key not in wanted:
            continue
        try:
            amount = float(f[col["AMOUNT_A"]] or 0)
        except ValueError:
            raise SourceError(f"SMRY_CD amount {f[col['AMOUNT_A']]!r} is not a number") from None
        totals[key[0]] = totals.get(key[0], 0.0) + amount
    return totals


def norm_name(name: str) -> str:
    """The form names are compared in: case, apostrophes and punctuation dropped, "&" read as "and", and a
    trailing "; The" (Cal-Access style) moved to the front. Cal-Access writes some apostrophes as an inverted
    question mark (U+00BF)."""
    s = name.casefold().replace("&", " and ")
    s = re.sub(r"['\u2018\u2019`\u00bf]", "", s)
    s = " ".join(re.sub(r"[^\w]+", " ", s).split())
    return "the " + s[:-4] if s.endswith(" the") else s


def employer_totals(reports: dict[str, dict], payments: dict[str, float]) -> dict[str, float]:
    """{normalized filer name: total} over all the reports kept; filer ids that share a name are added up."""
    latest_name = {}
    for fid, r in sorted(reports.items(), key=lambda kv: (kv[1]["quarter"], kv[1]["filed"])):
        latest_name[r["filer"]] = r["name"]
    totals: dict[str, float] = {}
    for fid, r in reports.items():
        key = norm_name(latest_name[r["filer"]])
        if key:
            totals[key] = totals.get(key, 0.0) + payments.get(fid, 0.0)
    return totals


def last_quarter(reports: dict[str, dict]) -> tuple[int, int] | None:
    """The latest quarter with a real filing season (at least 100 reports), so one mistyped date can't move it."""
    counts: dict[tuple[int, int], int] = {}
    for r in reports.values():
        counts[r["quarter"]] = counts.get(r["quarter"], 0) + 1
    full = [q for q, n in counts.items() if n >= 100]
    return max(full) if full else (max(counts) if counts else None)


def spending_basis(quarter) -> str:
    months = {1: "March", 2: "June", 3: "September", 4: "December"}
    through = f"{months[quarter[1]]} {quarter[0]}" if quarter else "the latest quarter filed"
    return ("Form 635 Summary of Payments, lines A-D (payments to in-house employee lobbyists, payments to lobbying "
            f"firms, activity expenses, other payments to influence), added over quarterly reports for January 2025 "
            f"through {through}, latest amendment of each; all issues")


def match_spending(by_bill: dict, totals: dict[str, float], basis: str) -> dict[str, dict]:
    """Spending for each organization spelling in by_bill whose normalized name is a filer's."""
    out = {}
    for rows in by_bill.values():
        for row in rows:
            key = norm_name(row["organization"])
            if key in totals:
                out[row["organization"]] = {"amount": round(totals[key], 2), "period": SPENDING_PERIOD, "basis": basis}
    return dict(sorted(out.items(), key=lambda kv: (kv[0].casefold(), kv[0])))


def collect_spending(by_bill: dict, fetcher: Fetcher) -> tuple[dict, dict]:
    z = RemoteZip(CALACCESS, fetcher)
    for member in (CVR_MEMBER, SMRY_MEMBER):
        if member not in z:
            raise SourceError(f"{member} is not in {CALACCESS}")
    reports = read_reports(z.lines(CVR_MEMBER))
    kept = one_per_quarter(reports)
    payments = read_payments(z.lines(SMRY_MEMBER), kept)
    totals = employer_totals(kept, payments)
    spending = match_spending(by_bill, totals, spending_basis(last_quarter(kept)))
    return spending, {"reports": len(reports), "kept": len(kept), "with_amounts": len(payments),
                      "employers": len(totals)}


# ---------------------------------------------------------------- output

def write(out: Path, by_bill: dict, spending: dict | None) -> None:
    """Replace out in one step, so a failed run never leaves half a file."""
    kinds = ["positions"] + (["spending"] if spending is not None else [])
    doc = {"state": "CA",
           "source": SOURCE + ("; " + SPENDING_SOURCE if spending is not None else ""),
           "source_url": PUBINFO,
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": kinds,
           "note": NOTE + (SPENDING_NOTE if spending is not None else "") + ".",
           "by_bill": dict(sorted(by_bill.items()))}
    if spending is not None:
        doc["spending"] = spending
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    tmp.replace(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="California organizations' registered positions on tracked bills.")
    ap.add_argument("--bills", type=Path, default=BILLS, help="directory of bill records (default data/bills)")
    ap.add_argument("--out", type=Path, default=OUT, help="output file (default data/state_lobbying/ca.json)")
    ap.add_argument("--no-spending", action="store_true", help="skip the Cal-Access spending totals")
    args = ap.parse_args(argv)
    bills = tracked(args.bills)
    fetcher = Fetcher()
    try:
        by_bill, stats = collect_positions(bills, fetcher)
        spending, sstats = (None, {}) if args.no_spending else collect_spending(by_bill, fetcher)
    except (SourceError, requests.RequestException, OSError) as e:
        print(f"California lobbying: {e}. {args.out} was left as it was.", file=sys.stderr)
        return 1
    write(args.out, by_bill, spending)
    print(f"California lobbying: {sum(map(len, by_bill.values()))} organizations' positions on {len(by_bill)} of "
          f"{len(bills)} tracked bills ({stats['bills_with_analyses']} have analyses; {stats['read']} of "
          f"{stats['analyses']} analyses read, {stats['unreadable']} unreadable)"
          + (f"; spending for {len(spending)} organizations from {sstats['kept']} Form 635 reports"
             if spending is not None else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
