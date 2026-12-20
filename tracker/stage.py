"""Turn official action histories into one normalized stage.

Rules (scope.md): status comes only from recorded actions; dead only after the
session ends or a recorded final defeat; stages never move backward without a
recorded action.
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
    # The Senate's wording is "Read twice and referred to the Committee on ..."; a committee can also
    # report a measure it wrote itself ("Committee on Intelligence. Original measure reported to Senate").
    (re.compile(r"^Referred to|^Sequentially referred to|\bread twice and referred to\b|\boriginal measure reported\b|^Reported by|^Ordered to be Reported", re.I), "in_committee"),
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
        return "enacted", []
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
    # Some states' records carry no "referred" progress event (Ohio); the action text still says so.
    if r.stage == "introduced" and any(_REFERRED.search(h.get("action") or "") for h in hist):
        when = next(h.get("date") for h in hist if _REFERRED.search(h.get("action") or ""))
        r.reach("in_committee", (when or "")[:10])
    # The enacted date is the signature date when the record has one; the progress date can be the later
    # day a chapter number was assigned or a journal recorded it.
    signed = [h.get("date") for h in hist if _SIGNED.search(h.get("action") or "") and h.get("date")]
    # A line-item veto of a spending bill leaves the rest of it law.
    partial = [h.get("date") for h in hist if _PARTIAL_VETO.search(h.get("action") or "") and h.get("date")]
    if partial and r.stage in ("passed_both", "vetoed"):
        r.stage = "enacted"
        r.history = [h for h in r.history if h["stage"] not in ("vetoed", "enacted")] + [{"stage": "enacted", "date": max(partial)[:10]}]
        r.flags.append("the governor vetoed part of this bill; the rest became law")
    # A veto overridden later (Maryland overrides at its next session) shows only in the action text.
    if r.stage == "vetoed":
        veto_on = next((h["date"] for h in r.history if h["stage"] == "vetoed"), "") or ""
        after = [h for h in hist if (h.get("date") or "") >= veto_on]
        later = [h for h in after if _OVERRIDE_LAW.search(h.get("action") or "")]
        votes = [h for h in after if _OVERRIDE_VOTE.search(h.get("action") or "") and not _OVERRIDE_FAILED.search(h.get("action") or "")]
        if not later and len({h.get("chamber") for h in votes if h.get("chamber")}) >= 2:
            later = votes  # each chamber recorded its override
        if later:
            r.stage = "enacted"
            r.history.append({"stage": "enacted", "date": (later[-1].get("date") or "")[:10]})
            r.flags.append("became law when the legislature overrode the governor's veto")
    for h in r.history:
        if h["stage"] == "enacted" and signed and not partial:
            h["date"] = min(signed)[:10]
    if bill.get("state") == "NY":
        _ny_passed_both_on_floor_vote(r, hist)
    # A stage is never dated before the stage it follows (sources sometimes date an enrollment early).
    floor = ""
    for h in r.history:
        if h.get("date") and h["date"] < floor:
            h["date"] = floor
        floor = max(floor, h.get("date") or "")
    note = superseded_note((r.last_action or {}).get("text", ""))
    if note:
        r.superseded = note
        r.stage = "dead"
        r.history = [h for h in r.history if h["stage"] not in ("enacted", "dead")]
        r.history.append({"stage": "dead", "date": (r.last_action or {}).get("date")})
        r.flags.insert(0, note)
        return r
    session = bill.get("session") or {}
    last_date = (r.last_action or {}).get("date") or f"{session.get('year_end', today.year)}-12-31"
    open_stage = r.stage in ("introduced", "in_committee", "passed_one_chamber")
    if open_stage and _DEFEATED.search((r.last_action or {}).get("text", "")):
        r.reach("dead", last_date)  # a recorded final defeat, whatever the session's status
    elif session_over(session, bill.get("state"), today):
        if open_stage:
            r.reach("dead", last_date)
        elif r.stage == "passed_both" and today > date.fromisoformat(last_date) + AWAITING_GOVERNOR_GRACE:
            r.reach("dead", last_date)
            r.flags.append("no governor action recorded within 90 days of the last action")
    return r


_NY_PASSED = re.compile(r"^\s*passed (senate|assembly)\b", re.I)


def _ny_passed_both_on_floor_vote(r: StageResult, hist: list[dict]) -> None:
    """New York's record marks a bill enrolled on the day it is delivered to the governor, which can be months
    after both chambers passed it (the governor calls bills in when ready to act). Date "passed both" from the
    floor votes instead: the later of each chamber's last passage on or before that day. A bill recalled and
    passed again counts from its final passage. Without a passage recorded in both chambers, nothing changes."""
    step = next((h for h in r.history if h["stage"] == "passed_both"), None)
    if not step or not step.get("date"):
        return
    last: dict[str, str] = {}
    for h in hist:
        on = (h.get("date") or "")[:10]
        m = _NY_PASSED.search(h.get("action") or "")
        if m and on and on <= step["date"]:
            last[m.group(1).lower()] = on
    if len(last) == 2:
        step["date"] = max(last.values())


_REFERRED = re.compile(r"\b(re-?)?referred to\b|\bassigned to\b.{0,60}\bcommittee\b", re.I)
_SIGNED = re.compile(r"signed by (the )?gov|approved by (the )?gov|governor (signed|approved)|^\s*signed chap", re.I)
_PARTIAL_VETO = re.compile(r"vetoed in part|line[- ]item veto|partial(ly)? veto|approved in part|signed in part|item[- ]veto", re.I)
_OVERRIDE_LAW = re.compile(r"veto overridden.{0,40}(chapter|became law|public act)|(gubernatorial )?veto override\W+chapter \d+|"
                           r"became law notwithstanding|passed notwithstanding the (governor'?s )?veto.{0,40}(chapter|public act)|"
                           r"chapter \d+.{0,30}veto overrid", re.I)
_OVERRIDE_VOTE = re.compile(r"veto overrid|overr[io]de.{0,30}veto|notwithstanding.{0,40}(veto|objections)", re.I)
_OVERRIDE_FAILED = re.compile(r"fail|sustain|lost|not overrid|refus|motion to|postpone|laid on|tabled", re.I)
# Final actions that end a bill before its session does.
_DEFEATED = re.compile(
    r"joint rule 56|^\s*died\b|indefinitely postponed|postponed? indefinitely|failed to pass|failed passage|"
    r"^\s*left in (committee|\w+ committee|[a-z ,&]+)$|stricken from (the )?(calendar|docket)|withdrawn by (the )?(sponsor|author|patron)",
    re.I)
# Legislatures that sit all year: their bills stay alive until the term ends, even after the main session's
# adjournment, and their terms end on fixed dates. (years after the session's last year, month, day)
YEAR_ROUND_END = {"CA": (0, 11, 30), "PA": (0, 11, 30), "NY": (0, 12, 31), "OH": (0, 12, 31), "MI": (0, 12, 31),
                  "IL": (1, 1, 13), "MA": (1, 1, 5), "WI": (1, 1, 4), "NJ": (1, 1, 12), "DE": (0, 11, 30)}


def session_over(session: dict, state: str | None, today: date) -> bool:
    """Whether bills still pending in this session are dead. For year-round legislatures that is the fixed
    end of the term; elsewhere it is the source's sine die flag, or February after the session's last year."""
    year_end = int(session.get("year_end") or 0)
    special = int(session.get("special") or 0) or "special" in (session.get("session_name") or "").lower()
    if state in YEAR_ROUND_END and not special and year_end:
        plus, month, day = YEAR_ROUND_END[state]
        return today > date(year_end + plus, month, day)
    if int(session.get("sine_die") or 0) == 1:
        return True
    return bool(year_end) and today > date(year_end + 1, 2, 1)
