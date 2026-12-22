"""Connecticut: organizations that submitted written testimony on each tracked AI bill, with the stance they chose.

Source (checked 2026-12-09): the General Assembly's testimony pages. "Testimony For Bill Number ... In All
Committees" (https://www.cga.ct.gov/aspx/CGADisplayTestimonies/CGADisplayTestimony.aspx?bill=SB-00002&doc_year=2025)
fills itself by POSTing {"billNum": "SB-00002", "SVSessYear": "2025"} to
  /aspx/CGADisplayTestimonies/CGADisplayTestimony.aspx/getTestimonyByAllCommAndBillNumber
which answers {"d": "<JSON list>"} of {"commCode", "LinkText", "LinkURL"}, one per testimony PDF, e.g.
  LinkText "January, Brianna, Director-Chamber of Progress-Opposes"
  LinkURL  https://www.cga.ct.gov/2025/gldata/TMY/2025SB-00002-R000226-<LinkText>-TMY.PDF  (R + 2 digits + MMDD of the hearing)
LinkText is "Last, First[, Title]" + "-Organization" when one was given + "-" + the stance from the submission
form's "Supports or Opposes" radio. The site leaves the stance blank when the submitter picked "General Comments": every
letter typed into the form prints its stance at the top, and all six with a blank stance read (checked 2026-12-21) say
"General Comments". No organization in the 812 entries for tracked bills holds a comma (one firm's "Inc." comes as
"VRSim-Inc."), so the organization starts at the first hyphen after the last comma; a spaced " - " (it seems to replace
"/" or "&", as in "President - CEO") is not a separator. A title with its own hyphen runs into the name ("Vice
President-Public Policy-CBIA"), so leading office names and job titles are taken off again.
robots.txt allows /aspx/; it disallows /asp/menu/ and /asp/cgabillstatus/, which are not used.
cga.ct.gov leaves its GoDaddy intermediate out of the TLS handshake; tracker/certs/ct/ ships it (in its own folder,
since tracker/lobbying_il.py loads every .pem directly in tracker/certs) and it is added to certifi's roots.

Rows without an organization, "self", legislators and people who sign with a profession only ("MD-Stamford Hospital",
"Educator-...") are left out; the last group speaks for itself unless a letter shows otherwise. An anonymous filing that
names an organization is kept: in 2025 the Connecticut Hospital Association and others filed official letters that way.
When several people file for one organization on the same day, its president or director counts over a member.
tracker/lobbying_ct_curated.json holds corrections that need the letter itself (filed under the wrong bill or the wrong
organization, a personal letter, a position the letter states and the form does not), keyed by the PDF's file name, each
with the reason and a quote from the letter.
Output: data/state_lobbying/ct.json (contract: docs/state-lobbying-module-spec.md).
Usage: python -m tracker.lobbying_ct [--bills data/bills] [--out data/state_lobbying/ct.json]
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
from urllib.parse import unquote
from urllib.robotparser import RobotFileParser

import certifi
import requests
from requests.utils import requote_uri

from .files import lost_bills

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "state_lobbying" / "ct.json"
CERT = Path(__file__).resolve().parent / "certs" / "ct" / "godaddy-secure-certificate-authority-g2.pem"
BASE = "https://www.cga.ct.gov"
ENDPOINT = f"{BASE}/aspx/CGADisplayTestimonies/CGADisplayTestimony.aspx/getTestimonyByAllCommAndBillNumber"
PAGE = f"{BASE}/aspx/CGADisplayTestimonies/CGADisplayTestimony.aspx"
AGENT = "ai-policy-tracker"
HEADERS = {"User-Agent": f"{AGENT} (+https://github.com/bkharrat/AI-policy-tracker)"}
CURATED = json.loads((Path(__file__).resolve().parent / "lobbying_ct_curated.json").read_text())
STANCES = {"supports": "support", "support": "support", "opposes": "oppose", "oppose": "oppose",
           "general comments": "neutral", "neutral": "neutral", "": "neutral",  # blank is General Comments, see above
           "na": "lobbied"}
SEP = re.compile(r"(?:(?<! )-|-(?! ))(?!s\b)")  # not " - ", and not the "-s" left by a dropped apostrophe
# An office or job title left in front of the organization by a hyphen inside the title.
UNIT = re.compile(r"^((Government|Public|External|Legislative|Regulatory|State) (Relations|Affairs|Policy)|"
                  r"([\w ]+ )?(Director|President|Representative|Counsel|Manager|Officer|Program|Nurse))"
                  r"-(?!(CT|NE|US|USA)$)(?=\w)", re.I)
# Names cut short by the form, garbled by the site, or with a unit in front that no rule can tell from a name.
NAMES = {
    "Northeast-TechNet": "TechNet", "CIPP-US-RMAI": "RMAI",
    "Workers Rights-Ctr for Democracy": "Center for Democracy & Technology",
    "Center for Democracy": "Center for Democracy & Technology",
    "Center for Democracy - Tech.": "Center for Democracy & Technology",
    "Connecticut Children s": "Connecticut Children's",
    "Partnership for Strong Comm": "Partnership for Strong Communities",
    "The Partnership -PSC-": "Partnership for Strong Communities",
    "Middlesex County Chamber of C": "Middlesex County Chamber of Commerce",
    "Stamford Hosp Stamford Health": "Stamford Health", "SoNE Healthcaree": "SoNE Health",
    "Pediatric Assoc Westren CT": "Pediatric Associates of Western CT",
    "State Board of Accountancy": "CT State Board of Accountancy",
}
# Bodies that file under their own name, so the list shows no organization after it.
BODIES = {"External Affairs, Judicial Branch": "Judicial Branch", "University, Yale": "Yale University"}
ORG_WORD = re.compile(r"\b(Association|Assoc|Coalition|Council|Alliance|Union|Federation|Society|Institute|League|Chamber)\b", re.I)
NOT_ORG = re.compile(r"^(self|myself|none|n[-/]?a|not applicable|individual|citizen|private citizen|retired|resident|parent)\.?$"
                     r"|^SDO$"  # Senate Democrats' office
                     r"|^(CGA|(CT |Connecticut )?General Assembly|\d+(st|nd|rd|th) (House |Assembly |Senate )?District)$"
                     r"|\b(House|Senate) (Democrats|Republicans|Democratic Caucus|Republican Caucus)\b", re.I)
LEGISLATOR = re.compile(r"\b(State Represen\w*|Senators?|(House|Senate) (Majority|Minority) Leader|Speaker of the House|"
                        r"President Pro Tem\w*)\b", re.I)
# Who signs, from the title after the name: the head of the organization, someone who holds an office in it, or a person
# known only by a profession.
HEAD = re.compile(r"\b(CEO|Chief Executive|(?<!Vice )(?<!Past )President|Exec(utive)? Directors?|Commm?issioner|Chancellor|Chair|"
                  r"First Selectman|Mayor|Secretary of the State|Attorney General|State Comptroller)\b", re.I)
OFFICE = re.compile(r"\b(President|E?VP|Vice Pres|Directors?|Counsel|Affairs|Relations|Policy|Legislative|Lobbyist|Advoca\w*|"
                    r"Manager|Mgr|Secretary|Undersecretary|Treasurer|Deputy|Chief|Officer|Trustee|Coordinator|Organizer|Board|"
                    r"Provost|Founder|Principal|Partner|Owner|Agent|Lead|Fellow)\b", re.I)
PROFESSION = re.compile(r"\b(MD|DO|DR|RN|DNP|LCSW|CPA|Physician|Nurse|\w*Surgeon|Psychologist|(Associate |Assistant )?Professor|"
                        r"Educator|Teacher|Student|Driver|Worker|Mom|Mother|Father|Parent)\b", re.I)


class SourceError(Exception):
    pass


def split_entry(text: str) -> tuple[str, str, str] | None:
    """(submitter with title, organization, position) from one LinkText, or None when it names no organization."""
    m = re.match(r"(.*)-([A-Za-z ]*)$", text.strip())
    if not m or m.group(2).strip().lower() not in STANCES:
        return None
    who, position = m.group(1).strip(), STANCES[m.group(2).strip().lower()]
    if who in BODIES or ("," not in who and ORG_WORD.search(who)):  # "CT Police Chiefs Association-Supports"
        return "", BODIES.get(who, who), position
    head, comma, tail = who.rpartition(",")
    sep = SEP.search(tail) if comma else None
    if not sep:
        return None  # no organization given
    org = " ".join(tail[sep.end():].split())
    while unit := UNIT.match(org):
        org = org[unit.end():]
    org = NAMES.get(org, org)
    org = re.sub(r"(?<=\w)-s\b", "'s", org)  # the site turns an apostrophe into a hyphen: "Macy-s Inc"
    org = re.sub(r" -([^-]+)-$", r" (\1)", org)  # and brackets too: "Easie -soEasie.com-"
    return head + "," + tail[:sep.start()], org, position


def standing(person: str) -> int:
    """How far the submitter speaks for the organization: 3 its head, 2 an officer, 1 no title, 0 a profession only."""
    name = person.split(",")
    if not person or name[0].strip() == name[-1].strip() != "Anonymous":  # filed under the body's own name ("CHA, CHA")
        return 3
    title = ",".join(name[2:])
    return 3 if HEAD.search(title) else 2 if OFFICE.search(title) else 0 if PROFESSION.search(title) else 1


def parse_entry(text: str) -> tuple[str, str] | None:
    """(organization, position) from one LinkText, or None for individuals, legislators and unknown stances."""
    got = split_entry(text)
    if not got or not got[1] or NOT_ORG.search(got[1]) or LEGISLATOR.search(got[0]) or not standing(got[0]):
        return None
    return got[1:]


def document(url: str) -> str:
    """The key of one testimony PDF in lobbying_ct_curated.json: its file name without "-TMY.PDF"."""
    return re.sub(r"-TMY\.PDF$", "", unquote(url).rsplit("/", 1)[-1], flags=re.I)


def read_filing(row: dict) -> list[tuple[str, str, int]]:
    """[(organization, position, standing)] of one filing after the curated corrections; several for a joint letter."""
    text = row.get("LinkText") or ""
    fix = CURATED.get(document(row.get("LinkURL") or ""), {})
    if fix.get("drop"):
        return []
    got = parse_entry(text)
    if not got and not fix:
        return []
    person, org, position = split_entry(text) or (text, "", "")
    rank = max(standing(person), 1)
    if not position:  # no organization in the list, so split_entry read nothing: take the stance alone
        position = STANCES[text.rsplit("-", 1)[-1].strip().lower()]
    return [(o, fix.get("position", position), rank) for o in fix.get("organizations", [org])]


def same(name: str) -> str:
    """A key under which spellings of one name on one bill match: case, punctuation, "CT", "Inc." and "The" ignored."""
    s = re.sub(r"\bct\b", "connecticut", name.lower().replace("&", " and "))
    return re.sub(r"[^a-z0-9]", "", re.sub(r"^the\s+|[\s,-]+inc\.?$", "", s))


def hearing_date(url: str, year: int, bill: str) -> str | None:
    """Hearing date from a testimony URL, or None when the URL is for another bill."""
    m = re.search(rf"/{year}{bill}-R\d\d(\d\d)(\d\d)-", url, re.I)
    return f"{year}-{m.group(1)}-{m.group(2)}" if m else None


def parse(rows: list[dict], year: int, bill: str) -> list[dict]:
    """One row per organization from its latest testimony. On one day its head counts over a member, then a stated side
    over General Comments. A side given at an earlier hearing and not repeated is kept as `earlier`."""
    filings = []
    for r in rows:
        date = hearing_date(r.get("LinkURL") or "", year, bill)
        if date:
            filings += [(date, rank, pos not in ("neutral", "lobbied"), org, pos, r["LinkURL"])
                        for org, pos, rank in read_filing(r)]
    latest: dict[str, dict] = {}
    for date, _, _, org, pos, url in sorted(filings, key=lambda f: f[:3]):
        k, row = same(org), {"organization": org, "position": pos, "date": date, "lobbyist": None,
                             "source_url": requote_uri(url)}
        old = latest.get(k)
        if old and pos not in ("support", "oppose"):
            if old["date"] < date and old["position"] in ("support", "oppose"):
                row["earlier"] = {"position": old["position"], "until": old["date"]}
            elif "earlier" in old:
                row["earlier"] = old["earlier"]
        latest[k] = row
    return sorted(latest.values(), key=lambda x: x["organization"].lower())


def index(bills_dir: Path) -> list[tuple[str, int, str]]:
    """[(record id, session year, bill as the site writes it, e.g. "SB-00002")]."""
    out = []
    for p in sorted(Path(bills_dir).glob("ct-*.json")):
        rec = json.loads(p.read_text())
        s = re.match(r"(\d{4}) General Assembly$", rec.get("session") or "")
        m = re.match(r"(HB|SB)0*(\d+)$", rec["identifier"])
        if s and m:
            out.append((rec["id"], int(s.group(1)), f"{m.group(1)}-{int(m.group(2)):05d}"))
    return out


def ca_file() -> str:
    """certifi's roots plus the GoDaddy intermediate; the caller removes the file."""
    fd, path = tempfile.mkstemp(prefix="cga-ca-", suffix=".pem")
    with os.fdopen(fd, "w") as f:
        f.write(Path(certifi.where()).read_text() + "\n" + CERT.read_text())
    return path


