"""Washington: who testified in support, in opposition or otherwise on each tracked AI bill.

Source: the Legislature's bill reports, written by committee staff for every committee hearing. Published as HTML at
  https://lawfilesext.leg.wa.gov/biennium/<2025-26>/Htm/Bill%20Reports/<House|Senate>/
Each ends with the people who testified, and then those who signed in to testify but did not. The two chambers
write the lists differently:
  House   Persons Testifying: (In support) Name, Organization; ... (Opposed) ...; (Other) ...
  Senate  Persons Testifying: PRO: Name, Organization; ... CON: ... OTHER: ...
When everyone at a House hearing took one side the list has no label, and the side is the only one in the Staff
Summary of Public Testimony above it that does not say "None". People who only signed in, on a list with no label,
took no recorded side and are left out. A report on a bill heard by two committees repeats the first committee's
list: "Persons Testifying (Labor & Workplace Standards): ...", and a Senate report on a bill heard twice gives each
day's: "Persons Testifying (March 28, 2025): ...". The "Committee Activity" line at the top gives each committee's
dates, with the action taken in brackets after a voting day ("2/20/26, 2/24/26 [DPA]"), so a hearing is a date
without brackets.

Witnesses listed without an organization are individuals and are left out, as are legislators, local officials who
named only their office, and job titles and degrees written where the organization goes. Each organization is filed
under one name (NAMES), with its latest position on each bill, dated by the hearing it was given at, and the last
date it was on record for or against if it has since testified as "Other".

Output: data/state_lobbying/wa.json (contract: docs/state-lobbying-module-spec.md).
Usage: python -m tracker.lobbying_wa [--bills data/bills] [--out data/state_lobbying/wa.json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote

import requests
from bs4 import BeautifulSoup

from .files import lost_bills

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "state_lobbying" / "wa.json"
BASE = "https://lawfilesext.leg.wa.gov"
HEADERS = {"User-Agent": "ai-policy-tracker (+https://github.com/bkharrat/AI-policy-tracker)"}
POSITIONS = {"in support": "support", "pro": "support", "opposed": "oppose", "con": "oppose", "other": "neutral"}
SIDES = ("support", "oppose")
LABEL_RE = re.compile(r"\((In support|Opposed|Other)\)|\b(PRO|CON|OTHER):")
DAY = r"\d{1,2}/\d{1,2}/\d{2}"
ACTIVITY_RE = re.compile(r"Committee Activity: ?(.*?)(?=Floor Activity|Brief Summary|Staff:|HOUSE COMMITTEE|Title:|$)")
COMMITTEE_RE = re.compile(rf"([A-Z][^:;.]*?): ?((?:{DAY}(?: ?\[[^\]]*\])?[,;. ]*)+)")
LIST_RE = re.compile(r"Persons (Testifying|Signed In To Testify But Not Testifying)((?: ?\([^()]*\))*) ?:"
                     r"(.*?)(?=Persons Testifying|Persons Signed In|Staff Summary|HOUSE COMMITTEE|EFFECT OF|$)")
SUMMARY_RE = re.compile(r"Staff Summary of Public Testimony([^:]*):(.*?)(?=Staff Summary of Public|Persons Testifying|$)")
# A side the program does not know ("NEUTRAL: ...", "(With concerns) ...") would be read as part of the one before it.
NEW_LABEL_RE = re.compile(r"\b[A-Z]{3,}: |(?:^|\. ?)\([A-Z][^()]*\) [A-Z]")
# Lists that name nobody: "None", "No one", "N/A", "See House Bill Report in the 2025 Legislative Session".
EMPTY_RE = re.compile(r"\s*(None\b|No one\b|N/A|See (?:House|Senate) Bill Report)")
TITLES = (r"director|ceo|coo|cfo|president|vp|chair|chairman|chairwoman|chairperson|co-chair|counsel|manager|officer|advisor|"
          r"adviser|founder|co-founder|owner|partner|professor|dr\.?|attorney|lobbyist|coordinator|executive|chief|principal|"
          r"fellow|consultant|specialist|analyst|mayor")
DEGREES = r"do|md|phd|rn|esq\.?"
TITLE_RE = re.compile(rf"^(?:(?:[\w&.'/-]+\s+){{0,4}}?(?:{TITLES})|{DEGREES})\s*,\s+", re.I)
END_TITLE_RE = re.compile(r",\s*mayor$", re.I)
# "Computer and Communications Industry Association; State Policy Manager, West": the second is the rest of a title.
TITLE_AS_NAME_RE = re.compile(rf"^(?:[\w&.'/-]+\s+){{1,4}}(?:{TITLES})$", re.I)
NOT_ORG = re.compile(rf"^(prime sponsor|sponsor|self|citizen|private citizen|none|{TITLES}|{DEGREES})$|^(senator|representative)\b|"
                     r"\b(commissioner|council ?(?:member|woman|man)|teacher|student)$", re.I)
AWHP = "Association of Washington Health Care Plans"
WACDL = "Washington Association of Criminal Defense Lawyers"
WDA = "Washington Defender Association"
# What a report prints (lower case, "&" as "and") -> the organization or organizations it means, so that later
# testimony replaces earlier testimony. An empty entry is not an organization's testimony.
NAMES: dict[str, tuple[str, ...]] = {
    "awb": ("Association of Washington Business",),
    "wtia": ("Washington Technology Industry Association",),
    "wa technology industry assn": ("Washington Technology Industry Association",),
    "technology network": ("TechNet",), "technet": ("TechNet",),
    "transparency coalition": ("Transparency Coalition.ai",),
    "wfse": ("Washington Federation of State Employees",),
    "wpea": ("Washington Public Employees Association",),
    "wacops - washington council of police and sheriffs": ("Washington Council of Police and Sheriffs",),
    "(wacops) washington council of police and sheriffs": ("Washington Council of Police and Sheriffs",),
    "washington state labor council": ("Washington State Labor Council, AFL-CIO",),
    "washington state labor council, afl-cio": ("Washington State Labor Council, AFL-CIO",),
    "wa state labor council aflcio": ("Washington State Labor Council, AFL-CIO",),
    "wa state labor council, afl cio": ("Washington State Labor Council, AFL-CIO",),
    "wa state medical assn": ("Washington State Medical Association",),
    "wa state medical association": ("Washington State Medical Association",),
    "wa assoc sheriffs and police chiefs": ("Washington Association of Sheriffs and Police Chiefs",),
    "wa association of prosecuting attorneys": ("Washington Association of Prosecuting Attorneys",),
    "wa state sentencing guidelines commission": ("Washington State Sentencing Guidelines Commission",),
    "wa retail association": ("Washington Retail Association",),
    "wa state auto dealers association": ("Washington State Auto Dealers Association",),
    "attorney general office": ("Washington State Attorney General's Office",),
    "washington technology services (watech)": ("WaTech",),
    "assoc of wa healthcare plans": (AWHP,), "association of wa healthcare plans (awhp)": (AWHP,),
    "the carson bride effect": ("The Carson J. Bride Effect",),
    "the social media victims law center": ("Social Media Victims Law Center",),
    "parents rise": ("Parents Rise!",),
    "city mercer island": ("City of Mercer Island",),
    "coordinated caare": ("Coordinated Care",),
    "office of financial managment": ("Office of Financial Management",),
    "king county medical society - seattle, wa": ("King County Medical Society",),
    "fife rv, plus several other local rv dealers": ("Fife RV",),
    "aircraft owners and pilots association (aopa) / northwest mountain regional manager": (
        "Aircraft Owners and Pilots Association (AOPA)",),
    "allied daily newspapers and wsabroadcasters": ("Allied Daily Newspapers", "Washington State Association of Broadcasters"),
    "washington defender association and washington association of criminal defense lawyers": (WDA, WACDL),
    "washington defender association/washington association of criminal defense lawyers": (WDA, WACDL),
    "washington association of criminal defense attorneys/washington defender association": (WDA, WACDL),
    "wda and wacdl": (WDA, WACDL),
    # The school of single witnesses at a hearing on HB 1168 and two on HB 1671, not the school's testimony.
    "lake washington high school": (), "lake washington high school, capitol classroom": (),
}


class SourceError(Exception):
    pass


def strip_title(org: str) -> str:
    """The organization without a job title or degree beside it ("Executive Director, Acme" gives "Acme")."""
    while True:
        m = TITLE_RE.match(org)
        if not m or not org[m.end():].strip():
            return END_TITLE_RE.sub("", org)
        org = org[m.end():].strip()


def organizations(entry: str) -> tuple[str, ...]:
    """The organizations one witness entry ("Name, Organization") speaks for; none for a private person."""
    name, comma, org = entry.partition(",")
    org = strip_title(org.strip()).strip().rstrip(".").strip()
    if not comma or not org or NOT_ORG.search(org) or TITLE_AS_NAME_RE.match(name.strip()):
        return ()
    return NAMES.get(" ".join(org.lower().replace("&", "and").split()), (org,))


def biennium(year: int) -> str:
    start = year if year % 2 else year - 1
    return f"{start}-{str(start + 1)[2:]}"


def iso(day: str) -> str:
    m, d, y = day.split("/")
    return f"20{y}-{int(m):02d}-{int(d):02d}"


def hearings(text: str) -> dict[str, list[str]]:
    """{committee: ISO hearing dates} from a report's Committee Activity line; voting days are left out."""
    m = ACTIVITY_RE.search(text)
    return {name.strip(): [iso(d) for d, vote in re.findall(rf"({DAY})( ?\[)?", days) if not vote]
            for name, days in COMMITTEE_RE.findall(m.group(1) if m else "")}


