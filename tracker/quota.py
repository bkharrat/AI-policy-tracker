"""One shared budget per API, so no run, and no string of reruns, can spend more than an API allows.

Each API has a ledger in data/state/usage/<api>.json that is committed with the data, so its count
carries across runs and across the separate workflows. Before every request a client asks its ledger
(Quota.take); when the answer is no, the client stops cleanly and the next run carries on from where
it stopped. The ledger counts every attempt, retries included, because the providers count them too.

The limits, as the providers state them (checked December 2026):
  legiscan         10,000 queries a month for this key. LegiScan's own quota error on Dec. 9, 2026 read
                   "exceeded maximum query count for December 2026 (10,241 of 10,000)".
  openstates       250 requests a day and 10 a minute on the free tier.
  congress         5,000 requests an hour (api.congress.gov).
  govinfo          36,000 requests an hour (api.govinfo.gov).
  lda              120 requests a minute (lda.gov). tracker/lobbying.py paces itself to 80; no daily cap.
  federalregister  No published limit; capped per run as a courtesy.
  gdelt            No published quota; GDELT asks for no more than one request every 5 seconds, which
                   tracker/news.py keeps to. Capped per run.
  bingnews         Bing News search results as RSS; no key and no published quota. tracker/news.py
                   waits 3 seconds between searches. Capped per run.
  newspages        Not an API: news article pages, opened once each to check which bills they name.
                   Capped per run.

How a run's allowance is worked out:
  month  What is left of the month (less a reserve) minus a floor held back for every night still to
         come, or an even share of what is left, whichever is larger. A burst of reruns early in the
         month therefore cannot leave later nights with nothing, but a one-off catch-up (say, after the
         raw cache is lost) can still spend what the rest of the month will not need.
  day    What is left of today's limit (less a reserve), shared by every run that day.
  hour   What is left of the limit (less a reserve) after the runs of the last hour.
  Every API also has a ceiling per run, so a bug cannot spend a whole month in one go.

Usage report: python -m tracker.quota (also written to the GitHub job summary).
"""
from __future__ import annotations

import atexit
import json
import math
import os
import re
import threading
from calendar import monthrange
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .files import write_atomic

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "data" / "state" / "usage"

LIMITS = {
    "legiscan": {"period": "month", "limit": 10_000, "reserve": 1_000, "night": 150, "run": 4_000,
                 "says": "10,000 a month"},
    "openstates": {"period": "day", "limit": 250, "reserve": 15, "run": 235, "says": "250 a day"},
    "congress": {"period": "hour", "limit": 5_000, "reserve": 1_000, "run": 3_000, "says": "5,000 an hour"},
    "govinfo": {"period": "hour", "limit": 36_000, "reserve": 6_000, "run": 2_000, "says": "36,000 an hour"},
    "lda": {"period": "minute", "limit": 120, "run": 10_000, "says": "120 a minute (paced by the client)"},
    "federalregister": {"period": None, "limit": None, "run": 1_000, "says": "no published limit"},
    "gdelt": {"period": None, "limit": None, "run": 200, "says": "one request every 5 seconds (paced by the client)"},
    "bingnews": {"period": None, "limit": None, "run": 300, "says": "no published limit (paced by the client)"},
    "newspages": {"period": None, "limit": None, "run": 600, "says": "article pages opened to check bill numbers; one site at a time"},
}
KEEP_DAYS, KEEP_MONTHS, KEEP_RUNS = 45, 13, 120


