"""New York: which clients' lobbyists reported lobbying on each tracked bill, from the Commission on Ethics and
Lobbying in Government (COELIG) datasets on data.ny.gov (Socrata). Checked 2026-12-09 against the datasets'
metadata (https://data.ny.gov/api/views/<id>.json) and their data dictionaries (PDF attachments on each page):

- Bills: "Lobbyist Bi-Monthly Reports: Beginning 2019", t9kf-dqbc
  (https://data.ny.gov/Transparency/Lobbyist-Bi-Monthly-Reports-Beginning-2019/t9kf-dqbc). Each principal lobbyist
  files one report per client per two-month period. Fields read: form_submission_id, reporting_year,
  reporting_period (Jan/Feb ... Nov/Dec), filing_type (Original or Amendment), principal_lobbyist_name,
  contractual_client_name, beneficial_client_name ("the 'true client'"; HTML-escaped, e.g. "M&amp;T BANK
  CORPORATION;", one or more names each ending in ";"), lobbying_focus_type ("State Bill" among others),
  focus_identifying_number (typed by the filer: "S6953", "S.3006-A", "A6635a/S5552a", "AB 7884/ SB 7604", or prose),
  type_of_lobbying_communication (Direct Lobbying, Grassroots Lobbying, Both, or Monitoring Only) and
  monitoring_only (Yes/No). There is no support/oppose field.
- Spending: "Client Semi-Annual Report: Beginning 2019", qym9-xzj6
  (https://data.ny.gov/Transparency/Client-Semi-Annual-Report-Beginning-2019/qym9-xzj6). The contractual client
  files it for Jan/June and July/Dec once it spends over $5,000, with one line per lobbyist it retained or employed:
  principal_lobbyist, beneficial_client, type_of_lobbying_relationship, level_of_government,
  current_period_compensation and current_period_reimbursement.

Why the client report is the spending basis: it is the client's own statement of what it paid each lobbyist. The
bi-monthly figures are what each lobbyist received, and summing them by client counts sub-lobbying twice (a firm
retained by the client's main lobbyist reports the client as its beneficial client, and the main lobbyist reports
the full fee). Checked 2026-12-09 for META PLATFORMS, INC.: each 2025 and 2026 client-report line equals the sum of
that lobbyist's bi-monthly compensation once amendments replace originals (e.g. Bluejacket Strategies, Jan-June 2025:
15,000 + 15,000 + 15,000 = 45,000). The client reports are complete through June 2026; the bi-monthly data stops
part-way through July/Aug 2026.

How the data is read. Every filing is a cross product of subjects, expenses, focuses and parties lobbied (58 million
"State Bill" rows for 2025), queries that scan the table time out, and form_submission_id is indexed. So the module
asks for ranges of form ids, filtered server-side to reporting years 2025 and 2026, and lets the server collapse each
range to one row per filing and bill entry ($group). A range that times out is split in half. Form ids are assigned
in filing order; on 2026-12-09 the lowest 2025 form was 678923, and ids 645000-678922 held none, hence FIRST_FORM_ID.
An amended filing restates the whole report, so only the latest form per lobbyist, client and period is used, for
bills and for money alike.

Output: data/state_lobbying/ny.json in the shape of docs/state-lobbying-module-spec.md.
Usage: python -m tracker.lobbying_ny [--bills DIR] [--out FILE] [--save FILE | --input FILE]
"""
from __future__ import annotations

import argparse
import calendar
import html
import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "data" / "bills"
OUT = ROOT / "data" / "state_lobbying" / "ny.json"

