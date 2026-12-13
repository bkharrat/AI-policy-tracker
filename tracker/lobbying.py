"""Federal lobbying: LD-2 quarterly reports from the Lobbying Disclosure Act API (lda.gov) that name
119th Congress bills or mention AI.

The API has no issue-code filter, so every 2025 and 2026 filing is read, oldest posting first, and
data/state/lobbying.json keeps a cursor (the last dt_posted read for each filing year). The first run
is a backfill of about 200,000 filings (8,000 pages of 25, about 1.5 seconds each); it stops after
--max-pages and the next run continues from the cursor. After that a night reads only the filings
posted since the cursor's day. An amendment is a new filing with its own posting time, so it is
picked up the same way. Bills added to data/bills later are caught up with the API's text search.

Docs: https://lda.gov/api/redoc/v1/ (OpenAPI file: https://lda.gov/api/openapi/v1/). Free key from
https://lda.gov/api/register/ in LDA_API_KEY; 120 requests a minute, shared by all of an account's keys.

Output: data/lobbying.json, plus the lobbying array and signals.lobbying_filings of each
data/bills/us-119-*.json record.
Usage: LDA_API_KEY=... python -m tracker.lobbying [--max-pages N] [--full] [--attach-only]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from .files import write_atomic
from .orgs import org_key
from .quota import OverBudget, Quota
from .terms import clean, load_terms

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BILLS = DATA / "bills"
OUT = DATA / "lobbying.json"
STATE_FILE = DATA / "state" / "lobbying.json"
TOTALS_FILE = DATA / "state" / "lobbying_totals.json"  # every quarterly report's amount, for total spending
API = "https://lda.gov/api/v1/"
DOC_URL = "https://lda.gov/filings/public/filing/{}/print/"  # the filing as filed; not rate limited
CONGRESS_BY_YEAR = {2025: 119, 2026: 119}  # bill numbers restart with each Congress
YEARS = tuple(sorted(CONGRESS_BY_YEAR, reverse=True))  # newest first, so a partial backfill has the current year
PAGE_SIZE = 25  # the API's maximum
INTERVAL = 0.75  # seconds between requests: at most 80 a minute, under the documented 120
MAX_WAIT = 600  # a 429 asking for a longer wait ends the run; the cursor is kept
SAVE_EVERY = 100  # pages
SNIPPET = 200
QUARTERS = {"first_quarter": "Q1", "second_quarter": "Q2", "third_quarter": "Q3", "fourth_quarter": "Q4"}
AMOUNT_NOTE = "reported for the whole filing, across all issues"
PER_BILL = 150
# Wording the API's terms of service require (https://lda.gov/api/tos/), with the retrieval date.
DISCLAIMER = ("Senate Office of Public Records cannot vouch for the data or analyses derived from these data "
              "after the data have been retrieved from LDA.gov.")
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# A bill or resolution number as filers write it: H.R. 1234, HR1234, H. R. 1234, S. 146, S.146, S 146,
# H.J.Res. 12, S.J. Res. 5, H.Con.Res. 3, H.ConRes.3, H.Res. 9, S.Res. 9. The "S" is case-sensitive
# because a lower-case "s. 301" means a section. Not matched: Section 230, S. Rept. 119-12, H.R. Rep.,
# Pub. L. 119-21, U.S. 2026, FCC'S 5G, $1,000, or a number glued to a hyphen or decimal.
BILL_RE = re.compile(
    r"(?<![\w.'’])"                                         # starts a word: not "U.S. 12" or "AMERICA'S 2026"
    r"(?:(?P<hr>H\.? ?R)|(?P<ch>[HS]))\.? ?"                # H.R. or HR, else H or S
    r"(?:(?P<kind>J|Con|CON)?\.? ?(?P<res>Res|RES)\.? ?)?"  # J.Res. / Con.Res. / Res.
    r"(?P<num>[1-9]\d{0,4})"
    r"(?!\d|[.,]\d| ?- ?\d)"                                # not 123456, 3.5, 1,000 or 119-21
    r"(?:(?!\w)|(?=[A-Z][a-z]))"                            # not "5G"; allows "H.R. 2866No Visas Act"
)
# Wording right after a bill number that places it in an earlier Congress. Reports for 2025 and 2026 still
# name bills of the 118th Congress, and the same number belongs to a different bill in the 119th.
EARLIER_CONGRESS = re.compile(r"11[0-8]th|(previous|prior|last) congress|\bAct,? (of )?20(1\d|2[0-4])\b", re.I)
NOT_AI = re.compile(r"\bAI/ANs?\b")  # American Indian/Alaska Native, common in health filings


class Budget(Exception):
    pass


class Client:
    def __init__(self, key: str, max_calls: int):
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Token {key}", "Accept": "application/json"})
        self.calls, self.max_calls, self.last = 0, max_calls, 0.0
        self.quota = Quota("lda", run_cap=max_calls)  # LDA limits per minute (paced below); the ledger records use

    def get(self, url: str, params: dict | None = None) -> dict:
        if not url.startswith(API):
            raise RuntimeError(f"unexpected next link {url}")  # never send the key elsewhere
        for attempt in range(5):
            try:
                self.quota.take()
            except OverBudget:
                raise Budget()
            wait = self.last + INTERVAL - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            self.calls += 1
            r = self.s.get(url, params=params, timeout=120)
            if r.status_code == 429:
                retry = r.headers.get("Retry-After", "")
                retry = int(retry) if retry.isdigit() else 60 * (attempt + 1)
                if retry > MAX_WAIT:
                    raise Budget(f"throttled for {retry} s")
                time.sleep(retry + 1)
                continue
            if r.status_code >= 500:
                time.sleep(30 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"LDA API kept failing: HTTP {r.status_code} for {r.url}")


def is_quarterly(ftype: str) -> bool:
    """LD-2 reports: Q1-Q4, terminations (1T), amendments (1A), termination amendments (1@), each with a
    no-activity "Y" variant. RR and RA are LD-1 registrations; MM and YY are pre-2008 half-year reports."""
    return ftype[:1] in ("Q", "1", "2", "3", "4")


def is_amendment(ftype: str) -> bool:
    return ftype[:1] in ("1", "2", "3", "4") and ftype[1:2] in ("A", "@")


def bill_refs(text: str | None, year: int | None) -> list[str]:
    """Record ids (us-119-hr-1234) of the bills a filing's issue text names, in order, without repeats."""
    congress = CONGRESS_BY_YEAR.get(year)
    if not congress or not text:
        return []
    text = " ".join(text.split())
    out = []
    for m in BILL_RE.finditer(text):
        if EARLIER_CONGRESS.search(text[m.end():m.end() + 90].split(";")[0]):  # "H.R. 4366 (118th Congress)", "S.2714, CREATE AI Act of 2023"
            continue
        if m["res"]:
            if m["hr"]:
                continue
            kind = m["ch"].lower() + (m["kind"] or "").lower() + "res"
        elif m["hr"]:
            kind = "hr"
        elif m["ch"] == "S":
            kind = "s"
        else:
            continue  # a lone "H 12" is not a bill
        rid = f"us-{congress}-{kind}-{int(m['num'])}"
        if rid not in out:
            out.append(rid)
    return out


