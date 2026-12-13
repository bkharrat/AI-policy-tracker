"""State bills from LegiScan: every 2025-2027 bill in all 50 states.

How it stays fast and inside this key's limit (10,000 queries a month; tracker/quota.py paces every run):
  1. getSessionList (one call per state, refreshed weekly) finds every 2025-2027 session.
  2. getMasterList (one call per session) lists every bill with its title, description and
     change_hash. Titles and descriptions are scanned locally for AI terms.
  3. getSearchRaw full-text searches find bills whose text mentions AI when the title doesn't.
  4. getBill is called only for candidates that are new or whose change_hash moved.
LegiScan's bulk dataset downloads are not used (their terms limit repeat downloads).

Output: raw/legiscan/bills/<bill_id>.json (cache) and data/state/legiscan.json.
Usage: LEGISCAN_API_KEY=... python -m tracker.legiscan
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

from .quota import OverBudget, Quota
from .terms import clean, load_terms

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "raw" / "legiscan"
BILLS = RAW / "bills"
STATE_FILE = ROOT / "data" / "state" / "legiscan.json"
API = "https://api.legiscan.com/"
YEARS = (2025, 2026, 2027)  # 2027 = bills pre-filed for next year's sessions
# A ceiling for one run; the monthly pacing in tracker/quota.py usually allows less.
MAX_CALLS = int(os.environ["LEGISCAN_MAX_CALLS"]) if os.environ.get("LEGISCAN_MAX_CALLS") else None
STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
    "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
SEARCHES = [
    '"artificial intelligence"', '"machine learning"', 'deepfake OR "deep fake"', '"synthetic media"',
    '"digital replica"', "chatbot", '"automated decision"', '"algorithmic discrimination"',
    '"generative"', '"facial recognition"', '"digitally altered" OR "digitally fabricated" OR "digital depiction"',
    '"algorithmic pricing" OR "pricing algorithm"', '"neural network" OR "large language model" OR "frontier model"',
    # Deepfake and AI child-abuse-image laws often avoid the words "artificial intelligence".
    '"computer-generated"', '"synthetically created" OR "synthetically generated" OR "synthetic intimate"',
    '"morphed image" OR "digitally forged" OR "forged digital" OR "digital forgery"',
    '"intimate digital depiction" OR "altered sexual depiction" OR "realistic depiction"',
    '"surveillance pricing" OR "algorithmic device" OR "rent-setting"',
]


class Budget(Exception):
    pass


class Client:
    def __init__(self, key: str, max_calls: int | None = MAX_CALLS):
        self.key, self.calls, self.errors = key, 0, 0
        self.quota = Quota("legiscan", run_cap=max_calls)
        self.s = requests.Session()
        self.s.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=8))

    def get(self, op: str, **params) -> dict:
        if self.errors > 50:
            raise Budget("too many errors this run")
        for attempt in range(3):
            try:
                self.quota.take()  # counts retries too: LegiScan does
            except OverBudget as e:
                raise Budget(str(e))
            self.calls += 1
            # LegiScan takes the key only in the URL, and requests puts the URL in its error messages: errors
            # are raised again without it, since scan() and others print them to the public Actions log.
            try:
                r = self.s.get(API, params={"key": self.key, "op": op, **params}, timeout=180)
            except requests.RequestException as e:
                raise requests.RequestException(f"LegiScan {op}: {type(e).__name__}") from None
            if r.status_code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise requests.HTTPError(f"LegiScan {op} answered HTTP {r.status_code}")
            data = r.json()
            if data.get("status") != "OK":
                if "maximum query count" in str(data):  # the month's quota is used up: every further call fails
                    self.quota.legiscan_refusal(str(data))  # no more calls until the 1st, in this run or any other
                    raise Budget("LegiScan says this month's query limit is reached")
                raise RuntimeError(f"LegiScan {op} error: {str(data)[:300]}")
            return data
        raise requests.HTTPError(f"LegiScan {op} answered HTTP {r.status_code} three times")


def _rows(obj) -> list[dict]:
    """LegiScan returns some lists as dicts keyed "0", "1", ...; normalize to a list."""
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        return [v for k, v in obj.items() if isinstance(v, dict) and k != "summary"]
    return []


def load_state() -> dict:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {"datasets": {}, "candidates": {}}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=0, sort_keys=True))


def sessions(c: Client, state: dict) -> list[dict]:
    """Every 2025-2027 session in the 50 states. Refreshed weekly (one call per state)."""
    cached = state.get("sessions")
    if cached and len(cached) > 40 and (datetime.now(timezone.utc) - datetime.fromisoformat(state["sessions_synced"])).days < 7:
        return cached
    out = []
    for st in sorted(STATES):
        for sess in _rows(c.get("getSessionList", state=st).get("sessions")):
            if int(sess.get("year_end") or 0) >= min(YEARS) and int(sess.get("year_start") or 0) <= max(YEARS):
                out.append({"session_id": sess["session_id"], "state": st, "year_start": sess.get("year_start"),
                            "year_end": sess.get("year_end"), "sine_die": sess.get("sine_die"), "name": sess.get("session_name")})
    state["sessions"] = out
    state["sessions_synced"] = datetime.now(timezone.utc).isoformat()
    save_state(state)
    return out


def watchlist() -> list[tuple[str, str, int]]:
    """Laws a reviewer confirmed are AI laws but whose titles and text the searches miss (checks/watchlist.json):
    (state, bill number, year). They are always fetched; data/overrides.json records the review."""
    path = ROOT / "checks" / "watchlist.json"
    rows = json.loads(path.read_text()) if path.exists() else []
    return [(r["state"], re.sub(r"[^A-Z0-9]", "", r["bill"].upper()), int(r["year"])) for r in rows]


def watch_keys(watch: list[tuple[str, str, int]], sess: dict) -> set[tuple[str, str]]:
    lo, hi = int(sess.get("year_start") or 0), int(sess.get("year_end") or 0)
    out = set()
    for st, num, year in watch:
        if st == sess["state"] and lo - 1 <= year <= hi + 1:
            m = re.match(r"([A-Z]+)0*(\d+)", num)
            out.add((st, num))
            if m:  # master lists pad numbers differently by state: HB143, HB0143, H5046
                for width in (0, 3, 4, 5):
                    out.add((st, f"{m.group(1)}{int(m.group(2)):0{width}d}"))
                out.add((st, f"{m.group(1)[0]}{int(m.group(2))}"))
                out.add((st, f"{m.group(1)[0]}{int(m.group(2)):04d}"))
                out.add((st, f"{m.group(1)[0]}{int(m.group(2)):05d}"))
    return out


def scan(c: Client, state: dict) -> tuple[dict[str, str], int]:
    """Read every bill's title and description from each session's master list.
    Sessions that have adjourned for good are re-read weekly instead of nightly."""
    terms = load_terms()
    watch = watchlist()
    # The saved scans are only good for the term list and watchlist they were made with.
    sig = hashlib.sha256((ROOT / "terms.yaml").read_bytes() + json.dumps(sorted(watch)).encode()).hexdigest()[:12]
    if state.get("scan_sig") != sig:
        state["session_scan"] = {}
        state["scan_sig"] = sig
    cache = state.setdefault("session_scan", {})
    now = datetime.now(timezone.utc)
    found, total = {}, 0
    for sess in sessions(c, state):
        sid = str(sess["session_id"])
        prev = cache.get(sid)
        if prev and int(sess.get("sine_die") or 0) == 1 and (now - datetime.fromisoformat(prev["at"])).days < 7:
            found.update(prev["found"])
            total += prev["total"]
            continue
        try:
            ml = c.get("getMasterList", id=sess["session_id"]).get("masterlist") or {}
        except Budget:
            raise
        except Exception as e:  # one bad session must not stop the other 49 states
            c.errors += 1
            print(f"master list failed for {sess['state']} {sess.get('name')}: {e}")
            if prev:
                found.update(prev["found"])
                total += prev["total"]
            continue
        hits, n = {}, 0
        keys = watch_keys(watch, sess)
        for b in _rows(ml):
            if "bill_id" not in b:
                continue
            n += 1
            head = clean(f"{b.get('title') or ''}. {b.get('description') or ''}", terms)
            watched = (sess["state"], re.sub(r"[^A-Z0-9]", "", str(b.get("number") or "").upper())) in keys
            if watched or terms.core.search(head) or terms.strong.search(head) or terms.standalone_ai.search(head):
                hits[str(b["bill_id"])] = b.get("change_hash", "")
        if n == 0 and prev:  # an empty list is an API hiccup, not a session without bills: keep the last scan
            found.update(prev["found"])
            total += prev["total"]
            continue
        cache[sid] = {"at": now.isoformat(), "found": hits, "total": n}
        found.update(hits)
        total += n
    return found, total


def search_candidates(c: Client, full: bool) -> dict[str, str]:
    """Full sweep (every page, both years) weekly; on other nights only the top 2,000 hits per
    query for the two most recent years, which keeps a normal night to about 30 queries."""
    found = {}
    years = YEARS if full else YEARS[-2:]
    for year in years:
        for q in SEARCHES:
            page, total = 1, 1
            while page <= min(total, 3 if full else 1):  # results are relevance-ranked; deep pages are weak matches
                res = c.get("getSearchRaw", state="ALL", query=q, year=year, page=page)["searchresult"]
                total = int((res.get("summary") or {}).get("page_total") or 1)
                for r in _rows(res.get("results")):
                    found[str(r["bill_id"])] = r.get("change_hash", "")
                page += 1
    return found


def refresh(c: Client, state: dict, cands: dict[str, str]) -> int:
    """getBill for every candidate that is new or whose change_hash moved."""
    BILLS.mkdir(parents=True, exist_ok=True)
    skip = set(state.setdefault("out_of_scope_bills", []))
    todo = []
    for bid, h in cands.items():
        if bid in skip:
            continue
        path = BILLS / f"{bid}.json"
        if path.exists() and (not h or json.loads(path.read_text()).get("change_hash") == h):
            continue
        todo.append(bid)

    def fetch(bid: str):
        try:
            return bid, c.get("getBill", id=bid).get("bill")
        except Budget:
            return bid, None
        except Exception as e:  # skip this bill tonight, try again tomorrow
            c.errors += 1
            print(f"getBill {bid} failed: {e}")
            return bid, None

    n = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for bid, bill in pool.map(fetch, todo):
            if not bill:
                continue
            if bill.get("state") in STATES:
                (BILLS / f"{bid}.json").write_text(json.dumps(bill, ensure_ascii=False))
                n += 1
            else:
                state["out_of_scope_bills"].append(bid)
    return n


def main() -> None:
    key = os.environ.get("LEGISCAN_API_KEY")
    if not key:
        raise SystemExit("LEGISCAN_API_KEY is not set")
    c = Client(key)
    state = load_state()
    refreshed = 0
    try:
        by_title, total = scan(c, state)
        state["archived_bills"] = total
        queries_changed = state.get("search_queries") != SEARCHES
        full = (os.environ.get("LEGISCAN_FULL_SEARCH") == "1" or datetime.now(timezone.utc).weekday() == 6
                or not state.get("search_hits") or queries_changed)
        state["search_queries"] = SEARCHES
        hits = search_candidates(c, full)
        if not full:
            hits = {**state.get("search_hits", {}), **hits}
        state["search_hits"] = hits
        # Title matches first, then full-text hits in relevance order, so a budget cut drops the weakest.
        cands = dict(by_title)
        cands.update({b: h for b, h in hits.items() if b not in cands})
        state["candidates"] = cands
        save_state(state)
        refreshed = refresh(c, state, cands)
        skip = set(state.get("out_of_scope_bills", []))
        state["candidates"] = {b: h for b, h in cands.items() if b not in skip and (BILLS / f"{b}.json").exists()}
    except Budget as e:
        print(f"LegiScan stopped: {e}. The next run continues.")
    finally:
        save_state(state)
        c.quota.save()
    print(f"LegiScan: {c.calls} calls (allowed this run: {c.quota.allowed:,}; {c.quota.reason}), {state.get('archived_bills', 0)} bills scanned, {len(state.get('candidates', {}))} candidates, {refreshed} fetched with getBill")


if __name__ == "__main__":
    main()