DOMAIN = "https://data.ny.gov"
REPORTS_ID = "t9kf-dqbc"  # Lobbyist Bi-Monthly Reports: Beginning 2019
CSA_ID = "qym9-xzj6"  # Client Semi-Annual Report: Beginning 2019
REPORTS_URL = f"{DOMAIN}/resource/{REPORTS_ID}.json"
CSA_URL = f"{DOMAIN}/resource/{CSA_ID}.json"
REPORTS_PAGE = f"{DOMAIN}/Transparency/Lobbyist-Bi-Monthly-Reports-Beginning-2019/{REPORTS_ID}"
CSA_PAGE = f"{DOMAIN}/Transparency/Client-Semi-Annual-Report-Beginning-2019/{CSA_ID}"
SOURCE = ("New York State Commission on Ethics and Lobbying in Government: Lobbyist Bi-Monthly Reports "
          f"(data.ny.gov {REPORTS_ID}) for bills, Client Semi-Annual Reports (data.ny.gov {CSA_ID}) for spending")

YEARS = (2025, 2026)
FIRST_FORM_ID = 675000  # see the module docstring
WINDOW = 5000  # form ids per request; 5,000 took 30-130 s on 2026-12-09, and timed out in filing seasons
MIN_WINDOW = 100
FAST = 45  # seconds; a window answered faster than this lets the next one grow back toward WINDOW
PAGE = 50000
PAUSE = 1.0  # data.ny.gov robots.txt: Crawl-delay 1
TIMEOUT = (30, 240)
BATCH_CHARS = 3000  # client names per spending request, by length of the quoted list

REPORT_COLUMNS = ("form_submission_id", "reporting_year", "reporting_period", "filing_type", "principal_lobbyist_name",
                  "contractual_client_name", "beneficial_client_name", "lobbying_focus_type", "focus_identifying_number",
                  "type_of_lobbying_communication", "monitoring_only")
CSA_COLUMNS = ("form_submission_id", "reporting_year", "reporting_period", "filing_type", "contractual_client_name",
               "beneficial_client", "principal_lobbyist", "type_of_lobbying_relationship", "level_of_government",
               "current_period_compensation", "current_period_reimbursement")
# One row per filing and State Bill entry; each filing's other rows collapse into one row with no bill.
_ON_BILL = "lobbying_focus_type = 'State Bill'"
REPORT_EXPRS = {"bill": f"case({_ON_BILL}, focus_identifying_number)",
                "how": f"case({_ON_BILL}, type_of_lobbying_communication)",
                "monitoring": f"case({_ON_BILL}, monitoring_only)"}
REPORT_GROUP = REPORT_COLUMNS[:7]
# One bi-monthly report: a lobbyist's filing for one client registration and period. Amendments share the key.
FILING_KEY = ("reporting_year", "reporting_period", "principal_lobbyist_name", "contractual_client_name",
              "beneficial_client_name")

# Last month of each reporting period, as the datasets spell them.
PERIOD_END = {"Jan/Feb": 2, "Mar/Apr": 4, "May/June": 6, "July/Aug": 8, "Sep/Oct": 10, "Nov/Dec": 12,
              "Jan/June": 6, "July/Dec": 12}

POSITIONS = {"support", "oppose", "amend", "neutral", "monitor", "lobbied"}


class SourceError(Exception):
    pass


class SlowQuery(Exception):
    """The server timed out or was briefly unavailable; a smaller request may work."""


# ---------------------------------------------------------------------------------------------- bill numbers

_REF = re.compile(r"""
    (?<![A-Za-z0-9])
    (?P<prefix>
        (?i:senate|assembly)(?:\s+(?i:bill))?
      | (?i:sen|assem|asm)\.(?:\s*(?i:bill))?
      | [SsAa]\.?[Bb]\.?
      | [SsAa]
    )
    (?P<sep>(?:\s*(?i:no)\.?|\s*\#|[\s.\-:])*?)
    0*(?P<num>\d{1,5})
    (?!\d)(?![.,]\d)
    (?:\s*-?\s*[A-Za-z](?![A-Za-z]))?
""", re.X)
# Words that put a lone letter in a label rather than a bill number ("Part S 12", "Tier A 300").
_LABEL_WORDS = {"part", "parts", "section", "article", "title", "chapter", "schedule", "exhibit", "appendix", "plan",
                "phase", "tier", "level", "class", "type", "grade", "region", "route", "category", "option", "unit",
                "lot", "block", "building", "pier", "gate", "line", "form", "group", "item", "district", "zone"}