def ai_snippet(text: str | None, terms) -> str | None:
    """Up to 200 characters around the first AI term, or None if the text has none (terms.yaml rules)."""
    flat = " ".join((text or "").split())
    masked = NOT_AI.sub(lambda m: " " * len(m.group()), flat)
    body = clean(masked, terms)
    if not (terms.core.search(body) or terms.standalone_ai.search(body)):
        return None
    m = terms.core.search(masked) or terms.standalone_ai.search(masked)
    start = max(0, m.start() - 60) if m else 0
    if start:
        start = flat.rfind(" ", 0, start) + 1  # begin on a whole word
    return flat[start:start + SNIPPET].strip()


def is_self(f: dict) -> bool:
    """An organization reporting its own in-house lobbying (expenses), not a firm reporting a client's fees."""
    cli = f.get("client") or {}
    if cli.get("client_self_select") is not None:
        return bool(cli["client_self_select"])
    return f.get("expenses") is not None and f.get("income") is None


def total_row(f: dict) -> tuple[str, list] | None:
    """(key, [is_amendment, posted, amount, self, client name, period]) for any quarterly report."""
    ftype = f.get("filing_type") or ""
    if not is_quarterly(ftype):
        return None
    reg, cli = f.get("registrant") or {}, f.get("client") or {}
    quarter = QUARTERS.get(f.get("filing_period")) or "Q" + ftype.lstrip("Q")[:1]
    period = f"{f.get('filing_year')} {quarter}"
    amount = f.get("income") if f.get("income") is not None else f.get("expenses")
    key = f"{reg.get('id')}|{cli.get('id')}|{period}"
    return key, [int(is_amendment(ftype)), f.get("dt_posted") or "", float(amount) if amount is not None else None,
                 int(is_self(f)), " ".join((cli.get("name") or "").split()), period]