class OverBudget(Exception):
    pass


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class Quota:
    """The ledger for one API during one run. Call take() before each request."""

    def __init__(self, api: str, run_cap: int | None = None, now: datetime | None = None):
        self.api, self.cfg = api, LIMITS[api]
        self.now = now or datetime.now(timezone.utc)
        self.path = DIR / f"{api}.json"
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.spent, self.lock, self.reason = 0, threading.Lock(), ""
        self.marked: dict = {}
        self.allowed = self._allowance(run_cap)
        atexit.register(self.save)

    # ---- the allowance for this run ----
    def _allowance(self, run_cap: int | None) -> int:
        cfg, d, now = self.cfg, self.data, self.now
        cap = cfg["run"] if run_cap is None else run_cap
        until = d.get("exhausted_until")
        if until and now < _parse(until):
            self.reason = f"the provider reported the limit reached; resumes {until[:10]}"
            return 0
        period = cfg["period"]
        today, month = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
        used_today = d.get("days", {}).get(today, 0)
        if period == "month":
            usable = cfg["limit"] - cfg["reserve"]
            used_month = d.get("months", {}).get(month, 0)
            left = usable - used_month
            days_left = monthrange(now.year, now.month)[1] - now.day + 1
            burst = left - cfg["night"] * (days_left - 1)
            even = math.ceil((left + used_today) / days_left) - used_today
            room = min(left, max(burst, even))
            self.reason = f"{used_month:,} of {cfg['limit']:,} used this month"
        elif period == "day":
            room = cfg["limit"] - cfg["reserve"] - used_today
            self.reason = f"{used_today:,} of {cfg['limit']:,} used today"
        elif period == "hour":
            hour_ago = now - timedelta(hours=1)
            recent = sum(r["calls"] for r in d.get("runs", []) if _parse(r["at"]) > hour_ago)
            room = cfg["limit"] - cfg["reserve"] - recent
            self.reason = f"{recent:,} of {cfg['limit']:,} used in the last hour"
        else:
            room = cap
        return max(0, min(cap, room))

    def take(self, n: int = 1) -> None:
        """Count n requests, or raise OverBudget if this run's allowance is used up."""
        with self.lock:
            if self.spent + n > self.allowed:
                raise OverBudget(f"{self.api}: this run's allowance of {self.allowed:,} requests is used up ({self.reason})")
            self.spent += n

    @property
    def left(self) -> int:
        return self.allowed - self.spent

    # ---- what the provider says ----
    def exhausted(self, until: datetime, used: int | None = None) -> None:
        """The provider refused for quota: no more requests until `until`. `used` is its own count, if it gave one."""
        self.marked = {"exhausted_until": _iso(until), "used": used}
        self.allowed = self.spent

    def legiscan_refusal(self, message: str) -> None:
        """LegiScan's quota error, e.g. "...for December 2026 (10,241 of 10,000); limit resets January 1st"."""
        m = re.search(r"\(([\d,]+) of ([\d,]+)\)", message)
        used = int(m.group(1).replace(",", "")) if m else None
        first_next = (self.now.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        self.exhausted(first_next, used)

    # ---- the ledger ----
    def save(self) -> None:
        """Write the ledger. Safe to call more than once: counts are rebuilt from the values read at start."""
        if not self.spent and not self.marked:
            return
        d = json.loads(json.dumps(self.data))  # the values as read, so a second save does not double count
        today, month = self.now.strftime("%Y-%m-%d"), self.now.strftime("%Y-%m")
        d["api"], d["limit"] = self.api, self.cfg["says"]
        days, months = d.setdefault("days", {}), d.setdefault("months", {})
        days[today] = days.get(today, 0) + self.spent
        months[month] = months.get(month, 0) + self.spent
        if self.marked.get("used"):
            months[month] = max(months[month], self.marked["used"])
        if self.marked.get("exhausted_until"):
            d["exhausted_until"] = self.marked["exhausted_until"]
        if self.spent:
            d.setdefault("runs", []).append({"at": _iso(self.now), "calls": self.spent,
                                             "job": os.environ.get("GITHUB_WORKFLOW", "local")})
        d["days"] = dict(sorted(days.items())[-KEEP_DAYS:])
        d["months"] = dict(sorted(months.items())[-KEEP_MONTHS:])
        d["runs"] = d.get("runs", [])[-KEEP_RUNS:]
        write_atomic(self.path, json.dumps(d, indent=1, sort_keys=True) + "\n")


def report(now: datetime | None = None) -> str:
    """A table of every API: its limit, what has been used, and what a run could spend now."""
    now = now or datetime.now(timezone.utc)
    rows = ["| API | Limit | Used today | Used this month | A run could spend now |", "|---|---|---:|---:|---:|"]
    for api, cfg in LIMITS.items():
        q = Quota(api, now=now)
        atexit.unregister(q.save)
        d = q.data
        note = f" ({q.reason})" if q.allowed == 0 and q.reason else ""
        rows.append(f"| {api} | {cfg['says']} | {d.get('days', {}).get(now.strftime('%Y-%m-%d'), 0):,} | "
                    f"{d.get('months', {}).get(now.strftime('%Y-%m'), 0):,} | {q.allowed:,}{note} |")
    return "\n".join(rows)


if __name__ == "__main__":
    out = report()
    print(out)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write("### API budgets\n\n" + out + "\n")
