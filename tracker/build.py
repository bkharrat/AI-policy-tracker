"""Turn candidate state bills (LegiScan) into published records (schema/bill.schema.json).

Writes:
  data/bills/<id>.json        every Tier 1 and Tier 2 bill
  data/candidates.json        every candidate, with its tier and the reason
  data/index.json             compact list of published bills, for the site
  data/summary.json           counts, for the home page and monitoring
  data/state/recall_gaps.json AI bills Open States found that the LegiScan pass missed

Usage: python -m tracker.build
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path

from jsonschema import Draft202012Validator

from . import topics as topic_rules
from .classify import classify
from .classify import rules_version
from .stage import RANK, confirm_enacted, guard_regression, legiscan_stage, superseded_note

ROOT = Path(__file__).resolve().parent.parent
LS_BILLS = ROOT / "raw" / "legiscan" / "bills"
OS_BILLS = ROOT / "raw" / "openstates"
TEXT = ROOT / "raw" / "text"
DATA = ROOT / "data"
BILLS = DATA / "bills"
STATE = DATA / "state"
SCHEMA = Draft202012Validator(json.loads((ROOT / "schema" / "bill.schema.json").read_text()))
VOLUME_GUARD = int(os.environ.get("VOLUME_GUARD", "75"))
WINDOW_START = "2025-01-01"  # the site covers bills introduced or acted on since this date
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# LegiScan bill types that are ceremonial or simple resolutions (scope.md).
EXCLUDED_TYPES = {"R", "M", "C", "JM", "CM", "P", "A", "RM", "PET"}
PARTY = {"D": "D", "R": "R", "I": "I", "G": "Green", "L": "Libertarian", "N": "Nonpartisan"}
CHAMBER = {"S": "upper", "H": "lower", "A": "lower"}
WEIGHT = {"introduced": 0.1, "in_committee": 0.2, "passed_one_chamber": 0.6, "passed_both": 0.8, "vetoed": 0.5, "enacted": 1.0, "dead": 0.0}
STATE_NAMES = dict(
    AL="Alabama", AK="Alaska", AZ="Arizona", AR="Arkansas", CA="California", CO="Colorado", CT="Connecticut", DE="Delaware",
    FL="Florida", GA="Georgia", HI="Hawaii", ID="Idaho", IL="Illinois", IN="Indiana", IA="Iowa", KS="Kansas", KY="Kentucky",
    LA="Louisiana", ME="Maine", MD="Maryland", MA="Massachusetts", MI="Michigan", MN="Minnesota", MS="Mississippi",
    MO="Missouri", MT="Montana", NE="Nebraska", NV="Nevada", NH="New Hampshire", NJ="New Jersey", NM="New Mexico",
    NY="New York", NC="North Carolina", ND="North Dakota", OH="Ohio", OK="Oklahoma", OR="Oregon", PA="Pennsylvania",
    RI="Rhode Island", SC="South Carolina", SD="South Dakota", TN="Tennessee", TX="Texas", UT="Utah", VT="Vermont",
    VA="Virginia", WA="Washington", WV="West Virginia", WI="Wisconsin", WY="Wyoming",
)


def _load(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def norm_number(n: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (n or "").upper())


def match_key(n: str) -> str:
    """One key for a bill number however a source writes it: "S 933" and "S00933", "SB 2499" and "S2499",
    "HJ 32" and "HJR32" all match, while a bill, a study bill and a resolution of the same number do not."""
    m = re.match(r"([A-Z]+)0*(\d+)", norm_number(n))
    if not m:
        return norm_number(n)
    letters, c = m.group(1), m.group(1)[0]
    if "J" in letters:
        kind = "J" + ("M" if letters.endswith("M") else "")
    elif letters[1:] in ("CR", "C"):
        kind = "C"
    elif letters[1:] in ("R", "RES"):
        kind = "R"
    else:
        kind = letters[1:].replace("B", "").replace("F", "")
    return f"{c}{kind}{m.group(2)}"


_ORDINALS = {"first": 1, "1st": 1, "i": 1, "second": 2, "2nd": 2, "ii": 2, "third": 3, "3rd": 3, "iii": 3,
             "fourth": 4, "4th": 4, "iv": 4, "fifth": 5, "5th": 5, "v": 5, "sixth": 6, "6th": 6, "vi": 6}


def session_tag(session: dict) -> str:
    """'2025' for a regular session; '2025s1' for the first special session of 2025, so a special-session
    bill never shares an id with the regular-session bill of the same number (CO SB25-004 vs SB25B-004)."""
    year = str(session.get("year_start", ""))
    if not int(session.get("special") or 0) and "special" not in (session.get("session_name") or "").lower():
        return year
    words = re.findall(r"[a-z0-9]+", (session.get("session_name") or "").lower())
    n = next((_ORDINALS[w] for w in words if w in _ORDINALS), None)
    return f"{year}s{n or session.get('session_id', 'x')}"


def record_id(bill: dict) -> str:
    number = re.sub(r"([A-Za-z])(\d)", r"\1-\2", bill["bill_number"])
    tag = session_tag(bill.get("session") or {})
    return re.sub(r"[^a-z0-9]+", "-", f"{bill['state']}-{tag}-{number}".lower()).strip("-")


def _bipartisan(sponsors: list[dict]) -> float | None:
    parties = [s["party"] for s in sponsors if s.get("party") in ("D", "R")]
    if len(parties) < 2:
        return None
    d, r = parties.count("D"), parties.count("R")
    return round(min(d, r) / (d + r), 3)


DISAGREEMENTS: list[dict] = []
# Official action wording that records a bill becoming law.
LAW_ACTION = re.compile(
    r"signed|chapter(ed)?\b|approved by (the )?gov|became (a )?law|public (act|law|chapter)|\bact (no|number)|acts of assembly|"
    r"effective date|without (the )?(governor'?s )?signature|veto overridden|\bassigned (act|chapter)", re.I)


def openstates_index() -> dict[tuple[str, str], list[dict]]:
    idx: dict[tuple[str, str], list[dict]] = {}
    for p in OS_BILLS.glob("*.json"):
        b = json.loads(p.read_text())
        m = re.search(r"/state:(\w\w)/", b["jurisdiction"]["id"])
        if m:
            idx.setdefault((m.group(1).upper(), match_key(b["identifier"])), []).append(b)
    return idx


def os_confirmation(bill: dict, os_idx: dict, enacted_on: str | None) -> bool | None:
    """True if Open States also shows a signature or became-law action; False if it has a record
    updated after the enactment date without one; None if it doesn't carry the bill."""
    year = int((bill.get("session") or {}).get("year_start") or 0)
    for ob in os_idx.get((bill["state"], match_key(bill["bill_number"])), []):
        first = int((ob.get("first_action_date") or "0")[:4] or 0)
        if not (year - 1 <= first <= year + 1):
            continue
        kinds = {k for a in ob.get("actions") or [] for k in a.get("classification") or []}
        if kinds & {"executive-signature", "became-law", "veto-override-passage"}:
            return True
        if enacted_on and (ob.get("latest_action_date") or "")[:10] >= enacted_on:
            return False
    return None


