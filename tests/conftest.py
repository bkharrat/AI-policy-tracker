import os

import pytest

from tracker import quota


@pytest.fixture(autouse=True)
def _no_run_caches(monkeypatch):
    """The data jobs set cache paths for the slow state sources (NY_LOBBY_CACHE and the like); tests must never read
    or write them. On December 9, 2026 a test run wrote its invented New York filings into the real cache, and six
    of them were published as if they were real until December 22."""
    for var in [v for v in os.environ if v.endswith("_CACHE")]:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _temp_api_ledgers(tmp_path, monkeypatch):
    """API usage ledgers go to a temp dir in tests, never data/state/usage."""
    monkeypatch.setattr(quota, "DIR", tmp_path / "usage")
