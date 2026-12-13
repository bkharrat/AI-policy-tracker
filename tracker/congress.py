"""Bills in the current Congress (119th): every bill listed from the Congress.gov API, plus
GovInfo full-text search for bills that mention AI only in their text.

Free key from api.data.gov (CONGRESS_API_KEY), 5,000 requests an hour. Writes
data/bills/us-119-<type>-<number>.json for Tier 1 and Tier 2 bills and
data/state/congress.json with every candidate's tier and reason.

Usage: CONGRESS_API_KEY=... python -m tracker.congress
"""
from __future__ import annotations

import html
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests


from . import topics as topic_rules
from .build import SCHEMA, WEIGHT, _bipartisan
from .classify import classify
from .quota import OverBudget, Quota
from .stage import federal_stage, guard_regression
from .terms import clean, load_terms
from .text import extract_text

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BILLS = DATA / "bills"
STATE_FILE = DATA / "state" / "congress.json"
RAW = ROOT / "raw" / "congress"
CONGRESS = 119
CONGRESS_ENDS = date(2027, 1, 3)
API = "https://api.congress.gov/v3"
GOVINFO = "https://api.govinfo.gov/search"
EXCLUDED_TYPES = {"HRES", "SRES"}  # simple resolutions (scope.md)
SEARCHES = ['"artificial intelligence"', '"machine learning"', "deepfake", '"synthetic media"', '"digital replica"',
            '"automated decision"', "chatbot", '"generative"', '"large language model"', '"frontier model"']
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
PARTY = {"D": "D", "R": "R", "I": "I", "ID": "I", "L": "Libertarian"}
TEXT_LOGIC = "2"  # bump when bill_text() or build() changes in a way that needs every bill re-read
TOPIC_LOGIC = "3"  # bump when topic rules change, so every bill is re-tagged
URL_TYPES = {"HR": "house-bill", "S": "senate-bill", "HJRES": "house-joint-resolution", "SJRES": "senate-joint-resolution",
             "HCONRES": "house-concurrent-resolution", "SCONRES": "senate-concurrent-resolution"}