def apply_stage_override(record: dict, o: dict) -> None:
    """Set a status a reviewer read on the legislature's own site, for actions the feed never recorded
    (Maryland's veto override at a later special session, a signature date the feed lacks)."""
    record["stage"] = o["stage"]
    record["stage_history"] = [h for h in record["stage_history"] if h["stage"] != o["stage"]] + [{"stage": o["stage"], "date": o["stage_date"]}]
    if o["stage"] == "enacted":
        record["dates"]["enacted"] = o["stage_date"]
    if o.get("last_action"):
        record["last_action"] = {"text": o["last_action"], "chamber": None}
        record["dates"]["last_action"] = max(record["dates"]["last_action"] or "", o["stage_date"])
    record["flags"] = [f for f in record["flags"] if "pending" not in f] + [f"status checked against the official record: {o.get('note', '')}".rstrip(": ")]


def fold_companions(loaded: dict, skip: set, aliases: dict) -> None:
    """A bill replaced by its companion (New York "substituted by", Tennessee "Comp. became Pub. Ch.", Florida
    "laid on table, companion passed") is the same measure under another number. When the companion is
    tracked too, the replaced bill is folded into it, so a law is counted once."""
    def key(bill):
        return (bill["state"], (bill.get("session") or {}).get("session_id"))

    by_number, by_title = {}, {}
    for bid, (bill, rid) in loaded.items():
        if bid not in skip:
            by_number[key(bill) + (match_key(bill["bill_number"]),)] = bid
            by_title.setdefault(key(bill) + ((bill.get("title") or "").strip().lower(),), []).append(bid)
    for bid, (bill, rid) in loaded.items():
        if bid in skip:
            continue
        hist = sorted(bill.get("history") or [], key=lambda h: h.get("date") or "")
        action = hist[-1].get("action", "") if hist else ""
        if not superseded_note(action):
            continue
        target = None
        for sa in bill.get("sasts") or []:  # LegiScan's "same as" links
            if str(sa.get("sast_bill_id")) in loaded and str(sa.get("sast_bill_id")) not in skip:
                target = str(sa["sast_bill_id"])
                break
        if not target:  # the companion's number, when the action names it ("Substituted by S 6453", "see CS/HB 1161")
            for m in COMPANION_NUMBER.finditer(action):
                target = by_number.get(key(bill) + (match_key(m.group(1) + m.group(2)),))
                if target:
                    break
        chapter = re.search(r"pub(?:lic|\.)? ?ch(?:apter|\.)? ?(\d+)", action, re.I)
        if not target and chapter:  # Tennessee: the bill whose own record carries that public chapter number
            want = re.compile(rf"pub(?:lic|\.)? ?ch(?:apter|\.)? ?{chapter.group(1)}\b", re.I)
            hits = [b for b, (o, _) in loaded.items() if b != bid and b not in skip and key(o) == key(bill)
                    and not superseded_note(_last_action(o)) and any(want.search(h.get("action") or "") for h in o.get("history") or [])]
            target = hits[0] if len(hits) == 1 else None
        if not target:  # otherwise the one tracked bill of the other chamber, same session, with the same title
            same = [b for b in by_title.get(key(bill) + ((bill.get("title") or "").strip().lower(),), [])
                    if b != bid and loaded[b][0]["bill_number"][:1] != bill["bill_number"][:1]]
            target = same[0] if len(same) == 1 else None
        if target and target != bid and loaded[target][1] != rid and not superseded_note(_last_action(loaded[target][0])):
            aliases[rid] = loaded[target][1]
            skip.add(bid)


