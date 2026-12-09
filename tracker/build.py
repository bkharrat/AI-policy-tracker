"""Turn raw state bills into published records (schema/bill.schema.json).

Reads raw/openstates/ and raw/text/ (caches) plus committed state; writes:
  data/bills/<id>.json   every Tier 1 and Tier 2 bill
  data/candidates.json   every candidate seen, with its tier and the reason
  data/index.json        compact list of published bills, for the site
  data/summary.json      counts, for the home page and for monitoring

Usage: python -m tracker.build
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from pathlib import Path

from jsonschema import Draft202012Validator

from . import topics as topic_rules
from .classify import classify
from .openstates import in_scope
from .stage import RANK, confirm_enacted, guard_regression, state_stage

ROOT = Path(__file__).resolve().parent.parent
RAW_BILLS = ROOT / "raw" / "openstates"
TEXT = ROOT / "raw" / "text"
DATA = ROOT / "data"
BILLS = DATA / "bills"
STATE = DATA / "state"
SCHEMA = Draft202012Validator(json.loads((ROOT / "schema" / "bill.schema.json").read_text()))
VOLUME_GUARD = int(os.environ.get("VOLUME_GUARD", "75"))

EXCLUDED_TYPES = {"resolution", "memorial", "proclamation", "commemoration"}
STATE_NAMES = {}  # filled from bills as they are read


def _load(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _party(p: str | None) -> str | None:
    if not p:
        return None
    p = p.lower()
    if p.startswith("democrat"):
        return "D"
    if p.startswith("republican"):
        return "R"
    if p.startswith("independent"):
        return "I"
    return p.title()


def _bill_type(classes: list[str]) -> str | None:
    classes = [c.lower() for c in classes or []]
    if classes and all(c in EXCLUDED_TYPES for c in classes):
        return "resolution"
    return None


def _bipartisan(sponsors: list[dict]) -> float | None:
    parties = [s["party"] for s in sponsors if s.get("party") in ("D", "R")]
    if len(parties) < 2:
        return None
    d, r = parties.count("D"), parties.count("R")
    return round(min(d, r) / (d + r), 3)


WEIGHT = {"introduced": 0.1, "in_committee": 0.2, "passed_one_chamber": 0.6, "passed_both": 0.8, "vetoed": 0.5, "enacted": 1.0, "dead": 0.0}


def build_record(bill: dict, text: str | None, sessions: dict, previous: dict | None, today: date) -> tuple[dict, str | int, str]:
    jur = bill["jurisdiction"]
    code = jur["id"].split("state:")[1][:2].upper()
    abstract = next((a["abstract"] for a in bill.get("abstracts") or [] if a.get("abstract")), None)
    decision = classify(bill["title"], abstract, text, _bill_type(bill.get("classification")))

    session_info = sessions.get(code, {}).get(bill["session"], {})
    end = session_info.get("end")
    st = state_stage(bill.get("actions") or [], date.fromisoformat(end) if end else None, today)
    enacted_on = next((h["date"] for h in st.history if h["stage"] == "enacted"), None)
    stage, flags = confirm_enacted(st.stage, None, enacted_on, today)
    stage, more = guard_regression((previous or {}).get("stage"), stage)
    flags += more + st.flags

    sponsors = [
        {
            "name": s.get("name") or "",
            "party": _party((s.get("person") or {}).get("party")),
            "role": "primary" if s.get("primary") else "cosponsor",
            "district": ((s.get("person") or {}).get("current_role") or {}).get("district"),
        }
        for s in bill.get("sponsorships") or []
    ]
    votes = []
    for v in bill.get("votes") or []:
        counts = {c["option"]: c["value"] for c in v.get("counts") or []}
        chamber = (v.get("organization") or {}).get("classification")
        if chamber in ("upper", "lower"):
            votes.append({
                "date": (v.get("start_date") or "")[:10], "chamber": chamber, "motion": v.get("motion_text") or "",
                "yes": counts.get("yes", 0), "no": counts.get("no", 0),
                "result": "pass" if v.get("result") == "pass" else "fail", "url": None,
            })
    last = (bill.get("latest_action_date") or "")[:10] or (st.last_action or {}).get("date") or today.isoformat()
    days = (today - date.fromisoformat(last)).days
    versions = bill.get("versions") or []
    text_url = None
    if versions:
        links = sorted(versions, key=lambda v: v.get("date") or "")[-1].get("links") or []
        text_url = links[0]["url"] if links else None

    record = {
        "id": RAW_ID(bill),
        "jurisdiction": {"code": code, "name": jur["name"], "level": "state"},
        "session": bill["session"],
        "identifier": bill["identifier"],
        "title": bill["title"],
        "summary": {"text": abstract, "source": "state_digest" if abstract else "title_only", "url": None},
        "tier": decision.tier if decision.tier in (1, 2) else 0,
        "inclusion_reason": decision.reason,
        "topics": topic_rules.assign(bill["title"], abstract, text),
        "topics_overridden": False,
        "stage": stage,
        "cleared_committee": st.cleared_committee,
        "stage_history": st.history,
        "dates": {
            "introduced": (bill.get("first_action_date") or last)[:10],
            "last_action": last,
            "enacted": enacted_on if stage == "enacted" else None,
            "effective": None,
            "session_ends": end,
        },
        "last_action": {"text": bill.get("latest_action_description") or (st.last_action or {}).get("text", ""), "chamber": (st.last_action or {}).get("chamber") if (st.last_action or {}).get("chamber") in ("upper", "lower", "executive") else None},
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
        "text_url": text_url,
        "has_text": bool(text),
        "flags": flags,
        "sources": [{"name": "Open States", "url": bill.get("openstates_url") or "https://openstates.org", "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}],
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return record, decision.tier, decision.reason


def RAW_ID(bill: dict) -> str:
    from .openstates import slug

    return slug(bill)


def main() -> None:
    today = date.today()
    sessions = _load(STATE / "sessions.json", {})
    overrides = _load(DATA / "overrides.json", {})
    candidates = _load(DATA / "candidates.json", {})
    progress = _load(STATE / "openstates_progress.json", {})
    BILLS.mkdir(parents=True, exist_ok=True)

    new_published, held, invalid = [], 0, 0
    for path in sorted(RAW_BILLS.glob("*.json")):
        bill = json.loads(path.read_text())
        slug = path.stem
        if not in_scope(bill):
            (BILLS / f"{slug}.json").unlink(missing_ok=True)
            candidates.pop(slug, None)
            continue
        text_path = TEXT / f"{slug}.txt"
        text = text_path.read_text() if text_path.exists() else None
        out = BILLS / f"{slug}.json"
        previous = _load(out, None)
        record, tier, reason = build_record(bill, text, sessions, previous, today)

        if slug in overrides:
            o = overrides[slug]
            if "tier" in o:
                record["tier"], record["inclusion_reason"] = o["tier"], f"override: {o.get('note', 'manual correction')}"
                tier = o["tier"]
            if "topics" in o:
                record["topics"], record["topics_overridden"] = o["topics"], True

        candidates[slug] = {"tier": tier, "reason": reason, "title": bill["title"][:200], "updated": today.isoformat()}

        if previous and previous.get("tier") in (1, 2) and tier == "review":
            held += 1  # keep the published version until the rules settle it
            continue
        if tier == 0 and previous and previous.get("tier") in (1, 2):
            record["flags"].append("AI provisions removed in a later version")
        elif tier not in (1, 2):
            continue

        errors = list(SCHEMA.iter_errors(record))
        if errors:
            invalid += 1
            print(f"schema check failed for {slug}: {errors[0].message}")
            continue
        if not previous:
            new_published.append((out, record))
        else:
            out.write_text(json.dumps(record, indent=1, ensure_ascii=False))

    # Volume guard: a flood of new inclusions after backfill usually means a bad term or a source glitch.
    guard_tripped = progress.get("backfill_done") and len(new_published) > VOLUME_GUARD
    if guard_tripped:
        print(f"VOLUME GUARD: {len(new_published)} new inclusions held for review")
        (STATE / "volume_guard.json").write_text(json.dumps([r["id"] for _, r in new_published], indent=0))
    else:
        for out, record in new_published:
            out.write_text(json.dumps(record, indent=1, ensure_ascii=False))

    (DATA / "candidates.json").write_text(json.dumps(candidates, indent=0, sort_keys=True, ensure_ascii=False))
    published = [_load(p, None) for p in sorted(BILLS.glob("*.json"))]
    published = [r for r in published if r and r.get("tier") in (1, 2)]
    index = [
        {k: r[k] for k in ("id", "identifier", "title", "tier", "topics", "stage", "cleared_committee")}
        | {"state": r["jurisdiction"]["code"], "last_action": r["dates"]["last_action"], "momentum": r["signals"]["momentum"]}
        for r in published
    ]
    index.sort(key=lambda r: (RANK.get(r["stage"], 0), r["last_action"]), reverse=True)
    (DATA / "index.json").write_text(json.dumps(index, indent=0, ensure_ascii=False))

    tiers = [c["tier"] for c in candidates.values()]
    summary = {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "candidates": len(candidates),
        "published": len(published),
        "tier_1": sum(1 for r in published if r["tier"] == 1),
        "tier_2": sum(1 for r in published if r["tier"] == 2),
        "needs_review": tiers.count("review"),
        "not_ai": tiers.count(0),
        "enacted": sum(1 for r in published if r["stage"] == "enacted"),
        "states_with_enacted": len({r["jurisdiction"]["code"] for r in published if r["stage"] == "enacted"}),
        "held_for_review": held,
        "schema_failures": invalid,
        "volume_guard_tripped": bool(guard_tripped),
    }
    (DATA / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
