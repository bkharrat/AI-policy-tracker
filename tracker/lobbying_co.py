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

A client often has several lobbyists, each reporting for it, and they do not always agree or update together. So each
lobbyist's latest position is worked out first and then the client's: see settle(). A client is one organization however
its lobbyists typed its name (org_key in tracker/orgs.py).

Output: data/state_lobbying/co.json, by_bill keyed by record id (co-2025-sb-288), one entry per client with
its latest position, the date it took that position and, when it ended up seeking amendments or only monitoring after
supporting or opposing the bill, `earlier`: {"position": "oppose", "until": "2025-08-26"}.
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

from .orgs import display_name, state_key

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills"
OUT = ROOT / "data" / "state_lobbying" / "co.json"
URL = "https://www.coloradosos.gov/pubs/lobby/downloadFiles/prof_bills_5_years.txt"
SOURCE = f"Colorado Secretary of State, lobbyist client positions on bills (5-year history), {URL}"
ENCODING = "cp1252"  # the file has no charset; its only non-ASCII bytes are 0xA7 (§) and 0xA0 (no-break space)
COLUMNS = ("lobbyistName", "billNumber", "clientName", "position", "reportDueDate")  # the ones read
POSITIONS = {"Supporting": "support", "Opposing": "oppose", "Amending": "amend", "Monitoring": "monitor"}
BILL_RE = re.compile(r"(HB|SB|HJR|SJR|HCR|SCR|HR|SR|HM|SM|HJM|SJM)(\d\d)-(B?)(\d+)")
SIDES = {"support", "oppose"}
STRENGTH = {"support": 2, "oppose": 2, "amend": 1, "monitor": 0}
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


def closing_dates(bills_dir: Path) -> dict[str, str]:
    """The date each Colorado record's bill was signed, vetoed or died, for bills that have finished."""
    out = {}
    for p in Path(bills_dir).glob("co-*.json"):
        done = [h["date"] for h in json.loads(p.read_text()).get("stage_history") or []
                if h.get("stage") in ("enacted", "vetoed", "dead") and h.get("date")]
        if done:
            out[p.stem] = max(done)
    return out


def spans(position: str) -> list[tuple[str, str, str]]:
    """(start, end, position) for each span in a position field, as ISO dates; "Ongoing" sorts after any date."""
    return [(f"{yyyy}-{mm}-{dd}", "9999-12-31" if end == "Ongoing" else f"{end[6:]}-{end[:2]}-{end[3:5]}", POSITIONS[word])
            for word, mm, dd, yyyy, end in SPAN_RE.findall(position)]


def settle(histories: dict[str, list[tuple[str, str, str]]], closed: str | None = None) -> dict:
    """One client's position on one bill, from each of its lobbyists' spans in the order they began.

    A lobbyist's latest position is the span that began last. The client's comes from the lobbyists still reporting at
    its last reported date. If any of them still supports or opposes the bill, that is the client's position, because a
    colleague who only monitors the bill does not withdraw it. Otherwise, or if both sides are open, the latest to begin.
    `closed` is the day the bill was signed, vetoed or died. Spans that ran past it all count as open to the end: the
    dates after that are when each lobbyist's registration lapsed ("Opposing ... to 12/31/2025" beside a colleague's
    "to 06/30/2026" on a bill that died in August).

    `date` is the day the client took the position: the start of the unbroken stretch in which one lobbyist or another
    reported it, after the last day any of them reported a stronger or an opposite position. If they overlapped to the
    end, it is the latest start.
    `earlier` is the last side the client took, and the date it ended, when the position is not itself a side."""
    latest, held = [], []
    for who, reported in histories.items():
        runs = []  # back-to-back spans of one position made into one
        for start, end, position in reported:
            if runs and runs[-1][2] == position:
                runs[-1] = (runs[-1][0], max(runs[-1][1], end), position)
            else:
                runs.append((start, end, position))
        start, end, position = runs[-1]
        latest.append((start, min(end, closed or end), position, who))
        for (start, end, position), after in zip(runs, runs[1:] + [None]):
            # Some reports leave a replaced position running to the same end date as the one that replaced it.
            held.append((start, min(end, after[0]) if after else end, position))
    last = max(x[1] for x in latest)
    still_open = [x for x in latest if x[1] == last]
    date, _, position, who = max([x for x in still_open if x[2] in SIDES] or still_open, key=lambda x: x[0])
    other = max((end for _, end, pos in held if pos != position and STRENGTH[pos] >= STRENGTH[position]), default="")
    since = date
    for start, end, pos in sorted(held, reverse=True):
        # A gap between two lobbyists when none reported anything else is not a change of position.
        gap = end < since and any(p != position and s < since and e > end for s, e, p in held)
        if pos == position and start < since and not gap:
            since = start
            if start >= other:
                date = start
    out = {"position": position, "date": date, "lobbyist": who}
    sides = [(end, start, pos) for start, end, pos in held if pos in SIDES]
    if position not in SIDES and sides:
        until, _, side = max(sides)
        out["earlier"] = {"position": side, "until": until}
    return out


def clean(s: str | None) -> str:
    return " ".join((s or "").split())  # also turns the file's no-break spaces into plain spaces


FIRM_BRACKET = re.compile(
    r"\s*\((?=[^()]*(?:\b(?:inc|llc|lp|llp|corp|strategies|consulting|public affairs|government relations|associates|"
    r"advocacy|partners|group|firm)\b|c/o))[^()]*\)[\s.,;]*$", re.I)


