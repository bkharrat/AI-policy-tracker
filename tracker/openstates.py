"""Pull candidate AI bills from the Open States API (state legislatures).

Free tier: 10 requests a minute, 250 a day. The first runs backfill 2025 onward and
resume where they stopped; after that each run asks only for bills updated since
the last run. Raw bills go to raw/openstates/ (a cache, not committed).

Usage: OPENSTATES_API_KEY=... python -m tracker.openstates
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .quota import OverBudget, Quota

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "raw" / "openstates"
STATE = ROOT / "data" / "state"
PROGRESS = STATE / "openstates_progress.json"
SESSIONS = STATE / "sessions.json"

API = "https://v3.openstates.org"
INCLUDE = ["sponsorships", "abstracts", "actions", "versions", "votes", "sources"]
BACKFILL_FROM = "2025-01-01"
MAX_CALLS = int(os.environ.get("OPENSTATES_MAX_CALLS", "235"))  # stay under 250/day
SPACING = 6.5  # seconds between calls: under 10 a minute

# Full-text queries (Postgres websearch syntax). Broad on purpose: precision comes
# later from tracker.classify. Grouped so each bill is fetched about once.
QUERIES = [
    '"artificial intelligence" or "machine learning" or "neural network" or "large language model" or "foundation model" or "frontier model"',
    'deepfake or "deep fake" or "synthetic media" or "digital replica" or "digitally altered" or "materially deceptive" or "synthetic content"',
    'chatbot or "automated decision" or "algorithmic discrimination" or "algorithmic pricing" or "facial recognition" or "generative"',
]


class Budget(Exception):
    pass


class Client:
    def __init__(self, key: str, max_calls: int = MAX_CALLS):
        self.s = requests.Session()
        self.s.headers["X-API-KEY"] = key
        self.calls, self.last = 0, 0.0
        self.quota = Quota("openstates", run_cap=max_calls)  # 250 a day, shared by every run that day

    def get(self, path: str, params: list[tuple[str, str]]) -> dict:
        wait = SPACING - (time.monotonic() - self.last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            try:
                self.quota.take()
            except OverBudget as e:
                raise Budget(str(e))
            self.last = time.monotonic()
            r = self.s.get(f"{API}{path}", params=params, timeout=60)
            self.calls += 1
            if r.status_code == 429:
                if "day" in r.text.lower():  # the day's limit: nothing more until midnight UTC, in any run
                    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                    self.quota.exhausted(tomorrow)
                    raise Budget("Open States says today's limit is reached")
                time.sleep(60)
                continue
            r.raise_for_status()
            return r.json()
        raise Budget()


def state_code(bill: dict) -> str | None:
    """Two-letter code for the 50 states; None for Congress, DC and territories (out of scope)."""
    m = re.search(r"/state:(\w\w)/", bill.get("jurisdiction", {}).get("id", ""))
    return m.group(1) if m else None


def slug(bill: dict) -> str:
    raw = f"{state_code(bill)}-{bill['session']}-{bill['identifier']}".lower()
    return re.sub(r"[^a-z0-9]+", "-", raw).strip("-")


def in_scope(bill: dict) -> bool:
    """50 states only, and no Montana-style draft requests ("LC 1234"), which duplicate real bills."""
    return bool(state_code(bill)) and not re.match(r"^LC\b", bill.get("identifier", "").upper())


def save_bill(bill: dict) -> bool:
    if not in_scope(bill):
        return False
    RAW.mkdir(parents=True, exist_ok=True)
    (RAW / f"{slug(bill)}.json").write_text(json.dumps(bill, ensure_ascii=False))
    return True


def load_json(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def sync_sessions(c: Client) -> None:
    data = c.get("/jurisdictions", [("classification", "state"), ("include", "legislative_sessions"), ("per_page", "52")])
    out = {}
    for j in data.get("results", []):
        code = re.search(r"state:(\w\w)", j["id"])
        if code:
            out[code.group(1).upper()] = {
                s["identifier"]: {"start": s.get("start_date") or None, "end": s.get("end_date") or None}
                for s in j.get("legislative_sessions", [])
            }
    STATE.mkdir(parents=True, exist_ok=True)
    SESSIONS.write_text(json.dumps(out, indent=1, sort_keys=True))


def run_query(c: Client, q: str, since_field: str, since: str, sort: str, cursor: dict) -> int:
    """Fetch pages starting at cursor["next_page"], saving progress after every page."""
    saved = 0
    while cursor["next_page"] <= cursor.get("max_page", cursor["next_page"]):
        params = [("q", q), (since_field, since), ("sort", sort), ("per_page", "20"), ("page", str(cursor["next_page"]))]
        params += [("include", i) for i in INCLUDE]
        data = c.get("/bills", params)
        for bill in data.get("results", []):
            saved += save_bill(bill)
        cursor["max_page"] = data.get("pagination", {}).get("max_page", cursor["next_page"])
        cursor["next_page"] += 1
    cursor["done"] = True
    return saved


def main() -> None:
    key = os.environ.get("OPENSTATES_API_KEY")
    if not key:
        raise SystemExit("OPENSTATES_API_KEY is not set")
    c = Client(key)
    prog = load_json(PROGRESS, {"backfill": {}, "backfill_done": False, "last_sync": None, "incremental": None})
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    saved = 0
    try:
        if prog.get("sessions_synced") != now[:10]:
            sync_sessions(c)
            prog["sessions_synced"] = now[:10]
        if not prog["backfill_done"]:
            # Stable order (first action date) so paging can resume across days.
            prog.setdefault("backfill_started", now)
            for i, q in enumerate(QUERIES):
                cur = prog["backfill"].setdefault(str(i), {"next_page": 1, "done": False})
                if not cur["done"]:
                    saved += run_query(c, q, "action_since", BACKFILL_FROM, "first_action_asc", cur)
            prog["backfill_done"] = True
            prog["last_sync"] = prog["backfill_started"]
        else:
            inc = prog.get("incremental") or {}
            if not inc or all(cur.get("done") for cur in inc.get("cursors", {}).values()):
                since = (datetime.fromisoformat(prog["last_sync"]) - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S")
                inc = {"since": since, "started": now, "cursors": {}}
                prog["incremental"] = inc
            for i, q in enumerate(QUERIES):
                cur = inc["cursors"].setdefault(str(i), {"next_page": 1, "done": False})
                if not cur["done"]:
                    saved += run_query(c, q, "updated_since", inc["since"], "updated_asc", cur)
            prog["last_sync"] = inc["started"]
    except Budget as e:
        print(f"Open States stopped: {e or 'request budget for this run reached'}. Will resume next run.")
    finally:
        c.quota.save()
        STATE.mkdir(parents=True, exist_ok=True)
        PROGRESS.write_text(json.dumps(prog, indent=1))
    print(f"Open States: {c.calls} requests, {saved} bills saved, backfill done: {prog['backfill_done']}")


if __name__ == "__main__":
    main()
