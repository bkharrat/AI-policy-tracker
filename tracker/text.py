"""Download the latest text of each candidate bill, only when a new version appears.

First choice is the state's own link (free); if that fails, LegiScan's getBillText
(one query). Text is cached in raw/text/ (not committed); data/state/text_index.json
records which document each cached text came from.

Usage: python -m tracker.text
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

import requests

from .quota import OverBudget, Quota

ROOT = Path(__file__).resolve().parent.parent
BILLS = ROOT / "raw" / "legiscan" / "bills"
TEXT = ROOT / "raw" / "text"
INDEX = ROOT / "data" / "state" / "text_index.json"
LS_STATE = ROOT / "data" / "state" / "legiscan.json"
TIME_LIMIT = int(os.environ.get("TEXT_TIME_LIMIT_SECONDS", "3000"))
LEGISCAN_TEXT_CALLS = int(os.environ.get("LEGISCAN_TEXT_CALLS", "1500"))  # ceiling per run; tracker/quota.py paces the month
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ai-policy-tracker/0.1; +https://github.com/bkharrat/AI-policy-tracker)"}
MIMES = {1: "text/html", 2: "application/pdf"}


def latest_doc(bill: dict) -> dict | None:
    texts = [t for t in bill.get("texts") or [] if int(t.get("mime_id") or 0) in MIMES]
    return sorted(texts, key=lambda t: (t.get("date") or "", t.get("doc_id") or 0))[-1] if texts else None


def extract_text(content: bytes, media_type: str) -> str:
    if media_type == "application/pdf" or content[:4] == b"%PDF":
        from pypdf import PdfReader

        return "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(content)).pages)
    from bs4 import BeautifulSoup

    return BeautifulSoup(content, "html.parser").get_text(" ")


def from_state_site(doc: dict) -> str:
    url = doc.get("state_link")
    if not url:
        return ""
    r = requests.get(url, headers=HEADERS, timeout=40)
    r.raise_for_status()
    return extract_text(r.content, MIMES[int(doc["mime_id"])])


class QuotaHit(Exception):
    pass


def from_legiscan(doc: dict, key: str, quota: Quota) -> str:
    quota.take()
    r = requests.get("https://api.legiscan.com/", params={"key": key, "op": "getBillText", "id": doc["doc_id"]}, timeout=90)
    r.raise_for_status()
    data = r.json()
    if data.get("status") != "OK":
        if "maximum query count" in str(data):
            quota.legiscan_refusal(str(data))
            raise QuotaHit()
        raise RuntimeError(str(data)[:200])
    t = data.get("text") or {}
    return extract_text(base64.b64decode(t.get("doc") or b""), t.get("mime") or MIMES[int(doc["mime_id"])])


def main() -> None:
    TEXT.mkdir(parents=True, exist_ok=True)
    index = json.loads(INDEX.read_text()) if INDEX.exists() else {}
    candidates = json.loads(LS_STATE.read_text()).get("candidates", {}) if LS_STATE.exists() else {}
    key = os.environ.get("LEGISCAN_API_KEY", "")
    todo = []
    today = date.today().isoformat()
    week_ago = (date.today() - timedelta(days=7)).isoformat()
    for bid in candidates:
        path = BILLS / f"{bid}.json"
        if not path.exists():
            continue
        doc = latest_doc(json.loads(path.read_text()))
        if not doc:
            continue
        known = index.get(bid)
        if known and known.get("doc_id") == doc["doc_id"]:
            if known.get("ok") and (TEXT / f"{bid}.txt").exists():
                continue
            if not known.get("ok") and known.get("at", "") > week_ago:  # unreadable: tried again once a week
                continue
        todo.append((bid, doc))

    start, ok_n, fail_n, ls_calls = time.monotonic(), 0, 0, 0

    def work(bid: str, doc: dict) -> tuple[str, dict, str, str]:
        try:
            text = from_state_site(doc)
            if len(text.strip()) > 200:
                return bid, doc, text, "state"
        except Exception:
            pass
        return bid, doc, "", "retry"

    retry = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(work, bid, doc) for bid, doc in todo]
        for f in as_completed(futures):
            bid, doc, text, how = f.result()
            if how == "state":
                (TEXT / f"{bid}.txt").write_text(text)
                index[bid] = {"doc_id": doc["doc_id"], "date": doc.get("date"), "ok": True, "via": "state", "chars": len(text), "at": today}
                ok_n += 1
            else:
                retry.append((bid, doc))
            if time.monotonic() - start > TIME_LIMIT:
                pool.shutdown(wait=False, cancel_futures=True)  # a plain break would still wait for every queued download
                break

    quota = Quota("legiscan", run_cap=LEGISCAN_TEXT_CALLS) if key else None
    for bid, doc in retry:  # state site failed: one LegiScan query each, within the shared monthly budget
        if not quota or quota.left <= 0 or time.monotonic() - start > TIME_LIMIT:
            break
        try:
            text = from_legiscan(doc, key, quota)
            good = len(text.strip()) > 200
        except (OverBudget, QuotaHit):
            break  # not this bill's fault: leave it for the next run, unrecorded
        except Exception:
            text, good = "", False
        ls_calls += 1
        if good:
            (TEXT / f"{bid}.txt").write_text(text)
            ok_n += 1
        else:
            fail_n += 1
        index[bid] = {"doc_id": doc["doc_id"], "date": doc.get("date"), "ok": good, "via": "legiscan", "chars": len(text), "at": today}

    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(index, indent=0, sort_keys=True))
    if quota:
        quota.save()
    print(f"Bill text: {len(todo)} needed, {ok_n} read, {fail_n} unreadable, {ls_calls} via LegiScan, {len(todo) - ok_n - fail_n} left for next run")


if __name__ == "__main__":
    main()
