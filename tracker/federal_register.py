"""Pull federal executive orders, rules and notices about AI from the Federal Register.

No key needed. Keeps a document only when an AI term is in its title or official
abstract (scope.md), since the API's term search also returns passing mentions.

Usage: python -m tracker.federal_register [--since 2025-01-20]
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date, timedelta
from pathlib import Path

import requests

from .terms import clean, load_terms

API = "https://www.federalregister.gov/api/v1/documents.json"
OUT = Path(__file__).resolve().parent.parent / "data" / "actions.json"
REVIEW_OUT = OUT.with_name("actions_review.json")
TYPES = ["PRESDOCU", "RULE", "PRORULE", "NOTICE"]
# One query per term; results are deduplicated by document number.
SEARCH_TERMS = ['"artificial intelligence"', '"machine learning"', "deepfake", '"automated decision"']
FIELDS = [
    "document_number", "title", "abstract", "type", "subtype", "publication_date",
    "html_url", "agencies", "executive_order_number", "signing_date",
    "regulations_dot_gov_info",
]


def _months(start: date, end: date):
    cur = start.replace(day=1)
    while cur <= end:
        nxt = (cur + timedelta(days=32)).replace(day=1)
        yield max(cur, start), min(nxt - timedelta(days=1), end)
        cur = nxt


def fetch(since: date, until: date) -> list[dict]:
    """Query term by term and month by month, so no slice hits the API's 2,000-result cap."""
    docs: list[dict] = []
    session = requests.Session()
    slices = [(t, lo, hi) for t in SEARCH_TERMS for lo, hi in _months(since, until)]
    for term, lo, hi in slices:
        params = [
            ("conditions[term]", term),
            ("conditions[publication_date][gte]", lo.isoformat()),
            ("conditions[publication_date][lte]", hi.isoformat()),
            ("per_page", "1000"),
            ("order", "newest"),
        ] + [("conditions[type][]", t) for t in TYPES] + [("fields[]", f) for f in FIELDS]
        url, query = API, params
        while url:
            resp = session.get(url, params=query, timeout=60)
            resp.raise_for_status()
            page = resp.json()
            docs.extend(page.get("results", []))
            url, query = page.get("next_page_url"), None
    return docs


# Routine paperwork that mentions AI in passing: meetings, nominations, filings.
ROUTINE = re.compile(
    r"meeting|sunshine act|advisory committee|nominations?|self-regulatory organizations|"
    r"information collection|cooperative research and development agreement|privacy act of 1974|"
    r"submission for omb review|termination of",
    re.I,
)


def decide(doc: dict) -> str:
    """'publish' if the title names AI or the abstract is substantially about AI (2+ mentions);
    'review' for a single abstract mention (kept off the site, listed for review); else 'drop'."""
    terms = load_terms()
    title = clean(doc.get("title"), terms)
    abstract = clean(doc.get("abstract"), terms)
    if terms.core.search(title) or terms.standalone_ai.search(title):
        return "publish"
    if doc.get("type") == "Notice" and ROUTINE.search(title):
        return "drop"
    mentions = len(terms.core.findall(abstract))
    return "publish" if mentions >= 2 else "review" if mentions == 1 else "drop"


def is_ai_action(doc: dict) -> bool:
    return decide(doc) == "publish"


def to_record(doc: dict) -> dict:
    info = doc.get("regulations_dot_gov_info") or {}
    return {
        "id": f"fr-{doc['document_number']}",
        "type": doc.get("type"),
        "subtype": doc.get("subtype"),
        "executive_order_number": doc.get("executive_order_number"),
        "title": doc.get("title"),
        "abstract": doc.get("abstract"),
        "agencies": [a.get("name") for a in doc.get("agencies") or [] if a.get("name")],
        "date": doc.get("signing_date") or doc.get("publication_date"),
        "published": doc.get("publication_date"),
        "url": doc.get("html_url"),
        "comments_count": info.get("comments_count"),
        "docket_id": info.get("docket_id"),
        "source": "Federal Register",
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2025-01-20")
    args = ap.parse_args()
    docs = fetch(date.fromisoformat(args.since), date.today())
    seen, records, review = set(), [], []
    for d in docs:
        if d["document_number"] in seen:
            continue
        seen.add(d["document_number"])
        verdict = decide(d)
        if verdict == "publish":
            records.append(to_record(d))
        elif verdict == "review":
            review.append(to_record(d))
    for rows, path in ((records, OUT), (review, REVIEW_OUT)):
        rows.sort(key=lambda r: r["published"] or "", reverse=True)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(seen)} documents matched the search; {len(records)} published, {len(review)} held for review")


if __name__ == "__main__":
    main()