# JLH hands clients on to other lobbyists, who type its name in front: "JLH Consulting & Public Affairs, LLC - Pikes Peak
# School District Alliance", "JLH Consulting and Public Affairs LLC (Douglas County School District)".
VIA_FIRM = re.compile(r"^JLH Consulting (?:&|and) Public Affairs,? LLC\s*(?:-\s*(?P<dash>.+)|\((?P<bracket>[^()]+)\))$", re.I)
AFTER_DASHES = re.compile(r"\s+--\s+\S.*$")  # "COLORADO CHIROPRATIC ASSOCIATION -- 5280 Strategies"


def client_name(s: str | None) -> str:
    """The client's name without a lobbying firm typed around it ("Ibotta Inc. (Political Advocacy Inc)." gives
    "Ibotta Inc") and without the trailing punctuation that leaves."""
    name = clean(s)
    via = VIA_FIRM.match(name)
    name = (via["dash"] or via["bracket"]) if via else AFTER_DASHES.sub("", name)
    stripped, n = FIRM_BRACKET.subn("", name)
    stripped = stripped.strip(" .,;") if n else name
    return stripped or name


def client_key(name: str) -> str:
    """One key per organization, however its lobbyists typed it: "Ibotta, Inc" and "Ibotta Inc.", "US Chamber of
    Commerce" and "U.S. Chamber of Commerce"."""
    return state_key(name, "CO")


def best_spelling(names: list[str], key: str) -> str:
    """The spelling to show for a client, always one its lobbyists filed: the one tracker/orgs.py would pick, or the
    commonest where that would only tidy one up ("Comcast" from "COMCAST")."""
    pick = display_name(sorted(set(names)), key)
    return pick if pick in names else max(dict.fromkeys(names), key=names.count)


def parse(lines, bills: dict[str, bool], source_url: str = URL, closed: dict[str, str] | None = None) -> dict[str, list[dict]]:
    """by_bill from the file's lines, header first. Raises SourceError if the layout has changed."""
    rows = csv.DictReader(lines, delimiter="\t", quoting=csv.QUOTE_NONE)
    missing = [c for c in COLUMNS if c not in (rows.fieldnames or [])]
    if missing:
        raise SourceError(f"column(s) {', '.join(missing)} not in the header {str(rows.fieldnames)[:300]}")
    # (record, client) -> lobbyist -> (start, position) -> (report's due date, end, place in the field)
    held: dict[tuple[str, str], dict[str, dict[tuple[str, str], tuple[str, str, int]]]] = {}
    spellings: dict[tuple[str, str], list[str]] = {}
    lobbyists: dict[str, str] = {}
    bill_rows = read = unreadable = 0
    for row in rows:
        ref = record_id(row["billNumber"] or "")
        if not ref:
            continue
        bill_rows += 1
        rid, special = ref
        if rid not in bills or bills[rid] != special:
            continue
        read += 1
        found = spans(row["position"] or "")
        if not found:
            unreadable += 1
            continue
        org, lobbyist = client_name(row["clientName"]), clean(row["lobbyistName"])
        key = (rid, client_key(org))
        spellings.setdefault(key, []).append(org)
        who = lobbyist.casefold()
        lobbyists.setdefault(who, lobbyist)
        mine = held.setdefault(key, {}).setdefault(who, {})
        due = re.sub(r"(\d\d)/(\d\d)/(\d{4})", r"\3-\1-\2", row["reportDueDate"] or "")
        for i, (start, end, position) in enumerate(found):
            # Each monthly report repeats the spans that touch its month; the newest report has the right end date.
            new = (due, end, i)
            mine[(start, position)] = max(mine.get((start, position), new), new)
    if not bill_rows:
        raise SourceError("no bill numbers recognized; the billNumber format may have changed")
    if read and unreadable == read:
        raise SourceError("no position could be read; the position format may have changed")
    by_bill: dict[str, list[dict]] = {}
    for (rid, key), who in sorted(held.items()):
        # In the order they began; on a tie the one that ran longer is the later, then the one written later.
        histories = {w: [(start, end, position) for start, end, _, position in sorted(
            (start, end, i, position) for (start, position), (_, end, i) in mine.items())] for w, mine in who.items()}
        got = settle(histories, (closed or {}).get(rid))
        entry = {"organization": best_spelling(spellings[(rid, key)], key), "lobbyist": lobbyists[got["lobbyist"]],
                 "position": got["position"], "date": got["date"], "source_url": source_url}
        if "earlier" in got:
            entry["earlier"] = got["earlier"]
        by_bill.setdefault(rid, []).append(entry)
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
                   "seeking amendments or monitoring. Each organization's latest position is shown. Where its lobbyists "
                   "reported different ones, a side still open when the bill was finished counts over the others.",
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
    bills, closed = tracked(args.bills), closing_dates(args.bills)
    try:
        if args.input:
            with open(args.input, encoding=ENCODING, errors="replace", newline="") as f:
                by_bill = parse(f, bills, closed=closed)
        else:
            by_bill = parse(fetch_lines(), bills, closed=closed)
    except (SourceError, requests.RequestException, OSError) as e:
        print(f"Colorado lobbying: {e}. {args.out} was left as it was.", file=sys.stderr)
        return 1
    write(args.out, by_bill)
    print(f"Colorado lobbying: {sum(map(len, by_bill.values()))} organizations' positions on "
          f"{len(by_bill)} of {len(bills)} tracked bills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
