"""Illinois: committee witness slips from ilga.gov. Anyone may file a slip before a committee hearing on a bill
or amendment, as Proponent, Opponent or No Position, giving a name, a "Firm, Business Or Agency" and whom
they represent. Slips are the main public record of who backs or fights a bill in Illinois; the Secretary of
State's lobbyist reports name subject matter, not bills.

Endpoints, all on www.ilga.gov (checked 2026-12-09; robots.txt allows them and asks for a 10 s crawl delay):
1. /Legislation/RegularSession/HB?SessionId=114 (the "House Bills" link on /Legislation/) lists every bill of
   that type in the session with its LegId, in one page (2 MB for 4,250 Senate bills). The site's 100-bill
   range pages are not used: a range it does not list (SB 4201-4300) silently returns SB 1-100 instead.
2. /Legislation/BillStatus/WitnessSlips?GAID=18&DocNum=35&DocTypeID=HB&LegId=155693&SessionID=114 links every
   version that takes slips (the bill and each amendment, each by LegDocId), the "Save Text File" export, and
   the slip counts of the version shown. Without the right LegId it answers HTTP 500.
3. /Legislation/BillStatus/ExportWitnessSlips?legdocid=195459&legislationname=HB0035 is that export: every slip
   on one version, across all its hearings. Pipe-delimited text, CRLF, no quoting, header
   Legislation|Name|Firm|Representation|Position|Committee|ScheduledDateTime and rows like
   HB0035|<name>|<firm>|<representing>|Proponent|Insurance|2025-03-11 14:00. Position is Proponent, Opponent
   or No Position On Merits. The export has no testimony type. An amendment's export also carries the bill's name.
   The open-source scraper tyler-morales/ilga-graph reads the same export from my.ilga.gov (identical bytes).
The file repository https://ftp.ilga.gov/, which robots.txt asks automated clients to prefer, has bill status
XML and texts but no witness slips.

ilga.gov sends its certificate without the Sectigo intermediate that issued it. The intermediate is shipped in
tracker/certs/ and appended to certifi's roots, so verification stays on.

Output: data/state_lobbying/il.json. by_bill holds one row per organization per bill: the "Representing" entry, with
the position of its latest slip on the bill or any of its amendments. When "Representing" is blank the firm is used,
but a public body, school, college or hospital there is usually where the filer works (state employees filed for
HB 4980 with "DHS" as their firm), so it is used only if some slip names it under "Representing"; companies whose
employees filed that way are listed in lobbying_il_curated.json. A lobbyist who types their own name under
"Representing" speaks for their firm if they name it there on another slip.
At one hearing the position most slips give wins; a tie is settled by all the organization's slips on the bill, and if
that is a tie too the row says neutral, with a "comment". When the latest position is neutral and it supported or
opposed the bill at an earlier hearing, `earlier` holds that side and the last hearing it took it at:
{"position": "oppose", "until": "2026-03-24"}.
"lobbyist" is any other firm that filed for it, often a contract lobbyist; filers' names are not kept.
Slips from people who represent only themselves are counted, per bill and position, under "individuals".

lobbying_il_curated.json holds what no rule can tell, each with its reason: bills that became AI bills by amendment,
whose earlier slips are about something else (SB 1920 was about American Sign Language); amendments that were tabled
for a different one; and entries whose "Representing" describes people instead of naming their organization. Slips
on an amendment that was replaced by a later draft of the same proposal are kept.
Usage: python -m tracker.lobbying_il [--bills DIR] [--out FILE]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import certifi
import requests
from bs4 import BeautifulSoup

from .files import lost_bills
from .orgs import is_org, state_key

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills"
OUT = ROOT / "data" / "state_lobbying" / "il.json"
CERTS = Path(__file__).resolve().parent / "certs"
CURATED = Path(__file__).with_name("lobbying_il_curated.json")
BASE = "https://www.ilga.gov"
LANDING = f"{BASE}/Legislation/"
ROBOTS = f"{BASE}/robots.txt"
AGENT = "ai-policy-tracker"
MIN_DELAY = 1.0  # seconds between requests when robots.txt asks for less
RETRY_WAITS = (30, 90)  # seconds before the second and third tries of a request that failed in transit or with 5xx
# General Assembly -> (GaId, SessionId) as the site's own links give them. Checked 2026-12-09; the GA that
# /Legislation/ currently lists is read from that page, so only past GAs need an entry here.
GA_IDS = {104: (18, 114)}
SOURCE = "Illinois General Assembly, committee witness slips"
NOTE = ("Positions come from witness slips filed for committee hearings on the bill or its amendments "
        "(proponent = support, opponent = oppose, no position = neutral). Each organization is shown with its position "
        "at the latest hearing it filed for. People who filed only for themselves are left out.")
COLUMNS = ("Name", "Firm", "Representation", "Position", "ScheduledDateTime")  # the ones read
# The export writes "No Position On Merits"; the page's tab says "No Position".
POSITIONS = {"proponent": "support", "opponent": "oppose", "no position on merits": "neutral", "no position": "neutral"}
TABS = {"support": "prop", "oppose": "opp", "neutral": "nopos"}
WHEN_RE = re.compile(r"(\d{4}-\d\d-\d\d)(?: (\d\d:\d\d))?")
# Words that describe a person rather than name an organization. A "Representing" or firm entry whose words
# (of three letters or more) all come from here, such as "Self", "Educator", "Business owner", "self only" or
# "Sv parent", means the filer speaks for themselves. Drawn from the 2025-2026 slips on tracked bills.
PERSONAL = {"self", "myself", "individual", "individually", "personal", "personally", "private", "concerned",
            "only", "own", "behalf", "citizen", "citizens", "resident", "residents", "constituent", "voter",
            "taxpayer", "person", "persons", "people", "public", "member", "community", "parent", "parents",
            "mother", "father", "mom", "dad", "grandparent", "family", "student", "students", "teacher",
            "teachers", "educator", "educators", "kindergarten", "school", "education", "retired", "retiree",
            "homeowner", "landlord", "tenant", "renter", "business", "owner", "small", "employed", "consumer",
            "patient", "caregiver", "veteran", "worker", "workers", "employee", "social", "lcsw", "lsw", "lcpc",
            "therapist", "therapists", "counselor", "nurse", "physician", "doctor", "advocate", "survivor", "consultant"}
# What filers write when "Representing" says nothing or points back to the firm ("Organization"), and bare
# legal suffixes that name nothing ("LLc"). The firm is used instead.
BLANK = {"", "n a", "na", "none", "no", "nothing", "not applicable", "x", "null", "organization", "company",
         "employer", "my employer", "same", "same as above", "see above", "firm", "agency", "llc", "inc", "ltd",
         "corp"}
# Words that mark a filer's name as an organization's, as when a slip is filed in the name of the association.
ORG_WORDS = {"association", "assn", "council", "coalition", "union", "society", "foundation", "alliance",
             "center", "institute", "chamber", "network", "committee", "league", "federation", "inc", "llc",
             "corp", "corporation", "company", "group", "partners", "department", "office", "county", "city",
             "village", "district", "board", "commission", "university", "college", "hospital", "church", "fund",
             "trust", "agency", "services", "pbc", "research"}
# Organizations whose names are made only of words that describe people.
PLAIN_WORD_ORGS = {"public citizen"}
# A firm that is a public body, school, college or hospital: with "Representing" blank, usually the filer's workplace.
WORKPLACE = re.compile(
    r"\b(city|village|town|township|state|dep(artmen)?t|bureau|office|library|elementary|middle school|high school|schools?|"
    r"academy|usd|cusd|ccsd|cps|unit \d+|universit(y|ies)|colleges?|hospitals?|medical center|health (system|care)|healthcare|"
    r"medicine|human services|dhs|dcfs|hfs|idva|idph|cms|wgu|d ?\d{2,3})\b|\b(district|dist)\b(?! council)|"
    r"^county of\b|^(?!.*\b(of|in)\b).*\bcounty$|\bhealth and family serv", re.I)
# ... unless its name says it is people joined together: a teachers' union, a hospital association, a college of
# physicians, a church, a residents' group.
JOINED = re.compile(r"\b(associat\w*|assoc|assn|union|council|coalition|alliance|federation|society|network|chamber|league|conference|"
                    r"afscme|foundation|committee|local \d+|project|parents?|families|consortium|caucus|church|"
                    r"(academy|college) of (\w+ ){0,4}(physicians?|surgeons|pediatrics|dentistry|gynecologists|nurs\w+))\b", re.I)
# A filer who gives their office with their name speaks for the body: "Michael Inman-- Mayor of Macomb".
OFFICER = re.compile(r"\b(mayor|village president|city manager|superintendent|sheriff|president|chancellor)\b", re.I)
TITLES = {"jr", "sr", "ii", "iii", "iv", "dr", "mr", "mrs", "ms", "md", "phd", "rn", "esq", "jd", "cpa"}


class SourceError(Exception):
    pass


def clean(s: str | None) -> str:
    return " ".join((s or "").split())


def _norm(s: str) -> str:
    """Lower case, apostrophes dropped, other punctuation turned into spaces: "N/A" -> "n a", "O'Brien" -> "obrien"."""
    return " ".join(re.findall(r"[a-z0-9]+", re.sub(r"['\u2019`]", "", s.casefold())))


def is_blank(value: str) -> bool:
    return _norm(value) in BLANK


def org_key(org: str) -> str:
    """What one bill's slips are grouped by: case, punctuation, "of"/"the"/"and", a parenthetical and a legal
    suffix aside, so "ACLU-IL" and "ACLU of IL", or "APCIA Inc" and "APCIA (American ...)", are one."""
    words = _norm(re.sub(r"\([^)]*\)", " ", org)).split()
    return " ".join(w for w in words if w not in {"of", "the", "and", "inc", "llc", "ltd", "corp", "pbc"}) or _norm(org)


def own_name(value: str, name: str) -> bool:
    """True if value is the filer's own name: every word is a word of the name, an initial, or a short form of a
    word of the name ("Steve" for Steven), and at least one full word matches. "B. Kharpak" for Boris Kharpak
    and "Tomas J. Brandt" for Tomas Brandt match; "Brandt Consulting" does not."""
    n = [w for w in _norm(name).split() if w not in TITLES]
    if ORG_WORDS & set(n):  # filed under an organization's name, not a person's
        return False
    v = [w for w in _norm(value).split() if w not in TITLES and w not in PERSONAL]  # "Jane Doe, parent"
    exact = 0
    for w in v:
        if w in n:
            exact += len(w) > 1
        elif len(w) > 1 and not any(len(x) >= 3 and len(w) >= 3 and (x.startswith(w) or w.startswith(x))
                                    for x in n):
            return False
    return exact > 0


def is_self(value: str, name: str) -> bool:
    """True if value says the filer speaks only for themselves: words that describe a person ("Self", "Retired
    teacher"), a slip of the finger in "Self" ("Salf"), or the filer's own name."""
    if _norm(value) in PLAIN_WORD_ORGS:
        return False
    words = [w for w in _norm(value).split() if len(w) > 2 and w not in ("and", "the")]
    if words and set(words) <= PERSONAL:
        return True
    if len(words) == 1 and _one_slip(words[0], "self") and not value.strip().isupper():  # but "SELC" is an acronym
        return True
    return own_name(value, name)


def _one_slip(typed: str, word: str) -> bool:
    """True if one wrong, missing, extra or swapped letter turns word into typed: "salf", "selfu", "sefl"."""
    if len(typed) == len(word):
        wrong = [i for i in range(len(word)) if typed[i] != word[i]]
        return len(wrong) == 1 or (len(wrong) == 2 and wrong[1] == wrong[0] + 1
                                   and typed[wrong[0]] == word[wrong[1]] and typed[wrong[1]] == word[wrong[0]])
    short, long = sorted((typed, word), key=len)
    return len(long) == len(short) + 1 and any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def without_self(value: str) -> str:
    """"Self, Carmenta Education" and "Love is Key Counseling PLLC; Self" name an organization next to the filer."""
    parts = [p.strip() for p in re.split(r"[;,]", value)]
    if len(parts) > 1 and any(_norm(p) in ("self", "myself") for p in parts):
        return ", ".join(p for p in parts if p and _norm(p) not in ("self", "myself"))
    return value


def group_key(org: str) -> str:
    """What one bill's slips are grouped by: the key its organization page uses, less small words."""
    return org_key(state_key(org, "IL"))


def load_curated(path: Path = CURATED) -> dict:
    """lobbying_il_curated.json as {"since": {bill: first date kept}, "skip": {LegDocId, ...}, "entries": {(bill, firm,
    representing): organization or None}, "employers": {group key, ...}}, firm and representing in lower case."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {"since": {b: e["ai_added"] for b, e in doc["became_ai_bills"].items()},
                "skip": {int(e["legdocid"]) for e in doc["dropped_amendments"]},
                "entries": {(e["bill"], e["firm"].casefold(), e["representing"].casefold()): e["organization"] for e in doc["entries"]},
                "employers": {group_key(n) for n in doc["employers"]}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as err:
        raise SourceError(f"{path} could not be read: {err!r}") from err


def who_is_named(slips: list[dict]) -> dict:
    """What the slips of every bill together show: "named", the organizations given under "Representing", and
    "speakers", each filer with the firm they said there that they represent."""
    named, speakers = set(), set()
    for s in slips:
        org = clean(s["representing"])
        if is_blank(org) or is_self(org, s["name"]):
            continue
        key = group_key(org)
        named.add(key)
        if group_key(s["firm"] or "-") == key or org_key(s["firm"]) == org_key(org):
            speakers.add((_norm(s["name"]), key))
    return {"named": named, "speakers": speakers}


NOBODY: dict = {"named": frozenset(), "speakers": frozenset(), "employers": frozenset()}


def organization(name: str, firm: str, representing: str, known: dict = NOBODY) -> str | None:
    """The organization a slip speaks for: "Representing" when it names one, else the firm when "Representing"
    says nothing and the firm is not just where the filer works. None when the filer represents only themselves; an
    explicit "Self" in "Representing" wins over the firm, which is then usually the filer's employer (a school
    district, say), not a principal. `known` is who_is_named() of all slips, with the curated employers."""
    value, firm = without_self(clean(representing)), clean(firm)
    key = group_key(firm) if firm and not is_blank(firm) and not is_self(firm, name) else None
    speaks = key is not None and (_norm(name), key) in known["speakers"]
    if not is_blank(value):
        if not is_self(value, name):
            return value if is_org(value, "IL") else None
        return firm if speaks and own_name(value, name) else None
    if key is None or not is_org(firm, "IL") or sum(c.isalnum() for c in firm) < 3:  # "ba"
        return None
    workplace = key in known.get("employers", ()) or (WORKPLACE.search(firm) and not JOINED.search(firm))
    return None if workplace and key not in known["named"] and not speaks and not OFFICER.search(name) else firm


# --- robots.txt -------------------------------------------------------------------------------------------

def robots_policy(text: str, agent: str = AGENT) -> tuple[list[tuple[bool, str]], float | None]:
    """(rules, crawl delay) for agent: every group that names it, else every "*" group, merged as RFC 9309 says.
    Python's robotparser reads only the first "*" group, and ilga.gov puts its Crawl-delay in a second one."""
    groups: list[tuple[list[str], list[tuple[str, str]]]] = []
    in_agents = False
    for raw in text.splitlines():
        key, sep, value = raw.split("#", 1)[0].partition(":")
        if not sep:
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if not in_agents:
                groups.append(([], []))
                in_agents = True
            groups[-1][0].append(value.lower())
        elif groups:
            in_agents = False
            groups[-1][1].append((key, value))
    mine = [g for g in groups if agent.lower() in g[0]] or [g for g in groups if "*" in g[0]]
    rules, delays = [], []
    for _, lines in mine:
        for key, value in lines:
            if key in ("allow", "disallow") and value:
                rules.append((key == "allow", value))
            elif key == "crawl-delay":
                try:
                    delays.append(float(value))
                except ValueError:
                    pass
    return rules, (max(delays) if delays else None)


