"""Iowa: organizations whose registered lobbyists declared For, Against or Undecided on each tracked bill.

Source: lobbyist declarations filed with the Iowa Legislature, real time and timestamped. The public page
  https://www.legis.iowa.gov/lobbyist/reports/declarations?ba=HF2082&ga=91
shows only the latest 50 rows; its "Click to load all declarations" link POSTs the page's search form to
?action=search with loadAll=true and gets back every row as <tr class="decRow"> fragments. Columns (checked
2026-12-09): Bill, LSB Number, Lobbyist, Declaration, Client, Date ("Last declaration action date",
MM/DD/YYYY hh:mm AM), Comments. A change of position is filed as a new row, so one client can have several
rows on a bill. Declarations are For, Against, Undecided or Withdrawn. robots.txt (checked 2026-12-09)
disallows only /chambers/; the site's disclaimer restricts reuse of photographs only.

Each client keeps its latest declaration on the bill, dated from the day it first took that position. A lobbyist's
withdrawn declaration is dropped, so a client whose lobbyists all withdrew is left out. A For or Against that still
stands counts over a colleague's Undecided. The lobbyists who last filed the position shown are joined with "; ".
A client now Undecided that had been For or Against also gets `earlier`: {"position": "oppose", "until": "2026-03-10"},
the day that declaration was replaced. A person who registered on their own behalf (client and lobbyist are the same
name, as "Katherine Bogaards" on SF 2166) is not an organization and is left out.

Output: data/state_lobbying/ia.json (contract: docs/state-lobbying-module-spec.md).
Usage: python -m tracker.lobbying_ia [--bills data/bills] [--out data/state_lobbying/ia.json]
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

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "state_lobbying" / "ia.json"
URL = "https://www.legis.iowa.gov/lobbyist/reports/declarations"
HEADERS = {"User-Agent": "ai-policy-tracker (+https://github.com/bkharrat/AI-policy-tracker)"}
COLUMNS = ["Bill", "LSB Number", "Lobbyist", "Declaration", "Client", "Date", "Comments"]
POSITIONS = {"For": "support", "Against": "oppose", "Undecided": "neutral", "Withdrawn": None}
SIDES = {"support", "oppose"}
EMPTY = "No declarations in the system"


class SourceError(Exception):
    pass


def bill_key(s: str) -> tuple[str, int] | None:
    """("HF", 2082) from "HF 2082", "HF2082" or "hf-2082"."""
    m = re.fullmatch(r"([A-Z]+)[\s-]*0*(\d+)", (s or "").strip().upper())
    return (m.group(1), int(m.group(2))) if m else None


def general_assembly(rec: dict) -> int | None:
    """91 from "91st General Assembly"; else from the introduced year (the 91st sat in 2025-2026)."""
    m = re.search(r"(\d+)(?:st|nd|rd|th) General Assembly", rec.get("session") or "")
    if m:
        return int(m.group(1))
    year = (rec.get("dates") or {}).get("introduced", "")[:4]
    return (int(year) - 1843) // 2 if year.isdigit() else None


def check_columns(html: str) -> None:
    table = BeautifulSoup(html, "html.parser").find("table", id="declarationsTable")
    heads = [th.get_text(" ", strip=True) for th in table.find_all("th")] if table else []
    if heads != COLUMNS:
        raise SourceError(f"declarations table columns changed: {heads}")


def parse(html: str) -> list[dict]:
    """Every declaration row in a declarations page or load-all fragment, in source order."""
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.select("tr.decRow"):
        cells = [" ".join(td.get_text(" ", strip=True).split()) for td in tr.find_all("td")]
        if len(cells) != len(COLUMNS) or cells[3] not in POSITIONS:
            raise SourceError(f"unexpected declaration row: {cells}")
        try:
            when = datetime.strptime(cells[5], "%m/%d/%Y %I:%M %p")
        except ValueError:
            raise SourceError(f"unexpected declaration date: {cells[5]!r}") from None
        rows.append({"bill": cells[0], "lobbyist": cells[2], "declaration": cells[3], "client": cells[4],
                     "when": when})
    if not rows and EMPTY not in soup.get_text():
        raise SourceError("declarations response has neither rows nor the no-declarations notice")
    return rows


def same_name(name: str) -> str:
    """A name with case and punctuation dropped, to tell when a client is the lobbyist."""
    return " ".join(re.sub(r"[^\w ]", " ", name.lower()).split())


def latest(rows: list[dict]) -> list[dict]:
    """One entry per client: the position it now holds, with the lobbyists who last filed it."""
    clients: dict[str, dict[str, list[dict]]] = {}  # client -> lobbyist -> its declarations
    for r in rows:
        if same_name(r["client"]) != same_name(r["lobbyist"]):
            clients.setdefault(" ".join(r["client"].lower().split()), {}).setdefault(r["lobbyist"], []).append(r)
    out = []
    for by_lobbyist in clients.values():
        for filed in by_lobbyist.values():  # oldest first; the page lists the newest first, also within a minute
            filed.reverse()
            filed.sort(key=lambda r: r["when"])
        standing = [filed[-1] for filed in by_lobbyist.values() if POSITIONS[filed[-1]["declaration"]]]
        if not standing:
            continue
        top = max([r for r in standing if POSITIONS[r["declaration"]] in SIDES] or standing, key=lambda r: r["when"])
        position = POSITIONS[top["declaration"]]
        filers = [r["lobbyist"] for r in standing if r["when"] == top["when"] and r["declaration"] == top["declaration"]]
        # Sides that were replaced or withdrawn: (the day that happened, the side).
        ended = [(after["when"], POSITIONS[r["declaration"]]) for filed in by_lobbyist.values()
                 for r, after in zip(filed, filed[1:]) if POSITIONS[r["declaration"]] in SIDES and after["declaration"] != r["declaration"]]
        # The position dates from its first filing by any lobbyist after the client's last different side ended.
        since = max((when for when, side in ended if side != position), default=datetime.min)
        date = min([r["when"] for filed in by_lobbyist.values() for r in unbroken(filed, position) if r["when"] >= since], default=top["when"])
        entry = {"organization": top["client"], "position": position, "date": date.strftime("%Y-%m-%d"), "lobbyist": "; ".join(filers) or None}
        if position not in SIDES and ended:
            when, side = max(ended)
            entry["earlier"] = {"position": side, "until": when.strftime("%Y-%m-%d")}
        out.append(entry)
    return sorted(out, key=lambda r: r["organization"].lower())


def unbroken(filed: list[dict], position: str) -> list[dict]:
    """A lobbyist's last declarations in a row for a position; none if it has since declared another."""
    out = []
    for r in reversed(filed):
        if POSITIONS[r["declaration"]] != position:
            break
        out.append(r)
    return out


