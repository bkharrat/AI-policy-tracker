import json
from datetime import date, timedelta

from tracker import text


def tried(tmp_path, monkeypatch, last_try):
    """Whether a bill whose text was unreadable on last_try is downloaded again today."""
    bills = tmp_path / "bills"
    bills.mkdir()
    (bills / "7.json").write_text(json.dumps({"texts": [{"doc_id": 5, "mime_id": 1, "date": "2026-02-01", "state_link": "https://x"}]}))
    (tmp_path / "ls.json").write_text(json.dumps({"candidates": {"7": {}}}))
    (tmp_path / "index.json").write_text(json.dumps({"7": {"doc_id": 5, "ok": False, **({"at": last_try} if last_try else {})}}))
    calls = []
    for name, value in {"BILLS": bills, "LS_STATE": tmp_path / "ls.json", "INDEX": tmp_path / "index.json",
                        "TEXT": tmp_path / "text", "from_state_site": lambda doc: calls.append(doc) or "x" * 300}.items():
        monkeypatch.setattr(text, name, value)
    monkeypatch.delenv("LEGISCAN_API_KEY", raising=False)
    text.main()
    return bool(calls)


def test_unreadable_text_waits_a_week_before_another_try(tmp_path, monkeypatch):
    assert not tried(tmp_path, monkeypatch, (date.today() - timedelta(days=2)).isoformat())


def test_unreadable_text_is_tried_again_after_a_week(tmp_path, monkeypatch):
    assert tried(tmp_path, monkeypatch, (date.today() - timedelta(days=8)).isoformat())


def test_old_failures_without_a_date_are_tried_again(tmp_path, monkeypatch):
    assert tried(tmp_path, monkeypatch, None)
