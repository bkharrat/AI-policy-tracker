"""Maryland: committee witness sign-up lists, which record each witness's position on a bill at a hearing:
FAV (favorable), UNF (unfavorable), FWA (favorable with amendments) or INFO (informational). One public page per
bill, https://mgaleg.maryland.gov/mgawebsite/Legislation/WitnessSignup/HB0956?ys=2025RS. The number must be
padded to four digits (HB956 redirects to a not-found page); special sessions use ys=2026S1. The site has no
robots.txt (404) and no data feed behind the page: the table is in the served HTML.

Page layout (checked 2026-12-09 on all 81 tracked bills): an <h4> holding the bill number (HB0956) and title,
one <h5> per hearing ("Economic Matters 2/18/2025 1:00:00 PM"), and table#legislationTestimony with columns
Name, Organization, Position, Testimony, Committee. Committee is a code (ECM, FIN). A bill heard by both chambers
has two <h5> lines, and COMMITTEES below ties each code to its heading. A joint hearing (Appropriations with Ways
and Means) has one heading and two codes. A bill with no hearing has no <h5> and an empty table. Position also
takes "N/A", used for merged "Testimony, All" entries; those rows are skipped.

Organization is free text, blank on about 40% of sign-ups. Most blank ones are private individuals, but some
lobbyists never fill it in (TechNet's left it blank on all 41 of hers), some type their lobbying firm's name, and
some a job title. lobbying_md_testimony.json says whom those witnesses spoke for, each entry read from the testimony
file linked on the page (2025 and 2026 sessions, checked December 22, 2026). It is keyed by bill, witness, hearing date
and what the box held; "regulars" are witnesses who always speak for one organization, for the sign-ups they filed
no letter with. We do not carry an organization over from a witness's other sign-ups by rule: the same person can
sign up for one group and send a letter for another. A blank sign-up by someone in the file that the file does not
cover is reported, so a new session's can be read and added.
Other rows with a blank organization, a placeholder ("self", "none", "retired"), the witness's own name, a job title
or a legislator's office are not organizations and are skipped.

Output: data/state_lobbying/md.json, by_bill keyed by record id (md-2025-hb-956), one entry per organization with its
position at its latest hearing, the date of that hearing and, when it asked for amendments or took no side after
supporting or opposing the bill at an earlier one, `earlier`: {"position": "oppose", "until": "2025-02-18"}, the date
of the last hearing it took that side at. lobbyist holds the witness who signed up for it.
Usage: python -m tracker.lobbying_md [--bills DIR] [--out FILE]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from .orgs import is_org, state_key

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills"
OUT = ROOT / "data" / "state_lobbying" / "md.json"
TESTIMONY = Path(__file__).with_name("lobbying_md_testimony.json")
SITE = "https://mgaleg.maryland.gov/mgawebsite/"
PAGE = SITE + "Legislation/WitnessSignup/{bill}?ys={session}"
SOURCE = ("Maryland General Assembly, committee witness sign-up lists, one page per bill "
          "(https://mgaleg.maryland.gov/mgawebsite/Legislation/WitnessSignup/<bill>?ys=<session>)")
NOTE = ("Positions are what witnesses chose when they signed up for a committee hearing: for, against, for with "
        "amendments, or information only. An organization that signed up at more than one hearing is shown with its "
        "position at the latest one. Where the sign-up named a lobbying firm or nobody, the organization is the one "
        "its written testimony names. Individuals are left out.")
INTERVAL = 1.0  # seconds between requests; the site states no rate
POSITIONS = {"FAV": "support", "UNF": "oppose", "FWA": "amend", "INFO": "neutral"}
SIDES = ("support", "oppose")
SKIPPED_POSITIONS = {"N/A"}
COLUMNS = ("Name", "Organization", "Position", "Committee")  # the ones read
# Witness-list committee codes and the names the hearing headings use, each seen on a single-hearing page
# (2025-2026). A code missing here still works when the bill had one hearing.
COMMITTEES = {
    "APP": "Appropriations", "B&T": "Budget and Taxation", "ECM": "Economic Matters",
    "EEE": "Education, Energy, and the Environment", "ENT": "Environment and Transportation", "FIN": "Finance",
    "GVC": "Government, Labor, and Elections", "HGO": "Health and Government Operations", "HLT": "Health",
    "JPR": "Judicial Proceedings", "JUD": "Judiciary", "W&M": "Ways and Means",
}
# Organization entries that describe a private individual rather than name an organization. All but the
# generic ones were seen in 2025-2026; "Year" was typed by one individual on 29 sign-ups.
NOT_ORGANIZATIONS = {"self", "myself", "none", "n/a", "na", "retired", "individual", "individual resident",
                     "resident", "citizen", "private citizen", "concerned citizen", "constituent", "year"}
BILL_RE = re.compile(r"([A-Z]+)0*(\d+)")
DETAILS_RE = re.compile(r"/Legislation/Details/", re.I)
HEARING_RE = re.compile(r"(.+?)\s+(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?\s*[AP]M)?")
ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3}


class SourceError(Exception):
    pass


def clean(s: str | None) -> str:
    return " ".join((s or "").split())


def bill_key(text: str) -> tuple[str, int] | None:
    """("HB", 956) for HB0956, HB956 or "hb 956"."""
    m = BILL_RE.fullmatch(clean(text).upper().replace(" ", ""))
    return (m[1], int(m[2])) if m else None


def session_code(session: str) -> str | None:
    """The site's ys code: 2025RS for "2025 Regular Session", 2026S1 for a first special session. None when the
    session names no year, or a special session without saying which one."""
    s = clean(session).lower()
    year = re.match(r"(\d{4})\b", s)
    if not year:
        return None
    if "special" not in s:
        return f"{year[1]}RS"
    n = re.search(r"special session (\d)\b", s)
    if n:
        return f"{year[1]}S{n[1]}"
    word = re.search(r"\b(first|second|third|1st|2nd|3rd) (?:extraordinary |special )", s)
    return f"{year[1]}S{ORDINALS[word[1]]}" if word else None


def page_url(identifier: str, session: str) -> str | None:
    key, code = bill_key(identifier), session_code(session)
    return PAGE.format(bill=f"{key[0]}{key[1]:04d}", session=code) if key and code else None


def tracked(bills_dir: Path) -> dict[str, tuple[str, str]]:
    """Maryland record ids in bills_dir, each with its identifier and session."""
    out = {}
    for p in sorted(Path(bills_dir).glob("md-*.json")):
        rec = json.loads(p.read_text())
        out[p.stem] = (rec.get("identifier") or "", rec.get("session") or "")
    return out


def hearing_dates(hearings: list[tuple[str, str]], codes: set[str]) -> dict[str, str]:
    """Each committee code's hearing date. One hearing covers every code on the page (a joint hearing lists two
    committees under one heading). With several, a code is dated only if its committee has exactly one heading."""
    if len(hearings) == 1:
        return {c: hearings[0][1] for c in codes}
    out = {}
    for code in codes:
        dates = {d for name, d in hearings if name.casefold() == COMMITTEES.get(code, "").casefold()}
        if len(dates) == 1:
            out[code] = dates.pop()
    return out


def parse_page(html: str, identifier: str) -> list[dict]:
    """The sign-ups on one witness page, in page order: name, organization, code (FAV...), committee and date
    (None if the hearing could not be told). Raises SourceError if the layout has changed."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", id="legislationTestimony")
    if table is None:
        raise SourceError(f"{identifier}: no table#legislationTestimony on the page")
    header = [clean(th.get_text()) for th in table.find_all("th")]
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise SourceError(f"{identifier}: column(s) {', '.join(missing)} not in the header {header}")
    col = {c: header.index(c) for c in COLUMNS}
    h4 = next((h for h in soup.find_all("h4") if h.find("a", href=DETAILS_RE)), None)
    found = clean(h4.find("a", href=DETAILS_RE).get_text()) if h4 else None
    if found is None or bill_key(found) != bill_key(identifier):
        raise SourceError(f"{identifier}: the page is for {found!r}, not {identifier}")
    hearings = []
    for h5 in h4.find_parent("div").find_all("h5"):
        m = HEARING_RE.fullmatch(clean(h5.get_text()))
        if not m:
            raise SourceError(f"{identifier}: hearing heading {clean(h5.get_text())!r} not understood")
        name, mm, dd, yyyy = m.groups()
        hearings.append((name, f"{yyyy}-{int(mm):02d}-{int(dd):02d}"))
    rows = []
    for tr in (table.tbody or table).find_all("tr"):
        cells = [clean(td.get_text(" ")) for td in tr.find_all("td")]
        if len(cells) < len(header):
            continue
        rows.append({"name": cells[col["Name"]], "organization": cells[col["Organization"]],
                     "code": cells[col["Position"]].upper(), "committee": cells[col["Committee"]].upper()})
    if rows and not hearings:
        raise SourceError(f"{identifier}: {len(rows)} sign-ups but no hearing heading")
    dates = hearing_dates(hearings, {r["committee"] for r in rows})
    for r in rows:
        r["date"] = dates.get(r["committee"])
    return rows


