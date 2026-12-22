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

A bill number in a report is not proof of the bill: filers copy numbers from earlier Congresses and mistype
them ("H.R. 3434 - The National Defense Authorization Act"). named_bills() therefore reads the words on both
sides of each number and compares them with the bill's title. Mistakes in reports read before that rule existed,
and wording no rule can judge, are listed in tracker/lobbying_corrections.json, each with a quote from the filing.

Output: data/lobbying.json, plus the lobbying array and signals.lobbying_filings of each
data/bills/us-119-*.json record.
Usage: LDA_API_KEY=... python -m tracker.lobbying [--max-pages N] [--full] [--attach-only] [--rebuild] [--no-attach]
"""
from __future__ import annotations

import argparse
import difflib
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
CORRECTIONS_FILE = Path(__file__).resolve().parent / "lobbying_corrections.json"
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
AMOUNT_NOTE = "the one amount the report gives, for every issue on it, not only AI"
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
    r"(?!\d|[.,]\d| ?- ?(?!11\dth)\d)"                      # not 123456, 3.5, 1,000 or 119-21; "H.R. 6875 - 119th" is
    r"(?:(?!\w)|(?=[A-Z][a-z]))"                            # not "5G"; allows "H.R. 2866No Visas Act"
)
# Wording right after a bill number that places it in an earlier Congress. Reports for 2025 and 2026 still
# name bills of the 118th Congress, and the same number belongs to a different bill in the 119th.
EARLIER_CONGRESS = re.compile(r"11[0-8]th|(previous|prior|last) congress", re.I)
EARLIER_YEAR = re.compile(r"\bAct,? (of )?20(1\d|2[0-4])\b", re.I)
NEXT_ITEM = re.compile(r";|(?<![\w.])(?:H\. ?R\.|HR|S\.) ?(?:X{2,}|_{2,}|\d)")  # where the text about one bill ends
IN_PAREN = re.compile(r"[\s/,&]*(?:(?:and|or)[\s/,&]*)*", re.I)  # what stands between bill numbers in one parenthesis
# Two items run together: "S.1792H.R.3460", "S. 2750SANDBOX Act".
GLUED = re.compile(r"(?<![\w.'’])((?:H\.? ?R\.?|S\.?) ?\d{1,5})(?=H\.? ?R\.? ?\d|S\. ?\d|(?!(?:TH|ST|ND|RD|[KMG]W|[KMG]HZ)\b)[A-Z]{2,})")
OWN_TITLE = re.compile(r".*?\bAct\b(?:,? (?:of )?20\d\d)?(?:\s*\([^()]*\bAct,? (?:of )?20\d\d\))?", re.I)  # up to the first title's end: a later title's year is not ours
WHOLE_LIST = re.compile(r"\s*[-–—,]?\s*[(\[]?\s*(?:the )?(?:11[0-8]th|previous|prior|last) Congress", re.I)  # "H.R. 6371, H.R. 2474 (118th Congress)"
# The same, before the number: "118th Congress: S. 1213: ..." (a heading that covers the bills listed after it),
# "118th Congress S. 1213", and "Recycling Infrastructure and Accessibility Act of 2023 (S. 1189, H.R. 6159)".
# "Draft legislation from 118th Congress - all provisions" is about one item, not a heading.
CONGRESS_HEADING = re.compile(r"(?<!from )(?<!from the )(?<!in the )\b(1[01]\d)th Congress\s*(?::|-(?=\s))", re.I)
EARLIER_BEFORE = re.compile(r"(?:\b11[0-8]th Congress(?:'s|,)?|\bAct,? (?:of )?20(?:1\d|2[0-4])) ?\($|\b11[0-8]th Congress(?:'s|,)? $", re.I)
# The public law a bill became: "(S. 3775/H.R. 7218 - P.L. 118-142)". Only right after the number, because a
# law cited further on is usually the one the bill would amend.
EARLIER_LAW = re.compile(r"^[\s,:()-]{0,4}(?:P\.? ?L\.?|Pub(?:lic|\.)? L(?:aw|\.)?)(?: No\.?)? ?11[0-8]-\d", re.I)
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


SIDE = 160  # characters read on each side of a bill number for its title
_SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with", "not"}
_NOT_TITLE_WORDS = _SMALL_WORDS | {"act", "bill", "fiscal", "year", "issues", "provisions", "related", "regarding", "entire", "all"}
COMPANION_GAP = re.compile(r"\s*(?:/|,|&)?\s*(?:and|or)?\s*")
OFFICIAL_TITLE = re.compile(r"^(?:A (?:joint )?(?:bill|resolution) |An act )?to [a-z]", re.I)
ABOUT_AI = re.compile(r"\bA\.?I\b|artificial intelligence|machine learning|algorithm|automated|chatbot|deep-? ?fake|digital replica", re.I)


class BillTitle:
    """What a report may call one of our bills: its title's main words, its initials, and other names in use."""

    def __init__(self, title: str, tier: int | None = None, other_names=(), wrong_names=()):
        self.title, self.tier = title, tier
        self.words = _title_words(title)
        self.initials = "".join(re.findall(r"\b[A-Z]{2,}\b", re.sub(r"\bA\.?I\b", "", title)))
        self.official = bool(OFFICIAL_TITLE.match(title))  # "To require the Secretary ...": no short title to compare with
        self.other_names = [n.lower() for n in other_names]
        self.wrong_names = [n.lower() for n in wrong_names]
        # Reports call these many things (OBBBA, reconciliation, NDAA, the SPEED Act), so their numbers are taken as they are.
        self.broad = bool(re.search(r"pursuant to title II of H\. ?Con\. ?Res|National Defense Authorization", title))

    def beside(self, text: str) -> bool:
        """Is this bill's title, or one of its other names, in the words beside its number?"""
        low = text.lower()
        if any(n in low for n in self.other_names):
            return True
        if len(self.initials) >= 3 and _spells(self.initials, text):
            return True
        if len(self.words) == 1:  # "KIDS Act": the word alone could be anything, so it must lead to "Act"
            return bool(re.search(rf"\b{re.escape(next(iter(self.words)))}\b[^;]{{0,60}}\bact\b", low))
        if any(_spells(short, self.title) for short in re.findall(r"\b[A-Z]{3,}\b", text) if short not in ("ACT", "THE")):
            return True  # "FSGG Appropriations Act", "GUARD Financial Data Act" for a title we have spelled out
        return _shared(self.words, _title_words(text)) >= len(self.words) / 2 > 0

    def is_other(self, title: str) -> bool:
        """Is this, clearly, a different bill's title? "CLARITY Act" is not: every word of it is in ours."""
        if self.beside(title) or ABOUT_AI.search(title) or (self.official and self.tier != 1):
            return False
        return _shared(self.words, _title_words(title)) < min(len(self.words), len(_title_words(title))) / 2