_YEAR = re.compile(r"(?<![A-Za-z0-9])(?<!FY)(?<!FY )(?<!FY-)((?:19|20)\d\d)(?!\d)")


def bill_refs(text: str | None) -> tuple[list[tuple[str, int]], set[int]]:
    """The (chamber letter, number) pairs a filer typed, e.g. ([("S", 6953), ("A", 6453)], set()) for
    "S.6953-B/A6453B", plus the years the text mentions outside its bill numbers ({2023} for "S7543-A of 2023").
    Amendment letters are dropped: S6953-B is S6953."""
    text = html.unescape(text or "")
    refs, spans = [], []
    for m in _REF.finditer(text):
        prefix, sep, num = m.group("prefix"), m.group("sep"), int(m.group("num"))
        if num == 0:
            continue
        lone = len(prefix) == 1
        word = prefix.lower().startswith(("sen", "assem", "asm"))  # Senate, Assembly, Sen., Assem.
        if lone:
            before = text[:m.start()].split()
            if before and before[-1].strip("(,:;").lower() in _LABEL_WORDS:
                continue
            if m.start() and text[m.start() - 1] in ".'’":  # "U.S. 1234", "CHILDREN'S 100"
                continue
            if len(m.group("num").lstrip("0")) < 2:  # "A1C", "S3"
                continue
            if sep and not sep.strip():  # "S 6953": only a space between letter and number
                if prefix.islower() or len(m.group("num")) < 3 or 1990 <= num <= 2039:
                    continue
            elif sep and prefix.islower():
                continue
        if word and "bill" not in m.group(0).lower() and 1990 <= num <= 2039:  # "Senate 2025 session"
            continue
        refs.append(("S" if prefix[0] in "Ss" else "A", num))
        spans.append(m.span())
    rest = text
    for a, b in reversed(spans):
        rest = rest[:a] + " " + rest[b:]
    years = {int(y) for y in _YEAR.findall(rest)}
    return list(dict.fromkeys(refs)), years


def _session_years(session: str | None, introduced: str | None) -> set[int]:
    m = re.search(r"((?:19|20)\d\d)(?:\s*[-–]\s*((?:19|20)\d\d))?", session or "")
    if m:
        first, last = int(m.group(1)), int(m.group(2) or m.group(1))
        return set(range(first, last + 1))
    return {int(introduced[:4])} if introduced and introduced[:4].isdigit() else set()


def index_bills(bills_dir: Path) -> dict[tuple[str, int], list[dict]]:
    """New York records by (type letters, number): {("S", 6953): [{"id": "ny-2025-s-06953", "years": {2025, 2026},
    "introduced": "2025-03-27"}]}. Built from each record's identifier, session and introduced date."""
    index: dict[tuple[str, int], list[dict]] = {}
    for p in sorted(Path(bills_dir).glob("ny-*.json")):
        rec = json.loads(p.read_text())
        m = re.fullmatch(r"([A-Z]+)0*(\d+)", (rec.get("identifier") or "").strip().upper())
        if not m:
            continue
        introduced = (rec.get("dates") or {}).get("introduced")
        index.setdefault((m.group(1), int(m.group(2))), []).append(
            {"id": rec.get("id") or p.stem, "years": _session_years(rec.get("session"), introduced),
             "introduced": introduced})
    return index


# ---------------------------------------------------------------------------------------------- parsing

def clean(s: str | None) -> str:
    return " ".join(html.unescape(s or "").split())


def names(beneficial: str | None, fallback: str | None) -> list[str]:
    """Beneficial clients as listed, unescaped before splitting since "&amp;" holds a semicolon."""
    out = [clean(x) for x in html.unescape(beneficial or "").split(";")]
    out = [x for x in out if x]
    return list(dict.fromkeys(out)) or ([clean(fallback)] if clean(fallback) else [])


