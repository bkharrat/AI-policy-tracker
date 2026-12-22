import json
from pathlib import Path

import pytest

from tracker import lobbying_tx as tx

FIXTURE = Path(__file__).parent / "fixtures" / "tx_witness_list_sample.htm"
# The Senate's list for HB 500 (2025) with its markup and Windows-1252 bytes unchanged and the witnesses' names replaced.
SENATE = Path(__file__).parent / "fixtures" / "tx_senate_witness_list_sample.htm"


def sides(rows):
    return {org: pos for org, pos, _ in rows}


def page(*lines):
    return "".join(f"<p>{l}</p>" for l in lines)


def test_parse_witness_list():
    date, rows = tx.parse(FIXTURE.read_text())
    assert date == "2025-03-26"
    rows = sides(rows)
    assert rows["Lone Star Policy Lab"] == rows["Small Biz Texas"] == "support"
    assert rows["Prairie Liberty Alliance"] == "oppose" and rows["TechGuild"] == "neutral"
    assert rows["City of Example"] == "support"  # registered, not testifying, still counts
    assert not any(o.lower() == "self" for o in rows)


def test_parse_senate_list():
    """Wrapped entries, cities after the organization, the written testimony mark and a date split over two lines."""
    date, rows = tx.parse(tx.decode(SENATE.read_bytes()))
    assert date == "2025-05-23"
    assert sides(rows) == {
        "Retired State Employees Association": "support",  # filed as "Retired State Employees Association, Pres."
        "Texas State Employees Union": "neutral", "Texans Care for Children": "neutral",
        "Texas Water Infrastructure Network": "neutral", "Texas Water Supply Partners": "neutral",  # neither gives a city
        "Texas Public Employees Association": "neutral",  # "((TPEA) Texas Public Employees Assoc.)"
        "Texas Parent to Parent": "neutral", "Lone Star Chapter Sierra Club": "neutral", "Legislative Budget Board": "neutral",
        "Port Houston": "support", "Texas Licensed Child Care Association": "support", "Texas 2036": "support",
        "Disability Rights Texas": "neutral", "Texas Juvenile Justice Department": "neutral",
        "Texas Comptroller of Public Accounts": "neutral", "Texas Water Development Board": "neutral",
        "Example Officers’ Union": "neutral", "The Arc of Texas": "neutral"}


def test_entries_across_wraps_and_pages():
    head = ["WITNESS LIST", "SB 20", "Senate Committee Report", "Criminal Justice"]
    lines = [*head, "March 4, 2025 - 8:00 AM", "ON:", "Roe, Ann Assistant Attorney General (Office of the Attorney General), Austin, TX,", "TX",
             "Registering, but not testifying:", "FOR:", "Poe, Al (Self) , Mont Belvieu, TX", "1", *head,
             "Doe, Jo Deputy Executive Director (Combined Law Enforcement", "Associations of Texas (CLEAT)), Fort", "Worth, TX", "2"]
    assert tx.entries(lines) == [
        ("neutral", "Roe, Ann Assistant Attorney General (Office of the Attorney General), Austin, TX, TX"),
        ("support", "Poe, Al (Self) , Mont Belvieu, TX"),
        ("support", "Doe, Jo Deputy Executive Director (Combined Law Enforcement Associations of Texas (CLEAT)), Fort Worth, TX")]
    # A city outside Texas with no state, then a parenthesis that never closes: neither swallows the next witness.
    assert [e for _, e in tx.entries(["ON:", "Roe, Ann (Guild), London", "Poe, Al (Example", "Union), Austin, TX", "Doe, Jo (League", "Fay, Di (Self)"])] == [
        "Roe, Ann (Guild), London", "Poe, Al (Example Union), Austin, TX", "Doe, Jo (League", "Fay, Di (Self)"]