def allowed(rules: list[tuple[bool, str]], path: str) -> bool:
    """The longest matching rule decides and Allow wins a tie; * matches anything and a final $ ends the path."""
    best = None
    for allow, pattern in rules:
        regex = "".join(".*" if c == "*" else "$" if c == "$" and i == len(pattern) - 1 else re.escape(c)
                        for i, c in enumerate(pattern))
        if re.match(regex, path):
            if best is None or (len(pattern), allow) > best:
                best = (len(pattern), allow)
    return best is None or best[1]


# --- fetching ---------------------------------------------------------------------------------------------

def ca_bundle() -> str:
    """A CA file holding certifi's roots plus the intermediates in tracker/certs/, removed when the run ends."""
    extra = sorted(CERTS.glob("*.pem"))
    if not extra:
        raise SourceError(f"no intermediate certificate in {CERTS}")
    fd, path = tempfile.mkstemp(prefix="ilga-ca-", suffix=".pem")
    with os.fdopen(fd, "w") as f:
        f.write(Path(certifi.where()).read_text())
        for p in extra:
            f.write("\n" + p.read_text())
    return path


class Fetcher:
    """GETs from www.ilga.gov with verified TLS, obeying robots.txt and its crawl delay (at least MIN_DELAY)."""

    def __init__(self, session: requests.Session | None = None, verify: str | None = None):
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = AGENT
        self.verify = verify
        self.rules: list[tuple[bool, str]] = []
        self.delay, self.last, self.count = MIN_DELAY, None, 0
        r = self._get(ROBOTS)
        if r.status_code == 200:
            self.rules, delay = robots_policy(r.content.decode("utf-8-sig", errors="replace"))
            self.delay = max(MIN_DELAY, delay or 0)
        elif not 400 <= r.status_code < 500:  # RFC 9309: 4xx means no rules; anything else, stay away
            raise SourceError(f"{ROBOTS} answered HTTP {r.status_code}")

    def _get(self, url: str) -> requests.Response:
        err: object = None
        for attempt in range(len(RETRY_WAITS) + 1):
            if attempt:
                time.sleep(RETRY_WAITS[attempt - 1])
            elif self.last is not None:
                wait = self.last + self.delay - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            self.last = time.monotonic()
            self.count += 1
            try:  # verify goes on each call: REQUESTS_CA_BUNDLE would override a session-wide setting
                r = self.session.get(url, timeout=(30, 120), verify=self.verify or True)
            except requests.exceptions.SSLError as e:
                raise SourceError(
                    f"TLS verification failed for {url} ({e}). If ilga.gov's certificate now comes from a different "
                    f"intermediate, add that intermediate to {CERTS}: its URL is the CA Issuers entry of the "
                    "certificate's Authority Information Access extension") from e
            except requests.RequestException as e:
                err = e
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                err = f"HTTP {r.status_code}"
                continue
            return r
        raise SourceError(f"could not download {url}: {err}")

    def get(self, url: str) -> str:
        u = urlparse(url)
        if not allowed(self.rules, u.path + (f"?{u.query}" if u.query else "")):
            raise SourceError(f"robots.txt disallows {url}")
        r = self._get(url)
        if r.status_code != 200:
            raise SourceError(f"{url} answered HTTP {r.status_code}")
        try:
            return r.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            return r.content.decode("cp1252", errors="replace")