def period_end(year, period: str | None) -> str:
    month = PERIOD_END.get((period or "").strip())
    try:
        y = int(year)
    except (TypeError, ValueError):
        y = None
    if not month or not y:
        raise SourceError(f"unrecognized reporting period {year!r} {period!r}; the format may have changed")
    return date(y, month, calendar.monthrange(y, month)[1]).isoformat()


def latest_forms(rows: list[dict], key_fields: tuple[str, ...]) -> set[str]:
    """form_submission_id of the latest filing for each key: an amendment restates the whole report."""
    best: dict[tuple, int] = {}
    for r in rows:
        key = tuple(clean(r.get(f)).casefold() for f in key_fields)
        try:
            fid = int(r["form_submission_id"])
        except (KeyError, TypeError, ValueError):
            raise SourceError(f"row without a numeric form_submission_id: {str(r)[:200]}") from None
        best[key] = max(best.get(key, fid), fid)
    return {str(v) for v in best.values()}


def row_url(form_id: str, bill_text: str) -> str:
    return f"{REPORTS_URL}?form_submission_id={form_id}&focus_identifying_number={quote(bill_text, safe='')}"


def parse_reports(rows: list[dict], index: dict, stats: dict | None = None) -> dict[str, list[dict]]:
    """by_bill from grouped bi-monthly rows (fields as in REPORT_GROUP plus bill, how, monitoring and n)."""
    stats = stats if stats is not None else {}
    if rows and not any(k in rows[0] for k in ("form_submission_id", "reporting_period")):
        raise SourceError(f"unexpected row layout: {str(rows[0])[:200]}")
    keep = latest_forms(rows, FILING_KEY)
    stats.update(rows=sum(int(r.get("n") or 0) for r in rows), filings=len({r["form_submission_id"] for r in rows}),
                 filings_used=len(keep), bill_entries=0, entries_with_number=0, matched=0, untracked=0,
                 ambiguous=0, before_introduced=0, earlier_session=0, superseded_entries=0, monitoring_only=0)
    best: dict[tuple[str, str], dict] = {}
    for r in rows:
        text = r.get("bill")
        if not text:
            continue
        stats["bill_entries"] += 1
        if r["form_submission_id"] not in keep:
            stats["superseded_entries"] += 1
            continue
        refs, years = bill_refs(text)
        if refs:
            stats["entries_with_number"] += 1
        year, end = int(r["reporting_year"]), period_end(r.get("reporting_year"), r.get("reporting_period"))
        monitor = (r.get("how") or "").strip().lower() == "monitoring only" or \
            (r.get("monitoring") or "").strip().lower() == "yes"
        for ref in refs:
            records = index.get(ref)
            if not records:
                stats["untracked"] += 1
                continue
            records = [x for x in records if year in x["years"]]
            if len(records) != 1:
                stats["ambiguous" if records else "untracked"] += 1
                continue
            rec = records[0]
            if any(y < min(rec["years"]) for y in years):  # "S7543-A of 2023": an earlier session's bill
                stats["earlier_session"] += 1
                continue
            if rec["introduced"] and end < rec["introduced"]:  # number not yet in use in this session
                stats["before_introduced"] += 1
                continue
            stats["matched"] += 1
            stats["monitoring_only"] += monitor
            principal, contractual = clean(r.get("principal_lobbyist_name")), clean(r.get("contractual_client_name"))
            for org in names(r.get("beneficial_client_name"), contractual):
                lobbyist = principal or None
                if lobbyist and contractual and contractual.casefold() not in (org.casefold(), principal.casefold()):
                    lobbyist = f"{principal} (retained by {contractual})"
                e = best.setdefault((rec["id"], org.casefold()), {"date": "", "lobbied": False, "lobbyists": {},
                                                                  "form": 0})
                fid = int(r["form_submission_id"])
                if end > e["date"]:
                    e.update(date=end, lobbied=False, form=0)
                if end == e["date"]:
                    e["lobbied"] |= not monitor
                    if fid > e["form"]:
                        e.update(form=fid, org=org, url=row_url(r["form_submission_id"], text))
                if lobbyist:
                    e["lobbyists"][lobbyist] = max(e["lobbyists"].get(lobbyist, ""), end)
    # One spelling per organization across bills: the one in its latest filing.
    spelling: dict[str, tuple[str, int, str]] = {}
    for (_, key), e in best.items():
        if (e["date"], e["form"]) > spelling.get(key, ("", 0, ""))[:2]:
            spelling[key] = (e["date"], e["form"], e["org"])
    by_bill: dict[str, list[dict]] = {}
    for (rid, key), e in sorted(best.items()):
        lobbyists = sorted(e["lobbyists"], key=lambda x: (-int(e["lobbyists"][x].replace("-", "")), x))
        by_bill.setdefault(rid, []).append({
            "organization": spelling[key][2], "position": "lobbied" if e["lobbied"] else "monitor",
            "date": e["date"], "lobbyist": "; ".join(lobbyists) or None, "source_url": e["url"]})
    for rid in by_bill:
        by_bill[rid].sort(key=lambda x: x["organization"].casefold())
    if rows and stats["bill_entries"] and not stats["entries_with_number"]:
        raise SourceError("no bill numbers recognized in any State Bill entry; the format may have changed")
    return by_bill


