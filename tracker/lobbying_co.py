"""Colorado: professional lobbyists' monthly reports of each client's position on each bill (Supporting,
Opposing, Amending or Monitoring, with dates), from https://www.coloradosos.gov/pubs/lobby/reports.html
("Updated daily"). It offers a current-fiscal-year file (from July 1) and a 5-year history, nothing per year.
The 2025 and 2026 sessions fall in fiscal years 2024-25 and 2025-26, so only the 5-year file has them (196 MB,
736,000 rows on 2026-12-09). It is streamed. The current-year file is a subset of it.

Header row (checked 2026-12-09): lobbyistName, lobbyistLastName, lobbyistFirstName, lobbyistFirmName,
lobbyistZip, primaryLobbyistID, annualLobbyistRegistrationID, billNumber, billInformation, clientName,
clientZip, position, reportMonth, reportDueDate, fiscalYear, runDate. Tab-delimited, Windows-1252, CRLF, no
quoting. billNumber is SB25-288 or HB26-1139; special-session bills put a B before the number (SB25-B004 is
the legislature's SB25B-004); non-bills are OTHER26, RULES24 and so on. position holds one or more spans,
e.g. "Monitoring 08/21/2025 to 08/25/2025, Supporting 08/25/2025 to Ongoing".

Output: data/state_lobbying/co.json, by_bill keyed by record id (co-2025-sb-288), one entry per client with
its latest position and the date its first reported span began (the earliest across all lobbyists).
Usage: python -m tracker.lobbying_co [--bills DIR] [--out FILE] [--input SAVED_COPY]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills"
OUT = ROOT / "data" / "state_lobbying" / "co.json"
URL = "https://www.coloradosos.gov/pubs/lobby/downloadFiles/prof_bills_5_years.txt"
SOURCE = f"Colorado Secretary of State, lobbyist client positions on bills (5-year history), {URL}"
ENCODING = "cp1252"  # the file has no charset; its only non-ASCII bytes are 0xA7 (§) and 0xA0 (no-break space)
COLUMNS = ("lobbyistName", "billNumber", "clientName", "position")  # the ones read
POSITIONS = {"Supporting": "support", "Opposing": "oppose", "Amending": "amend", "Monitoring": "monitor"}
BILL_RE = re.compile(r"(HB|SB|HJR|SJR|HCR|SCR|HR|SR|HM|SM|HJM|SJM)(\d\d)-(B?)(\d+)")
SPAN_RE = re.compile(r"(Supporting|Opposing|Amending|Monitoring) (\d\d)/(\d\d)/(\d{4}) to (\d\d/\d\d/\d{4}|Ongoing)")


class SourceError(Exception):
    pass


def record_id(bill_number: str) -> tuple[str, bool] | None:
    """("co-2025-sb-004", True) for SB25-B004: the tracker files the 2025 special session under 2025 and
    keeps the number's zeros. None for subjects that are not bills (OTHER26, RULES24, JBC25-001)."""
    m = BILL_RE.fullmatch(bill_number.strip().upper())
    if not m:
        return None
    kind, yy, special, num = m.groups()
    # The tracker files Colorado's extraordinary sessions as 20YYs1 (B), 20YYs2 (C).
    tag = f"20{yy}s{ord(special.upper()) - ord('A')}" if special else f"20{yy}"
    return f"co-{tag}-{kind.lower()}-{num}", bool(special)


def tracked(bills_dir: Path) -> dict[str, bool]:
    """Colorado record ids in bills_dir, each with whether its session is a special session. Both sessions
    number bills from 1, so SB25-004 and SB25-B004 share the id co-2025-sb-004 and the session tells them apart."""
    return {p.stem: "special" in (json.loads(p.read_text()).get("session") or "").lower()
            for p in Path(bills_dir).glob("co-*.json")}


def latest_span(position: str) -> tuple[str, str, str] | None:
    """(position, start, end) of the span that began last, as ISO dates; "Ongoing" sorts after any date.
    On a tie the span that runs longer wins, then the one written later."""
    best = None
    for word, mm, dd, yyyy, end in SPAN_RE.findall(position):
        end = "9999-12-31" if end == "Ongoing" else f"{end[6:]}-{end[:2]}-{end[3:5]}"
        span = (POSITIONS[word], f"{yyyy}-{mm}-{dd}", end)
        if best is None or span[1:] >= best[1:]:
            best = span
    return best


def clean(s: str | None) -> str:
    return " ".join((s or "").split())  # also turns the file's no-break spaces into plain spaces


FIRM_BRACKET = re.compile(
    r"\s*\((?=[^()]*(?:\b(?:inc|llc|lp|llp|corp|strategies|consulting|public affairs|government relations|associates|"
    r"advocacy|partners|group|firm)\b|c/o))[^()]*\)[\s.,;]*$", re.I)