def _title_words(text: str) -> set[str]:
    text = re.sub(r"\bunited states\b|\bu\.s\.", "us", text.lower().replace("’", "").replace("'", ""))
    return {w for w in re.findall(r"[a-z]+", text) if len(w) > 1 and w not in _NOT_TITLE_WORDS}


def _shared(words: set[str], others: set[str]) -> int:
    return sum(any(_same_word(w, o) for o in others) for w in words)


def _same_word(a: str, b: str) -> bool:
    """Allow for plurals, endings and slips of the pen: chip/chips, agriculture/agricultural, FRONTEIR/FRONTIER."""
    return a == b or (len(a) > 3 < len(b) and (a.rstrip("s") == b.rstrip("s") or (len(a) > 6 and a[:7] == b[:7])
                                               or (a[0] == b[0] and difflib.SequenceMatcher(None, a, b).ratio() >= 0.85)))


def _spells(initials: str, text: str) -> bool:
    """Do the text's words spell the initials ("Nurture Originals, Foster Art, and Keep Entertainment Safe" for
    NO FAKES), or does the text use the initials themselves?"""
    if re.search(rf"\b{r'[ -]?'.join(initials)}\b", text, re.I if len(initials) > 4 else 0):
        return True

    def rest(words: list[str], i: int, k: int) -> bool:
        if k == len(initials):
            return True
        if i == len(words):
            return False
        w, want = words[i], initials[k].lower()
        return ((w[0] == want or (want == "x" and w.startswith("ex"))) and rest(words, i + 1, k + 1)) or (w in _SMALL_WORDS and rest(words, i + 1, k))
    text = re.sub(r"['’]", "", text)  # "Children's Health" is two words, not three
    for pattern in (r"[a-z]+", r"[a-z]+(?:-[a-z]+)*"):  # "Large-scale" may give one initial or two
        words = re.findall(pattern, text.lower())
        if any(rest(words, i, 0) for i in range(len(words))):
            return True
    return False