def page_url(ident: str, ga: int) -> str:
    return f"{URL}?ba={ident}&ga={ga}"


def fetch_all(session, ident: str, ga: int) -> str:
    """Every declaration on one bill, as the page's own "load all" request gets them."""
    data = {"ga": ga, "date": datetime.now(timezone.utc).strftime("%m/%d/%Y %H:%M:%S"), "personID": "",
            "clientID": "", "ba": ident, "index": 1, "loadAll": "true"}
    r = session.post(f"{URL}?action=search", data=data, headers=HEADERS, timeout=60)
    if r.status_code != 200:
        raise SourceError(f"{ident}: HTTP {r.status_code}")
    return r.text


def build(bills_dir: Path, session, pause: float = 1.0) -> dict[str, list[dict]]:
    index: dict[tuple[str, int, int], list[str]] = {}
    for p in sorted(Path(bills_dir).glob("ia-*.json")):
        rec = json.loads(p.read_text())
        key, ga = bill_key(rec.get("identifier", "")), general_assembly(rec)
        if key and ga:
            index.setdefault((*key, ga), []).append(rec["id"])
    by_bill: dict[str, list[dict]] = {}
    checked = False
    for (kind, num, ga), ids in sorted(index.items()):
        if len(ids) > 1:  # two records for one bill: ambiguous, never guess
            continue
        ident = f"{kind}{num}"
        if not checked:
            r = session.get(page_url(ident, ga), headers=HEADERS, timeout=60)
            if r.status_code != 200:
                raise SourceError(f"declarations page: HTTP {r.status_code}")
            check_columns(r.text)
            checked = True
            time.sleep(pause)
        rows = [r for r in parse(fetch_all(session, ident, ga)) if bill_key(r["bill"]) == (kind, num)]
        time.sleep(pause)
        entries = [{**e, "source_url": page_url(ident, ga)} for e in latest(rows)]
        if entries:
            by_bill[ids[0]] = entries
    return dict(sorted(by_bill.items()))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    try:
        by_bill = build(args.bills, requests.Session())
    except (requests.RequestException, SourceError) as e:
        print(f"Iowa lobbyist declarations unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    out = {"state": "IA", "source": "Iowa Legislature, lobbyist declarations on bills",
           "source_url": URL, "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"],
           "note": "Registered lobbyists declare For, Against or Undecided on a bill for each client; "
                   "this lists each client's latest declaration and the day it took that position. Undecided is "
                   "shown as neutral.",
           "by_bill": by_bill}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=args.out.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o644)  # mkstemp makes it owner-only
    os.replace(tmp, args.out)
    print(f"Iowa: {sum(len(v) for v in by_bill.values())} organization positions on {len(by_bill)} tracked bills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
