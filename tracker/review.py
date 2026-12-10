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


def _seen() -> set[str]:
    """Bills a person has already labeled or overridden: they cannot measure the rules on unseen bills."""
    import glob

    seen = set(load("overrides.json"))
    for f in glob.glob(str(OUT / "labels_*.json")):
        seen |= set(json.loads(Path(f).read_text()))
    return seen


def federal_snippets(ids: list[str]) -> dict[str, str]:
    """Text passages for Congress bills, read from GovInfo's latest published version (no API key, no quota).
    Cached in data/review/federal_snippets.json."""
    import re
    import time
    from concurrent.futures import ThreadPoolExecutor

    import requests

    from .build import snippet
    from .text import extract_text

    path = OUT / "federal_snippets.json"
    cache = json.loads(path.read_text()) if path.exists() else {}

    def one(rid: str) -> tuple[str, str]:
        _, cong, kind, num = rid.split("-")
        url = f"https://www.govinfo.gov/link/bills/{cong}/{kind}/{num}?link-type=html"
        for attempt in range(3):
            try:
                r = requests.get(url, timeout=60, headers={"User-Agent": "ai-policy-tracker (open source)"})
                if r.status_code == 200:
                    text = extract_text(r.content, "text/html")
                    return rid, snippet(text) or f"[no AI-related terms in {len(text):,} characters of text]"
                if r.status_code == 404:
                    return rid, ""
            except requests.RequestException:
                pass
            time.sleep(3 * (attempt + 1))
        return rid, ""

    todo = [r for r in ids if r not in cache]
    with ThreadPoolExecutor(4) as ex:
        for rid, snip in ex.map(one, todo):
            cache[rid] = snip
    path.write_text(json.dumps(dict(sorted(cache.items())), indent=0, ensure_ascii=False))
    return cache


def _rows(ids: list[str], cands: dict, fed: dict, blind: bool) -> list[dict]:
    rows = []
    for rid in ids:
        c = cands[rid]
        row = {"id": rid, "state": c["state"], "identifier": c.get("identifier"), "title": c["title"],
               "description": c.get("description", ""), "snippet": c.get("snippet") or fed.get(rid, ""),
               "url": c.get("url"), "has_text": c.get("has_text")}
        if rid.startswith("us-"):
            _, cong, kind, num = rid.split("-")
            row["text_url"] = f"https://www.govinfo.gov/link/bills/{cong}/{kind}/{num}?link-type=html"
        if not blind:
            row["reason"] = c["reason"]
        rows.append(row)
    return rows


def heldout(n_published: int = 150, n_excluded: int = 100, size: int = 110) -> None:
    """A fresh measurement: every bill still held for review, plus a random sample (new seed) of published and
    excluded bills that no person has labeled before. The sample is labeled blind (no rules call, no reason,
    published and excluded shuffled together) and twice, by independent reviewers.
    Writes heldout_key.json (which group each sampled bill came from) and batch files for labeling."""
    cands = all_candidates()
    seen = _seen()
    rng = random.Random(20261210)
    published = sorted(k for k, c in cands.items() if c["tier"] in (1, 2) and k not in seen)
    excluded = sorted(k for k, c in cands.items() if c["tier"] == 0 and k not in seen)
    review = sorted(k for k, c in cands.items() if c["tier"] == "review")
    pub_pick = rng.sample(published, n_published)
    exc_pick = rng.sample(excluded, n_excluded)
    fed = federal_snippets([r for r in review + pub_pick + exc_pick if r.startswith("us-")])
    key = {"seed": 20261210, "population": {"published_unseen": len(published), "excluded_unseen": len(excluded),
                                            "review": len(review),
                                            "published_seen": sum(1 for k, c in cands.items() if c["tier"] in (1, 2) and k in seen)},
           "published": {r: cands[r]["tier"] for r in pub_pick}, "excluded": {r: 0 for r in exc_pick}}
    (OUT / "heldout_key.json").write_text(json.dumps(key, indent=1))
    (OUT / "heldout_review_ids.json").write_text(json.dumps(review, indent=0))
    mixed = pub_pick + exc_pick
    rng.shuffle(mixed)
    half = len(mixed) // 2
    for i, part in enumerate((mixed[:half], mixed[half:]), 1):
        (OUT / f"batch_heldout_{i}.json").write_text(json.dumps(_rows(part, cands, fed, blind=True), indent=1, ensure_ascii=False))
    # Review pile: state bills first, then Congress, in batches of about `size`.
    n = max(1, round(len(review) / size))
    for i in range(n):
        part = review[i::n]
        (OUT / f"batch_review_{i + 3}.json").write_text(json.dumps(_rows(sorted(part), cands, fed, blind=False), indent=1, ensure_ascii=False))
    print({"review": len(review), "review_batches": n, "published_sample": len(pub_pick), "excluded_sample": len(exc_pick),
           "federal_snippets": sum(1 for r in fed if fed[r])})