def one_side(summaries: list[tuple[str, str]], committee: str | None) -> str | None:
    """The side everybody took, from the last staff summary above an unlabelled list (or the named committee's)."""
    if committee:
        summaries = [x for x in summaries if committee in x[0]]
    if not summaries:
        return None
    parts = LABEL_RE.split(summaries[-1][1])
    said = [(a or b).lower() for a, b, text in zip(parts[1::3], parts[2::3], parts[3::3]) if not EMPTY_RE.match(text)]
    return POSITIONS[said[0]] if len(said) == 1 else None


def parse(html: str, dates: dict[str, list[str]] | None = None) -> list[tuple[str, str, str]]:
    """[(organization, position, ISO hearing date)] from one bill report. `dates` holds the hearings other reports
    on the bill give, for a report that repeats a committee's testimony but not its dates."""
    text = report_text(html)
    own, rows, n = hearings(text), [], -1
    for m in LIST_RE.finditer(text):
        testified, tags, body = m.group(1) == "Testifying", re.findall(r"\(([^()]*)\)", m.group(2)), m.group(3).strip()
        n += testified
        day = committee = None
        for tag in tags:
            try:
                day = datetime.strptime(tag, "%B %d, %Y").strftime("%Y-%m-%d")
            except ValueError:
                committee = tag
        if EMPTY_RE.match(body):
            continue
        # Lists with no committee in the heading come in the order of the committees above.
        where = committee or (list(own)[min(n, len(own) - 1)] if own else None)
        parts = LABEL_RE.split(body)
        for chunk in parts[::3]:
            if NEW_LABEL_RE.search(chunk):
                raise SourceError(f"unknown label in a testimony list: {NEW_LABEL_RE.search(chunk).group().strip()}")
        chunks = [(POSITIONS[(a or b).lower()], c) for a, b, c in zip(parts[1::3], parts[2::3], parts[3::3])]
        if parts[0].strip():
            side = one_side(SUMMARY_RE.findall(text[:m.start()]), committee) if testified else None
            if testified and not side:
                print(f"warning: no side given for: {parts[0].strip()[:120]}", file=sys.stderr)
            chunks.append((side, parts[0]))
        found = [(org, side) for side, chunk in chunks if side for entry in re.split(r";\s*(?:and\s+)?", chunk)
                 for org in organizations(re.sub(r"^and\s+", "", entry.strip()))]
        days = own.get(where) or (dates or {}).get(where) or []
        if found and not (day or days):
            raise SourceError(f"no hearing date for {where or 'a committee'}'s testimony list")
        rows += [(org, side, day or days[-1]) for org, side in found]
    return rows


