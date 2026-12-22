"""Missouri: who testified for, against or for information on each tracked AI bill at committee hearings.

House: house.mo.gov's robots.txt bars bill pages and query strings and points to documents.house.mo.gov (Crawl-delay
20): xml/<code>.zip has a past session's bill XMLs (code 261 = 2026 regular session; see XMLPastExports.html), the
current one xml/<code>-HB112.xml and xml/<code>-SenateActList.xml. Their <WitnessFormsLink> PDFs (bills261/witnesses/
HB1747Testimony3-30.pdf) hold one WITNESS APPEARANCE FORM per page: BUSINESS/ORGANIZATION (organization in "BUSINESS/
ORGANIZATION NAME"), REGISTERED LOBBYIST ("REPRESENTING"; the witness is kept as lobbyist) or INDIVIDUAL (left out).
The stance is one of three drawn boxes, IN SUPPORT OF / IN OPPOSITION TO / FOR INFORMATIONAL PURPOSES, left to right:
9.75 pt squares in the content stream, the ticked one with a tick path ("x y m ...") inside it. SenateActList links
Senate bills' forms without the hearing date the files carry (SB1012Testimony.pdf is an error page,
SB1012Testimony5-12.pdf the PDF), so each House hearing date of the bill is tried, keeping only forms naming the bill.
Senate (robots.txt bars only /Trade/ and /DistrictWebApps/): BillTracking/Bills/BillList?year=2026&session=R gives
billids; BillList?billId=<id>&year=2026&handler=CommitteeMinutes links Reports/Reports?handler=WitnessTestimonyReport
&year=2026&minuteId=<n>, a PDF of "Name - Organization" lines under WITNESSES GIVING INFORMATION / FOR / AGAINST.

An organization heard more than once keeps its latest position; `earlier` holds the last hearing at which it was for
or against, when it has since only given information. A form on which a person represents only that person is left out.
The House's crawl delay makes a full read take about 20 minutes. MO_WITNESS_CACHE names an optional file that holds
what each House PDF said, saved after every one, so a run that is cut off goes on from there the next time.
Usage: python -m tracker.lobbying_mo [--bills data/bills] [--out data/state_lobbying/mo.json]
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests
from pypdf import PdfReader
from pypdf.errors import PyPdfError

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "state_lobbying" / "mo.json"
HOUSE, SENATE = "https://documents.house.mo.gov", "https://www.senate.mo.gov"
AGENT = "ai-policy-tracker"
HEADERS = {"User-Agent": f"{AGENT} (+https://github.com/bkharrat/AI-policy-tracker)"}
STANCES = ("support", "oppose", "neutral")  # the House form's boxes, left to right
SENATE_SECTIONS = {"GIVING INFORMATION": "neutral", "FOR": "support", "AGAINST": "oppose"}
NOT_ORG = re.compile(r"^(self|myself|none|n/?a|individual|citizen|private citizen|retired|state public advoca(?:te|cy))\.?$", re.I)
SIDES = ("support", "oppose")
# Witnesses who speak for an organization; they count over its members and other staff.
HEAD = re.compile(r"\b(president|ceo|chief|director|chair(man|woman|person)?|owner|counsel|government(al)? (affairs|relations))\b", re.I)
SETTLED = timedelta(days=30)  # forms are added for some days after a hearing; after this a PDF is not read again
CACHE_FORMAT = 1  # raise it when house_forms changes, so that saved PDFs are read again
# Missouri organizations that the forms spell in more than one way, by the name to show. Each spelling was read on a
# form or report; where two could be different bodies, the witness named beside them gives both.
SAME_ORG = {
    "Freedom Principle": ["Freedom Principle MO"],  # Byron Keelin
    "Missouri Association of Veterans Organizations": ["MAVO/VFW"],  # Troy Williams, its chairman, HB 970 and HB 2989
    "Missouri Attorney General's Office": ["Attorney General's Office"],
    "Missouri Chapter of the American Academy of Pediatrics": ["American Academy of Pediatrics"],  # Garrett Webb
    "Missouri Coalition Against Domestic & Sexual Violence": ["MO Coalition Against Domestic-Sexual Violence"],  # Tricia Workman
    "Missouri Department of Corrections": [],  # an empty list writes out "MO", "Natl", "Dept" and "Assoc."
    "Missouri Department of Revenue": ["Department of Revenue"],
    "Missouri Gaming Association": [],
    "Missouri Petroleum & Convenience Association (MPCA)": ["MPCA-MO Petroleum & Convenience Assoc"],  # Ron Leone
    "Missouri Psychological Association": ["MO Phychological Assocition", "MO Phycological Association"],  # SB 1444
    "MotoMart": ["Moto Mart", "Motomart/ FKGoil"],  # Kenneth D. Goins, HB 970 and HB 2989
    "National Alliance on Mental Illness - Missouri": ["Natl Alliance on Mental Illness"],  # Tyler Travers
    "National Association of Social Workers": [],
    "Synergy Services": ["Synergy Services- KC MO"],
    "Warrenton Oil Company": ["Warrenton Oil"],  # Leland Moloney
}
BOX, MOVE = re.compile(rb"([\d.]+) ([\d.]+) 9\.75 9\.75 re f\b"), re.compile(rb"(?<![\d.])([\d.]+) ([\d.]+) m\b")
MDY = r"(\d{1,2})/(\d{1,2})/(\d{4})"


class SourceError(Exception):
    """A download, robots.txt or format problem; the previous output is kept."""


class Fetcher:
    """GETs that obey each host's robots.txt and crawl delay (never faster than one request a second)."""

    def __init__(self, session: requests.Session):
        self.s, self.hosts, self.last = session, {}, {}

    def get(self, url: str, ok404: bool = False, robots: bool = False) -> requests.Response | None:
        host = urlparse(url).netloc
        if not robots and host not in self.hosts:
            rp, r = RobotFileParser(), self.get(f"https://{host}/robots.txt", robots=True)
            if r.status_code >= 500:  # RFC 9309: robots.txt unreachable, so stay away
                raise SourceError(f"https://{host}/robots.txt answered HTTP {r.status_code}")
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            self.hosts[host] = (rp, max(1.0, float(rp.crawl_delay(AGENT) or 0)))
        rp, delay = self.hosts.get(host, (None, 1.0))
        if rp and not rp.can_fetch(AGENT, url):
            raise SourceError(f"robots.txt disallows {url}")
        time.sleep(max(0.0, self.last.get(host, 0) + delay - time.monotonic()))
        try:
            r = self.s.get(url, headers=HEADERS, timeout=(30, 180))
        except requests.RequestException as e:
            raise SourceError(f"could not download {url}: {e}") from e
        self.last[host] = time.monotonic()
        if robots or r.status_code == 200:
            return r
        if r.status_code == 404 and ok404:
            return None
        raise SourceError(f"{url} answered HTTP {r.status_code}")