def _last_action(bill: dict) -> str:
    hist = sorted(bill.get("history") or [], key=lambda h: h.get("date") or "")
    return hist[-1].get("action", "") if hist else ""


COMPANION_NUMBER = re.compile(r"\b([HSA][BRFJ]?)\.?\s*0*(\d{1,5})[A-Z]?\b")


def build_record(bill: dict, text: str | None, previous: dict | None, os_idx: dict, today: date) -> tuple[dict, int | str, str]:
    desc = bill.get("description") or ""
    summary = desc if desc and desc.strip().rstrip(".") != (bill.get("title") or "").strip().rstrip(".") else None
    bill_type = "resolution" if (bill.get("bill_type") or "").upper() in EXCLUDED_TYPES else None
    decision = classify(bill.get("title"), summary or desc, text, bill_type)

    st = legiscan_stage(bill, today)
    enacted_on = next((h["date"] for h in st.history if h["stage"] == "enacted"), None)
    # Status follows the official action record. The second source is compared, and a disagreement about
    # an enactment is logged for review (data/state/enactment_disagreements.json) instead of holding the
    # bill back: an audit found every such hold was the second source missing a signature, not an error.
    stage, flags = st.stage, list(st.flags)
    if not st.superseded:  # a companion going forward instead is a recorded action, so the guard does not apply
        stage, more = guard_regression((previous or {}).get("stage"), stage)
        flags += more
    if stage == "enacted" and os_confirmation(bill, os_idx, enacted_on) is False:
        DISAGREEMENTS.append({"id": record_id(bill), "enacted_on": enacted_on, "last_action": (st.last_action or {}).get("text", "")[:120]})

    def role(s: dict) -> str:
        t = int(s.get("sponsor_type_id") or 0)
        return "primary" if t == 1 or (t == 0 and int(s.get("sponsor_order") or 0) == 1) else "cosponsor"

    sponsors = [
        {"name": s.get("name") or "", "party": PARTY.get(s.get("party"), s.get("party") or None), "role": role(s), "district": s.get("district") or None}
        for s in bill.get("sponsors") or []
        if not int(s.get("committee_sponsor") or 0)
    ]
    votes = [
        {
            "date": (v.get("date") or "")[:10], "chamber": CHAMBER[v["chamber"]], "motion": v.get("desc") or "",
            "yes": int(v.get("yea") or 0), "no": int(v.get("nay") or 0),
            "result": "pass" if int(v.get("passed") or 0) else "fail", "url": v.get("state_link") or v.get("url"),
        }
        for v in bill.get("votes") or []
        if v.get("chamber") in CHAMBER and v.get("date")
    ]
    hist = sorted(bill.get("history") or [], key=lambda h: h.get("date") or "")
    last = ((st.last_action or {}).get("date") or bill.get("status_date") or today.isoformat())[:10]
    days = (today - date.fromisoformat(last)).days
    texts = sorted(bill.get("texts") or [], key=lambda t: t.get("date") or "")
    session = bill.get("session") or {}

    record = {
        "id": record_id(bill),
        "jurisdiction": {"code": bill["state"], "name": STATE_NAMES.get(bill["state"], bill["state"]), "level": "state"},
        "session": session.get("session_name") or str(session.get("year_start", "")),
        "identifier": bill["bill_number"],
        "title": bill.get("title") or desc,
        "summary": {"text": summary, "source": "state_digest" if summary else "title_only", "url": None},
        "tier": decision.tier if decision.tier in (1, 2) else 0,
        "inclusion_reason": decision.reason,
        "topics": topic_rules.assign(bill.get("title") or "", summary, text, decision.tier),
        "topics_overridden": False,
        "stage": stage,
        "cleared_committee": st.cleared_committee,
        "stage_history": st.history,
        "dates": {
            "introduced": (hist[0]["date"] if hist else last)[:10],
            "last_action": last,
            "enacted": enacted_on if stage == "enacted" else None,
            "effective": None,
            "session_ends": None,
        },
        "last_action": {"text": (st.last_action or {}).get("text", ""), "chamber": (st.last_action or {}).get("chamber")},
        "sponsors": sponsors,
        "votes": votes,
        "signals": {
            "days_since_action": max(days, 0),
            "bipartisan_share": _bipartisan(sponsors),
            "lobbying_filings": 0,
            "momentum": round(WEIGHT.get(stage, 0) * (0.5 + 0.5 * max(0.0, 1 - days / 180)), 3),
        },
        "lobbying": [],
        "similar_bills": [],
        "headlines": [],
        "text_url": (texts[-1].get("state_link") or texts[-1].get("url")) if texts else None,
        "has_text": bool(text),
        "flags": flags,
        "sources": [{"name": "LegiScan (CC BY 4.0)", "url": bill.get("url") or "https://legiscan.com", "retrieved_at": NOW}],
        "updated_at": NOW,
    }
    return record, decision.tier, decision.reason