def report_text(html: str) -> str:
    return re.sub(r"\s+", " ", BeautifulSoup(html, "html.parser").get_text(" "))


def listing(session: requests.Session, bienn: str, chamber: str) -> list[str]:
    url = f"{BASE}/biennium/{bienn}/Htm/Bill%20Reports/{chamber}/"
    r = session.get(url, headers=HEADERS, timeout=60)
    if r.status_code == 404 and int(bienn[:4]) >= datetime.now(timezone.utc).year:  # no reports yet (bills pre-filed for the next session)
        return []
    r.raise_for_status()
    return [unquote(h) for h in re.findall(r'HREF="([^"]+\.htm)"', r.text, re.I)]


def merge(rows: list[dict]) -> list[dict]:
    """One row per organization: its latest position. Of two for one hearing the later in the list wins. An
    organization that has since testified as "Other" keeps the last date it was on record for or against."""
    history: dict[str, list[dict]] = {}
    for r in rows:
        history.setdefault(" ".join(r["organization"].lower().split()), []).append(r)
    out = []
    for seen in history.values():
        seen.sort(key=lambda r: r["date"])
        row = dict(seen[-1])
        sides = [r for r in seen if r["position"] in SIDES and r["date"] < row["date"]]
        if row["position"] not in SIDES and sides:
            row["earlier"] = {"position": sides[-1]["position"], "until": sides[-1]["date"]}
        out.append(row)
    return sorted(out, key=lambda r: r["organization"].lower())