def _money(v, field: str) -> float:
    if v in (None, ""):
        return 0.0
    try:
        return float(str(v).replace(",", "").replace("$", ""))
    except ValueError:
        raise SourceError(f"{field} is not a number: {v!r}") from None


def _half(year: str, period: str) -> str:
    return f"{period.strip()} {year}"


def parse_spending(rows: list[dict], orgs: list[str]) -> dict[str, dict]:
    """Each organization's Client Semi-Annual Report totals for 2025-2026, as contractual client (the payer), from the
    latest filing for each half-year. Organizations without a client report are left out."""
    wanted = {o.casefold(): o for o in orgs}
    rows = [r for r in rows if clean(r.get("contractual_client_name")).casefold() in wanted
            and str(r.get("reporting_year")) in {str(y) for y in YEARS}]
    keep = latest_forms(rows, ("contractual_client_name", "reporting_year", "reporting_period"))
    totals: dict[str, dict] = {}
    for r in rows:
        if r["form_submission_id"] not in keep:
            continue
        period_end(r.get("reporting_year"), r.get("reporting_period"))  # validates the period
        org = wanted[clean(r["contractual_client_name"]).casefold()]
        t = totals.setdefault(org, {"amount": 0.0, "halves": set()})
        t["amount"] += _money(r.get("current_period_compensation"), "current_period_compensation") + \
            _money(r.get("current_period_reimbursement"), "current_period_reimbursement")
        t["halves"].add((int(r["reporting_year"]), PERIOD_END[r["reporting_period"].strip()], r["reporting_period"].strip()))
    out = {}
    for org in sorted(totals, key=str.casefold):
        halves = ", ".join(f"{p} {y}" for y, _, p in sorted(totals[org]["halves"]))
        out[org] = {"amount": round(totals[org]["amount"], 2), "period": "2025-2026",
                    "basis": ("Current Period Compensation plus Current Period Reimbursement for every lobbyist the "
                              "organization retained or employed, as stated on its own Client Semi-Annual Reports "
                              f"as contractual client ({halves}; latest amendment of each), all subjects, state and "
                              "municipal")}
    return out


# ---------------------------------------------------------------------------------------------- fetching