def add_total(totals: dict, f: dict) -> None:
    row = total_row(f)
    if row:
        key, val = row
        cur = totals.get(key)
        if cur is None or (val[0], val[1]) >= (cur[0], cur[1]):  # an amendment, then the latest posting, wins
            totals[key] = val


def parse_filing(f: dict, tracked: set[str], terms) -> dict | None:
    """The part of one LD-2 filing worth keeping, or None. Kept: bills named next to AI text, tracked bills
    named anywhere, the AI snippets, and every amendment (so it can replace the report it amends)."""
    ftype = f.get("filing_type") or ""
    if not is_quarterly(ftype):
        return None
    year = f.get("filing_year")
    bills, snippets = [], []
    for a in f.get("lobbying_activities") or []:
        refs = bill_refs(a.get("description"), year)
        snip = ai_snippet(a.get("description"), terms)
        if snip and snip not in snippets:
            snippets.append(snip)
        bills += [b for b in refs if (snip or b in tracked) and b not in bills]
    if not bills and not snippets and not is_amendment(ftype):
        return None
    reg, cli = f.get("registrant") or {}, f.get("client") or {}
    amount = f.get("income") if f.get("income") is not None else f.get("expenses")
    quarter = QUARTERS.get(f.get("filing_period")) or "Q" + ftype.lstrip("Q")[:1]
    return {"type": ftype, "self": is_self(f), "period": f"{year} {quarter}", "posted": f.get("dt_posted") or "",
            "registrant": " ".join((reg.get("name") or "").split()), "registrant_id": reg.get("id"),
            "client": " ".join((cli.get("name") or "").split()), "client_id": cli.get("id"),
            "url": f.get("filing_document_url") or DOC_URL.format(f["filing_uuid"]),
            "amount": float(amount) if amount is not None else None, "bills": sorted(bills), "ai": snippets}


def pages(c: Client, params: dict):
    """Every page of /filings/ for these filters, following the API's next links."""
    url = API + "filings/"
    while url:
        page = c.get(url, params)
        yield page
        url, params = page.get("next"), None


def _time(posted: str) -> datetime:
    return datetime.fromisoformat(posted or "1970-01-01T00:00:00+00:00")


def scan(c: Client, state: dict, year: int, tracked: set[str], terms) -> int:
    """Read the year's filings posted since the cursor; return how many were read."""
    cursor = state["cursor"].get(str(year))
    params = {"filing_year": year, "ordering": "dt_posted", "page_size": PAGE_SIZE}
    if cursor:  # a date takes in that whole day (Eastern time, as dt_posted is given); repeats are harmless
        params["filing_dt_posted_after"] = cursor[:10]
    n = 0
    for i, page in enumerate(pages(c, params), 1):
        for f in page.get("results") or []:
            add_total(state["totals"], f)
            rec = parse_filing(f, tracked, terms)
            if rec:
                state["filings"][f["filing_uuid"]] = rec
            else:
                state["filings"].pop(f["filing_uuid"], None)
            if f.get("dt_posted") and (not cursor or _time(f["dt_posted"]) > _time(cursor)):
                cursor = f["dt_posted"]
            n += 1
        state["cursor"][str(year)] = cursor
        if i % SAVE_EVERY == 0:
            save_state(state)
    state["backfilled"][str(year)] = True
    if not state["cursor_at_start"].get(str(year)):  # this year's totals were collected from its first filing
        state["totals_backfilled"][str(year)] = True
    return n


SEARCH_FORMS = {"hr": ["H.R.", "HR", "H. R."], "s": ["S.", "S"], "hres": ["H.Res.", "H. Res."], "sres": ["S.Res.", "S. Res."],
                "hjres": ["H.J.Res.", "H.J. Res."], "sjres": ["S.J.Res.", "S.J. Res."],
                "hconres": ["H.Con.Res.", "H. Con. Res."], "sconres": ["S.Con.Res.", "S. Con. Res."]}