def same(name: str) -> str:
    """One key for one organization: "MO Chamber of Commerce" and "MISSOURI CHAMBER OF COMMERCE" are the same."""
    k = re.sub(r"[^a-z0-9]+", " ", re.sub(r"['’]", "", name.lower().replace("&", " and "))).strip()
    for short, full in (("mo", "missouri"), ("natl", "national"), ("assoc|assn", "association"), ("dept", "department")):
        k = re.sub(rf"\b({short})\b", full, k)
    return re.sub(r"^the ", "", k)


NAMES = {same(n): shown for shown, others in SAME_ORG.items() for n in [shown, *others]}


def ymd(m: re.Match | None) -> str | None:
    return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else None


def organizations(field: str) -> list[str]:
    """The organizations in one REPRESENTING or organization field: clients are separated by ";"."""
    return [o for o in (" ".join(x.split()) for x in field.split(";")) if o and not NOT_ORG.match(o)]


def house_forms(pdf: bytes, bill: str | None = None) -> tuple[list[tuple[str, str, str | None, str | None, bool]], int]:
    """([(organization, position, lobbyist, date, whether its lobbyist or head signed)], unreadable forms) from one PDF;
    only forms naming bill if given."""
    rows, unread = [], 0
    for page in PdfReader(io.BytesIO(pdf)).pages:
        text = page.extract_text() or ""
        if "WITNESS APPEARANCE FORM" not in text or (bill and not re.search(rf"\b{bill}\b", text)):
            continue  # a continuation page of someone's comments, or another bill
        kind = re.search(r"(BUSINESS/ORGANIZATION|REGISTERED LOBBYIST|INDIVIDUAL):", text)
        org = re.search(r"(?:BUSINESS/ORGANIZATION NAME|REPRESENTING):\s*(.*?)\s*TITLE:", text, re.S)
        org = " ".join(org.group(1).split()) if org else ""
        name = re.search(r"WITNESS NAME:\s*(.*?)\s*(?:PHONE NUMBER|REPRESENTING|BUSINESS)", text, re.S)
        name = " ".join(name.group(1).split()) if name else ""
        if not kind or kind.group(1) == "INDIVIDUAL" or not org or NOT_ORG.match(org) or same(org) == same(name):
            continue  # "REGISTERED LOBBYIST: Kendra Heiss, REPRESENTING: Kendra Heiss" is one person's own view
        raw = page.get_contents().get_data()
        boxes, moves = [sorted({(float(x), float(y)) for x, y in r.findall(raw)}) for r in (BOX, MOVE)]
        ticked = [i for i, (x, y) in enumerate(boxes) if any(x <= a <= x + 9.75 and y <= b <= y + 9.75 for a, b in moves)]
        if len(boxes) != 3 or len(ticked) != 1:
            unread += 1
            continue
        lobbyist = name if name and kind.group(1) == "REGISTERED LOBBYIST" else None
        title = re.search(r"TITLE:\s*(.*?)\s*ADDRESS:", text, re.S)
        rows.append((org, STANCES[ticked[0]], lobbyist, ymd(re.search(rf"DATE:\s*{MDY}", text)),
                     bool(lobbyist or title and HEAD.search(title.group(1)))))
    return rows, unread


