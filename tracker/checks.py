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


if __name__ == "__main__":
    main()