class Client:
    def __init__(self, key: str):
        self.s = requests.Session()
        self.s.headers["X-Api-Key"] = key  # a header, so the key never appears in a URL an error message prints
        self.key, self.calls = key, 0
        self.quota = Quota("congress")  # 5,000 an hour, shared with the federal workflow

    def get(self, path: str, **params) -> dict:
        for attempt in range(4):
            self.quota.take()
            self.calls += 1
            r = self.s.get(f"{API}{path}", params={"format": "json", **params}, timeout=60)
            if r.status_code == 429:  # the hour's limit: stop, and keep every run off the API for an hour
                self.quota.exhausted(datetime.now(timezone.utc) + timedelta(hours=1))
                raise OverBudget("Congress.gov says this hour's limit is reached")
            if r.status_code >= 500:
                time.sleep(20 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        r.raise_for_status()
        return {}


def list_bills(c: Client) -> list[dict]:
    out, offset = [], 0
    while True:
        page = c.get(f"/bill/{CONGRESS}", limit=250, offset=offset)
        bills = page.get("bills", [])
        out.extend(bills)
        if len(bills) < 250:
            return out
        offset += 250


def govinfo_hits(key: str) -> set[tuple[str, str]]:
    """(type, number) of bills whose text matches any AI search."""
    hits, s, quota = set(), requests.Session(), Quota("govinfo")
    for q in SEARCHES:
        mark = "*"
        while mark:
            body = {"query": f"collection:(BILLS) AND congress:{CONGRESS} AND {q}", "pageSize": 1000, "offsetMark": mark,
                    "sorts": [{"field": "score", "sortOrder": "DESC"}]}
            quota.take()
            r = s.post(GOVINFO, headers={"X-Api-Key": key}, json=body, timeout=90)
            r.raise_for_status()
            data = r.json()
            for res in data.get("results", []):
                m = re.match(r"BILLS-\d+([a-z]+)(\d+)[a-z]+$", res.get("packageId", ""))
                if m:
                    hits.add((m.group(1).upper(), m.group(2)))
            nxt = data.get("offsetMark")
            mark = nxt if nxt and nxt != mark and data.get("results") else None
    return hits


def bill_text(c: Client, btype: str, num: str) -> str | None:
    versions = c.get(f"/bill/{CONGRESS}/{btype.lower()}/{num}/text").get("textVersions") or []
    versions = [v for v in versions if v.get("formats")]
    if not versions:
        return None
    # Newest version first. Enacted bills list the public law (PLAW-...) as their newest text.
    for v in sorted(versions, key=lambda v: v.get("date") or "", reverse=True):
        for f in v["formats"]:
            m = re.search(r"((?:BILLS|PLAW)-[0-9a-z]+)\.htm", f.get("url", ""))
            if m:
                pkg = m.group(1)
                try:
                    r = requests.get(f"https://www.govinfo.gov/content/pkg/{pkg}/html/{pkg}.htm", timeout=90)
                except requests.RequestException as e:
                    raise RuntimeError(f"text of {pkg} could not be downloaded ({type(e).__name__})") from None
                if r.ok:
                    return extract_text(r.content, "text/html")
                if r.status_code == 429 or r.status_code >= 500:
                    raise RuntimeError(f"text of {pkg} could not be downloaded (GovInfo answered {r.status_code})")
    return None


def rules_hash() -> str:
    """Changes whenever the terms or the classifier change (or TEXT_LOGIC is bumped), so every candidate is re-checked."""
    import hashlib
    h = hashlib.sha256((TEXT_LOGIC + TOPIC_LOGIC).encode())
    for f in (ROOT / "terms.yaml", ROOT / "tracker" / "classify.py", ROOT / "tracker" / "terms.py", ROOT / "tracker" / "topics.py", ROOT / "tracker" / "stage.py"):
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def apply_overrides() -> None:
    """Manual corrections in data/overrides.json, applied to federal records without any API calls."""
    path = ROOT / "data" / "overrides.json"
    overrides = json.loads(path.read_text()) if path.exists() else {}
    for rid, o in overrides.items():
        out = BILLS / f"{rid}.json"
        if not rid.startswith("us-") or not out.exists():
            continue
        rec = json.loads(out.read_text())
        if o.get("title") and not rec.get("title", "").lower().startswith(o["title"].lower()[:60]):
            print(f"override for {rid} skipped: its title no longer matches the bill")
            continue
        if "tier" in o:
            rec["tier"] = o["tier"] if o["tier"] in (0, 1, 2) else 0
            rec["inclusion_reason"] = o.get("note") or "manual correction"
        if "topics" in o:
            rec["topics"] = o["topics"]
        out.write_text(json.dumps(rec, indent=1, ensure_ascii=False))


def fetch_bundle(c: Client, item: dict) -> dict:
    """Everything the record needs from the API, cached in raw/congress/ by the bill's updateDate,
    so a rule change re-classifies every bill without calling the API again."""
    btype, num = item["type"].upper(), str(item["number"])
    path = RAW / f"{btype.lower()}-{num}.json"
    if path.exists():
        cached = json.loads(path.read_text())
        if cached.get("updateDate") == item.get("updateDate") and cached.get("text_logic") == TEXT_LOGIC:
            return cached
    base = f"/bill/{CONGRESS}/{btype.lower()}/{num}"
    bundle = {
        "updateDate": item.get("updateDate"), "text_logic": TEXT_LOGIC,
        "detail": c.get(base).get("bill", {}),
        "summaries": c.get(f"{base}/summaries").get("summaries") or [],
        "text": bill_text(c, btype, num),
    }
    RAW.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bundle, ensure_ascii=False))
    return bundle


def fetch_history(c: Client, item: dict, bundle: dict) -> dict:
    """Actions and cosponsors, fetched only for bills that pass the rules, and cached with the rest."""
    if "actions" not in bundle:
        base = f"/bill/{CONGRESS}/{item['type'].lower()}/{item['number']}"
        bundle["actions"] = c.get(f"{base}/actions", limit=250).get("actions") or []
        bundle["cosponsors"] = c.get(f"{base}/cosponsors", limit=250).get("cosponsors") or []
        (RAW / f"{item['type'].lower()}-{item['number']}.json").write_text(json.dumps(bundle, ensure_ascii=False))
    return bundle