def senate_report(text: str) -> tuple[str | None, list[tuple[str, str]]]:
    """(hearing date, [(organization, position)]) from the text of one Senate witness report."""
    rows, pos = [], None
    for line in text.splitlines():
        line = " ".join(line.split())
        m = re.match(r"WITNESSES (GIVING INFORMATION|FOR|AGAINST):?\s*(.*)$", line)
        if m:
            pos, line = SENATE_SECTIONS[m.group(1)], m.group(2)
        elif line.startswith("CHAIRMAN"):
            pos = None
        name, org = map(str.strip, line.split(" - ", 1)) if pos and " - " in line else ("", "")
        if org and not NOT_ORG.match(org) and same(org) != same(name):
            rows.append((org, pos))
    return ymd(re.search(rf"HEARING DATE:\s*{MDY}", text)), rows


def bill_xml(content: bytes) -> dict[str, tuple[list[str], list[str]]]:
    """{bill number: ([witness form URLs], [hearing dates])} from one House XML export file."""
    return {bi.findtext("BillNumber", "").strip(): ([w.findtext("WitnessFormsLink", "").strip() for w in bi.iter("Witness")],
                                                    [h.findtext("NoticeDate", "")[:10] for h in bi.iter("Hearings")])
            for bi in ET.fromstring(content).iter("BillInformation")}


def index(bills_dir: Path) -> dict[tuple[int, str, int], str]:
    """(session year, "HB"/"SB", number) -> record id, regular sessions only."""
    out = {}
    for p in sorted(Path(bills_dir).glob("mo-*.json")):
        rec = json.loads(p.read_text())
        s, m = re.match(r"(\d{4}) Regular Session$", rec.get("session") or ""), re.match(r"(HB|SB)(\d+)$", rec["identifier"])
        if s and m:
            out[(int(s.group(1)), m.group(1), int(m.group(2)))] = rec["id"]
    return out


def house_bills(f: Fetcher, year: int, nums: list[str], past: set[str]) -> dict[str, tuple[list[str], list[str]]]:
    code, found = f"{year % 100}1", {}
    if code in past:
        z = zipfile.ZipFile(io.BytesIO(f.get(f"{HOUSE}/xml/{code}.zip").content))
        for n in z.namelist():
            if re.match(rf"{code}-(HB\d+|SenateActList)\.xml$", n.rsplit("/", 1)[-1], re.I):
                found.update(bill_xml(z.read(n)))
        if absent := [n for n in nums if n.startswith("HB") and n not in found]:
            raise SourceError(f"tracked bills missing from the House's {year} export: {', '.join(absent)}")
        return found
    for name in [n for n in nums if n.startswith("HB")] + ["SenateActList"]:
        r = f.get(f"{HOUSE}/xml/{code}-{name}.xml", ok404=True)
        found.update(bill_xml(r.content) if r is not None else {})
    return found