def snippet(text: str | None, width: int = 220, most: int = 3) -> str:
    """Up to three passages where AI or deepfake terms appear, for review and labeling.
    Passages are joined with ' ... ', and the count of mentions is noted at the end."""
    if not text:
        return ""
    from .terms import clean, load_terms

    terms = load_terms()
    t = clean(text, terms)
    hits = sorted([m.start() for m in terms.core.finditer(t)] + [m.start() for m in terms.strong.finditer(t)])
    if not hits:
        return ""
    parts, last_end = [], -1
    for h in hits:
        lo = max(0, h - width)
        if lo <= last_end:
            continue
        hi = min(len(t), h + width)
        parts.append(re.sub(r"\s+", " ", t[lo:hi]).strip())
        last_end = hi
        if len(parts) == most:
            break
    return " ... ".join(parts) + f" [{len(hits)} AI-related mentions in {len(t):,} characters]"


def main() -> None:
    today = date.today()
    overrides = _load(DATA / "overrides.json", {})
    ls_state = _load(STATE / "legiscan.json", {})
    os_idx = openstates_index()
    BILLS.mkdir(parents=True, exist_ok=True)
    previous_published = {p.stem: _load(p, None) for p in BILLS.glob("*.json") if not p.stem.startswith("us-")}
    backfill = len(previous_published) < 100

    # Fail safe: if the raw cache was lost, publish nothing new and keep last night's records.
    wanted = list(ls_state.get("candidates", {}))
    present = sum((LS_BILLS / f"{b}.json").exists() for b in wanted)
    if wanted and present < 0.95 * len(wanted):
        print(f"Raw cache incomplete ({present}/{len(wanted)} candidate bills present); keeping existing records.")
        return

    # Load every candidate once, then settle which record stands for each bill. LegiScan lists a bill that
    # carries over into the next year's session under both sessions (Virginia, Oklahoma, Hawaii): same
    # state, number and introduction date. One record is kept, the copy with the latest action (the earlier
    # session's copy when nothing happened since), and the other id becomes an alias of it.
    loaded = {}
    for bid in wanted:
        path = LS_BILLS / f"{bid}.json"
        if path.exists():
            bill = json.loads(path.read_text())
            loaded[bid] = (bill, record_id(bill))
    groups: dict[tuple, list[str]] = {}
    for bid, (bill, rid) in loaded.items():
        hist = sorted(h.get("date") or "" for h in bill.get("history") or [])
        if hist:
            groups.setdefault((bill["state"], norm_number(bill["bill_number"]), hist[0][:10]), []).append(bid)
    aliases, skip = {}, set()
    for bids in groups.values():
        if len({loaded[b][1] for b in bids}) < 2:
            continue
        def rank(b):
            bill = loaded[b][0]
            last = max((h.get("date") or "" for h in bill.get("history") or []), default="")
            return (last, -int((bill.get("session") or {}).get("year_start") or 0))
        keep = max(bids, key=rank)
        for b in bids:
            if b != keep:
                aliases[loaded[b][1]] = loaded[keep][1]
                skip.add(b)
    fold_companions(loaded, skip, aliases)
    for old_id in list(aliases):  # an alias of an alias points at the final record
        seen = {old_id}
        while aliases[old_id] in aliases and aliases[old_id] not in seen:
            seen.add(aliases[old_id])
            aliases[old_id] = aliases[aliases[old_id]]
    also = {}  # kept id -> ids folded into it, so an override or review made under either id still applies
    for old_id, kept in aliases.items():
        also.setdefault(kept, []).append(old_id)
    (DATA / "aliases.json").write_text(json.dumps(dict(sorted(aliases.items())), indent=0))

    # Reviewed laws the searches miss (checks/watchlist.json): their reviewed tier applies like an override.
    watch_path = ROOT / "checks" / "watchlist.json"
    watched = {}
    for w in (json.loads(watch_path.read_text()) if watch_path.exists() else []):
        m = re.match(r"([A-Z]+)0*(\d+)", re.sub(r"[^A-Z0-9]", "", w["bill"].upper()))
        if m and w.get("tier") in (0, 1, 2):
            watched[(w["state"], m.group(1)[0], m.group(2), int(w["year"]))] = {"tier": w["tier"], "note": w.get("note")}

    def _watch_key(bill: dict) -> tuple:
        m = re.match(r"([A-Z]+)0*(\d+)", norm_number(bill["bill_number"]))
        if not m:
            return ()
        sess = bill.get("session") or {}
        for year in range(int(sess.get("year_start") or 0), int(sess.get("year_end") or 0) + 1):
            k = (bill["state"], m.group(1)[0], m.group(2), year)
            if k in watched:
                return k
        return ()

    candidates, records, held, out_of_window = {}, {}, 0, 0
    for bid, (bill, rid) in loaded.items():
        if bid in skip:
            continue
        text_path = TEXT / f"{bid}.txt"
        text = text_path.read_text() if text_path.exists() else None
        previous = previous_published.get(rid)
        record, tier, reason = build_record(bill, text, previous, os_idx, today)
        if record["dates"]["last_action"] < WINDOW_START:
            out_of_window += 1  # finished before January 2025 (e.g. New Jersey's 2024-25 session bills settled in 2024)
            continue
        o = (overrides.get(rid) or next((overrides[a] for a in also.get(rid, []) if a in overrides), None)
             or watched.get(_watch_key(bill)))
        if o and o.get("title") and not (bill.get("title") or "").lower().startswith(o["title"].lower()[:60]):
            print(f"override for {rid} skipped: its title no longer matches the bill")
            o = None
        if o:
            if "tier" in o:
                tier = o["tier"]
                record["tier"] = tier if tier in (0, 1, 2) else 0
                record["inclusion_reason"] = o.get("note") or "manual correction"
            if "topics" in o:
                record["topics"], record["topics_overridden"] = o["topics"], True
            if "stage" in o:  # status checked by hand against the legislature's own record, which the feed lacks
                apply_stage_override(record, o)
        candidates[rid] = {"tier": tier, "reason": reason, "title": (bill.get("title") or "")[:200], "state": bill["state"],
                           "identifier": bill["bill_number"], "has_text": bool(text), "legiscan_id": bid,
                           "description": (bill.get("description") or "")[:400], "snippet": snippet(text),
                           "url": bill.get("url"), "stage": record["stage"]}
        if tier == "review" and previous and previous.get("tier") in (1, 2):
            held += 1  # was published, now unclear: taken off until reviewed (precision first)
        if tier == 0 and previous and previous.get("tier") in (1, 2):
            record["flags"].append("AI provisions removed in a later version")
        elif tier not in (1, 2):
            continue
        errors = list(SCHEMA.iter_errors(record))
        if errors:
            print(f"schema check failed for {rid}: {errors[0].message}")
            if previous:
                records[rid] = previous
            continue
        records[rid] = record

    new = [r for r in records if r not in previous_published]
    # A jump in new bills is suspicious unless the published rules themselves changed tonight. Bills a
    # reviewer put in scope (data/overrides.json) are documented decisions and never count toward it.
    new = [r for r in new if (overrides.get(r) or {}).get("tier") not in (1, 2)]
    build_state = _load(STATE / "build.json", {})
    rules_changed = build_state.get("rules") != rules_version()
    guard = not backfill and not rules_changed and len(new) > VOLUME_GUARD
    if rules_changed and len(new) > VOLUME_GUARD:
        print(f"{len(new)} new inclusions after a rule change; volume guard not applied")
    (STATE / "build.json").write_text(json.dumps({"rules": rules_version()}))
    if guard:
        print(f"VOLUME GUARD: {len(new)} new inclusions held")
        (STATE / "volume_guard.json").write_text(json.dumps(new, indent=0))
        for rid in new:
            records.pop(rid)

    # Drop guard: a rule change moves a few percent of bills, never a tenth. A bigger fall means missing
    # source data (an emptied cache, an API quota), so last night's records stay up and nothing is written.
    before = sum(1 for r in previous_published.values() if r and r.get("tier") in (1, 2))
    if before >= 200 and len(records) < 0.9 * before:
        print(f"DROP GUARD: only {len(records)} state bills would be published, down from {before}; keeping existing records.")
        (STATE / "drop_guard.json").write_text(json.dumps({"at": NOW, "would_publish": len(records), "published": before}))
        return

    # Rewrite the published set: drop files that are no longer published (e.g. old ID formats).
    for p in BILLS.glob("*.json"):
        if not p.stem.startswith("us-") and p.stem not in records:
            p.unlink()
    for rid, rec in records.items():
        (BILLS / f"{rid}.json").write_text(json.dumps(rec, indent=1, ensure_ascii=False))

    # Recall check against the second source: AI bills Open States has that LegiScan candidates don't.
    have = {(c["state"], match_key(c["identifier"])) for c in candidates.values()}
    gaps = []
    for (st_code, num), obs in os_idx.items():
        if (st_code, num) in have:
            continue
        ob = obs[0]
        d = classify(ob["title"], next((a["abstract"] for a in ob.get("abstracts") or []), None), None)
        if d.tier in (1, 2):
            gaps.append({"state": st_code, "identifier": ob["identifier"], "title": ob["title"][:200], "reason": d.reason})
    (STATE / "recall_gaps.json").write_text(json.dumps(gaps, indent=1, ensure_ascii=False))

    (STATE / "enactment_disagreements.json").write_text(json.dumps(DISAGREEMENTS, indent=1, ensure_ascii=False))
    (DATA / "candidates.json").write_text(json.dumps(candidates, indent=0, sort_keys=True, ensure_ascii=False))
    federal = [r for r in (_load(p, None) for p in sorted(BILLS.glob("us-*.json"))) if r and r.get("tier") in (1, 2)]
    published = list(records.values()) + federal
    index = [
        {k: r[k] for k in ("id", "identifier", "title", "tier", "topics", "stage", "cleared_committee")}
        | {"state": r["jurisdiction"]["code"], "last_action": r["dates"]["last_action"], "momentum": r["signals"]["momentum"]}
        for r in published
    ]
    index.sort(key=lambda r: (RANK.get(r["stage"], 0), r["last_action"]), reverse=True)
    (DATA / "index.json").write_text(json.dumps(index, indent=0, ensure_ascii=False))
    tiers = [c["tier"] for c in candidates.values()]
    summary = {
        "generated": NOW,
        "bills_scanned": ls_state.get("archived_bills", 0),
        "candidates": len(candidates),
        "federal_published": len(federal),
        "published": len(published),
        "tier_1": sum(r["tier"] == 1 for r in published),
        "tier_2": sum(r["tier"] == 2 for r in published),
        "needs_review": tiers.count("review"),
        "not_ai": tiers.count(0),
        "enacted": sum(r["stage"] == "enacted" for r in published),
        "states_with_enacted": len({r["jurisdiction"]["code"] for r in published if r["stage"] == "enacted"}),
        "candidates_without_text": sum(not c["has_text"] for c in candidates.values()),
        "recall_gaps_vs_open_states": len(gaps),
        "held_for_review": held,
        "carried_over_duplicates_folded": len(aliases),
        "finished_before_2025": out_of_window,
        "volume_guard_tripped": guard,
    }
    (DATA / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