def load_overrides() -> dict:
    path = ROOT / "data" / "overrides.json"
    return {k: v for k, v in (json.loads(path.read_text()) if path.exists() else {}).items() if k.startswith("us-")}


def reviewed_tier(rid: str, title: str, overrides: dict) -> tuple[int, str] | None:
    """A person's documented decision on this bill (data/overrides.json), if its title still matches."""
    o = overrides.get(rid)
    if not o or o.get("tier") not in (0, 1, 2):
        return None
    if o.get("title") and not (title or "").lower().startswith(o["title"].lower()[:60]):
        return None
    return o["tier"], o.get("note") or "manual correction"


def build(c: Client, item: dict, previous: dict | None, today: date, overrides: dict | None = None) -> tuple[dict | None, int | str, str]:
    btype, num = item["type"].upper(), str(item["number"])
    b = fetch_bundle(c, item)
    detail, summaries, text = b["detail"], b["summaries"], b["text"]
    crs = html.unescape(re.sub(r"<[^>]+>", " ", sorted(summaries, key=lambda s: s.get("updateDate") or "")[-1].get("text") or "")).strip() if summaries else None
    decision = classify(detail.get("title") or item.get("title"), crs, text, "resolution" if btype in EXCLUDED_TYPES else None)
    tier, reason = decision.tier, decision.reason
    # A reviewed bill keeps the reviewer's call, so a bill the rules hold for review can still be published.
    reviewed = reviewed_tier(f"us-{CONGRESS}-{btype.lower()}-{num}", detail.get("title") or item.get("title"), overrides or {})
    if reviewed:
        tier, reason = reviewed
    if tier not in (1, 2):
        return None, tier, reason

    b = fetch_history(c, item, b)
    actions = b["actions"]
    st = federal_stage(actions, CONGRESS_ENDS, today)
    stage, flags = guard_regression((previous or {}).get("stage"), st.stage)
    cos = b["cosponsors"]
    sponsors = [{"name": s.get("fullName") or s.get("lastName", ""), "party": PARTY.get(s.get("party"), s.get("party")), "role": "primary", "district": str(s.get("district")) if s.get("district") else s.get("state")} for s in detail.get("sponsors") or []]
    sponsors += [{"name": s.get("fullName") or "", "party": PARTY.get(s.get("party"), s.get("party")), "role": "cosponsor", "district": str(s.get("district")) if s.get("district") else s.get("state")} for s in cos]
    last = (detail.get("latestAction") or {}).get("actionDate") or (st.last_action or {}).get("date") or today.isoformat()
    days = (today - date.fromisoformat(last[:10])).days
    enacted_on = next((h["date"] for h in st.history if h["stage"] == "enacted"), None)
    rid = f"us-{CONGRESS}-{btype.lower()}-{num}"
    url = f"https://www.congress.gov/bill/{CONGRESS}th-congress/{URL_TYPES.get(btype, 'bill')}/{num}"
    record = {
        "id": rid,
        "jurisdiction": {"code": "US", "name": "Congress", "level": "federal"},
        "session": f"{CONGRESS}th Congress",
        "identifier": {"HR": "H.R.", "S": "S.", "HJRES": "H.J.Res.", "SJRES": "S.J.Res.", "HCONRES": "H.Con.Res.", "SCONRES": "S.Con.Res."}.get(btype, btype) + " " + num,
        "title": detail.get("title") or item.get("title") or "",
        "summary": {"text": crs, "source": "crs" if crs else "title_only", "url": url + "/summary" if crs else None},
        "tier": tier,
        "inclusion_reason": reason,
        "topics": topic_rules.assign(detail.get("title") or "", crs, text, tier),
        "topics_overridden": False,
        "stage": stage,
        "cleared_committee": st.cleared_committee,
        "stage_history": st.history,
        "dates": {"introduced": detail.get("introducedDate") or last[:10], "last_action": last[:10], "enacted": enacted_on, "effective": None, "session_ends": CONGRESS_ENDS.isoformat()},
        "last_action": {"text": (detail.get("latestAction") or {}).get("text") or (st.last_action or {}).get("text", ""), "chamber": None},
        "sponsors": sponsors,
        "votes": [],
        "signals": {"days_since_action": max(days, 0), "bipartisan_share": _bipartisan(sponsors), "lobbying_filings": ((previous or {}).get("signals") or {}).get("lobbying_filings", 0),
                    "momentum": round(WEIGHT.get(stage, 0) * (0.5 + 0.5 * max(0.0, 1 - days / 180)), 3)},
        "lobbying": (previous or {}).get("lobbying", []),
        "similar_bills": [],
        "headlines": [],
        "text_url": url + "/text",
        "has_text": bool(text),
        "flags": flags + st.flags,
        "sources": [{"name": "Congress.gov", "url": url, "retrieved_at": NOW}],
        "updated_at": NOW,
    }
    return record, tier, reason


