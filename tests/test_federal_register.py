import json
import sys

from tracker import federal_register as fr

EO = {"document_number": "2025-0001", "type": "Presidential Document", "title": "Sustaining American Leadership",
      "raw_text_url": "https://example.gov/eo.txt", "publication_date": "2025-01-23"}


def run(tmp_path, monkeypatch, published_before):
    out = tmp_path / "actions.json"
    out.write_text(json.dumps([{"id": i} for i in published_before]))
    saved = {}
    monkeypatch.setattr(fr, "OUT", out)
    monkeypatch.setattr(fr, "fetch", lambda since, until: [EO])
    monkeypatch.setattr(fr, "full_text", lambda doc, session: None)  # the text download failed
    monkeypatch.setattr(fr, "write", lambda records, review, overrides: saved.update(records=records))
    monkeypatch.setattr(sys, "argv", ["federal_register"])
    fr.main()
    return [r["id"] for r in saved["records"]]


def test_failed_text_download_keeps_a_published_order(tmp_path, monkeypatch):
    assert run(tmp_path, monkeypatch, ["fr-2025-0001"]) == ["fr-2025-0001"]


def test_failed_text_download_does_not_publish_a_new_order(tmp_path, monkeypatch):
    assert run(tmp_path, monkeypatch, []) == []