def build(bills_dir: Path, session: requests.Session) -> dict[str, list[dict]]:
    records = [json.loads(p.read_text()) for p in sorted(Path(bills_dir).glob("wa-*.json"))]
    cache: dict[tuple[str, str], list[str]] = {}
    by_bill = {}
    lists = {"House": [0, 0], "Senate": [0, 0]}  # testimony lists that name somebody, and organizations read from them
    for rec in records:
        m = re.match(r"wa-(\d{4})-[a-z]+-(\d+)$", rec["id"])
        if not m:
            continue
        year, num = int(m.group(1)), m.group(2).lstrip("0")
        bienn = biennium(year)
        rows: list[dict] = []
        for chamber in ("Senate", "House"):
            if (bienn, chamber) not in cache:
                cache[(bienn, chamber)] = listing(session, bienn, chamber)
                time.sleep(1)
            files = [f for f in cache[(bienn, chamber)] if re.match(rf"^{num}(-|\s)", f.rsplit("/", 1)[-1])]
            pages, dates = [], {}
            for f in files:
                url = BASE + quote(f)
                r = session.get(url, headers=HEADERS, timeout=60)
                time.sleep(1)
                r.raise_for_status()
                html = r.content.decode("utf-8", errors="replace")
                pages.append((url, html))
                for committee, days in hearings(report_text(html)).items():
                    dates[committee] = sorted({*dates.get(committee, []), *days})
            for url, html in pages:
                try:
                    found = parse(html, dates)
                except SourceError as e:
                    raise SourceError(f"{url}: {e}") from None
                lists[chamber][0] += any(not EMPTY_RE.match(x.group(3)) for x in LIST_RE.finditer(report_text(html)))
                lists[chamber][1] += len(found)
                rows += [{"organization": org, "position": pos, "date": day, "lobbyist": None, "source_url": url}
                         for org, pos, day in found]
        if rows:
            by_bill[rec["id"]] = merge(rows)
    for chamber, (named, read) in lists.items():
        if named and not read:
            raise SourceError(f"no organization could be read from the {chamber} bill reports; the layout may have changed")
    if records and not by_bill:
        raise SourceError("no testimony found in any bill report; the site layout may have changed")
    return by_bill


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    try:
        by_bill = build(args.bills, requests.Session())
        if lost := lost_bills(args.out, by_bill, args.bills):
            raise SourceError(f"no testimony now on {', '.join(lost)}, which had some; if that is right, take them out of {args.out}")
    except (requests.RequestException, SourceError) as e:
        print(f"Washington bill reports unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    out = {"state": "WA", "source": "Washington State Legislature bill reports",
           "source_url": f"{BASE}/biennium/", "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"],
           "note": "Testimony at committee hearings, as listed in House and Senate staff bill reports: in support, opposed or "
                   "other. Dates are hearing dates.",
           "by_bill": by_bill}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=args.out.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o644)
    os.replace(tmp, args.out)
    print(f"Washington: {sum(len(v) for v in by_bill.values())} organization positions on {len(by_bill)} tracked bills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