# --- bills and pages --------------------------------------------------------------------------------------

def ga_number(session: str) -> int | None:
    """104 for "104th General Assembly"; None for special sessions, which have their own numbering."""
    if "special" in session.lower():
        return None
    m = re.search(r"(\d+)(?:st|nd|rd|th) General Assembly", session)
    return int(m.group(1)) if m else None


def tracked(bills_dir: Path) -> dict[str, tuple[int, str, int]]:
    """Illinois record id -> (General Assembly, doc type, number), from each record's identifier and session.
    Records that cannot be placed, or that share a bill with another record, are left out."""
    found: dict[tuple[int, str, int], list[str]] = {}
    for p in sorted(Path(bills_dir).glob("il-*.json")):
        d = json.loads(p.read_text())
        m = re.fullmatch(r"([A-Z]+)0*(\d+)", re.sub(r"\s+", "", (d.get("identifier") or "").upper()))
        ga = ga_number(d.get("session") or "")
        if m and ga:
            found.setdefault((ga, m.group(1), int(m.group(2))), []).append(p.stem)
    return {rids[0]: key for key, rids in found.items() if len(rids) == 1}


def _query(href: str) -> tuple[str, dict[str, str]]:
    u = urlparse(href)
    return u.path, {k.lower(): v[0] for k, v in parse_qs(u.query).items()}


