import pytest

from tracker import quota


@pytest.fixture(autouse=True)
def _no_run_caches(monkeypatch):
    """The nightly job sets cache paths for the slow state sources; tests must never read or write them."""
    for var in ("IL_SLIPS_CACHE", "NY_LOBBY_CACHE", "CA_ANALYSIS_CACHE"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _temp_api_ledgers(tmp_path, monkeypatch):
    """API usage ledgers go to a temp dir in tests, never data/state/usage."""
    monkeypatch.setattr(quota, "DIR", tmp_path / "usage")