def merge_heldout() -> None:
    """Combine the two independent reviewers' labels of the held-out sample. Where they agree on in or out,
    that call stands (with the first reviewer's tier and reason); where they disagree, or either is unsure,
    the bill goes to heldout_disagreements.json to be settled by a third read in heldout_adjudicated.json."""
    import glob

    def side(x: str) -> dict:
        out = {}
        for f in sorted(glob.glob(str(OUT / f"labels_heldout_*_{x}.json"))):
            out.update(json.loads(Path(f).read_text()))
        (OUT / f"labels_heldout_{x}.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
        return out

    a, b = side("A"), side("B")
    adj_path = OUT / "heldout_adjudicated.json"
    adj = json.loads(adj_path.read_text()) if adj_path.exists() else {}
    final, open_ = {}, {}
    for rid in sorted(set(a) | set(b)):
        la, lb = a.get(rid, {}).get("label"), b.get(rid, {}).get("label")
        if rid in adj:
            final[rid] = adj[rid]
        elif la in (0, 1, 2) and lb in (0, 1, 2) and (la == 0) == (lb == 0):
            final[rid] = a[rid] if la == lb or la == 0 else {"label": la, "why": a[rid]["why"], "tier_split": [la, lb]}
        else:
            open_[rid] = {"A": a.get(rid), "B": b.get(rid)}
    (OUT / "labels_heldout_final.json").write_text(json.dumps(final, indent=1, ensure_ascii=False))
    (OUT / "heldout_disagreements.json").write_text(json.dumps(open_, indent=1, ensure_ascii=False))
    print({"labeled_A": len(a), "labeled_B": len(b), "settled": len(final), "to_adjudicate": len(open_)})


def score_heldout() -> None:
    """Accuracy on bills no person had labeled before (labels_heldout_final.json). Writes
    data/review/heldout_score.json, which the Method page shows.

    rules_precision: share of the sampled bills the rules published that are in scope.
    excluded_miss_rate: share of the sampled bills the rules excluded that are in scope.
    Site-wide estimates count bills a person decided (overrides, the review pile) as right and apply the
    sampled rates to the bills only the rules decided."""
    import glob

    key = json.loads((OUT / "heldout_key.json").read_text())
    final = json.loads((OUT / "labels_heldout_final.json").read_text())
    lab = {k: v["label"] for k, v in final.items() if v.get("label") in (0, 1, 2)}
    pub = [k for k in key["published"] if k in lab]
    exc = [k for k in key["excluded"] if k in lab]
    tp = sum(lab[k] in (1, 2) for k in pub)
    missed = sum(lab[k] in (1, 2) for k in exc)
    precision, miss_rate = tp / len(pub), missed / len(exc)
    tier_agree = sum(lab[k] == key["published"][k] for k in pub if lab[k] in (1, 2))
    a = json.loads((OUT / "labels_heldout_A.json").read_text())
    b = json.loads((OUT / "labels_heldout_B.json").read_text())
    both = [k for k in a if a[k].get("label") in (0, 1, 2) and b.get(k, {}).get("label") in (0, 1, 2)]
    agree = sum((a[k]["label"] == 0) == (b[k]["label"] == 0) for k in both)
    # Review pile, decided bill by bill.
    rv = {}
    for f in sorted(glob.glob(str(OUT / "labels_review_*.json"))):
        rv.update(json.loads(Path(f).read_text()))
    review_ids = set(json.loads((OUT / "heldout_review_ids.json").read_text())) if (OUT / "heldout_review_ids.json").exists() else set()
    review_in = sum(1 for k in review_ids if rv.get(k, {}).get("label") in (1, 2))
    review_unsure = sum(1 for k in review_ids if rv.get(k, {}).get("label") not in (0, 1, 2))
    pop = key["population"]
    published_before = pop["published_unseen"] + pop.get("published_seen", 0)
    person_pub = pop.get("published_seen", 0) + review_in
    right = person_pub + pop["published_unseen"] * precision
    shown = person_pub + pop["published_unseen"]
    missed_est = pop["excluded_unseen"] * miss_rate
    out = {
        "date": __import__("datetime").date.today().isoformat(),
        "sample": f"{len(pub)} published and {len(exc)} excluded bills drawn at random from bills no person had labeled, each labeled blind by two reviewers",
        "published_sampled": len(pub), "excluded_sampled": len(exc),
        "rules_precision": round(precision, 3),
        "rules_tier_agreement": round(tier_agree / tp, 3) if tp else None,
        "wrongly_included": [k for k in pub if lab[k] == 0],
        "excluded_miss_rate": round(miss_rate, 3),
        "excluded_but_in_scope": [k for k in exc if lab[k] in (1, 2)],
        "reviewer_agreement": round(agree / len(both), 3) if both else None,
        "review_pile": {"bills": len(review_ids), "in_scope": review_in, "unsure": review_unsure},
        "site_precision_estimate": round(right / shown, 3),
        "site_recall_estimate": round(right / (right + missed_est + review_unsure * 0.5), 3),
        "published_before": published_before,
    }
    (OUT / "heldout_score.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


def apply_heldout() -> None:
    """Held-out labels become documented overrides too, so bills the sample found misjudged are corrected.
    Where the two reviewers agreed a bill is in scope but split on tier, the rules' tier stands if it is
    one of theirs."""
    path = DATA / "overrides.json"
    overrides = json.loads(path.read_text()) if path.exists() else {}
    key = json.loads((OUT / "heldout_key.json").read_text())
    final = json.loads((OUT / "labels_heldout_final.json").read_text())
    titles = {k: c.get("title", "") for k, c in all_candidates().items()}
    changed = {"removed": 0, "added": 0, "tier": 0}
    for rid, v in final.items():
        label = v.get("label")
        if label not in (0, 1, 2) or (overrides.get(rid) or {}).get("source") == "report":
            continue
        rules = key["published"].get(rid, 0)
        if label in (1, 2) and rules in v.get("tier_split", []):
            label = rules
        kind = "removed" if rules and not label else "added" if label and not rules else "tier" if label != rules else "same"
        changed[kind] = changed.get(kind, 0) + 1
        overrides[rid] = {"tier": label, "note": f"Reviewed individually: {v['why'].removeprefix('Third read: ').rstrip('.')}",
                          "source": "review", "title": (titles.get(rid) or "")[:120]}
    path.write_text(json.dumps(dict(sorted(overrides.items())), indent=1, ensure_ascii=False) + "\n")
    print(f"held-out overrides: {changed}")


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
    {"sample": sample, "score": score, "heldout": heldout, "merge_heldout": merge_heldout, "score_heldout": score_heldout,
     "apply_heldout": apply_heldout}[sys.argv[1] if len(sys.argv) > 1 else "sample"]()