def parse_ga(html: str) -> tuple[int, int, int] | None:
    """(GA, GaId, SessionId) for the General Assembly that /Legislation/ lists."""
    m = re.search(r"Bills and Resolutions - (\d+)(?:st|nd|rd|th) General Assembly", html)
    q = re.search(r"GaId=(\d+)&(?:amp;)?SessionId=(\d+)", html)
    return (int(m.group(1)), int(q.group(1)), int(q.group(2))) if m and q else None


def index_url(doc_type: str, sid: int) -> str:
    return f"{BASE}/Legislation/RegularSession/{doc_type}?SessionId={sid}"


def parse_leg_ids(html: str, gaid: int, sid: int) -> dict[tuple[str, int], int]:
    """(doc type, number) -> LegId, from the bill status links on a bill-list page."""
    out = {}
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        path, q = _query(a["href"])
        if path.rstrip("/").lower() != "/legislation/billstatus":
            continue
        if q.get("gaid") != str(gaid) or q.get("sessionid") != str(sid):
            continue
        try:
            out[(q["doctypeid"].upper(), int(q["docnum"]))] = int(q["legid"])
        except (KeyError, ValueError):
            continue
    return out


def tab_url(doc_type: str, number: int, legid: int, gaid: int, sid: int, **extra) -> str:
    q = {"GAID": gaid, "DocNum": number, "DocTypeID": doc_type, "LegId": legid, "SessionID": sid, **extra}
    return f"{BASE}/Legislation/BillStatus/WitnessSlips?{urlencode(q)}"