def load_corrections() -> dict:
    """tracker/lobbying_corrections.json, checked: every correction needs a reason and a quote from the filing."""
    d = json.loads(CORRECTIONS_FILE.read_text())
    for uuid, c in d["filings"].items():
        for rid, why in c.get("drop_bills", {}).items():
            if not (rid.startswith("us-") and why.get("reason") and why.get("quote")):
                raise ValueError(f"{CORRECTIONS_FILE.name}: {uuid} {rid} needs a reason and a quote")
        for why in c.get("not_ai", []):
            if not (why.get("reason") and why.get("quote")):
                raise ValueError(f"{CORRECTIONS_FILE.name}: {uuid} not_ai needs a reason and a quote")
    for key, why in d["self"].items():
        if "|" not in key or not isinstance(why.get("self"), bool) or not (why.get("reason") and why.get("quote")):
            raise ValueError(f"{CORRECTIONS_FILE.name}: self {key} needs true or false, a reason and a quote")
    return d


def apply_corrections(filings: dict, corrections: dict) -> dict:
    """The filings without the bill links and AI snippets that reading the report itself showed to be wrong.
    A snippet is matched by a quote it contains, so a later re-read that cuts it differently is still caught."""
    out = dict(filings)
    for uuid, c in corrections["filings"].items():
        r = filings.get(uuid)
        if r:
            quotes = [why["quote"] for why in c.get("not_ai", [])]
            out[uuid] = {**r, "bills": [b for b in r["bills"] if b not in c.get("drop_bills", {})],
                         "ai": [s for s in r["ai"] if not any(q in s for q in quotes)]}
    own = corrections["self"]  # "registrant id|client id": in-house or not
    for uuid, r in out.items():
        fix = own.get(f"{r.get('registrant_id')}|{r.get('client_id')}")
        if fix and bool(r.get("self")) != fix["self"]:
            out[uuid] = {**r, "self": fix["self"]}
    return out


def correct_totals(rows: dict, corrections: dict) -> dict:
    """The same in-house corrections for the totals file, whose keys are registrant id|client id|period."""
    own = {k: int(why["self"]) for k, why in corrections["self"].items()}
    return {k: v[:3] + [own[pair]] + v[4:] if (pair := k.rsplit("|", 1)[0]) in own else v for k, v in rows.items()}


class Titles(dict):
    """Bill id -> BillTitle. data_centers matches the titles of tracked bills that contain "AI data center"."""
    data_centers: re.Pattern | None = None


def load_titles(bills: Path) -> Titles:
    names = load_corrections()
    out = Titles()
    for p in bills.glob("us-119-*.json"):
        r = json.loads(p.read_text())
        out[p.stem] = BillTitle(r.get("title") or "", r.get("tier"), names["other_names"].get(p.stem, ()), names["wrong_names"].get(p.stem, ()))
    named = {t.title for t in out.values() if t.tier in (1, 2) and re.search(r"(?i)\b(intelligence|AI)[ -]data cent", t.title)}
    if named:
        out.data_centers = re.compile("|".join(map(re.escape, sorted(named))), re.I)
    return out


def _title_after(text: str) -> str | None:
    """The title that starts the text, up to "Act": "- Medicaid Third Party Liability Act - Rep. Burgess"."""
    if re.match(r"[\s,]*(?:and|or|as well as|along with|plus)\b", text):  # "S. 2938 and the Kids Online Safety Act": two bills
        return None
    m = re.match(r"[\s,.:(\"“–—-]{0,6}(?P<t>(?:[^;:.()]|\([^()]{2,15}\)){3,140}?\b(?:Act|ACT)\b)", text)
    return _as_title(m["t"].split()) if m else None


def _title_before(text: str) -> str | None:
    """The title that ends the text, when the bill number stands in parentheses after it: "REUNITING FAMILIES ACT ("."""
    m = re.search(r"(?P<t>(?:[^;:.()]|\([^()]{2,15}\)){3,140}\b(?:Act|ACT))(?:,? (?:of )?20\d\d)?[\s,\"”-]{0,3}\($", text)
    if not m:
        return None
    words = m["t"].split()
    start = len(words) - 1
    while start and (words[start - 1][0].isupper() or words[start - 1].lower() in _SMALL_WORDS or words[start - 1] == "&") and not re.search(r"(?i)^act\W*$|-$", words[start - 1]):
        start -= 1
    return _as_title(words[start:])


