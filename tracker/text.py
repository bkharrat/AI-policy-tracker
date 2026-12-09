"""Download the latest text of each candidate bill, only when a new version appears.

Text is cached in raw/text/ (not committed). data/state/text_index.json records which
version each cached text came from, so unchanged bills are never downloaded twice.

Usage: python -m tracker.text
"""
from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
RAW_BILLS = ROOT / "raw" / "openstates"
TEXT = ROOT / "raw" / "text"
INDEX = ROOT / "data" / "state" / "text_index.json"
MAX_FETCHES = int(os.environ.get("TEXT_MAX_FETCHES", "900"))
TIME_LIMIT = int(os.environ.get("TEXT_TIME_LIMIT_SECONDS", "2700"))
HEADERS = {"User-Agent": "ai-policy-tracker/0.1 (+https://github.com/bkharrat/AI-policy-tracker)"}


def latest_link(bill: dict) -> tuple[str, str, str] | None:
    """(url, media_type, version_date) of the newest version, preferring HTML over PDF."""
    versions = sorted(bill.get("versions") or [], key=lambda v: v.get("date") or "")
    for v in reversed(versions):
        links = v.get("links") or []
        for wanted in ("text/html", "application/pdf"):
            for link in links:
                if (link.get("media_type") or "").startswith(wanted):
                    return link["url"], wanted, v.get("date") or ""
    return None


def extract_text(content: bytes, media_type: str) -> str:
    if media_type == "application/pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    from bs4 import BeautifulSoup

    return BeautifulSoup(content, "html.parser").get_text(" ")


def main() -> None:
    TEXT.mkdir(parents=True, exist_ok=True)
    index = json.loads(INDEX.read_text()) if INDEX.exists() else {}
    session = requests.Session()
    session.headers.update(HEADERS)
    start, fetched, failed = time.monotonic(), 0, 0
    bills = sorted(RAW_BILLS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in bills:
        if fetched >= MAX_FETCHES or time.monotonic() - start > TIME_LIMIT:
            break
        slug = path.stem
        link = latest_link(json.loads(path.read_text()))
        if not link:
            continue
        url, media_type, vdate = link
        known = index.get(slug)
        if known and known.get("url") == url and (known.get("ok") is False or (TEXT / f"{slug}.txt").exists()):
            continue  # same version already handled (or known to be unreadable)
        fetched += 1
        try:
            r = session.get(url, timeout=45)
            r.raise_for_status()
            text = extract_text(r.content, media_type)
            ok = len(text.strip()) > 200
            if ok:
                (TEXT / f"{slug}.txt").write_text(text)
        except Exception as exc:  # unreachable site, bad PDF: fall back to title and abstract
            ok, text = False, ""
            failed += 1
            print(f"text failed for {slug}: {type(exc).__name__}")
        index[slug] = {"url": url, "version_date": vdate, "ok": ok, "chars": len(text)}
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(index, indent=0, sort_keys=True))
    print(f"Bill text: {fetched} downloaded, {failed} failed")


if __name__ == "__main__":
    main()