def test_a_list_that_cannot_be_read_stops_the_run():
    top = ["WITNESS LIST", "HB 1", "Senate Committee Report", "Finance", "May 1, 2025 - 8:00 AM"]
    with pytest.raises(tx.SourceError, match="2 of 2 witnesses"):
        tx.parse(page(*top, "FOR:", "Roe, Ann - Example Guild, Austin, TX", "AGAINST:", "Poe, Al - Example Union, Austin, TX"))
    with pytest.raises(tx.SourceError, match="no For, Against or On"):
        tx.parse(page(*top, "In favor", "Roe, Ann (Example Guild), Austin, TX"))
    with pytest.raises(tx.SourceError, match="no hearing date"):
        tx.parse(page("WITNESS LIST", "FOR:", "Roe, Ann (Example Guild), Austin, TX"))
    # Only people speaking for themselves: readable, with no organization on it.
    assert tx.parse(page(*top, "FOR:", "Roe, Ann (Self) , Austin, TX")) == ("2025-05-01", [])


def test_names_kept_as_one_organization():
    rows = page("April 9, 2025", "On :", "Roe, Ann (Department of Informatin Resources)", "Poe, Al (Texas DIR)", "Doe, Jo (Self; Texas UU Justice Ministry)",
                "Lee, Kim (Texas Council of Administrators of Special Education, Amarillo ISD)", "Low, Max (TCASE)", "For :", "Fay, Di (The Texas Catholic Conference of Bishops)")
    date, rows = tx.parse(rows)
    assert [r["organization"] for r in tx.merge([(date, rows, "u")])] == [
        "Texas Catholic Conference of Bishops", "Texas Council of Administrators of Special Education",
        "Texas Department of Information Resources", "Texas Unitarian Universalist Justice Ministry"]


def test_merge_latest_hearing_and_earlier_side():
    house = ("2025-03-26", [("Guild", "oppose", False), ("Union", "neutral", False), ("League", "support", False)], "H")
    senate = ("2025-05-01", [("Guild", "neutral", False), ("Union", "support", False), ("Union", "oppose", True)], "S")
    rows = {r["organization"]: r for r in tx.merge([senate, house])}
    assert rows["Guild"] == {"organization": "Guild", "position": "neutral", "date": "2025-05-01", "lobbyist": None, "source_url": "S",
                             "earlier": {"position": "oppose", "until": "2025-03-26"}}
    assert rows["Union"]["position"] == "oppose" and "earlier" not in rows["Union"]  # its head counts over a member
    assert rows["League"]["date"] == "2025-03-26"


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
    assert rows["TechGuild"]["date"] == "2025-04-30"
    assert rows["Lone Star Policy Lab"]["source_url"] == "https://capitol.texas.gov/tlodocs/89R/witlistbill/html/HB00149S.htm"
    assert "tx-2027-hb-1" not in out


def test_main_reads_a_folder_and_refuses_to_lose_a_bill(tmp_path, capsys):
    bills, lists, out = tmp_path / "bills", tmp_path / "lists" / "89R", tmp_path / "tx.json"
    bills.mkdir(), lists.mkdir(parents=True)
    for n in (149, 500):
        (bills / f"tx-2025-hb-{n}.json").write_text(json.dumps({"id": f"tx-2025-hb-{n}", "identifier": f"HB{n}"}))
    (lists / "HB00149H.htm").write_text(FIXTURE.read_text())
    (lists / "HB00500S.HTM").write_bytes(SENATE.read_bytes())
    args = ["--bills", str(bills), "--out", str(out), "--input", str(tmp_path / "lists")]
    assert tx.main(args) == 0
    saved = json.loads(out.read_text())
    assert {k: len(v) for k, v in saved["by_bill"].items()} == {"tx-2025-hb-149": 8, "tx-2025-hb-500": 18}
    (lists / "HB00500S.HTM").unlink()
    assert tx.main(args) == 1 and json.loads(out.read_text()) == saved
    assert "tx-2025-hb-500" in capsys.readouterr().err