def _as_title(words: list[str]) -> str | None:
    """A title, not a sentence that happens to end in "Act": its main words are all capitalized, and there are two or more."""
    while words and words[0].lower() in _SMALL_WORDS:
        words = words[1:]
    phrase = " ".join(words)
    lower = [w for w in words if w[0].islower() and w.strip(",").lower() not in _SMALL_WORDS]
    return phrase if not lower and len(_title_words(phrase)) >= 2 else None


def named_bills(text: str | None, year: int | None, titles: dict[str, BillTitle] | None = None) -> tuple[list[str], list[str], list[list[str]]]:
    """The 119th Congress bills one lobbying activity names, in order: (record ids, those of them whose own title
    or other name stands beside the number, and [id, wording] for numbers dropped because another bill's title does)."""
    congress = CONGRESS_BY_YEAR.get(year)
    if not congress or not text:
        return [], [], []
    text = GLUED.sub(r"\1 ", " ".join(text.split()))
    found = []  # (start, end, chamber, id)
    for m in BILL_RE.finditer(text):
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
        found.append((m.start(), m.end(), kind[0], f"us-{congress}-{kind}-{int(m['num'])}"))
    out, titled, dropped = [], [], {}
    for i, (start, end, chamber, rid) in enumerate(found):
        # A House bill and its Senate companion ("H.R. 5077/S. 2714, CREATE AI Act") share one title.
        first, last = i, i
        if i + 1 < len(found) and found[i + 1][2] != chamber and COMPANION_GAP.fullmatch(text[end:found[i + 1][0]]):
            last = i + 1
        elif i and found[i - 1][2] != chamber and COMPANION_GAP.fullmatch(text[found[i - 1][1]:start]):
            first = i - 1
        left, right = found[first][0], found[last][1]
        before = text[max(found[first - 1][1] if first else 0, left - SIDE):left]
        after = text[right:min(found[last + 1][0] if last + 1 < len(found) else len(text), right + SIDE)]
        # "Affordable Connectivity Program Extension Act of 2024 (H.R. 6929/H.Res. 1119/S. 3565)": in a list of
        # numbers in parentheses, the title in front of them is every number's.
        paren = text.rfind("(", 0, start)
        listed = paren >= 0 and IN_PAREN.fullmatch(BILL_RE.sub("", text[paren + 1:start]))
        if listed:
            before = text[max([e for _, e, *_ in found if e <= paren] + [0, paren - SIDE]):paren + 1]
        # "H.R. 4366 (118th Congress)", "S.2714, CREATE AI Act of 2023", but not the year of the next item: in "S. 1367 -
        # NO FAKES Act S. XXXX - ... Act of 2024", or after the parenthesis that holds the number.
        beside = NEXT_ITEM.split(text[right:right + 90])[0]
        near = beside.split(")")[0] if listed else beside
        own = OWN_TITLE.match(near)
        if EARLIER_CONGRESS.search(beside) or EARLIER_YEAR.search(own.group() if own else near):
            continue
        # The Congress after the last number of a bare list is every number's.
        run = i
        while run + 1 < len(found) and re.fullmatch(r"\s*(?:,|/|&)?\s*(?:and|or)?\s*", text[found[run][1]:found[run + 1][0]]):
            run += 1
        if run > i and WHOLE_LIST.match(text[found[run][1]:found[run][1] + 40]):
            continue
        t = (titles or {}).get(rid)
        heading = [h[1] for h in CONGRESS_HEADING.finditer(text, 0, start)][-1:]
        # "... from 118th Congress. H.R. 3514 - Improving Seniors' Timely Access to Care Act of 2025": its own title and year win.
        ours = t and t.beside(after) and re.search(r"\b202[56]\b", after)
        if not ours and ((heading and int(heading[0]) < congress) or EARLIER_BEFORE.search(before) or EARLIER_LAW.match(after)):
            continue
        if t and any(n in (before + " " + after).lower() for n in t.wrong_names) and not (t.beside(before) or t.beside(after)):
            dropped.setdefault(rid, _around(text, start, end))
            continue
        if t and not t.broad:
            if t.beside(before) or t.beside(after):
                if rid not in titled:
                    titled.append(rid)
            else:
                # In "H.R. 5885, S. 3374 SAFE Chips Act" the title is the second bill's; in "H.R. 6621/S. 3339 - Workforce
                # of the Future Act" it is meant for both.
                if before.rstrip().endswith("("):
                    other = _title_before(before)
                else:
                    other = _title_after(after) if last == i or "/" in text[end:found[last][0]] else None
                # "Potential legislation similar to S. 2714": the number is an example, not the bill lobbied on.
                if before.endswith("similar to ") or (other and t.is_other(other)):
                    dropped.setdefault(rid, _around(text, start, end))
                    continue
        if rid not in out:
            out.append(rid)
    return out, titled, [[rid, quote] for rid, quote in dropped.items() if rid not in out]