def catch_up(c: Client, state: dict, new: set[str], tracked: set[str], terms) -> None:
    """Filings already read that name a bill added to data/bills since. The text search matches "S. 146"
    and "S.146" separately, so each spelling is searched; bill_refs() then checks every hit."""
    for rid in sorted(new):
        _, _, kind, num = rid.split("-")
        forms = SEARCH_FORMS.get(kind, [])
        query = " OR ".join(f'"{p}{sep}{num}"' for p in forms for sep in (" ", ""))
        for year in YEARS:
            if not query:
                break
            for page in pages(c, {"filing_year": year, "filing_specific_lobbying_issues": query, "page_size": PAGE_SIZE}):
                for f in page.get("results") or []:
                    rec = parse_filing(f, tracked, terms)
                    if rec:
                        state["filings"][f["filing_uuid"]] = rec
        state["tracked"].append(rid)  # done; a run that stops early searches the rest next time


def latest(filings: dict) -> dict:
    """One filing per registrant, client and quarter: an amendment over the original, then the latest posted."""
    best = {}
    for uuid, r in filings.items():
        key = (r["registrant_id"] or r["registrant"], r["client_id"] or r["client"], r["period"])
        rank = (is_amendment(r["type"]), _time(r["posted"]))
        if key not in best or rank > best[key][0]:
            best[key] = (rank, uuid)
    return {uuid: filings[uuid] for _, uuid in best.values()}


SPEND_NOTE = ("Quarterly reports give one amount for all issues. An organization that lobbies in-house reports its "
              "own expenses, which include what it paid outside firms, so firms' fees from that organization are not "
              "added again. Amounts under $5,000 are reported as a range and counted as zero.")


def _spend(rows: list[tuple[bool, float | None]]) -> float:
    """One organization's spending for one quarter: its in-house report if it filed one (that figure already
    includes outside firms), otherwise the sum of what its firms reported receiving."""
    own = [a or 0 for is_self, a in rows if is_self]
    return sum(own) if own else sum(a or 0 for _, a in rows)


def org_summaries(current: list[tuple[str, dict]], state: dict) -> dict:
    """Per organization: reports on AI, spending in those reports and in all reports, bills, firms, activities."""
    tier1, fed_bills = set(), set()
    for p in BILLS.glob("us-119-*.json"):
        r = json.loads(p.read_text())
        if r.get("tier") in (1, 2):
            fed_bills.add(p.stem)
            if r["tier"] == 1:
                tier1.add(p.stem)
    orgs: dict[str, dict] = {}
    for uuid, r in current:
        if not r["bills"] and not r["ai"]:
            continue
        o = orgs.setdefault(org_key(r["client"]), {"names": set(), "ai_rows": {}, "bills": {}, "firms": set(),
                                                    "activities": [], "periods": set(), "reports": 0})
        o["names"].add(r["client"])
        is_self = r.get("self", org_key(r["registrant"]) == org_key(r["client"]))
        if not is_self:
            o["firms"].add(r["registrant"])
        on_ai = bool(r["ai"]) or any(b in tier1 for b in r["bills"])
        if on_ai:
            o["reports"] += 1
            o["periods"].add(r["period"])
            o["ai_rows"].setdefault(r["period"], []).append((is_self, r["amount"]))
            for snip in r["ai"][:1]:
                o["activities"].append({"period": r["period"], "registrant": r["registrant"], "text": snip, "url": r["url"]})
        for b in r["bills"]:
            # A broad bill with an AI section (H.R. 1, the defense bills) counts only when the same report
            # describes AI work; otherwise the report is most likely about the bill's other provisions.
            if b in tier1 or (b in fed_bills and r["ai"]):
                o["bills"][b] = o["bills"].get(b, 0) + 1
    # Total spending on all issues, from every quarterly report read (the totals file).
    totals: dict[str, dict[str, list]] = {}
    for _, (_, _, amount, self_, client, period) in state.get("totals", {}).items():
        k = org_key(client)
        if k in orgs:
            totals.setdefault(k, {}).setdefault(period, []).append((bool(self_), amount))
    out = {}
    for k, o in orgs.items():
        if not o["reports"] and not o["bills"]:
            continue
        by_period = {p: _spend(rows) for p, rows in sorted(o["ai_rows"].items())}
        tot = {}
        for p, rows in (totals.get(k) or {}).items():
            tot[p[:4]] = tot.get(p[:4], 0) + _spend(rows)
        o["activities"].sort(key=lambda a: a["period"], reverse=True)
        out[k] = {
            "name": min(o["names"], key=len), "names": sorted(o["names"])[:6],
            "ai_reports": o["reports"], "ai_spend": round(sum(by_period.values())), "ai_spend_by_period": by_period,
            "total_by_year": {y: round(v) for y, v in sorted(tot.items())} if tot else None,
            "bills": [{"id": b, "reports": n} for b, n in sorted(o["bills"].items(), key=lambda kv: -kv[1])],
            "firms": sorted(o["firms"]), "activities": o["activities"][:12],
            "latest": max(o["periods"]) if o["periods"] else None,
        }
    return out