def export_url(legdocid: int, name: str) -> str:
    return f"{BASE}/Legislation/BillStatus/ExportWitnessSlips?{urlencode({'legdocid': legdocid, 'legislationname': name})}"


def parse_versions(html: str) -> tuple[list[tuple[int, str]], int, str, dict[str, int]]:
    """From a bill's witness-slip page: [(LegDocId, label)] for the bill and each amendment, the LegDocId the
    page shows (the bill itself), the export's legislationname, and that version's slip counts by position."""
    soup = BeautifulSoup(html, "html.parser")
    shown = name = None
    versions: dict[int, str] = {}
    for a in soup.find_all("a", href=True):
        path, q = _query(a["href"])
        path = path.rstrip("/").lower()
        if path.endswith("/billstatus/exportwitnessslips") and "legdocid" in q:
            shown, name = int(q["legdocid"]), q.get("legislationname", "")
        elif path.endswith("/billstatus/witnessslips") and "legdocid" in q and "tabname" not in q:
            versions.setdefault(int(q["legdocid"]), clean(a.get_text()))
    if shown is None or not name:
        raise SourceError("no export link on the witness slip page; its layout may have changed")
    versions.setdefault(shown, name)
    text = clean(soup.get_text(" "))
    counts = {}
    for label, position in (("Proponents", "support"), ("Opponents", "oppose"), ("No Position", "neutral")):
        m = re.search(rf"{label}: (\d+)", text)
        if m:
            counts[position] = int(m.group(1))
    return sorted(versions.items()), shown, name, counts


