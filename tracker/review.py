"""Review workbench and accuracy scoring.

  python -m tracker.review sample   -> data/review/sample.json: every 'review' bill plus a fixed
                                       random sample (seed 2026) of published and excluded bills
  python -m tracker.review score    -> precision and recall of the rules against labels.json

labels.json maps bill id -> 1, 2 or 0 (a person's call against scope.md). Labeled ids that
disagree with the rules can be copied into data/overrides.json.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "review"


def load(name: str):
    return json.loads((DATA / name).read_text())


def all_candidates() -> dict:
    """State candidates plus Congress candidates, in one shape."""
    cands = load("candidates.json")
    fed = load("state/congress.json").get("candidates", {}) if (DATA / "state/congress.json").exists() else {}
    for rid, c in fed.items():
        rec = DATA / "bills" / f"{rid}.json"
        r = json.loads(rec.read_text()) if rec.exists() else {}
        kind, num = rid.split("-")[2:4]
        cands[rid] = {"tier": c["tier"], "reason": c["reason"], "title": c["title"], "state": "US",
                      "identifier": f"{kind.upper()} {num}", "description": ((r.get("summary") or {}).get("text") or "")[:600], "snippet": "",
                      "url": f"https://www.congress.gov/bill/119th-congress/{'house' if kind.startswith('h') else 'senate'}-bill/{num}" if kind in ("hr", "s") else None,
                      "has_text": r.get("has_text")}
    return cands


def sample(n_published: int = 160, n_excluded: int = 100) -> None:
    cands = all_candidates()
    rng = random.Random(2026)
    published = sorted(k for k, c in cands.items() if c["tier"] in (1, 2))
    excluded = sorted(k for k, c in cands.items() if c["tier"] == 0)
    review = sorted(k for k, c in cands.items() if c["tier"] == "review")
    picks = {
        "review": review,
        "random_published": rng.sample(published, min(n_published, len(published))),
        "random_excluded": rng.sample(excluded, min(n_excluded, len(excluded))),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for group, ids in picks.items():
        for rid in ids:
            c = cands[rid]
            rows.append({"group": group, "id": rid, "state": c["state"], "identifier": c.get("identifier"), "title": c["title"],
                         "description": c.get("description", ""), "snippet": c.get("snippet", ""), "rules_call": c["tier"],
                         "reason": c["reason"], "url": c.get("url"), "has_text": c.get("has_text")})
    (OUT / "sample.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    print({k: len(v) for k, v in picks.items()})


def score() -> None:
    cands = all_candidates()
    labels = json.loads((OUT / "labels.json").read_text())
    rows = [(cands[k]["tier"], v) for k, v in labels.items() if k in cands and k in {r["id"] for r in json.loads((OUT / "sample.json").read_text()) if r["group"] != "review"}]
    tp = sum(1 for rule, lab in rows if rule in (1, 2) and lab in (1, 2))
    fp = sum(1 for rule, lab in rows if rule in (1, 2) and lab == 0)
    fn = sum(1 for rule, lab in rows if rule not in (1, 2) and lab in (1, 2))
    tier_agree = sum(1 for rule, lab in rows if rule in (1, 2) and lab in (1, 2) and rule == lab)
    out = {
        "labeled_random": len(rows),
        "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "recall_within_candidates": round(tp / (tp + fn), 3) if tp + fn else None,
        "tier_agreement": round(tier_agree / tp, 3) if tp else None,
        "false_positives": [k for k, v in labels.items() if k in cands and cands[k]["tier"] in (1, 2) and v == 0],
        "false_negatives": [k for k, v in labels.items() if k in cands and cands[k]["tier"] not in (1, 2) and v in (1, 2)],
    }
    (OUT / "score.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


def apply(*patterns: str) -> None:
    """Turn reviewers' labels into documented overrides (data/overrides.json). 'unsure' is skipped."""
    import glob

    path = DATA / "overrides.json"
    overrides = json.loads(path.read_text()) if path.exists() else {}
    titles = {k: c.get("title", "") for k, c in all_candidates().items()}
    added = {0: 0, 1: 0, 2: 0}
    for pat in patterns or ("labels_review_*.json", "labels_t2_laws_*.json"):
        for f in sorted(glob.glob(str(OUT / pat))):
            for rid, v in json.loads(Path(f).read_text()).items():
                if v.get("label") not in (0, 1, 2):
                    continue
                prev = overrides.get(rid, {})
                if prev.get("source") == "report":  # a correction from a reader's report wins
                    continue
                # The title travels with the override, so it can never land on a different bill if ids shift.
                overrides[rid] = {"tier": v["label"], "note": f"Reviewed individually: {v['why'].rstrip('.')}",
                                  "source": "review", "title": (titles.get(rid) or prev.get("title") or "")[:120]}
                added[v["label"]] += 1
    path.write_text(json.dumps(dict(sorted(overrides.items())), indent=1, ensure_ascii=False) + "\n")
    print(f"overrides written: {added} (tier: count)")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "apply":
        apply(*sys.argv[2:])
        sys.exit()
    {"sample": sample, "score": score}[sys.argv[1] if len(sys.argv) > 1 else "sample"]()
