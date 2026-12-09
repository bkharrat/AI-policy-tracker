"""Connecticut: organizations that submitted written testimony on each tracked AI bill, with the stance they chose.

Source (checked 2026-12-09): the General Assembly's testimony pages. "Testimony For Bill Number ... In All
Committees" (https://www.cga.ct.gov/aspx/CGADisplayTestimonies/CGADisplayTestimony.aspx?bill=SB-00002&doc_year=2025)
fills itself by POSTing {"billNum": "SB-00002", "SVSessYear": "2025"} to
  /aspx/CGADisplayTestimonies/CGADisplayTestimony.aspx/getTestimonyByAllCommAndBillNumber
which answers {"d": "<JSON list>"} of {"commCode", "LinkText", "LinkURL"}, one per testimony PDF, e.g.
  LinkText "January, Brianna, Director-Chamber of Progress-Opposes"
  LinkURL  https://www.cga.ct.gov/2025/gldata/TMY/2025SB-00002-R000226-<LinkText>-TMY.PDF  (R + 2 digits + MMDD of the hearing)
LinkText is "Last, First[, Title]" + "-Organization" when one was given + "-" + the stance from the submission
form's "Supports or Opposes" radio (CGATestimonySubmission.js offers Supports, Opposes, General Comments and NA; the
lists so far show only Supports, Opposes and blank). No organization in the 685 entries for tracked bills holds a comma
(one firm's "Inc." comes as "VRSim-Inc."), so the organization starts at the first hyphen after the last comma; a
spaced " - " (it seems to replace "/" or "&", as in "President - CEO") is not a separator.
robots.txt allows /aspx/; it disallows /asp/menu/ and /asp/cgabillstatus/, which are not used.
cga.ct.gov leaves its GoDaddy intermediate out of the TLS handshake; tracker/certs/ct/ ships it (in its own folder,
since tracker/lobbying_il.py loads every .pem directly in tracker/certs) and it is added to certifi's roots.

Rows without an organization, anonymous submissions, "self" and legislators are left out. A blank stance gives
position "lobbied": the organization submitted testimony on the bill without saying for or against.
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
from urllib.robotparser import RobotFileParser

import certifi
import requests
from requests.utils import requote_uri

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "state_lobbying" / "ct.json"
CERT = Path(__file__).resolve().parent / "certs" / "ct" / "godaddy-secure-certificate-authority-g2.pem"
BASE = "https://www.cga.ct.gov"
ENDPOINT = f"{BASE}/aspx/CGADisplayTestimonies/CGADisplayTestimony.aspx/getTestimonyByAllCommAndBillNumber"
PAGE = f"{BASE}/aspx/CGADisplayTestimonies/CGADisplayTestimony.aspx"
AGENT = "ai-policy-tracker"
HEADERS = {"User-Agent": f"{AGENT} (+https://github.com/bkharrat/AI-policy-tracker)"}
STANCES = {"supports": "support", "support": "support", "opposes": "oppose", "oppose": "oppose",
           "general comments": "neutral", "neutral": "neutral", "na": "lobbied", "": "lobbied"}
SEP = re.compile(r"(?:(?<! )-|-(?! ))(?!s\b)")  # not " - ", and not the "-s" left by a dropped apostrophe
NOT_ORG = re.compile(r"^(self|myself|none|n[-/]?a|individual|citizen|private citizen|retired|resident|parent)\.?$"
                     r"|^(CGA|(CT |Connecticut )?General Assembly|\d+(st|nd|rd|th) (House |Assembly |Senate )?District)$"
                     r"|\b(House|Senate) (Democrats|Republicans|Democratic Caucus|Republican Caucus)\b", re.I)
LEGISLATOR = re.compile(r"\b(State Represen\w*|Senators?|(House|Senate) (Majority|Minority) Leader|Speaker of the House)\b",
                        re.I)


class SourceError(Exception):
    pass


def parse_entry(text: str) -> tuple[str, str] | None:
    """(organization, position) from one LinkText, or None for individuals, legislators and unknown stances."""
    m = re.match(r"(.*)-([A-Za-z ]*)$", text.strip())
    if not m or m.group(2).strip().lower() not in STANCES:
        return None
    head, comma, tail = m.group(1).rpartition(",")
    sep = SEP.search(tail) if comma else None
    if not sep:
        return None  # no organization given
    person, org = head + "," + tail[:sep.start()], " ".join(tail[sep.end():].split())
    if not org or NOT_ORG.search(org) or LEGISLATOR.search(person) or person.lower().startswith("anonymous"):
        return None
    return org, STANCES[m.group(2).strip().lower()]


def hearing_date(url: str, year: int, bill: str) -> str | None:
    """Hearing date from a testimony URL, or None when the URL is for another bill."""
    m = re.search(rf"/{year}{bill}-R\d\d(\d\d)(\d\d)-", url, re.I)
    return f"{year}-{m.group(1)}-{m.group(2)}" if m else None


def parse(rows: list[dict], year: int, bill: str) -> list[dict]:
    """One row per organization, keeping its latest testimony (a stated stance wins over none on the same day)."""
    latest: dict[str, dict] = {}
    for r in rows:
        got, date = parse_entry(r.get("LinkText") or ""), hearing_date(r.get("LinkURL") or "", year, bill)
        if not got or not date:
            continue
        org, pos = got
        k, rank = " ".join(org.lower().split()), (date, pos != "lobbied")
        if k not in latest or rank >= (latest[k]["date"], latest[k]["position"] != "lobbied"):
            latest[k] = {"organization": org, "position": pos, "date": date, "lobbyist": None,
                         "source_url": requote_uri(r["LinkURL"])}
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
    by_bill = {}
    for rid, year, bill in index(bills_dir):
        r = call("POST", ENDPOINT, json={"billNum": bill, "SVSessYear": str(year)})
        if r.status_code != 200:
            raise SourceError(f"testimony list for {bill} ({year}) answered HTTP {r.status_code}")
        try:
            rows = json.loads(r.json()["d"])
        except (ValueError, KeyError, TypeError) as e:
            raise SourceError(f"unexpected testimony list for {bill} ({year}): {e}") from e
        if rows and not {"LinkText", "LinkURL"} <= set(rows[0]):
            raise SourceError(f"testimony list fields changed: {sorted(rows[0])}")
        if parsed := parse(rows, year, bill):
            by_bill[rid] = parsed
    return by_bill


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    verify = ca_file()
    try:
        by_bill = build(args.bills, requests.Session(), verify)
    except SourceError as e:
        print(f"Connecticut testimony unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    finally:
        os.unlink(verify)
    out = {"state": "CT", "source": "Connecticut General Assembly, written testimony submitted for committee public hearings",
           "source_url": f"{PAGE}?bill=SB-00002&doc_year=2025",
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions", "bills"],
           "note": ("Each row is written testimony filed for a committee public hearing on the bill, with the stance "
                    "the submitter picked (supports, opposes, or general comments as neutral); 'lobbied' means the "
                    "organization filed testimony but picked no stance. The organization is the affiliation the "
                    "submitter typed, so some rows are members or staff writing for themselves; anonymous filings and "
                    "legislators are left out."),
           "by_bill": by_bill}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=args.out.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o644)  # mkstemp makes it owner-only
    os.replace(tmp, args.out)
    n = sum(len(v) for v in by_bill.values())
    print(f"Connecticut: {n} organizations on {len(by_bill)} tracked bills "
          f"({sum(r['position'] != 'lobbied' for v in by_bill.values() for r in v)} with a stated position)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