def _around(text: str, start: int, end: int) -> str:
    return text[max(0, start - 60):end + 90].strip()


def bill_refs(text: str | None, year: int | None, titles: dict[str, BillTitle] | None = None) -> list[str]:
    """Record ids (us-119-hr-1234) of the bills a filing's issue text names, in order, without repeats."""
    return named_bills(text, year, titles)[0]


def _separate_data_centers(text: str, ours: re.Pattern | None = None) -> str:
    """terms.yaml leaves out "AI data center", which names a building. In a report the same words can be two issues
    in a list ("-Artificial Intelligence -Data Centers", or one per line) or the title of a bill the tracker does
    follow (S. 4214, Artificial Intelligence Data Center Moratorium Act). Those are kept, by putting ";" in between."""
    text = re.sub(r"(?i)\b(intelligence|AI)[ \t]*(?:\n\s*(?:[-–—•*·]\s*|(?=(?-i:D)))|\s[-–—•*·]\s*)(?=data cent)", r"\1;", text)
    text = " ".join(text.split())
    return ours.sub(lambda m: re.sub(r"(?i)\b(intelligence|AI)[ -](?=data cent)", r"\1;", m.group()), text) if ours else text


def ai_snippet(text: str | None, terms, ours: re.Pattern | None = None) -> str | None:
    """Up to 200 characters around the first AI term, or None if the text has none (terms.yaml rules)."""
    flat = " ".join((text or "").split())
    masked = NOT_AI.sub(lambda m: " " * len(m.group()), flat)
    body = clean(NOT_AI.sub(" ", _separate_data_centers(text or "", ours)), terms)
    if not (terms.core.search(body) or terms.standalone_ai.search(body)):
        return None
    m = terms.core.search(masked) or terms.standalone_ai.search(masked)
    start = max(0, m.start() - 60) if m else 0
    if start:
        start = flat.rfind(" ", 0, start) + 1  # begin on a whole word
    return flat[start:start + SNIPPET].strip()


def is_self(f: dict) -> bool:
    """An organization reporting its own in-house lobbying (expenses), not a firm reporting a client's fees (income).
    The amount given decides. client_self_select is wrong on some reports, so it is used only when neither amount,
    or both, are there (under $5,000, neither is; then an expense method also shows an in-house report)."""
    income, expenses = f.get("income") is not None, f.get("expenses") is not None
    if income != expenses:
        return expenses
    return bool(f.get("expenses_method") or (f.get("client") or {}).get("client_self_select"))


def method(f: dict) -> str | None:
    """How an in-house report counted its expenses: "A" is the Lobbying Disclosure Act's definition, federal lobbying
    only; "B" and "C" are the tax code's, and "C" also takes in state and grassroots lobbying."""
    m = (f.get("expenses_method") or "").upper()[:1]
    return m if m in ("A", "B", "C") and is_self(f) else None


def total_row(f: dict) -> tuple[str, list] | None:
    """(key, [is_amendment, posted, amount, self, client name, period, expense method]) for any quarterly report.
    Rows saved before the method was kept have no seventh value."""
    ftype = f.get("filing_type") or ""
    if not is_quarterly(ftype):
        return None
    reg, cli = f.get("registrant") or {}, f.get("client") or {}
    quarter = QUARTERS.get(f.get("filing_period")) or "Q" + ftype.lstrip("Q")[:1]
    period = f"{f.get('filing_year')} {quarter}"
    amount = f.get("income") if f.get("income") is not None else f.get("expenses")
    key = f"{reg.get('id')}|{cli.get('id')}|{period}"
    return key, [int(is_amendment(ftype)), f.get("dt_posted") or "", float(amount) if amount is not None else None,
                 int(is_self(f)), " ".join((cli.get("name") or "").split()), period, method(f)]


