"""Washington: who testified in support, in opposition or otherwise on each tracked AI bill.

Source: the Legislature's bill reports, written by committee staff for every committee hearing, which
end with "Persons Testifying: (In support) Name, Organization; ... (Opposed) ...; (Other) ...", and
the same for "Persons Signed In To Testify But Not Testifying". Published as HTML at
  https://lawfilesext.leg.wa.gov/biennium/<2025-26>/Htm/Bill%20Reports/<House|Senate>/
Witnesses listed without an organization are individuals and are left out, as are legislators.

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

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "state_lobbying" / "wa.json"
BASE = "https://lawfilesext.leg.wa.gov"
HEADERS = {"User-Agent": "ai-policy-tracker (+https://github.com/bkharrat/AI-policy-tracker)"}
LABELS = {"in support": "support", "pro": "support", "support": "support", "opposed": "oppose", "con": "oppose",
          "in opposition": "oppose", "other": "neutral", "neutral": "neutral", "concerns": "neutral"}
NOT_ORG = re.compile(r"^(prime sponsor|sponsor|self|citizen|private citizen|none)$|^(senator|representative)\b", re.I)


TITLE_RE = re.compile(
    r"^(?:[\w&.'/-]+\s+){0,4}?(?:director|ceo|coo|cfo|president|vp|chair|chairman|chairwoman|chairperson|co-chair|"
    r"counsel|manager|officer|advisor|adviser|founder|co-founder|owner|partner|professor|dr\.?|attorney|esq\.?|"
    r"lobbyist|coordinator|executive|chief|principal|fellow|consultant|specialist|analyst)\s*,\s+", re.I)


def strip_title(org: str) -> str:
    """The organization without a leading job title ("Executive Director, Acme" gives "Acme")."""
    while True:
        m = TITLE_RE.match(org)
        if not m or not org[m.end():].strip():
            return org
        org = org[m.end():].strip()


def biennium(year: int) -> str:
    start = year if year % 2 else year - 1
    return f"{start}-{str(start + 1)[2:]}"


def parse(html: str) -> tuple[str | None, list[tuple[str, str]]]:
    """(first hearing date, [(organization, position)]) from one bill report."""
    text = re.sub(r"\s+", " ", BeautifulSoup(html, "html.parser").get_text(" "))
    date = None
    m = re.search(r"Committee Activity:.*?(\d{1,2})/(\d{1,2})/(\d{2})", text)
    if m:
        date = f"20{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    rows = []
    for sec in re.finditer(r"Persons (?:Testifying|Signed In To Testify But Not Testifying)\s*(?:\([^)]*\))?\s*:(.*?)(?=Persons (?:Testifying|Signed In)|Persons Testifying|Staff Summary|$)", text, re.S):
        body = sec.group(1)
        parts = re.split(r"\((In support|Opposed|Other|Pro|Con|In opposition|Neutral|Concerns)\)", body, flags=re.I)
        for label, chunk in zip(parts[1::2], parts[2::2]):
            pos = LABELS.get(label.lower())
            if not pos:
                continue
            for entry in re.split(r";\s*(?:and\s+)?", chunk.strip().rstrip(".")):
                entry = re.sub(r"^and\s+", "", entry.strip())
                if "," not in entry:
                    continue  # a person with no organization
                org = strip_title(entry.split(",", 1)[1].strip()).rstrip(".")
                if org and not NOT_ORG.search(org):
                    rows.append((org, pos))
    return date, rows


def listing(session: requests.Session, bienn: str, chamber: str) -> list[str]:
    url = f"{BASE}/biennium/{bienn}/Htm/Bill%20Reports/{chamber}/"
    r = session.get(url, headers=HEADERS, timeout=60)
    if r.status_code == 404:  # a biennium with no reports yet (bills pre-filed for the next session)
        return []
    r.raise_for_status()
    return [unquote(h) for h in re.findall(r'HREF="([^"]+\.htm)"', r.text, re.I)]


def build(bills_dir: Path, session: requests.Session) -> dict[str, list[dict]]:
    records = [json.loads(p.read_text()) for p in sorted(Path(bills_dir).glob("wa-*.json"))]
    cache: dict[tuple[str, str], list[str]] = {}
    by_bill = {}
    for rec in records:
        m = re.match(r"wa-(\d{4})-[a-z]+-(\d+)$", rec["id"])
        if not m:
            continue
        year, num = int(m.group(1)), m.group(2).lstrip("0")
        bienn = biennium(year)
        latest: dict[str, dict] = {}
        for chamber in ("Senate", "House"):
            if (bienn, chamber) not in cache:
                cache[(bienn, chamber)] = listing(session, bienn, chamber)
                time.sleep(1)
            files = [f for f in cache[(bienn, chamber)] if re.match(rf"^{num}(-|\s)", f.rsplit("/", 1)[-1])]
            for f in files:
                url = BASE + quote(f)
                r = session.get(url, headers=HEADERS, timeout=60)
                time.sleep(1)
                if r.status_code != 200:
                    continue
                date, rows = parse(r.content.decode("latin-1"))
                for org, pos in rows:
                    k = " ".join(org.lower().split())
                    if k not in latest or (date or "") >= (latest[k]["date"] or ""):
                        latest[k] = {"organization": org, "position": pos, "date": date, "lobbyist": None, "source_url": url}
        if latest:
            by_bill[rec["id"]] = sorted(latest.values(), key=lambda r: r["organization"].lower())
    return by_bill


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    try:
        by_bill = build(args.bills, requests.Session())
    except requests.RequestException as e:
        print(f"Washington bill reports unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    out = {"state": "WA", "source": "Washington State Legislature bill reports",
           "source_url": f"{BASE}/biennium/", "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"],
           "note": "Testimony in support, in opposition or other at committee hearings, as summarized in staff bill reports.",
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
