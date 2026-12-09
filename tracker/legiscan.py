"""State bills from LegiScan: the complete set of 2025-2026 bills in all 50 states.

How it stays fast and inside the free tier (30,000 queries a month):
  1. getDatasetList + getDataset: one call downloads every bill in a session (about
     100 calls for all states). Archives are cached by their hash and re-downloaded
     only when LegiScan publishes a new version (weekly).
  2. getSearchRaw full-text searches (state=ALL, up to 2,000 hits a call) find bills
     whose text mentions AI even when the title doesn't.
  3. getBill refreshes only candidate bills whose change_hash moved since the
     archive, so candidates are current daily.

Output: raw/legiscan/bills/<bill_id>.json (cache) and data/state/legiscan.json.
Usage: LEGISCAN_API_KEY=... python -m tracker.legiscan
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import requests

from .terms import clean, load_terms

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "raw" / "legiscan"
BILLS = RAW / "bills"
ZIPS = RAW / "zips"
STATE_FILE = ROOT / "data" / "state" / "legiscan.json"
API = "https://api.legiscan.com/"
YEARS = (2025, 2026, 2027)  # 2027 = bills pre-filed for next year's sessions
MAX_CALLS = int(os.environ.get("LEGISCAN_MAX_CALLS", "1500"))
STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
    "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
SEARCHES = [
    '"artificial intelligence"', '"machine learning"', 'deepfake OR "deep fake"', '"synthetic media"',
    '"digital replica"', "chatbot", '"automated decision"', '"algorithmic discrimination"',
    '"generative"', '"facial recognition"', '"digitally altered" OR "digitally fabricated" OR "digital depiction"',
    '"algorithmic pricing" OR "pricing algorithm"', '"neural network" OR "large language model" OR "frontier model"',
]


class Budget(Exception):
    pass


class Client:
    def __init__(self, key: str, max_calls: int = MAX_CALLS):
        self.key, self.calls, self.max_calls = key, 0, max_calls
        self.s = requests.Session()

    def get(self, op: str, **params) -> dict:
        if self.calls >= self.max_calls:
            raise Budget()
        for attempt in range(3):
            self.calls += 1
            r = self.s.get(API, params={"key": self.key, "op": op, **params}, timeout=180)
            if r.status_code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            data = r.json()
            if data.get("status") != "OK":
                raise RuntimeError(f"LegiScan {op} error: {str(data)[:300]}")
            return data
        r.raise_for_status()
        return {}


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


def sync_datasets(c: Client, state: dict) -> int:
    """Download every 2025-2026 session archive whose hash changed. Archives stay zipped in the cache."""
    ZIPS.mkdir(parents=True, exist_ok=True)
    sessions = {}
    for year in YEARS:
        for d in _rows(c.get("getDatasetList", year=year).get("datasetlist")):
            sessions[str(d["session_id"])] = d
    downloaded = 0
    for sid, d in sorted(sessions.items()):
        if str(d.get("state_id")) in state.setdefault("out_of_scope_states", []):
            continue
        zpath = ZIPS / f"{sid}-{d['dataset_hash']}.zip"
        if zpath.exists():
            continue
        ds = c.get("getDataset", id=sid, access_key=d["access_key"])["dataset"]
        for old in ZIPS.glob(f"{sid}-*.zip"):
            old.unlink()
        zpath.write_bytes(base64.b64decode(ds["zip"]))
        state["datasets"][sid] = d["dataset_hash"]
        downloaded += 1
        save_state(state)
    return downloaded


def scan(state: dict) -> tuple[dict[str, str], dict[str, tuple[Path, str]]]:
    """Read every archived bill once. Returns title/description candidates and an index of all bills."""
    terms = load_terms()
    BILLS.mkdir(parents=True, exist_ok=True)
    found, index = {}, {}
    for zpath in sorted(ZIPS.glob("*.zip")):
        with zipfile.ZipFile(zpath) as z:
            for name in z.namelist():
                if "/bill/" not in name or not name.endswith(".json"):
                    continue
                bill = json.loads(z.read(name)).get("bill") or {}
                if bill.get("state") not in STATES:
                    sid = str(bill.get("state_id"))
                    if sid not in state.setdefault("out_of_scope_states", []):
                        state["out_of_scope_states"].append(sid)
                    break  # the whole archive is Congress, DC or a territory
                bid = str(bill["bill_id"])
                index[bid] = (zpath, name)
                head = clean(f"{bill.get('title') or ''}. {bill.get('description') or ''}", terms)
                if terms.core.search(head) or terms.strong.search(head) or terms.standalone_ai.search(head):
                    found[bid] = bill.get("change_hash", "")
                    _write_if_newer(bill)
    return found, index


def _write_if_newer(bill: dict) -> None:
    path = BILLS / f"{bill['bill_id']}.json"
    if path.exists():
        old = json.loads(path.read_text())
        if (old.get("status_date") or "") > (bill.get("status_date") or ""):
            return  # a getBill refresh is newer than the weekly archive
    path.write_text(json.dumps(bill, ensure_ascii=False))


def search_candidates(c: Client, full: bool) -> dict[str, str]:
    """Full sweep (every page, both years) weekly; on other nights only the top 2,000 hits per
    query for the two most recent years, which keeps a normal night to about 30 queries."""
    found = {}
    years = YEARS if full else YEARS[-2:]
    for year in years:
        for q in SEARCHES:
            page, total = 1, 1
            while page <= (total if full else 1):
                res = c.get("getSearchRaw", state="ALL", query=q, year=year, page=page)["searchresult"]
                total = int((res.get("summary") or {}).get("page_total") or 1)
                for r in _rows(res.get("results")):
                    found[str(r["bill_id"])] = r.get("change_hash", "")
                page += 1
    return found


def refresh(c: Client, state: dict, hits: dict[str, str], index: dict) -> int:
    """Bring every search hit up to date: from the archive if current, else one getBill call."""
    skip = set(state.setdefault("out_of_scope_bills", []))
    n = 0
    for bid, change_hash in hits.items():
        if bid in skip:
            continue
        path = BILLS / f"{bid}.json"
        if path.exists() and json.loads(path.read_text()).get("change_hash") == change_hash:
            continue
        if bid in index:
            zpath, name = index[bid]
            with zipfile.ZipFile(zpath) as z:
                bill = json.loads(z.read(name)).get("bill") or {}
            if bill.get("change_hash") == change_hash:
                path.write_text(json.dumps(bill, ensure_ascii=False))
                continue
        bill = c.get("getBill", id=bid)["bill"]
        if bill.get("state") in STATES:
            path.write_text(json.dumps(bill, ensure_ascii=False))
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
    downloaded = refreshed = 0
    try:
        downloaded = sync_datasets(c, state)
        by_title, index = scan(state)
        full = os.environ.get("LEGISCAN_FULL_SEARCH") == "1" or datetime.now(timezone.utc).weekday() == 6 or not state.get("candidates")
        hits = search_candidates(c, full)
        if not full:  # keep last full sweep's hits; tonight's search only adds and refreshes
            hits = {**{b: h for b, h in state.get("search_hits", {}).items()}, **hits}
        state["search_hits"] = hits
        refreshed = refresh(c, state, hits, index)
        skip = set(state.get("out_of_scope_bills", []))
        state["candidates"] = {b: h for b, h in {**by_title, **hits}.items() if b not in skip and (BILLS / f"{b}.json").exists()}
        state["archived_bills"] = len(index)
    except Budget:
        print("LegiScan call budget for this run reached; continuing next run.")
    finally:
        save_state(state)
    print(
        f"LegiScan: {c.calls} calls, {downloaded} archives downloaded, {state.get('archived_bills', 0)} bills scanned, "
        f"{len(state['candidates'])} candidates, {refreshed} refreshed by getBill"
    )


if __name__ == "__main__":
    main()
