import json
from pathlib import Path

from tracker import lobbying_tx as tx

FIXTURE = Path(__file__).parent / "fixtures" / "tx_witness_list_sample.htm"


def test_parse_witness_list():
    date, rows = tx.parse(FIXTURE.read_text())
    assert date == "2025-03-26"
    assert ("Lone Star Policy Lab", "support") in rows and ("Small Biz Texas", "support") in rows
    assert ("Prairie Liberty Alliance", "oppose") in rows and ("TechGuild", "neutral") in rows
    assert ("City of Example", "support") in rows  # registered, not testifying, still counts
    assert not any(o.lower() == "self" for o, _ in rows)


def test_paths():
    assert tx.session_dir({"id": "tx-2025-hb-149"}) == "89R"
    assert tx.session_dir({"id": "tx-2025s1-hb-167"}) == "891"
    assert tx.session_dir({"id": "tx-2027-hb-12"}) == "90R"
    assert tx.bill_parts("HB149") == ("HB", 149) and tx.bill_parts("SJR 5") == ("SJR", 5)
    assert tx.range_dir("HB", 149) == "HB00100_HB00199" and tx.range_dir("SB", 7) == "SB00001_SB00099"


class FakeFtp:
    def __init__(self, html):
        self.html = html
        self.asked = []

    def ls(self, path):
        self.asked.append(path)
        return ["HB00149H.htm", "HB00149S.HTM", "HB00150H.htm"] if path.endswith("HB00100_HB00199") else []

    def get(self, path):
        html = self.html if path.endswith("H.htm") else self.html.replace("March 26, 2025", "April 30, 2025").replace(
            "Prairie Liberty Alliance)", "Prairie Liberty Alliance)</p><p>For :</p><p>Wu, Al (TechGuild)")
        return html


def test_build_keeps_latest_position(tmp_path):
    (tmp_path / "tx-2025-hb-149.json").write_text(json.dumps({"id": "tx-2025-hb-149", "identifier": "HB149"}))
    (tmp_path / "tx-2027-hb-1.json").write_text(json.dumps({"id": "tx-2027-hb-1", "identifier": "HB1"}))
    out = tx.build(tmp_path, FakeFtp(FIXTURE.read_text()))
    rows = {r["organization"]: r for r in out["tx-2025-hb-149"]}
    assert rows["TechGuild"]["position"] in ("support", "neutral") and rows["TechGuild"]["date"] == "2025-04-30"
    assert rows["Lone Star Policy Lab"]["source_url"].endswith(("HB00149H.htm", "HB00149S.HTM"))
    assert "tx-2027-hb-1" not in out
