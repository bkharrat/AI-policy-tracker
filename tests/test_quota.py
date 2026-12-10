import json
from datetime import datetime, timezone

import pytest

from tracker import quota
from tracker.quota import OverBudget, Quota


def at(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def spend(api: str, n: int, now: datetime, cap=None) -> Quota:
    q = Quota(api, run_cap=cap, now=now)
    for _ in range(min(n, q.allowed)):
        q.take()
    q.save()
    return q


def test_month_start_allows_a_catch_up_but_keeps_every_later_night_covered():
    q = Quota("legiscan", now=at("2027-01-01T08:23:00"))
    # 9,000 usable; 30 more nights keep 150 each, so 4,500 could go today, capped at 4,000 a run.
    assert q.allowed == 4_000


def test_reruns_cannot_starve_the_rest_of_the_month():
    day = at("2027-01-01T08:23:00")
    spend("legiscan", 4_000, day)
    second = spend("legiscan", 10_000, day)
    assert second.allowed == 500  # 5,000 left, 4,500 held back for the 30 nights to come
    assert Quota("legiscan", now=day).allowed == 0
    # Every later night still gets its share.
    used = 4_500
    for d in range(2, 32):
        q = spend("legiscan", 10_000, at(f"2027-01-{d:02d}T08:23:00"))
        assert q.allowed >= 150
        used += q.allowed
    assert used <= 9_000


def test_a_quiet_month_lets_unspent_calls_roll_forward():
    spend("legiscan", 70, at("2027-01-01T08:23:00"))
    q = Quota("legiscan", now=at("2027-01-30T08:23:00"))
    assert q.allowed == 4_000  # nearly the whole month is unspent


def test_legiscan_refusal_stops_every_run_until_the_first():
    q = Quota("legiscan", now=at("2026-12-09T23:34:00"))
    q.take()
    q.legiscan_refusal("API key has exceeded maximum query count for December 2026 (10,241 of 10,000); limit resets January 1st")
    with pytest.raises(OverBudget):
        q.take()
    q.save()
    led = json.loads((quota.DIR / "legiscan.json").read_text())
    assert led["months"]["2026-12"] == 10_241 and led["exhausted_until"] == "2027-01-01T00:00:00Z"
    assert Quota("legiscan", now=at("2026-12-31T08:23:00")).allowed == 0
    assert Quota("legiscan", now=at("2027-01-01T08:23:00")).allowed == 4_000


def test_daily_limit_is_shared_by_every_run_that_day():
    day = at("2027-01-05T08:00:00")
    spend("openstates", 120, day, cap=120)
    assert Quota("openstates", now=day).allowed == 115  # 250 less a reserve of 15, less 120
    spend("openstates", 500, day)
    assert Quota("openstates", now=day).allowed == 0
    assert Quota("openstates", now=at("2027-01-06T08:00:00")).allowed == 235


def test_hourly_limit_counts_runs_in_the_last_hour():
    spend("congress", 3_000, at("2027-01-05T08:00:00"))
    assert Quota("congress", now=at("2027-01-05T08:30:00")).allowed == 1_000
    assert Quota("congress", now=at("2027-01-05T09:01:00")).allowed == 3_000


def test_saving_twice_does_not_double_count():
    q = Quota("govinfo", now=at("2027-01-05T08:00:00"))
    for _ in range(7):
        q.take()
    q.save()
    q.save()
    assert json.loads((quota.DIR / "govinfo.json").read_text())["days"]["2027-01-05"] == 7


def test_a_run_that_makes_no_calls_writes_nothing():
    Quota("lda", now=at("2027-01-05T08:00:00")).save()
    assert not (quota.DIR / "lda.json").exists()


def test_report_lists_every_api():
    out = quota.report(now=at("2027-01-05T08:00:00"))
    for api in quota.LIMITS:
        assert f"| {api} |" in out


class _Resp:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


def test_legiscan_client_stops_after_the_quota_error_and_the_next_run_makes_no_calls(monkeypatch):
    from tracker import legiscan as ls
    sent = []
    error = {"status": "ERROR", "alert": {"message": "API key has exceeded maximum query count for December 2026 (10,241 of 10,000)"}}

    class Session:
        def mount(self, *a):
            pass

        def get(self, *a, **k):
            sent.append(k["params"]["op"])
            return _Resp(error)

    monkeypatch.setattr(ls.requests, "Session", Session)
    c = ls.Client("key")
    with pytest.raises(ls.Budget):
        c.get("getMasterList", id=1)
    c.quota.save()
    again = ls.Client("key")
    with pytest.raises(ls.Budget):
        again.get("getMasterList", id=1)
    assert sent == ["getMasterList"]  # one call in the first run, none in the second