def add_total(totals: dict, f: dict) -> None:
    row = total_row(f)
    if row:
        key, val = row
        cur = totals.get(key)
        if cur is None or (val[0], val[1]) >= (cur[0], cur[1]):  # an amendment, then the latest posting, wins
            totals[key] = val


def parse_filing(f: dict, tracked: set[str], terms, titles: dict[str, BillTitle] | None = None) -> dict | None:
    """The part of one LD-2 filing worth keeping, or None. Kept: bills named next to AI text, tracked bills
    named anywhere, the AI snippets, and every amendment (so it can replace the report it amends).
    "unsure" lists tracked bills known only by a number, in a report that neither gives their titles nor mentions
    AI; "dropped" lists numbers left out because another bill's title stands beside them, for a person to check."""
    ftype = f.get("filing_type") or ""
    if not is_quarterly(ftype):
        return None
    year = f.get("filing_year")
    bills, snippets, sure, dropped = [], [], set(), {}
    for a in f.get("lobbying_activities") or []:
        refs, titled, other = named_bills(a.get("description"), year, titles)
        sure.update(titled)
        dropped.update({rid: quote for rid, quote in other if rid in tracked})
        snip = ai_snippet(a.get("description"), terms, getattr(titles, "data_centers", None))
        if snip and snip not in snippets:
            snippets.append(snip)
        bills += [b for b in refs if (snip or b in tracked) and b not in bills]
    dropped = {rid: quote for rid, quote in sorted(dropped.items()) if rid not in bills}
    if not bills and not snippets and not dropped and not is_amendment(ftype):
        return None
    reg, cli = f.get("registrant") or {}, f.get("client") or {}
    amount = f.get("income") if f.get("income") is not None else f.get("expenses")
    quarter = QUARTERS.get(f.get("filing_period")) or "Q" + ftype.lstrip("Q")[:1]
    rec = {"type": ftype, "self": is_self(f), "period": f"{year} {quarter}", "posted": f.get("dt_posted") or "",
            "registrant": " ".join((reg.get("name") or "").split()), "registrant_id": reg.get("id"),
            "client": " ".join((cli.get("name") or "").split()), "client_id": cli.get("id"),
            "url": f.get("filing_document_url") or DOC_URL.format(f["filing_uuid"]),
            "amount": float(amount) if amount is not None else None, "bills": sorted(bills), "ai": snippets}
    unsure = [] if snippets else sorted(b for b in bills if b in (titles or {}) and b not in sure and not titles[b].broad)
    if method(f):
        rec["method"] = method(f)
    if unsure:
        rec["unsure"] = unsure
    if dropped:
        rec["dropped"] = dropped
    return rec


def pages(c: Client, params: dict):
    """Every page of /filings/ for these filters, following the API's next links."""
    url = API + "filings/"
    while url:
        page = c.get(url, params)
        yield page
        url, params = page.get("next"), None


def _time(posted: str) -> datetime:
    return datetime.fromisoformat(posted or "1970-01-01T00:00:00+00:00")


def scan(c: Client, state: dict, year: int, tracked: set[str], terms, titles: dict[str, BillTitle]) -> int:
    """Read the year's filings posted since the cursor; return how many were read."""
    cursor = state["cursor"].get(str(year))
    params = {"filing_year": year, "ordering": "dt_posted", "page_size": PAGE_SIZE}
    if cursor:  # a date takes in that whole day (Eastern time, as dt_posted is given); repeats are harmless
        params["filing_dt_posted_after"] = cursor[:10]
    n = 0
    for i, page in enumerate(pages(c, params), 1):
        for f in page.get("results") or []:
            add_total(state["totals"], f)
            rec = parse_filing(f, tracked, terms, titles)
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


def companions(rid: str, titles: dict[str, BillTitle]) -> list[str]:
    """Tracked bills of the other chamber with the same title."""
    t = titles.get(rid)
    return sorted(o for o, x in titles.items() if t and t.words and x.words == t.words and o.split("-")[2][0] != rid.split("-")[2][0])