class Api:
    """Polite Socrata client: one request at a time, at least PAUSE seconds apart."""

    def __init__(self, session=None, pause: float = PAUSE):
        self.session = session or requests.Session()
        self.pause, self.last = pause, 0.0
        self.headers = {"User-Agent": "ai-policy-tracker", "Accept": "application/json"}
        if os.environ.get("SOCRATA_APP_TOKEN"):
            self.headers["X-App-Token"] = os.environ["SOCRATA_APP_TOKEN"]

    def get(self, url: str, params: dict | None = None):
        wait = self.last + self.pause - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()
        try:
            r = self.session.get(url, params=params, timeout=TIMEOUT, headers=self.headers)
        except (requests.Timeout, requests.ConnectionError) as e:
            raise SlowQuery(str(e)) from e
        except requests.RequestException as e:
            raise SourceError(f"could not fetch {url}: {e}") from e
        if r.status_code in (408, 429, 500, 502, 503, 504):
            raise SlowQuery(f"HTTP {r.status_code}: {r.text[:200]}")
        if r.status_code != 200:
            raise SourceError(f"{url} returned HTTP {r.status_code}: {r.text[:300]}")
        try:
            return r.json()
        except ValueError:
            raise SourceError(f"{url} did not return JSON: {r.text[:200]}") from None

    def rows(self, url: str, params: dict) -> list[dict]:
        """All rows of a query, page by page."""
        out, offset = [], 0
        while True:
            page = self.get(url, {**params, "$limit": PAGE, "$offset": offset})
            if not isinstance(page, list):
                raise SourceError(f"{url} returned {str(page)[:300]}")
            out += page
            if len(page) < PAGE:
                return out
            offset += PAGE

    def retry(self, fn, attempts: int = 3):
        for i in range(attempts):
            try:
                return fn()
            except SlowQuery as e:
                if i == attempts - 1:
                    raise SourceError(f"data.ny.gov kept timing out: {e}") from e
                time.sleep(self.pause * 10 * (i + 1))


def check_columns(api: Api, dataset: str, needed: tuple[str, ...]) -> dict:
    """The dataset's metadata, after checking that every column read is still there."""
    meta = api.retry(lambda: api.get(f"{DOMAIN}/api/views/{dataset}.json"))
    have = {c.get("fieldName") for c in (meta or {}).get("columns", [])}
    missing = [c for c in needed if c not in have]
    if missing:
        raise SourceError(f"{dataset} no longer has column(s) {', '.join(missing)}")
    return meta