def main() -> None:
    key = os.environ.get("CONGRESS_API_KEY")
    if not key:
        raise SystemExit("CONGRESS_API_KEY is not set")
    c, today, terms = Client(key), date.today(), load_terms()
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {"candidates": {}}
    try:
        listed = list_bills(c)
    except OverBudget as e:
        print(f"Congress stopped before listing bills: {e}. Last run's records stay up.")
        return
    try:
        text_hits = govinfo_hits(key)
    except Exception as exc:  # search outage: title matches still run
        print(f"GovInfo search failed: {exc}")
        text_hits = set()
    rules = rules_hash()
    seen_update = state.get("seen_update", {}) if state.get("rules") == rules else {}
    state["rules"] = rules
    cands = []
    for b in listed:
        head = clean(b.get("title"), terms)
        k = (b["type"].upper(), str(b["number"]))
        if terms.core.search(head) or terms.strong.search(head) or terms.standalone_ai.search(head) or k in text_hits:
            cands.append(b)
    built = 0
    overrides = load_overrides()
    stopped, skipped = "", 0
    for b in cands:
        rid = f"us-{CONGRESS}-{b['type'].lower()}-{b['number']}"
        out = BILLS / f"{rid}.json"
        # A bill a reviewer put in scope gets its record even when the bill itself has not changed.
        newly_reviewed_in = overrides.get(rid, {}).get("tier") in (1, 2) and not out.exists()
        if seen_update.get(rid) == b.get("updateDate") and (out.exists() or rid in state["candidates"]) and not newly_reviewed_in:
            continue  # unchanged since the last run
        previous = json.loads(out.read_text()) if out.exists() else None
        try:
            record, tier, reason = build(c, b, previous, today, overrides)
        except OverBudget as e:  # the rest wait for the next run: their update dates are not marked seen
            stopped = f"; stopped early ({e})"
            break
        except Exception as e:  # one bad bill (a failed download, an odd record) must not stop the rest
            skipped += 1
            print(f"::warning::{rid} skipped, tried again next run: {e}")
            continue
        built += 1
        state["candidates"][rid] = {"tier": tier, "reason": reason, "title": (b.get("title") or "")[:200]}
        seen_update[rid] = b.get("updateDate")
        if record and not list(SCHEMA.iter_errors(record)):
            out.write_text(json.dumps(record, indent=1, ensure_ascii=False))
        elif out.exists() and tier == 0:
            prev = json.loads(out.read_text())
            prev["tier"], prev["flags"] = 0, prev.get("flags", []) + ["AI provisions removed in a later version"]
            out.write_text(json.dumps(prev, indent=1, ensure_ascii=False))
        elif tier == "review" and (previous or {}).get("tier") in (1, 2):
            out.unlink()  # was published, now unclear: taken off until reviewed, as for state bills (precision first)
    state["seen_update"] = seen_update
    state["listed"] = len(listed)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=0, sort_keys=True))
    apply_overrides()
    pub = sum(1 for p in BILLS.glob("us-*.json") if json.loads(p.read_text()).get("tier") in (1, 2))
    print(f"Congress: {len(listed)} bills listed, {len(text_hits)} full-text hits, {len(cands)} candidates, {built} rebuilt, {skipped} skipped, {pub} published, {c.calls} API calls{stopped}")


if __name__ == "__main__":
    main()