def words(s: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]+", s.casefold()))


def is_individual(name: str, organization: str) -> bool:
    """True when the organization field is blank, a placeholder, or the witness's own name ("Travis Lerol" for
    "Lerol, Travis", "Liz Feighner, self"): a private individual. A single word that is also in the name
    ("Carrington" for "Carrington, Darrell") may be a firm, so it is kept."""
    if organization.casefold().strip(" .,-") in NOT_ORGANIZATIONS:
        return True
    rest = words(organization) - {"self", "myself"}
    return not rest or (len(rest) > 1 and rest <= words(name))


LEGISLATOR_RE = re.compile(
    r"^(?:the\s+)?(?:office\s+of\s+)?(?:(?:maryland|state)\s+)*"
    r"(?:(?:house\s+of\s+delegates|senate|general\s+assembly|house|legislature)\s*$"
    r"|(?:delegates?|senators?|speaker|representative|president\s+of\s+the\s+senate)\b)", re.I)


def is_legislator(organization: str) -> bool:
    """True when the organization is a legislative chamber or a legislator's title or office, not a group."""
    return bool(LEGISLATOR_RE.match(" ".join(organization.split())))


def load_testimony(path: Path = TESTIMONY) -> dict:
    """The file that says whom witnesses spoke for: {"signups": {(bill, witness, date, box): [organization, ...]},
    "regulars": {(witness, session code): organization}, "witnesses": everyone in it}. Witness and box in lower case."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        signups = {(e["bill"], e["witness"].casefold(), e["date"], e["box"].casefold()): e["organizations"] for e in doc["signups"]}
        regulars = {(e["witness"].casefold(), e["session"]): e["organization"] for e in doc["regulars"]}
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise SourceError(f"{path} could not be read: {err!r}") from err
    if len(signups) != len(doc["signups"]):
        raise SourceError(f"{path} has two entries for one sign-up")
    return {"signups": signups, "regulars": regulars, "witnesses": {k[1] for k in signups if signups[k]}}


def name_speakers(rows: list[dict], rid: str, session: str | None, testimony: dict, stats: dict) -> list[dict]:
    """The sign-ups with the organization the witness spoke for, one row for each organization a joint letter names."""
    out = []
    for r in rows:
        witness, box = r["name"].casefold(), r["organization"].casefold()
        key = (rid, witness, r["date"], box)
        if key in testimony["signups"]:
            stats["testimony used"].add(key)
            out += [{**r, "organization": o} for o in testimony["signups"][key]]
        elif not box and (witness, session) in testimony["regulars"]:
            out.append({**r, "organization": testimony["regulars"][(witness, session)]})
        else:
            if not box and witness in testimony["witnesses"] and r["code"] in POSITIONS:
                stats["to read"].append(f"{rid} {r['date']} {r['name']}")
            out.append(r)
    return out


def settle(signups: list[dict]) -> str:
    """One organization's position at one hearing. When its people signed up differently, asking for amendments is the
    fuller answer and wins, then the side with more sign-ups; for and against in equal numbers is no side."""
    said = [POSITIONS[r["code"]] for r in signups]
    if "amend" in said:
        return "amend"
    n = {side: said.count(side) for side in SIDES}
    if n["support"] == n["oppose"]:
        return "neutral"
    return max(SIDES, key=n.get)


def positions(rows: list[dict], source_url: str, stats: dict) -> list[dict]:
    """One entry per organization, however its name was spelled: its position at the latest hearing it signed up for."""
    orgs: dict[str, list[dict]] = {}
    for r in rows:
        if r["code"] not in POSITIONS:
            stats["no position" if r["code"] in SKIPPED_POSITIONS else "unknown position"] += 1
            continue
        stats["positions read"] += 1
        if is_individual(r["name"], r["organization"]):
            stats["individuals"] += 1
            continue
        if is_legislator(r["organization"]) or not is_org(r["organization"], "MD"):
            stats["not organizations"] += 1
            continue
        if r["date"] is None:
            stats["hearing not identified"] += 1
            stats["unknown committees"].add(r["committee"])
            continue
        orgs.setdefault(state_key(r["organization"], "MD"), []).append(r)
    out = []
    for signups in orgs.values():
        held = {d: settle([r for r in signups if r["date"] == d]) for d in {r["date"] for r in signups}}
        date = max(held)
        at = [r for r in signups if r["date"] == date]
        r = ([x for x in at if POSITIONS[x["code"]] == held[date]] or at)[-1]  # the later sign-up speaks for the rest
        entry = {"organization": r["organization"], "position": held[date], "date": date, "lobbyist": r["name"] or None,
                 "source_url": source_url}
        before = [d for d in held if d < date and held[d] in SIDES]
        if held[date] not in SIDES and before:
            entry["earlier"] = {"position": held[max(before)], "until": max(before)}
        out.append(entry)
    return sorted(out, key=lambda e: e["organization"].casefold())


def new_stats() -> dict:
    return {"pages": 0, "sign-ups": 0, "positions read": 0, "no position": 0, "unknown position": 0,
            "individuals": 0, "not organizations": 0, "hearing not identified": 0, "unknown committees": set(),
            "unsupported records": [], "testimony used": set(), "to read": []}


def collect(records: dict[str, tuple[str, str]], get, testimony: dict | None = None) -> tuple[dict[str, list[dict]], dict]:
    """by_bill for the records, reading each page with get(url). Raises SourceError on any failure."""
    by_bill, stats, testimony = {}, new_stats(), testimony or load_testimony()
    for rid, (identifier, session) in sorted(records.items()):
        url = page_url(identifier, session)
        if url is None:
            stats["unsupported records"].append(rid)
            continue
        rows = parse_page(get(url), identifier)
        stats["pages"] += 1
        stats["sign-ups"] += len(rows)
        entries = positions(name_speakers(rows, rid, session_code(session), testimony, stats), url, stats)
        if entries:
            by_bill[rid] = entries
    if stats["sign-ups"] and not stats["positions read"]:
        raise SourceError("no position code could be read; the Position column may have changed")
    stats["testimony unused"] = sorted(k for k in testimony["signups"] if k[0] in records and k not in stats["testimony used"])
    return by_bill, stats


class Fetcher:
    """GETs one page at a time, at most one request per INTERVAL seconds."""

    def __init__(self, http: requests.Session | None = None):
        self.http = http or requests.Session()
        self.last = None

    def __call__(self, url: str) -> str:
        if self.last is not None:
            time.sleep(max(0.0, INTERVAL - (time.monotonic() - self.last)))
        self.last = time.monotonic()
        try:
            # A missing bill answers with a redirect to an error page, so redirects count as failures.
            r = self.http.get(url, timeout=(30, 120), allow_redirects=False,
                              headers={"User-Agent": "ai-policy-tracker"})
        except requests.RequestException as e:
            raise SourceError(f"could not download {url}: {e}") from e
        if r.status_code != 200:
            raise SourceError(f"could not download {url}: HTTP {r.status_code}")
        return r.content.decode("utf-8", errors="replace")  # the site sends charset=utf-8


def write(out: Path, by_bill: dict) -> None:
    """Replace out in one step, so a failed run never leaves half a file."""
    doc = {"state": "MD", "source": SOURCE, "source_url": SITE,
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"], "note": NOTE, "by_bill": by_bill}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    tmp.replace(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Maryland committee witness positions on tracked bills.")
    ap.add_argument("--bills", type=Path, default=BILLS, help="directory of bill records (default data/bills)")
    ap.add_argument("--out", type=Path, default=OUT, help="output file (default data/state_lobbying/md.json)")
    args = ap.parse_args(argv)
    records = tracked(args.bills)
    try:
        by_bill, stats = collect(records, Fetcher())
    except (SourceError, OSError) as e:
        print(f"Maryland lobbying: {e}. {args.out} was left as it was.", file=sys.stderr)
        return 1
    write(args.out, by_bill)
    print(f"Maryland lobbying: {sum(map(len, by_bill.values()))} organizations' positions on {len(by_bill)} of "
          f"{len(records)} tracked bills, from {stats['pages']} pages and {stats['sign-ups']} sign-ups "
          f"({stats['individuals']} by individuals, {stats['not organizations']} by legislators and others who are not "
          f"organizations, and {stats['no position']} without a position skipped)")
    if stats["unknown position"]:
        print(f"  {stats['unknown position']} sign-ups had a position code not in {sorted(POSITIONS)}", file=sys.stderr)
    if stats["hearing not identified"]:
        print(f"  {stats['hearing not identified']} sign-ups dropped: committee code(s) "
              f"{sorted(stats['unknown committees'])} not in COMMITTEES on a bill with several hearings",
              file=sys.stderr)
    if stats["testimony unused"]:
        print(f"  {len(stats['testimony unused'])} entries in {TESTIMONY.name} match no sign-up now: "
              f"{', '.join(' '.join(k[:3]) for k in stats['testimony unused'])}", file=sys.stderr)
    if stats["to read"]:
        print(f"  {len(stats['to read'])} sign-ups with no organization by people known to speak for one; read their "
              f"testimony and add them to {TESTIMONY.name}: {'; '.join(stats['to read'])}", file=sys.stderr)
    if stats["unsupported records"]:
        print(f"  no page address for {', '.join(stats['unsupported records'])} (session not understood)",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