def drop_later_bills(filings: dict, introduced: dict[str, str]) -> dict:
    """A report cannot have lobbied on a bill introduced after the report was filed: the number it names
    belongs to an earlier Congress's bill ("H.R.10515 American Relief Act, 2025" in a report signed in
    October 2025). The filing date is used, not the quarter's end, because reports filed in July for the
    second quarter properly name bills that received their number in early July."""
    out = {}
    for uuid, r in filings.items():
        filed = (r.get("posted") or "")[:10] or "9999"
        keep = [b for b in r["bills"] if not (introduced.get(b) and introduced[b] > filed)]
        out[uuid] = r if len(keep) == len(r["bills"]) else {**r, "bills": keep}
    return out


def build_output(state: dict) -> dict:
    introduced = {p.stem: (json.loads(p.read_text()).get("dates") or {}).get("introduced") or "" for p in BILLS.glob("us-119-*.json")}
    current = sorted(drop_later_bills(latest(state["filings"]), introduced).items(), key=lambda kv: kv[1]["client"])
    current.sort(key=lambda kv: kv[1]["period"], reverse=True)  # newest quarter first, then client
    by_bill, ai_general, clients = {}, [], {}
    for uuid, r in current:
        if not r["bills"] and not r["ai"]:
            continue  # an amendment that dropped the AI text or bills it replaced
        entry = {"client": r["client"], "registrant": r["registrant"], "period": r["period"], "filing_uuid": uuid,
                 "url": r["url"], "amount": r["amount"]}
        for b in r["bills"]:
            by_bill.setdefault(b, []).append(entry)
        ai_general += [{**entry, "snippet": s} for s in r["ai"]]
        c = clients.setdefault(r["client"].upper(), {"filings": 0, "periods": set(), "bills": set()})
        c["filings"] += 1
        c["periods"].add(r["period"])
        c["bills"].update(r["bills"])
    # Only bills the tracker publishes, and at most PER_BILL of the newest reports each, with the full
    # count kept separately: omnibus bills such as H.R. 1 are named in thousands of reports.
    tracked = {p.stem for p in BILLS.glob("us-119-*.json")}
    counts = {b: len({e["filing_uuid"] for e in v}) for b, v in by_bill.items() if b in tracked}
    return {
        "orgs": org_summaries(current, state),
        "totals_complete": all(state.get("totals_backfilled", {}).get(str(y)) for y in YEARS),
        "spend_note": SPEND_NOTE,
        "retrieved_at": NOW,
        "source": "Lobbying Disclosure Act LD-2 reports, https://lda.gov/api/v1/filings/",
        "disclaimer": DISCLAIMER,
        "amount_note": AMOUNT_NOTE,
        "complete": all(state["backfilled"].get(str(y)) for y in YEARS),
        "by_bill_counts": dict(sorted(counts.items())),
        "by_bill": {b: v[:PER_BILL] for b, v in sorted(by_bill.items()) if b in tracked},
        "ai_general": ai_general,
        "by_client": {k: {"filings": v["filings"], "periods": sorted(v["periods"], reverse=True), "bills": sorted(v["bills"])}
                      for k, v in sorted(clients.items())},
    }


def attach(records_dir: Path, by_bill: dict | None = None) -> int:
    """Write the lobbying array and signals.lobbying_filings into each us-119-*.json that exists. Nothing
    else in the record changes. by_bill defaults to the one in data/lobbying.json. Returns files changed."""
    counts = {}
    if by_bill is None:
        data = json.loads(OUT.read_text()) if OUT.exists() else {}
        by_bill, counts = data.get("by_bill", {}), data.get("by_bill_counts", {})
    changed = 0
    for p in sorted(Path(records_dir).glob("us-119-*.json")):
        rec = json.loads(p.read_text())
        entries = by_bill.get(p.stem, [])
        lobbying = [{k: e[k] for k in ("client", "registrant", "period", "url")} for e in entries]
        filings = counts.get(p.stem, len({e["filing_uuid"] for e in entries}))
        if rec.get("lobbying") == lobbying and (rec.get("signals") or {}).get("lobbying_filings") == filings:
            continue
        rec["lobbying"] = lobbying
        rec.setdefault("signals", {})["lobbying_filings"] = filings
        p.write_text(json.dumps(rec, indent=1, ensure_ascii=False))
        changed += 1
    return changed