def catch_up(c: Client, state: dict, new: set[str], tracked: set[str], terms, titles: dict[str, BillTitle]) -> None:
    """Filings already read that name a bill added to data/bills since. The text search matches "S. 146"
    and "S.146" separately, so each spelling is searched; named_bills() then checks every hit. The search takes
    "633/S.146" for one word, so a number joined to its companion bill's by a slash is searched as a pair."""
    for rid in sorted(new):
        _, _, kind, num = rid.split("-")
        forms = [f"{p}{sep}{num}" for p in SEARCH_FORMS.get(kind, []) for sep in (" ", "")]
        for other in companions(rid, titles):
            _, _, okind, onum = other.split("-")
            forms += [f"{onum}/{f}" for f in forms if "/" not in f]
            forms += [f"{num}/{p}{sep}{onum}" for p in SEARCH_FORMS.get(okind, []) for sep in (" ", "")]
            # and "H.R.3447/S.1705", with no space at all, is one word in either order
            forms += [f"{a}{x}/{b}{y}" for (ka, x), (kb, y) in (((kind, num), (okind, onum)), ((okind, onum), (kind, num)))
                      for a in SEARCH_FORMS.get(ka, [])[:2] for b in SEARCH_FORMS.get(kb, [])[:2]]
        query = " OR ".join(f'"{f}"' for f in forms)
        for year in YEARS:
            if not query:
                break
            for page in pages(c, {"filing_year": year, "filing_specific_lobbying_issues": query, "page_size": PAGE_SIZE}):
                for f in page.get("results") or []:
                    rec = parse_filing(f, tracked, terms, titles)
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


SPEND_NOTE = ("Each quarterly report gives one amount for all its issues, so spending on AI alone is not known. The "
              "AI figure adds up the amounts on the organization's reports that mention AI or name a bill mainly "
              "about AI, whatever else those reports cover. It is not everything the organization spent in those "
              "quarters: its other reports are left out. When an organization's own report is counted, its outside "
              "firms' fees for that quarter are not added, because its own amount is supposed to include them. Amounts "
              "under $5,000 are reported as a range and counted as zero.")


def _spend(rows: list[tuple[bool, float | None]]) -> float:
    """One organization's spending for one quarter: its in-house report if it filed one (that figure already
    includes outside firms), otherwise the sum of what its firms reported receiving."""
    own = [a or 0 for is_self, a in rows if is_self]
    return sum(own) if own else sum(a or 0 for _, a in rows)


def org_summaries(current: list[tuple[str, dict]], state: dict) -> dict:
    """Per organization: reports on AI, spending in those reports and in all reports, bills, firms, activities."""
    tiers = {p.stem: json.loads(p.read_text()).get("tier") for p in BILLS.glob("us-119-*.json")}
    tier1, fed_bills = {b for b, t in tiers.items() if t == 1}, {b for b, t in tiers.items() if t in (1, 2)}
    orgs: dict[str, dict] = {}
    for uuid, r in current:
        if not r["bills"] and not r["ai"]:
            continue
        o = orgs.setdefault(org_key(r["client"]), {"names": set(), "ai_rows": {}, "bills": {}, "firms": set(),
                                                    "activities": [], "periods": set(), "reports": 0})
        o["names"].add(r["client"])
        is_self = r.get("self", org_key(r["registrant"]) == org_key(r["client"]))
        # A report that never mentions AI counts only for a bill mainly about AI whose title it gives: a number alone
        # may be a typing mistake. build_output() has already removed bills known only by an unexplained number.
        on_ai = bool(r["ai"]) or any(b in tier1 for b in r["bills"])
        if on_ai:
            # A firm that only named H.R. 1 or a defense bill did not lobby on AI. A few organizations type their own
            # expenses into the income box; they are not their own outside firm.
            if not is_self and org_key(r["registrant"]) != org_key(r["client"]):
                o["firms"].add(r["registrant"])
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
    methods: dict[str, dict[str, str]] = {}  # organization -> period -> how its own report counted expenses
    for _, (_, _, amount, self_, client, period, *how) in state.get("totals", {}).items():
        k = org_key(client)
        if k in orgs:
            totals.setdefault(k, {}).setdefault(period, []).append((bool(self_), amount))
            if self_ and how and how[0]:
                methods.setdefault(k, {})[period] = how[0]
    for _, r in current:
        if r.get("method") and r.get("self"):
            methods.setdefault(org_key(r["client"]), {})[r["period"]] = r["method"]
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
            "name": min(sorted(o["names"]), key=len), "names": sorted(o["names"])[:6],
            "ai_reports": o["reports"], "ai_spend": round(sum(by_period.values())), "ai_spend_by_period": by_period,
            "total_by_year": {y: round(v) for y, v in sorted(tot.items())} if tot else None,
            "bills": [{"id": b, "reports": n} for b, n in sorted(o["bills"].items(), key=lambda kv: -kv[1])],
            "firms": sorted(o["firms"]), "activities": o["activities"][:12],
            "latest": max(o["periods"]) if o["periods"] else None,
            "method": methods[k][max(methods[k])] if methods.get(k) else None,  # on its newest report that says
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