def parse_export(text: str) -> tuple[list[dict], int]:
    """(slips, unreadable lines) from one export. Raises SourceError if the header has changed."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    header = [clean(h) for h in lines[0].split("|")] if lines else []
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise SourceError(f"column(s) {', '.join(missing)} not in the export header {(lines or [''])[0][:200]!r}")
    slips, bad = [], 0
    for line in lines[1:]:
        fields = line.split("|")
        if len(fields) != len(header):  # a "|" inside a name or firm shifts the columns; don't guess
            bad += 1
            continue
        row = {h: clean(v) for h, v in zip(header, fields)}
        position = POSITIONS.get(row["Position"].casefold())
        when = WHEN_RE.fullmatch(row["ScheduledDateTime"])
        if not position or not when:
            bad += 1
            continue
        slips.append({"name": row["Name"], "firm": row["Firm"], "representing": row["Representation"],
                      "position": position, "when": f"{when.group(1)} {when.group(2) or '00:00'}"})
    return slips, bad


# --- summarizing ------------------------------------------------------------------------------------------

TIED = "Filed for and against, or with no position, in equal numbers."


def latest(slips: list[dict]) -> list[dict]:
    """The slips that hold a filer's latest position: those from the latest hearing (on the bill itself if it
    and an amendment were heard together) that share its majority position. A tie there goes to the position most of
    its slips on the bill give. Empty if that is a tie too."""
    top = max(s["when"] for s in slips)
    at = [s for s in slips if s["when"] == top]
    at = [s for s in at if s["on_bill"]] or at
    ranked = Counter(s["position"] for s in at).most_common()
    first = [p for p, n in ranked if n == ranked[0][1]]
    if len(first) > 1:
        overall = Counter(s["position"] for s in slips)
        most = max(overall[p] for p in first)
        first = [p for p in first if overall[p] == most]
        if len(first) > 1:
            return []
    return sorted((s for s in at if s["position"] == first[0]), key=lambda s: s["url"])


def summarize(slips: list[dict], known: dict = NOBODY, entries: dict | None = None) -> tuple[list[dict], dict[str, int]]:
    """One bill's slips -> (a row per organization, the count of individuals by latest position). `entries` are the
    bill's curated ones: (firm, representing) in lower case -> the organization, or None for a person."""
    orgs: dict[str, list[dict]] = {}
    people: dict[str, list[dict]] = {}
    for s in slips:
        filed = (s["firm"].casefold(), s["representing"].casefold())
        org = entries[filed] if entries and filed in entries else organization(s["name"], s["firm"], s["representing"], known)
        if org:
            orgs.setdefault(group_key(org), []).append({**s, "org": org})
        elif _norm(s["name"]):
            people.setdefault(_norm(s["name"]), []).append(s)
    rows = []
    for key in sorted(orgs):
        won = latest(orgs[key])
        tied = not won
        if tied:  # keep the organization, without choosing a side for it
            top = max(s["when"] for s in orgs[key])
            won = sorted((s for s in orgs[key] if s["when"] == top), key=lambda s: s["url"])
        position = "neutral" if tied else won[0]["position"]
        # The lobbyist is any other firm that filed for the organization at that hearing, often a contract
        # lobbying firm. Filers' own names are not kept: many are members or staff, not lobbyists.
        firms = sorted({s["firm"] for s in won if not is_blank(s["firm"]) and not is_self(s["firm"], s["name"])
                        and group_key(s["firm"]) != key}, key=str.casefold)
        row = {"organization": Counter(s["org"] for s in orgs[key]).most_common(1)[0][0],
               "position": position, "date": won[0]["when"][:10],
               "lobbyist": "; ".join(firms) or None, "source_url": won[0]["url"]}
        if position == "neutral":
            earlier = [s for s in orgs[key] if s["when"][:10] < row["date"]]
            for day in sorted({s["when"][:10] for s in earlier}, reverse=True):
                then = latest([s for s in earlier if s["when"][:10] <= day])
                if then and then[0]["position"] != "neutral":
                    row["earlier"] = {"position": then[0]["position"], "until": day}
                    break
        if tied:
            row["comment"] = TIED
        rows.append(row)
    counts = {"support": 0, "oppose": 0, "neutral": 0}
    for group in people.values():
        won = latest(group)
        if won:
            counts[won[0]["position"]] += 1
    return rows, counts