def updated(meta: dict) -> str | None:
    ts = meta.get("rowsUpdatedAt") or meta.get("viewLastModified")
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def fetch_reports(api: Api, first: int = FIRST_FORM_ID, window: int = WINDOW, log=print, after: int | None = None,
                  save=lambda rows: None) -> list[dict]:
    """Grouped bi-monthly rows for YEARS, one form-id range at a time. With after, only forms filed since
    (form ids are assigned in filing order, and an amendment is a new form)."""
    years = ", ".join(map(str, YEARS))
    top = api.retry(lambda: api.get(REPORTS_URL, {"$select": "form_submission_id",
                                                  "$where": f"reporting_year in ({years})",
                                                  "$order": "form_submission_id DESC", "$limit": 1}))
    if not isinstance(top, list) or not top:
        raise SourceError(f"no {years} filings found in {REPORTS_ID}")
    last = int(top[0]["form_submission_id"])
    if after is not None:
        if last <= after:
            return []
        first = after + 1
    elif last < first:
        raise SourceError(f"latest form id {last} is below FIRST_FORM_ID {first}; the ids may have been renumbered")
    select = ",".join(list(REPORT_GROUP) + [f"{e} as {a}" for a, e in REPORT_EXPRS.items()] + ["count(*) as n"])
    group = ",".join(list(REPORT_GROUP) + list(REPORT_EXPRS.values()))
    order = ",".join(list(REPORT_GROUP) + list(REPORT_EXPRS))
    out, a, size = [], first, window
    while a <= last:
        b = min(a + size, last + 1)
        params = {"$select": select, "$group": group, "$order": order,
                  "$where": f"form_submission_id between {a} and {b - 1} AND reporting_year in ({years})"}
        started = time.monotonic()
        try:
            out += api.rows(REPORTS_URL, params)
        except SlowQuery as e:
            if b - a <= MIN_WINDOW:
                out += api.retry(lambda: api.rows(REPORTS_URL, params))
            else:  # filing seasons are dense: halve the range, and keep it smaller until queries are quick again
                size = max(MIN_WINDOW, (b - a) // 2)
                log(f"  form ids {a}-{b - 1} timed out ({str(e)[:60]}); trying {size} ids")
                continue
        if time.monotonic() - started < FAST:
            size = min(size * 2, window)
        a = b
        log(f"  form ids up to {b - 1}: {len(out)} grouped rows ({100 * (b - first) // (last + 1 - first)}%)")
        save(out)
    return out


def _quoted(name: str) -> str:
    return "'" + name.upper().replace("'", "''") + "'"


CSA_BUDGET = int(os.environ.get("NY_CSA_SECONDS", "1500"))  # seconds allowed for the client spending reports


def fetch_csa(api: Api, orgs: list[str], deadline: float | None = None) -> list[dict]:
    """Client Semi-Annual lines for YEARS where the contractual client is one of orgs (case-insensitive)."""
    years = ", ".join(map(str, YEARS))
    batches, cur = [], []
    for name in sorted({o.upper() for o in orgs}):
        if cur and sum(len(_quoted(x)) + 1 for x in cur + [name]) > BATCH_CHARS:
            batches.append(cur)
            cur = []
        cur.append(name)
    if cur:
        batches.append(cur)
    out = []
    while batches:
        if deadline is not None and time.monotonic() > deadline:
            raise SlowQuery("time budget for the client spending reports used up")
        batch = batches.pop()
        params = {"$select": ",".join(CSA_COLUMNS) + ",count(*) as n", "$group": ",".join(CSA_COLUMNS),
                  "$order": ",".join(CSA_COLUMNS),
                  "$where": f"reporting_year in ({years}) AND upper(contractual_client_name) in "
                            f"({','.join(map(_quoted, batch))})"}
        try:
            out += api.rows(CSA_URL, params)
        except SlowQuery:
            if len(batch) == 1:
                out += api.retry(lambda: api.rows(CSA_URL, params))
            else:
                batches += [batch[len(batch) // 2:], batch[:len(batch) // 2]]
    return out


# ---------------------------------------------------------------------------------------------- output

def latest_period(rows: list[dict]) -> str | None:
    best = None
    for r in rows:
        try:
            key = (period_end(r.get("reporting_year"), r.get("reporting_period")), r["reporting_period"], r["reporting_year"])
        except (SourceError, KeyError):
            continue
        best = max(best, key) if best else key
    return f"{best[1]} {best[2]}" if best else None


def build(reports: list[dict], csa: list[dict] | None, index: dict, freshness: dict, stats: dict | None = None) -> dict:
    by_bill = parse_reports(reports, index, stats)
    orgs = sorted({x["organization"] for rows in by_bill.values() for x in rows}, key=str.casefold)
    spending = parse_spending(csa or [], orgs) if csa is not None else {}
    loaded = (freshness.get("reports_updated") or "unknown date")[:10]
    latest = freshness.get("latest_period") or latest_period(reports) or "none"
    note = ("New York reports name bills without a stance, so \"lobbied\" means a client's lobbyist reported the bill "
            "in a bi-monthly report (\"monitor\" where the filer marked it monitoring only) and the date is the last "
            f"day of the latest such two-month period; data.ny.gov last loaded these filings on {loaded} (latest "
            f"period present: {latest}), so the most recent months are incomplete.")
    doc = {"state": "NY", "source": SOURCE, "source_url": REPORTS_PAGE,
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["bills"] + (["spending"] if spending else []), "note": note, "by_bill": by_bill}
    if spending:
        doc["spending"] = spending
    return doc


def write(out: Path, doc: dict) -> None:
    """Replace out in one step, so a failed run never leaves half a file."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    tmp.replace(out)


def main(argv: list[str] | None = None, api: Api | None = None) -> int:
    ap = argparse.ArgumentParser(description="New York lobbying on tracked bills, with clients' reported spending.")
    ap.add_argument("--bills", type=Path, default=BILLS, help="directory of bill records (default data/bills)")
    ap.add_argument("--out", type=Path, default=OUT, help="output file (default data/state_lobbying/ny.json)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--input", type=Path, help="read a copy saved with --save instead of querying data.ny.gov")
    src.add_argument("--save", type=Path, help="also save the rows fetched, for --input")
    args = ap.parse_args(argv)
    index = index_bills(args.bills)
    tracked = len({r["id"] for recs in index.values() for r in recs})
    stats: dict = {}
    try:
        if args.input:
            saved = json.loads(args.input.read_text())
            reports, csa, freshness = saved["reports"], saved.get("csa"), saved.get("freshness", {})
            doc = build(reports, csa, index, freshness, stats)
        else:
            api = api or Api()
            meta = check_columns(api, REPORTS_ID, REPORT_COLUMNS)
            csa_meta = check_columns(api, CSA_ID, CSA_COLUMNS)
            freshness = {"reports_updated": updated(meta), "csa_updated": updated(csa_meta)}
            print(f"New York lobbying: reading {REPORTS_ID} (last loaded {freshness['reports_updated']})")
            # A cache of rows already read (NY_LOBBY_CACHE, kept in raw-slow/ by the slow-states run) spares the full
            # read, which takes more than an hour, on nights when the state has loaded nothing new.
            cache_path = Path(os.environ["NY_LOBBY_CACHE"]) if os.environ.get("NY_LOBBY_CACHE") else None
            saved = json.loads(cache_path.read_text()) if cache_path and cache_path.exists() else {}
            # The state loads old and new forms together, in no order, so a cache goes on only while the dataset and
            # YEARS are as they were when it was begun. Otherwise everything is read again.
            stamp = {"loaded": freshness["reports_updated"], "years": list(YEARS)}
            cached = saved.get("reports", []) if {k: saved.get(k) for k in stamp} == stamp else []

            def save(rows: list[dict]) -> None:
                """Keep every finished range, so a read that is cut off goes on from there the next night."""
                if cache_path:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = cache_path.with_name(cache_path.name + ".tmp")
                    tmp.write_text(json.dumps({**stamp, "reports": cached + rows}))
                    tmp.replace(cache_path)
            after = max((int(r["form_submission_id"]) for r in cached), default=None) if cached else None
            new = fetch_reports(api, after=after, save=save)
            save(new)
            reports = cached + new
            freshness["latest_period"] = latest_period(reports)
            by_bill = parse_reports(reports, index)
            orgs = sorted({x["organization"] for rows in by_bill.values() for x in rows}, key=str.casefold)
            print(f"New York lobbying: reading {CSA_ID} for {len(orgs)} organizations")
            try:  # spending is optional: if the client reports are too slow tonight, publish the bills without it
                csa = fetch_csa(api, orgs, deadline=time.monotonic() + CSA_BUDGET) if orgs else []
            except (SlowQuery, requests.RequestException) as e:
                print(f"New York lobbying: spending skipped this run ({str(e)[:80]})")
                csa = None
            if args.save:
                write(args.save, {"reports": reports, "csa": csa, "freshness": freshness})
            doc = build(reports, csa, index, freshness, stats)
    except (SourceError, SlowQuery, requests.RequestException, OSError, ValueError, KeyError) as e:
        print(f"New York lobbying: {e}. {args.out} was left as it was.", file=sys.stderr)
        return 1
    write(args.out, doc)
    rows = sum(map(len, doc["by_bill"].values()))
    print(f"New York lobbying: {stats.get('rows', 0):,} report rows in {stats.get('filings', 0):,} filings "
          f"({stats.get('filings_used', 0):,} after amendments); {stats.get('bill_entries', 0):,} State Bill entries, "
          f"{stats.get('matched', 0):,} naming a tracked bill; {rows} organization-bill rows on {len(doc['by_bill'])} "
          f"of {tracked} tracked bills; spending for {len(doc.get('spending', {}))} organizations")
    print("New York lobbying: dropped " + ", ".join(f"{k.replace('_', ' ')} {stats.get(k, 0):,}" for k in
          ("untracked", "ambiguous", "earlier_session", "before_introduced", "superseded_entries")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
