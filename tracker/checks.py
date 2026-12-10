"""Recall and status check against well-known AI laws (checks/known_laws.json).

Prints and saves data/state/known_laws_check.json. A miss means a vocabulary, source or
status bug to fix before trusting the numbers.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def norm(n: str) -> str:
    m = re.match(r"([A-Z]+)0*(\d+)", re.sub(r"[^A-Z0-9]", "", n.upper()))
    return f"{m.group(1)}{m.group(2)}" if m else n.upper()


def main() -> None:
    expect = json.loads((ROOT / "checks" / "known_laws.json").read_text())["expect"]
    cands = json.loads((ROOT / "data" / "candidates.json").read_text())
    by_key = {}
    for rid, c in cands.items():
        year = rid.split("-")[1]
        by_key[(c["state"], year, norm(c.get("identifier", "")))] = (rid, c)
    results, ok = [], 0
    for e in expect:
        numbers = e["number"] if isinstance(e["number"], list) else [e["number"]]
        found = [by_key.get((e["state"], str(e["year"]), norm(n))) for n in numbers]
        found = [f for f in found if f]
        if not found:
            status = "MISSING from candidates"
        else:
            rid, c = found[0]
            pub = c["tier"] in (1, 2)
            status = "ok" if pub and c.get("stage") == e["stage"] else f"tier={c['tier']} stage={c.get('stage')} ({c['reason']})"
        ok += status == "ok"
        results.append({**e, "result": status})
        print(f"{'OK ' if status == 'ok' else 'XX '} {e['state']} {numbers[0]:8} {e['name'][:45]:45} {status}")
    print(f"{ok}/{len(expect)} known laws correct")
    (ROOT / "data" / "state" / "known_laws_check.json").write_text(json.dumps({"passed": ok, "total": len(expect), "results": results}, indent=1))


def _ref_key(number: str) -> tuple[str, str]:
    n = re.sub(r"^([A-Za-z]+)\d{2}[A-Z]?-", r"\1", number.replace(".", "").replace(" ", ""))  # Colorado: SB25-288
    m = re.match(r"([A-Za-z]+)0*(\d+)", n)
    return (m.group(1).upper()[0], m.group(2)) if m else (number.upper(), "")


def reference_check() -> dict:
    """Compare the published state bills with independent lists of AI laws enacted or vetoed in 2025-26
    (checks/reference_state_*.json, compiled from official sources and other trackers). Saves
    data/state/reference_check.json: how many are on the site with the right status, and the misses."""
    ref = []
    for f in sorted((ROOT / "checks").glob("reference_state_*.json")):
        ref += json.loads(f.read_text())
    aliases_path = ROOT / "data" / "aliases.json"
    published = {}
    for p in (ROOT / "data" / "bills").glob("*.json"):
        r = json.loads(p.read_text())
        if r.get("tier") in (1, 2) and r["jurisdiction"]["level"] == "state":
            published.setdefault((r["jurisdiction"]["code"], _ref_key(r["identifier"])), []).append(r)
    # A bill folded into its companion or carry-over copy answers to both numbers.
    by_id = {r["id"]: r for rs in published.values() for r in rs}
    for old_id, kept in (json.loads(aliases_path.read_text()) if aliases_path.exists() else {}).items():
        m = re.match(r"([a-z]{2})-\d{4}[a-z0-9]*-([a-z]+)-0*(\d+)", old_id)
        if m and kept in by_id:
            published.setdefault((m.group(1).upper(), (m.group(2)[0].upper(), m.group(3))), []).append(by_id[kept])
    ref = [e for e in ref if not e.get("not_ai")]  # reviewed and found to hold no new AI provision
    ok, wrong, missing = 0, [], []
    for e in ref:
        hits = [r for r in published.get((e["state"], _ref_key(e["bill"])), [])
                if abs(int(r["id"].split("-")[1][:4]) - e["year"]) <= 2]
        label = f"{e['state']} {e['bill']} ({e['year']})"
        if not hits:
            missing.append({"law": label, "title": e["title"][:90], "confidence": e.get("confidence")})
        elif not any(r["stage"] == e["status"] for r in hits):
            wrong.append({"law": label, "site": hits[0]["stage"], "reference": e["status"], "id": hits[0]["id"]})
        else:
            ok += 1
    out = {"laws_checked": len(ref), "on_site_with_right_status": ok, "wrong_status": wrong, "missing": missing}
    (ROOT / "data" / "state" / "reference_check.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"{ok}/{len(ref)} independently listed AI laws are on the site with the right status; "
          f"{len(wrong)} wrong status, {len(missing)} missing")
    return out


if __name__ == "__main__":
    main()
    reference_check()
