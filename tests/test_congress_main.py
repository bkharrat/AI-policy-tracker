import json

from tracker import congress

LISTED = [{"type": "HR", "number": 1, "updateDate": "2026-12-01", "title": "A bill"},
          {"type": "HR", "number": 2, "updateDate": "2026-12-01", "title": "Another bill"}]


class FakeClient:
    calls = 0

    def __init__(self, key):
        pass


def run(tmp_path, monkeypatch, build):
    bills, state = tmp_path / "bills", tmp_path / "congress.json"
    bills.mkdir()
    (bills / "us-119-hr-2.json").write_text(json.dumps({"id": "us-119-hr-2", "tier": 1}))
    monkeypatch.setenv("CONGRESS_API_KEY", "test")
    for name, value in {"Client": FakeClient, "list_bills": lambda c: LISTED, "govinfo_hits": lambda key: {("HR", "1"), ("HR", "2")},
                        "build": build, "BILLS": bills, "STATE_FILE": state, "apply_overrides": lambda: None,
                        "load_overrides": lambda: {}}.items():
        monkeypatch.setattr(congress, name, value)
    congress.main()
    return bills, json.loads(state.read_text())


def test_a_failed_bill_is_skipped_and_tried_again_next_run(tmp_path, monkeypatch):
    def build(c, item, previous, today, overrides):
        if item["number"] == 1:
            raise RuntimeError("text could not be downloaded")
        return None, 0, "no AI"

    _, state = run(tmp_path, monkeypatch, build)
    assert "us-119-hr-1" not in state["seen_update"]  # not marked seen: the next run reads it again
    assert "us-119-hr-2" in state["seen_update"]  # the bills after it were still processed


def test_a_published_bill_the_rules_now_find_unclear_comes_off(tmp_path, monkeypatch):
    bills, _ = run(tmp_path, monkeypatch, lambda c, item, previous, today, overrides: (None, "review", "unclear"))
    assert not (bills / "us-119-hr-2.json").exists()
