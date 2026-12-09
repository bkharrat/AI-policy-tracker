"""Offline check of the LegiScan flow with a fake API."""
import json

import tracker.legiscan as ls


class FakeClient:
    calls = 0

    def get(self, op, **p):
        self.calls += 1
        if op == "getSessionList":
            return {"sessions": [{"session_id": 1, "year_start": 2025, "year_end": 2026, "session_name": "2025-2026"},
                                 {"session_id": 9, "year_start": 2023, "year_end": 2024}] if p["state"] == "CA" else []}
        if op == "getMasterList":
            return {"masterlist": {"session": {"session_id": 1},
                                   "0": {"bill_id": 11, "number": "SB1", "change_hash": "h1", "title": "Artificial intelligence: chatbots", "description": ""},
                                   "1": {"bill_id": 12, "number": "SB2", "change_hash": "h2", "title": "Water rights", "description": "Irrigation."}}}
        if op == "getSearchRaw":
            return {"searchresult": {"summary": {"page_total": 1}, "results": [{"bill_id": 13, "change_hash": "h3"}, {"bill_id": 99, "change_hash": "h9"}]}}
        if op == "getBill":
            bid = int(p["id"])
            return {"bill": {"bill_id": bid, "state": "US" if bid == 99 else "CA", "change_hash": f"h{bid % 10}", "bill_number": f"SB{bid}"}}
        raise AssertionError(op)


def test_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, "BILLS", tmp_path / "bills")
    monkeypatch.setattr(ls, "STATE_FILE", tmp_path / "state.json")
    c, state = FakeClient(), {}
    by_title, total = ls.scan(c, state)
    assert total == 2 and set(by_title) == {"11"}
    assert [s["session_id"] for s in state["sessions"]] == [1]  # 2023-2024 session dropped
    hits = ls.search_candidates(c, full=False)
    n = ls.refresh(c, state, {**hits, **by_title})
    assert n == 2 and "99" in state["out_of_scope_bills"]  # Congress bill from search skipped
    before = c.calls
    assert ls.refresh(c, state, {"11": "h1", "13": "h3"}) == 0 and c.calls == before  # unchanged: no calls