class Cache:
    """What each House PDF said, by its address, in the file MO_WITNESS_CACHE names (nothing is kept without one)."""

    def __init__(self, path: str | None):
        self.path, self.pdfs = Path(path) if path else None, {}
        if self.path and self.path.exists():
            try:
                got = json.loads(self.path.read_text())
                self.pdfs = got["pdfs"] if got["format"] == CACHE_FORMAT else {}
            except (ValueError, KeyError, TypeError):
                print(f"Missouri: {self.path} could not be read; starting it again", file=sys.stderr)

    def get(self, url: str, heard: str | None) -> dict | None:
        """The saved reading of a PDF, unless forms may have been added since: heard is the bill's last hearing date."""
        got = self.pdfs.get(url)
        if got and heard and date.fromisoformat(got["read"]) >= date.fromisoformat(heard) + SETTLED:
            return got
        # A run that was cut off goes on where it stopped, also for a bill still being heard.
        return got if got and got["read"] == datetime.now(timezone.utc).date().isoformat() else None

    def put(self, url: str, entry: dict) -> dict:
        self.pdfs[url] = entry = {"read": datetime.now(timezone.utc).date().isoformat(), **entry}
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, {"format": CACHE_FORMAT, "pdfs": self.pdfs})
        return entry


def write_json(path: Path, data: dict) -> None:
    """Swap the whole file in at once, so a run that is cut off never leaves half of one."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o644)  # mkstemp makes it owner-only
    os.replace(tmp, path)


def merge(heard: list[dict]) -> list[dict]:
    """One row per organization from one bill's rows, each with `head`: its position at its latest hearing. When its people
    disagree on one day its lobbyist or head counts, then a later form over an earlier one."""
    latest: dict[str, dict] = {}
    for r in sorted(heard, key=lambda r: (r["date"] or "", r["head"])):
        row, old = {k: v for k, v in r.items() if k != "head"}, latest.get(same(r["organization"]))
        if old and row["position"] not in SIDES:
            if old["position"] in SIDES and (old["date"] or "") < (row["date"] or ""):
                row["earlier"] = {"position": old["position"], "until": old["date"]}
            elif "earlier" in old:
                row["earlier"] = old["earlier"]
        latest[same(r["organization"])] = row
    return sorted(latest.values(), key=lambda r: r["organization"].lower())


def build(bills_dir: Path, f: Fetcher, cache: Cache | None = None) -> dict[str, list[dict]]:
    ids, found, missing, unread, cache = index(bills_dir), {}, [], 0, cache or Cache(None)
    past = set(re.findall(r"xml/(\d{3})\.zip", f.get(f"{HOUSE}/XMLPastExports.html").text))

    def pdf(url: str) -> bytes:
        """The PDF at url, or b"" for a dead link (the House answers some with HTTP 200 and an error page)."""
        r = f.get(url, ok404=True)
        return b"" if r is None or not r.content.startswith(b"%PDF") else r.content

    def forms(url: str, heard: str | None, bill: str | None = None) -> dict:
        """{"dead": True} or {"rows": house_forms' rows, "unread": n} for one House PDF, from the cache when it can."""
        if got := cache.get(url, heard):
            return got
        body = pdf(url)
        rows, bad = house_forms(body, bill) if body else ([], 0)
        return cache.put(url, {"rows": rows, "unread": bad} if body else {"dead": True})

    def add(rid: str, org: str, pos: str, day: str | None, lobbyist: str | None, head: bool, url: str) -> None:
        for one in organizations(org):
            found.setdefault(rid, []).append({"organization": NAMES.get(same(one), one), "position": pos, "date": day,
                                              "lobbyist": lobbyist, "source_url": url, "head": head})

    for year in sorted({y for y, _, _ in ids}):
        for num, (urls, dates) in house_bills(f, year, sorted(f"{t}{n}" for y, t, n in ids if y == year), past).items():
            m = re.match(r"([A-Z]+)(\d+)$", num)
            rid, bill = m and ids.get((year, m.group(1), int(m.group(2)))), m and f"{m.group(1)} {m.group(2)}"
            days = sorted({d for d in dates if d})
            heard = days[-1] if days else None
            for url in [u for u in urls if u and rid]:
                read = [(url, forms(url, heard))]
                if read[0][1].get("dead") and url.endswith("Testimony.pdf"):  # dateless Senate-bill link: see the docstring
                    read = [(u, forms(u, heard, bill)) for u in (f"{url[:-4]}{int(d[5:7])}-{int(d[8:10])}.pdf" for d in days)]
                live = [(u, got) for u, got in read if not got.get("dead")]
                missing.extend([] if live else [url])
                for u, got in live:
                    unread += got["unread"]
                    for org, pos, lobbyist, day, head in got["rows"]:
                        add(rid, org, pos, day, lobbyist, head, u)
        sbs = {n: ids[(year, "SB", n)] for y, t, n in ids if y == year and t == "SB"}
        page = f.get(f"{SENATE}/BillTracking/Bills/BillList?year={year}&session=R").text if sbs else ""
        billids = {int(n): b for b, n in re.findall(r"billid=(\d+)\"[^>]*>\s*SB (\d+)\s*</a>", page)}
        # The list once came back short and every 2026 Senate hearing left the data without a word.
        if absent := sorted(set(sbs) - set(billids)):
            raise SourceError(f"tracked bills missing from the Senate's {year} bill list ({len(billids)} bills): "
                              + ", ".join(f"SB {n}" for n in absent))
        for n, rid in sorted(sbs.items()):
            html = f.get(f"{SENATE}/BillTracking/Bills/BillList?billId={billids[n]}&year={year}&handler=CommitteeMinutes").text
            if "Bill Witnesses" not in html and "No committee minutes data" not in html:
                raise SourceError(f"unexpected committee minutes page for SB {n} ({year})")
            for minute in sorted(set(re.findall(r"WitnessTestimonyReport&amp;year=\d+&amp;minuteId=(\d+)", html))):
                url = f"{SENATE}/BillTracking/Reports/Reports?handler=WitnessTestimonyReport&year={year}&minuteId={minute}"
                body = pdf(url)
                text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(body)).pages) if body else ""
                if "WITNESSES FOR" not in text:
                    raise SourceError(f"no witness report for SB {n} ({year}) at {url}")
                day, rows = senate_report(text)
                for org, pos in rows:
                    add(rid, org, pos, day, None, True, url)
    for msg in ([f"{unread} House witness forms skipped: the ticked box could not be read"] if unread else []) + \
            [f"no PDF at {u}; skipped" for u in missing]:
        print(f"Missouri: {msg}", file=sys.stderr)
    return {rid: merge(rows) for rid, rows in sorted(found.items())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    try:
        by_bill = build(args.bills, Fetcher(requests.Session()), Cache(os.environ.get("MO_WITNESS_CACHE")))
        saved = json.loads(args.out.read_text())["by_bill"] if args.out.exists() else {}
        # Published hearings stay up, so a tracked bill that has lost all of its rows means part of a site was not read.
        if lost := sorted(b for b in saved if b not in by_bill and (args.bills / f"{b}.json").exists()):
            raise SourceError(f"no positions now on {', '.join(lost)}, which had some; if that is right, take them out of {args.out}")
    except (SourceError, PyPdfError, zipfile.BadZipFile, ET.ParseError, ValueError) as e:
        print(f"Missouri witness records unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    note = ("Positions are what witnesses marked at committee hearings: for, against or for information (neutral); "
            "people testifying for themselves are left out. An organization heard more than once shows its latest position.")
    out = {"state": "MO", "source": "Missouri House witness appearance forms and Senate committee witness reports",
           "source_url": f"{HOUSE}/", "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"], "note": note, "by_bill": by_bill}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.out, out)
    print(f"Missouri: {sum(len(v) for v in by_bill.values())} organization positions on {len(by_bill)} tracked bills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