def build_output(state: dict, retrieved_at: str | None = None) -> dict:
    records = {p.stem: json.loads(p.read_text()) for p in BILLS.glob("us-119-*.json")}
    introduced = {rid: (r.get("dates") or {}).get("introduced") or "" for rid, r in records.items()}
    tier1 = {rid for rid, r in records.items() if r.get("tier") == 1}
    corrections = load_corrections()
    filings = apply_corrections(state["filings"], corrections)
    state = {**state, "totals": correct_totals(state.get("totals", {}), corrections)}
    filings = {u: {**r, "bills": [b for b in r["bills"] if not (b in tier1 and b in r["unsure"])]} if r.get("unsure") else r
               for u, r in filings.items()}
    current = sorted(drop_later_bills(latest(filings), introduced).items(), key=lambda kv: kv[1]["client"])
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
        "retrieved_at": retrieved_at or NOW,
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
    # The cursor goes last: a run killed between the two writes reads some reports again and misses none.
    write_atomic(TOTALS_FILE, json.dumps({"backfilled": state.get("totals_backfilled", {}), "rows": state.get("totals", {})},
                                      separators=(",", ":"), sort_keys=True, ensure_ascii=False))
    write_atomic(STATE_FILE, json.dumps(body, indent=0, sort_keys=True, ensure_ascii=False))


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
        # Nothing is retrieved, so the date the reports were retrieved stays as it was.
        before = json.loads(OUT.read_text()).get("retrieved_at") if OUT.exists() else None
        write_atomic(OUT, json.dumps(build_output(load_state(), before), indent=1, ensure_ascii=False))
        print(f"Lobbying: {OUT.name} rebuilt from saved filings; {0 if args.no_attach else attach(BILLS)} bill records updated")
        return
    key = os.environ.get("LDA_API_KEY")
    if not key:
        raise SystemExit("LDA_API_KEY is not set")
    c, terms = Client(key, args.max_pages), load_terms()
    state = new_state() if args.full else load_state()
    if args.reread:  # read every report again with today's rules; saved reports stay published until each is re-read
        state["cursor"], state["cursor_at_start"] = {}, {}
    titles = load_titles(BILLS)
    tracked = set(titles)
    if not state["cursor"]:
        state["tracked"] = sorted(tracked)  # a fresh backfill checks every filing against today's bills
    new = tracked - set(state["tracked"])
    read, stopped, before = 0, "", len(state["tracked"])
    try:
        catch_up(c, state, new, tracked, terms, titles)
        for year in YEARS:
            read += scan(c, state, year, tracked, terms, titles)
    except Budget as e:
        stopped = f"; stopped early ({str(e) or f'{args.max_pages} requests'}), the next run continues"
    finally:
        save_state(state)
    out = build_output(state)
    write_atomic(OUT, json.dumps(out, indent=1, ensure_ascii=False))
    changed = 0 if args.no_attach else attach(BILLS)
    print(f"Lobbying: {read} filings read, {len(state['tracked']) - before} new bills searched, {c.calls} API calls; "
          f"{len(out['by_bill'])} bills named, {len(out['ai_general'])} AI activities, {len(out['by_client'])} clients; "
          f"{sum(len(r.get('dropped', ())) for r in state['filings'].values())} numbers dropped for another bill's title; "
          f"{changed} bill records updated{'' if out['complete'] else '; backfill not finished'}{stopped}")


if __name__ == "__main__":
    main()
