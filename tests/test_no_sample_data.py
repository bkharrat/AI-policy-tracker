"""The published data must never hold the invented organizations that the tests use."""
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "ny_lobbying_reports.json"


def _sample_names() -> set[str]:
    rows = json.loads(FIXTURE.read_text())
    rows = rows if isinstance(rows, list) else rows["reports"]
    out = set()
    for r in rows:
        for k in ("beneficial_client_name", "contractual_client_name", "principal_lobbyist_name"):
            out |= {x.strip().casefold() for x in html.unescape(r.get(k) or "").split(";") if x.strip()}
    return out


def test_no_sample_organization_is_published():
    sample = _sample_names()
    assert "saranac civic fund" in sample  # the fixture still holds the invented names this test looks for
    ny = json.loads((ROOT / "data" / "state_lobbying" / "ny.json").read_text())
    found = {r["organization"] for rows in ny["by_bill"].values() for r in rows if r["organization"].casefold() in sample}
    assert not found, found
    orgs = json.loads((ROOT / "data" / "orgs.json").read_text())
    found = {n for o in orgs["orgs"] for n in [o["name"], *o["aka"]] if n.casefold() in sample}
    assert not found, found


def test_no_sample_federal_report_is_saved():
    uuid = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b")
    sample = {u for p in (ROOT / "tests" / "fixtures").glob("lda*") for u in uuid.findall(p.read_text())}
    assert sample
    saved = json.loads((ROOT / "data" / "state" / "lobbying.json").read_text())["filings"]
    assert not sample & set(saved)
