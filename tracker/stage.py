"""Turn official action histories into one normalized stage.

Rules (scope.md): status comes only from recorded actions; dead only after the
session ends; enacted needs a second-source confirmation; stages never move
backward without a recorded action.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

STAGES = ["introduced", "in_committee", "passed_one_chamber", "passed_both", "vetoed", "enacted", "dead"]
RANK = {s: i for i, s in enumerate(STAGES)}

# A bill that passed both chambers but has no governor action this long after the
# session ends is treated as dead (covers pocket vetoes without guessing early).
AWAITING_GOVERNOR_GRACE = timedelta(days=90)
# If the second source never carries an enacted bill, accept the first source after this.
CONFIRMATION_WAIT = timedelta(days=7)


@dataclass
class StageResult:
    stage: str
    history: list[dict] = field(default_factory=list)  # [{"stage", "date"}], oldest first
    cleared_committee: bool = False
    last_action: dict | None = None
    flags: list[str] = field(default_factory=list)
    superseded: str | None = None  # set when a companion bill carried this bill's text forward instead

    def reach(self, stage: str, on: str) -> None:
        if RANK[stage] > RANK[self.stage] or not self.history:
            self.stage = stage
        if stage not in {h["stage"] for h in self.history}:
            self.history.append({"stage": stage, "date": on})


def _finish(r: StageResult, session_end: date | None, today: date) -> StageResult:
    if session_end and r.stage in ("introduced", "in_committee", "passed_one_chamber") and today > session_end:
        r.reach("dead", session_end.isoformat())
    elif session_end and r.stage == "passed_both" and today > session_end + AWAITING_GOVERNOR_GRACE:
        r.reach("dead", (session_end + AWAITING_GOVERNOR_GRACE).isoformat())
        r.flags.append("no governor action recorded within 90 days of session end")
    return r


def state_stage(actions: list[dict], session_end: date | None, today: date | None = None) -> StageResult:
    """Open States actions: {"date", "description", "classification": [...], "organization": {"classification"}}."""
    today = today or date.today()
    r = StageResult(stage="introduced")
    passed: set[str] = set()
    overrides: set[str] = set()
    for a in sorted(actions, key=lambda a: (a.get("date", ""), a.get("order", 0))):
        on = (a.get("date") or "")[:10]
        kinds = set(a.get("classification") or [])
        chamber = ((a.get("organization") or {}).get("classification") or "").lower()
        if kinds & {"filing", "introduction"}:
            r.reach("introduced", on)
        if "referral-committee" in kinds:
            r.reach("in_committee", on)
        if kinds & {"committee-passage", "committee-passage-favorable"}:
            r.cleared_committee = True
        if "passage" in kinds:
            passed.add(chamber)
            both = "legislature" in passed or {"upper", "lower"} <= passed
            r.reach("passed_both" if both else "passed_one_chamber", on)
            r.cleared_committee = True
        if "executive-veto" in kinds and r.stage != "enacted":
            r.reach("vetoed", on)
        if "veto-override-passage" in kinds:
            overrides.add(chamber)
            if "legislature" in overrides or {"upper", "lower"} <= overrides:
                r.reach("enacted", on)
        if kinds & {"executive-signature", "became-law"}:
            r.reach("enacted", on)
        r.last_action = {"date": on, "text": a.get("description", ""), "chamber": chamber or None}
    return _finish(r, session_end, today)


_FED = [
    (re.compile(r"^Introduced in (House|Senate)", re.I), "introduced"),
    (re.compile(r"^Referred to", re.I), "in_committee"),
    (re.compile(r"Became (Public|Private) Law", re.I), "enacted"),
    (re.compile(r"^Vetoed by President", re.I), "vetoed"),
]
_FED_PASSED = re.compile(r"^Passed/agreed to in (House|Senate)", re.I)
_FED_OVERRIDE = re.compile(r"^Passed (House|Senate) over veto", re.I)
_FED_REPORTED = re.compile(r"^(Reported by|Ordered to be Reported)", re.I)


def federal_stage(actions: list[dict], congress_end: date | None, today: date | None = None) -> StageResult:
    """Congress actions from bill status files: {"actionDate", "text"}."""
    today = today or date.today()
    r = StageResult(stage="introduced")
    passed: set[str] = set()
    overrides: set[str] = set()
    for a in sorted(actions, key=lambda a: a.get("actionDate", "")):
        on = (a.get("actionDate") or "")[:10]
        text = (a.get("text") or "").strip()
        for pattern, stage in _FED:
            if pattern.search(text) and not (stage == "vetoed" and r.stage == "enacted"):
                r.reach(stage, on)
        if _FED_REPORTED.search(text):
            r.cleared_committee = True
        if m := _FED_PASSED.search(text):
            passed.add(m.group(1).lower())
            r.reach("passed_both" if len(passed) == 2 else "passed_one_chamber", on)
            r.cleared_committee = True
        if m := _FED_OVERRIDE.search(text):
            overrides.add(m.group(1).lower())
            if len(overrides) == 2:
                r.reach("enacted", on)
        r.last_action = {"date": on, "text": text, "chamber": None}
    return _finish(r, congress_end, today)


def confirm_enacted(stage: str, confirmed: bool | None, enacted_on: str | None, today: date | None = None) -> tuple[str, list[str]]:
    """Show 'enacted' only after a second source agrees.

    confirmed: True = second source agrees, False = it disagrees, None = it doesn't carry the bill.
    """
    if stage != "enacted":
        return stage, []
    today = today or date.today()
    if confirmed:
        return "enacted", []
    if confirmed is None and enacted_on and today - date.fromisoformat(enacted_on) >= CONFIRMATION_WAIT:
        return "enacted", ["enacted on one source only; second source never carried the bill"]
    return "passed_both", ["enactment pending second-source confirmation"]


def guard_regression(previous: str | None, new: str) -> tuple[str, list[str]]:
    """Never move a stage backward without a recorded action; hold and flag instead."""
    if previous and previous != "dead" and new != "dead" and RANK[new] < RANK[previous]:
        return previous, [f"source moved stage backward ({previous} -> {new}); held"]
    return new, []


# Last actions that say a companion bill went forward in this bill's place. The bill itself did not become
# law, whatever its earlier progress, so it is not counted as enacted or as awaiting the governor.
_TN_COMPANION = re.compile(r"comp(?:anion)?\.? (?:bill )?became pub(?:lic|\.)? ?ch(?:apter|\.)? ?(\d+)", re.I)
_SUBSTITUTED = re.compile(r"^\s*substituted by\s+(.+?)\s*$", re.I)
_TABLED_FOR_COMPANION = re.compile(r"laid on (?:the )?table.{0,60}companion.*?(?:see\s+)?((?:cs/)*[hs]b\s*\d+)?", re.I)


def superseded_note(action: str) -> str | None:
    """A reader-facing note when the action says a companion replaced this bill; otherwise None."""
    a = action or ""
    m = _TN_COMPANION.search(a)
    if m:
        return f"Its companion bill became law (Public Chapter {m.group(1)}); this bill itself did not"
    m = _SUBSTITUTED.search(a)
    if m:
        return f"Replaced by its companion bill, {m.group(1).upper()}"
    m = _TABLED_FOR_COMPANION.search(a)
    if m:
        return "Set aside because its companion bill passed" + (f" ({m.group(1).upper()})" if m.group(1) else "")
    return None


# LegiScan progress events (API manual): 1 Introduced, 2 Engrossed (passed origin chamber),
# 3 Enrolled (passed both), 4 Passed (enacted), 5 Vetoed, 6 Failed, 7 Veto override,
# 8 Chaptered, 9 Referred to committee, 10 Reported favorably, 11 Reported do-not-pass.
_LS_EVENTS = {1: "introduced", 9: "in_committee", 2: "passed_one_chamber", 3: "passed_both", 5: "vetoed", 4: "enacted", 8: "enacted", 7: "enacted"}
_LS_CHAMBER = {"S": "upper", "H": "lower", "A": "lower"}


def legiscan_stage(bill: dict, today: date | None = None) -> StageResult:
    today = today or date.today()
    r = StageResult(stage="introduced")
    for p in sorted(bill.get("progress") or [], key=lambda p: p.get("date") or ""):
        ev, on = int(p.get("event") or 0), (p.get("date") or "")[:10]
        if ev == 10:
            r.cleared_committee = True
        if ev in (2, 3):
            r.cleared_committee = True
        if ev == 5 and r.stage == "enacted":
            continue
        if ev in _LS_EVENTS:
            r.reach(_LS_EVENTS[ev], on)
        if ev == 6:
            r.flags.append(f"failed a recorded step on {on}")
    hist = sorted(bill.get("history") or [], key=lambda h: h.get("date") or "")
    if hist:
        last = hist[-1]
        r.last_action = {"date": last.get("date"), "text": last.get("action", ""), "chamber": _LS_CHAMBER.get(last.get("chamber"))}
        if not r.history:
            r.history.append({"stage": "introduced", "date": hist[0].get("date")})
    note = superseded_note((r.last_action or {}).get("text", ""))
    if note:
        r.superseded = note
        r.stage = "dead"
        r.history = [h for h in r.history if h["stage"] not in ("enacted", "dead")]
        r.history.append({"stage": "dead", "date": (r.last_action or {}).get("date")})
        r.flags.insert(0, note)
        return r
    session = bill.get("session") or {}
    if int(session.get("sine_die") or 0) == 1:
        ended = (r.last_action or {}).get("date") or f"{session.get('year_end', today.year)}-12-31"
        if r.stage in ("introduced", "in_committee", "passed_one_chamber"):
            r.reach("dead", ended)
        elif r.stage == "passed_both" and today > date.fromisoformat(ended) + AWAITING_GOVERNOR_GRACE:
            r.reach("dead", ended)
            r.flags.append("no governor action recorded within 90 days of the last action")
    return r