def client_name(s: str | None) -> str:
    """The client's name without a trailing bracketed firm ("Ibotta Inc. (Political Advocacy Inc)." gives
    "Ibotta Inc") and without trailing punctuation."""
    name = clean(s)
    stripped, n = FIRM_BRACKET.subn("", name)
    stripped = stripped.strip(" .,;") if n else name
    return stripped or name


def client_key(name: str) -> str:
    """Case and punctuation-blind key, so "Ibotta, Inc" and "Ibotta Inc." are one client."""
    return " ".join(re.sub(r"[.,;]", " ", name.casefold()).split())


def first_start(position: str) -> str | None:
    """Earliest span start in a position field, as an ISO date."""
    starts = [f"{y}-{m}-{d}" for _, m, d, y, _ in SPAN_RE.findall(position)]
    return min(starts) if starts else None


def parse(lines, bills: dict[str, bool], source_url: str = URL) -> dict[str, list[dict]]:
    """by_bill from the file's lines, header first. Raises SourceError if the layout has changed."""
    rows = csv.DictReader(lines, delimiter="\t", quoting=csv.QUOTE_NONE)
    missing = [c for c in COLUMNS if c not in (rows.fieldnames or [])]
    if missing:
        raise SourceError(f"column(s) {', '.join(missing)} not in the header {str(rows.fieldnames)[:300]}")
    best, seen, bill_rows, unreadable = {}, set(), 0, 0
    for row in rows:
        ref = record_id(row["billNumber"] or "")
        if not ref:
            continue
        bill_rows += 1
        rid, special = ref
        if rid not in bills or bills[rid] != special:
            continue
        key = tuple(map(str, row.values()))  # str: a row with extra fields holds a list
        if key in seen:  # an exact repeat (85 in the file on 2026-12-09); monthly repeats collapse below
            continue
        seen.add(key)
        span = latest_span(row["position"] or "")
        if not span:
            unreadable += 1
            continue
        org = client_name(row["clientName"])
        key2, first = (rid, client_key(org)), first_start(row["position"] or "")
        old = best.get(key2)
        earliest = min(first, old[3]) if old else first
        if old is None or span[1:] > old[0][1:]:
            best[key2] = (span, org, clean(row["lobbyistName"]), earliest)
        else:
            best[key2] = old[:3] + (earliest,)
    if not bill_rows:
        raise SourceError("no bill numbers recognized; the billNumber format may have changed")
    if seen and unreadable == len(seen):
        raise SourceError("no position could be read; the position format may have changed")
    by_bill: dict[str, list[dict]] = {}
    for (rid, _), ((position, _start, _end), org, lobbyist, first) in sorted(best.items()):
        by_bill.setdefault(rid, []).append({"organization": org, "lobbyist": lobbyist, "position": position,
                                            "date": first, "source_url": source_url})
    return by_bill


def fetch_lines(url: str = URL):
    """The file's lines as they download, decoded."""
    try:
        r = requests.get(url, stream=True, timeout=(30, 300), headers={"User-Agent": "ai-policy-tracker"})
        r.raise_for_status()
    except requests.RequestException as e:
        raise SourceError(f"could not download {url}: {e}") from e
    return (line.decode(ENCODING, errors="replace") for line in r.iter_lines() if line)


def write(out: Path, by_bill: dict) -> None:
    """Replace out in one step, so a failed run never leaves half a file."""
    doc = {"state": "CO", "source": "Colorado Secretary of State, lobbyist positions on bills", "source_url": URL,
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "kinds": ["positions"],
           "note": "Positions that registered professional lobbyists reported for their clients: supporting, opposing, "
                   "seeking amendments or monitoring, latest per organization.",
           "by_bill": by_bill}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    tmp.replace(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Colorado lobbyists' positions on tracked bills.")
    ap.add_argument("--bills", type=Path, default=BILLS, help="directory of bill records (default data/bills)")
    ap.add_argument("--out", type=Path, default=OUT, help="output file (default data/state_lobbying/co.json)")
    ap.add_argument("--input", type=Path, help="read a saved copy of the 5-year file instead of downloading it")
    args = ap.parse_args(argv)
    bills = tracked(args.bills)
    try:
        if args.input:
            with open(args.input, encoding=ENCODING, errors="replace", newline="") as f:
                by_bill = parse(f, bills)
        else:
            by_bill = parse(fetch_lines(), bills)
    except (SourceError, requests.RequestException, OSError) as e:
        print(f"Colorado lobbying: {e}. {args.out} was left as it was.", file=sys.stderr)
        return 1
    write(args.out, by_bill)
    print(f"Colorado lobbying: {sum(map(len, by_bill.values()))} organizations' positions on "
          f"{len(by_bill)} of {len(bills)} tracked bills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