def build(bills_dir: Path, session: requests.Session, verify: str) -> dict[str, list[dict]]:
    def call(method: str, url: str, **kw) -> requests.Response:
        try:
            r = session.request(method, url, headers=HEADERS, timeout=(30, 120), verify=verify, **kw)
        except requests.exceptions.SSLError as e:
            raise SourceError(f"TLS verification failed for {url} ({e}); if cga.ct.gov changed CA, replace {CERT.name}") from e
        except requests.RequestException as e:
            raise SourceError(f"could not reach {url}: {e}") from e
        time.sleep(1)
        return r

    robots = RobotFileParser()
    r = call("GET", f"{BASE}/robots.txt")
    robots.parse(r.text.splitlines() if r.status_code == 200 else [])
    if not robots.can_fetch(AGENT, ENDPOINT):
        raise SourceError(f"robots.txt disallows {ENDPOINT}")
    by_bill, listed, tracked = {}, set(), index(bills_dir)
    for rid, year, bill in tracked:
        r = call("POST", ENDPOINT, json={"billNum": bill, "SVSessYear": str(year)})
        if r.status_code != 200:
            raise SourceError(f"testimony list for {bill} ({year}) answered HTTP {r.status_code}")
        try:
            rows = json.loads(r.json()["d"])
        except (ValueError, KeyError, TypeError) as e:
            raise SourceError(f"unexpected testimony list for {bill} ({year}): {e}") from e
        if rows and not {"LinkText", "LinkURL"} <= set(rows[0]):
            raise SourceError(f"testimony list fields changed: {sorted(rows[0])}")
        listed |= {document(r["LinkURL"] or "") for r in rows}
        if parsed := parse(rows, year, bill):
            by_bill[rid] = parsed
    # A correction whose letter is no longer listed does nothing. One may have been withdrawn; many means the site
    # renamed its files, and the rows those corrections fix would come back wrong.
    ours = [k for k in CURATED if any(k.startswith(f"{year}{bill}-") for _, year, bill in tracked)]
    lost = [k for k in ours if k not in listed]
    if len(lost) > max(3, len(ours) // 10):
        raise SourceError(f"{len(lost)} of {len(ours)} corrected letters are no longer listed, e.g. {lost[0]}")
    for k in lost:
        print(f"warning: corrected letter no longer listed: {k}", file=sys.stderr)
    return by_bill


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    verify = ca_file()
    try:
        by_bill = build(args.bills, requests.Session(), verify)
        if lost := lost_bills(args.out, by_bill, args.bills):
            raise SourceError(f"no testimony now on {', '.join(lost)}, which had some; if that is right, take them out of {args.out}")
    except SourceError as e:
        print(f"Connecticut testimony unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    finally:
        os.unlink(verify)
    out = {"state": "CT", "source": "Connecticut General Assembly, written testimony submitted for committee public hearings",
           "source_url": f"{PAGE}?bill=SB-00002&doc_year=2025",
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"],
           "note": ("Each row is written testimony filed for a committee public hearing on the bill, with the stance "
                    "the submitter picked: supports, opposes, or general comments (shown as neutral). Where the letter "
                    "itself takes another position, such as opposed unless amended, the letter's is shown. Legislators "
                    "and people who wrote only for themselves are left out."),
           "by_bill": by_bill}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=args.out.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o644)  # mkstemp makes it owner-only
    os.replace(tmp, args.out)
    n = sum(len(v) for v in by_bill.values())
    print(f"Connecticut: {n} organizations on {len(by_bill)} tracked bills "
          f"({sum(r['position'] in ('support', 'oppose') for v in by_bill.values() for r in v)} for or against)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