def legdocid(slip: dict) -> int | None:
    """The version of the bill a slip was filed on, from its page address."""
    m = re.search(r"[?&]legdocid=(\d+)", slip["url"])
    return int(m.group(1)) if m else None


def bill_slips(fetcher: Fetcher, doc_type: str, number: int, legid: int, gaid: int, sid: int,
               warn=lambda msg: None) -> tuple[list[dict], int]:
    """Every slip on a bill and its amendments, each marked with its version and page, plus unreadable lines."""
    page = tab_url(doc_type, number, legid, gaid, sid)
    versions, own, name, counts = parse_versions(fetcher.get(page))
    slips, bad = [], 0
    for legdocid, _label in versions:
        got, unreadable = parse_export(fetcher.get(export_url(legdocid, name)))
        bad += unreadable
        if legdocid == own and counts:
            have = Counter(s["position"] for s in got)
            if any(have[p] != n for p, n in counts.items()):
                warn(f"{name}: the page counts {counts} but the export has {dict(have)} readable slips")
        for s in got:
            s["on_bill"] = legdocid == own
            s["url"] = tab_url(doc_type, number, legid, gaid, sid, legdocid=legdocid, tabname=TABS[s["position"]])
        slips += got
    return slips, bad


REFRESH_DAYS = 7  # a bill's slips are re-read weekly, or sooner when the bill has moved recently


def collect(fetcher: Fetcher, bills: dict[str, tuple[int, str, int]], warn=lambda msg: None,
            progress=lambda msg: None, cache: dict | None = None, fresh: set[str] = frozenset(),
            save=lambda cache: None, curated: dict | None = None) -> tuple[dict, dict]:
    """(by_bill, individuals) for the tracked bills. With a cache (rid -> {"at", "slips"}), bills read within
    REFRESH_DAYS are not read again unless they are in fresh (bills with a recent official action): robots.txt
    asks for 10 s between requests, so a full read takes most of an hour."""
    cache = {} if cache is None else cache
    curated = curated or load_curated()  # read before the hour of requests
    now = datetime.now(timezone.utc)

    def stale(rid: str) -> bool:
        c = cache.get(rid)
        return rid in fresh or not c or (now - datetime.fromisoformat(c["at"])).days >= REFRESH_DAYS
    ids = dict(GA_IDS)
    if {ga for ga, _, _ in bills.values()} - set(ids):
        current = parse_ga(fetcher.get(LANDING))
        if current:
            ids.setdefault(current[0], current[1:])
    missing = sorted({ga for ga, _, _ in bills.values()} - set(ids))
    if missing:  # fail rather than drop a whole General Assembly's bills from the output
        raise SourceError(f"no GaId/SessionId known for General Assembly {missing}; add it to GA_IDS from the "
                          "links on that Assembly's bill pages")
    legids: dict[tuple[int, str, int], int] = {}
    for ga, doc_type in sorted({(ga, t) for rid, (ga, t, _) in bills.items() if stale(rid)}):
        gaid, sid = ids[ga]
        found = {(ga, t, n): legid for (t, n), legid in
                 parse_leg_ids(fetcher.get(index_url(doc_type, sid)), gaid, sid).items() if t == doc_type}
        if not found:
            raise SourceError(f"no bill links on {index_url(doc_type, sid)}; its layout may have changed")
        legids.update(found)
    read: dict[str, list[dict]] = {}
    by_bill, individuals, total, bad = {}, {}, 0, 0
    for i, (rid, (ga, doc_type, number)) in enumerate(sorted(bills.items()), 1):
        if not stale(rid):
            slips, unreadable = cache[rid]["slips"], 0
        else:
            legid = legids.get((ga, doc_type, number))
            if legid is None:
                warn(f"{rid}: {doc_type} {number} is not on the bill list of General Assembly {ga}")
                if rid not in cache:
                    continue
                slips, unreadable = cache[rid]["slips"], 0  # the list left it out tonight; its slips are still the record
            else:
                slips, unreadable = bill_slips(fetcher, doc_type, number, legid, *ids[ga], warn=warn)
                cache[rid] = {"at": now.isoformat(), "slips": slips}
                save(cache)  # a read that is cut off keeps the bills it got through
        total, bad = total + len(slips), bad + unreadable
        read[rid] = [s for s in slips if s["when"][:10] >= curated["since"].get(rid, "") and legdocid(s) not in curated["skip"]]
        progress(f"{i}/{len(bills)} {rid}: {len(slips)} slips")
    # Who a slip speaks for can depend on what the same people wrote on other bills, so all are read first.
    known = {**who_is_named([s for slips in read.values() for s in slips]), "employers": curated["employers"]}
    for rid, slips in read.items():
        rows, counts = summarize(slips, known, {k[1:]: org for k, org in curated["entries"].items() if k[0] == rid})
        if rows:
            by_bill[rid] = rows
        if slips:
            individuals[rid] = counts
    if bad and not total:
        raise SourceError("no witness slip could be read; the export format may have changed")
    if bad:
        warn(f"{bad} unreadable export line(s) skipped")
    return by_bill, individuals