def new_state() -> dict:
    return {"cursor": {}, "backfilled": {}, "totals_backfilled": {}, "tracked": [], "filings": {}, "totals": {},
            "cursor_at_start": {}}


def load_state() -> dict:
    state = {**new_state(), **json.loads(STATE_FILE.read_text())} if STATE_FILE.exists() else new_state()
    totals = json.loads(TOTALS_FILE.read_text()) if TOTALS_FILE.exists() else {}
    state["totals"] = totals.get("rows", {})
    state["totals_backfilled"] = totals.get("backfilled", state.get("totals_backfilled") or {})
    state["cursor_at_start"] = dict(state["cursor"])
    return state


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    body = {k: v for k, v in state.items() if k not in ("totals", "cursor_at_start", "totals_backfilled")}
    write_atomic(STATE_FILE, json.dumps(body, indent=0, sort_keys=True, ensure_ascii=False))
    write_atomic(TOTALS_FILE, json.dumps({"backfilled": state.get("totals_backfilled", {}), "rows": state.get("totals", {})},
                                      separators=(",", ":"), sort_keys=True, ensure_ascii=False))


def main() -> None:
    ap = argparse.ArgumentParser(description="LD-2 lobbying reports that name 119th Congress bills or mention AI.")
    ap.add_argument("--max-pages", type=int, default=int(os.environ.get("LDA_MAX_PAGES", "1200")),
                    help="API requests allowed this run (about 1.5 s each); the next run continues from the cursor")
    ap.add_argument("--full", action="store_true", help="forget the cursor and saved filings; read both years again")
    ap.add_argument("--attach-only", action="store_true", help="copy data/lobbying.json into the bill records; no API calls")
    ap.add_argument("--reread", action="store_true", help="read both years again, keeping the saved reports in place meanwhile")
    ap.add_argument("--rebuild", action="store_true", help="rebuild data/lobbying.json from the saved filings; no API calls")
    ap.add_argument("--no-attach", action="store_true", help="update data/lobbying.json only; the nightly run copies it into bill records")
    args = ap.parse_args()
    if args.attach_only:
        print(f"Lobbying: {attach(BILLS)} bill records updated from {OUT.name}")
        return
    if args.rebuild:
        write_atomic(OUT, json.dumps(build_output(load_state()), indent=1, ensure_ascii=False))
        print(f"Lobbying: {OUT.name} rebuilt from saved filings; {attach(BILLS)} bill records updated")
        return
    key = os.environ.get("LDA_API_KEY")
    if not key:
        raise SystemExit("LDA_API_KEY is not set")
    c, terms = Client(key, args.max_pages), load_terms()
    state = new_state() if args.full else load_state()
    if args.reread:  # read every report again with today's rules; saved reports stay published until each is re-read
        state["cursor"], state["cursor_at_start"] = {}, {}
    tracked = {p.stem for p in BILLS.glob("us-119-*.json")}
    if not state["cursor"]:
        state["tracked"] = sorted(tracked)  # a fresh backfill checks every filing against today's bills
    new = tracked - set(state["tracked"])
    read, stopped, before = 0, "", len(state["tracked"])
    try:
        catch_up(c, state, new, tracked, terms)
        for year in YEARS:
            read += scan(c, state, year, tracked, terms)
    except Budget as e:
        stopped = f"; stopped early ({str(e) or f'{args.max_pages} requests'}), the next run continues"
    finally:
        save_state(state)
    out = build_output(state)
    write_atomic(OUT, json.dumps(out, indent=1, ensure_ascii=False))
    changed = 0 if args.no_attach else attach(BILLS)
    print(f"Lobbying: {read} filings read, {len(state['tracked']) - before} new bills searched, {c.calls} API calls; "
          f"{len(out['by_bill'])} bills named, {len(out['ai_general'])} AI activities, {len(out['by_client'])} clients; "
          f"{changed} bill records updated{'' if out['complete'] else '; backfill not finished'}{stopped}")


if __name__ == "__main__":
    main()