def write(out: Path, by_bill: dict, individuals: dict) -> None:
    """Replace out in one step, so a failed run never leaves half a file."""
    doc = {"state": "IL", "source": SOURCE, "source_url": LANDING,
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"], "note": NOTE, "by_bill": by_bill, "individuals": individuals}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    tmp.replace(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Illinois witness slips on tracked bills.")
    ap.add_argument("--bills", type=Path, default=BILLS, help="directory of bill records (default data/bills)")
    ap.add_argument("--out", type=Path, default=OUT, help="output file (default data/state_lobbying/il.json)")
    ap.add_argument("--quiet", action="store_true", help="don't report progress")
    args = ap.parse_args(argv)
    bills = tracked(args.bills)
    say = (lambda msg: None) if args.quiet else (lambda msg: print(f"  {msg}", file=sys.stderr, flush=True))
    warn = lambda msg: print(f"Illinois witness slips: warning: {msg}", file=sys.stderr, flush=True)  # noqa: E731
    bundle = None
    try:
        bundle = ca_bundle()
        fetcher = Fetcher(verify=bundle)
        say(f"{len(bills)} bills; robots.txt asks for {fetcher.delay:g} s between requests")
        cache_path = Path(os.environ["IL_SLIPS_CACHE"]) if os.environ.get("IL_SLIPS_CACHE") else None
        cache = json.loads(cache_path.read_text()) if cache_path and cache_path.exists() else {}
        fresh = set()
        for p in Path(args.bills).glob("il-*.json"):  # bills that moved in the last three weeks are re-read nightly
            rec = json.loads(p.read_text())
            last = (rec.get("dates") or {}).get("last_action") or ""
            if last and (datetime.now(timezone.utc).date() - datetime.fromisoformat(last[:10]).date()).days <= 21:
                fresh.add(rec["id"])

        def save(c: dict) -> None:
            if cache_path:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache_path.with_name(cache_path.name + ".tmp")
                tmp.write_text(json.dumps(c))
                tmp.replace(cache_path)
        by_bill, individuals = collect(fetcher, bills, warn=warn, progress=say, cache=cache, fresh=fresh, save=save)
        if lost := lost_bills(args.out, by_bill, args.bills):
            raise SourceError(f"no slips now on {', '.join(lost)}, which had some; if that is right, take them out of {args.out}")
    except (SourceError, requests.RequestException, OSError) as e:
        print(f"Illinois witness slips: {e}. {args.out} was left as it was.", file=sys.stderr)
        return 1
    finally:
        if bundle:
            Path(bundle).unlink(missing_ok=True)
    write(args.out, by_bill, individuals)
    print(f"Illinois witness slips: {sum(map(len, by_bill.values()))} organizations' positions on "
          f"{len(by_bill)} of {len(bills)} tracked bills ({len(individuals)} bills had any slips; "
          f"{fetcher.count} requests)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
