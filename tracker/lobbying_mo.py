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
from datetime import datetime, timezone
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


def ymd(m: re.Match | None) -> str | None:
    return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else None


def organizations(field: str) -> list[str]:
    """The organizations in one REPRESENTING or organization field: clients are separated by ";"."""
    return [o for o in (" ".join(x.split()) for x in field.split(";")) if o and not NOT_ORG.match(o)]


def house_forms(pdf: bytes, bill: str | None = None) -> tuple[list[tuple[str, str, str | None, str | None]], int]:
    """([(organization, position, lobbyist, date)], unreadable forms) from one PDF; only forms naming bill if given."""
    rows, unread = [], 0
    for page in PdfReader(io.BytesIO(pdf)).pages:
        text = page.extract_text() or ""
        if "WITNESS APPEARANCE FORM" not in text or (bill and not re.search(rf"\b{bill}\b", text)):
            continue  # a continuation page of someone's comments, or another bill
        kind = re.search(r"(BUSINESS/ORGANIZATION|REGISTERED LOBBYIST|INDIVIDUAL):", text)
        org = re.search(r"(?:BUSINESS/ORGANIZATION NAME|REPRESENTING):\s*(.*?)\s*TITLE:", text, re.S)
        org = " ".join(org.group(1).split()) if org else ""
        if not kind or kind.group(1) == "INDIVIDUAL" or not org or NOT_ORG.match(org):
            continue
        raw = page.get_contents().get_data()
        boxes, moves = [sorted({(float(x), float(y)) for x, y in r.findall(raw)}) for r in (BOX, MOVE)]
        ticked = [i for i, (x, y) in enumerate(boxes) if any(x <= a <= x + 9.75 and y <= b <= y + 9.75 for a, b in moves)]
        if len(boxes) != 3 or len(ticked) != 1:
            unread += 1
            continue
        name = re.search(r"WITNESS NAME:\s*(.*?)\s*(?:PHONE NUMBER|REPRESENTING|BUSINESS)", text, re.S)
        lobbyist = " ".join(name.group(1).split()) if kind.group(1) == "REGISTERED LOBBYIST" and name else None
        rows.append((org, STANCES[ticked[0]], lobbyist, ymd(re.search(rf"DATE:\s*{MDY}", text))))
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
        org = line.split(" - ", 1)[1].strip() if pos and " - " in line else ""
        if org and not NOT_ORG.match(org):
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
        return found
    for name in [n for n in nums if n.startswith("HB")] + ["SenateActList"]:
        r = f.get(f"{HOUSE}/xml/{code}-{name}.xml", ok404=True)
        found.update(bill_xml(r.content) if r is not None else {})
    return found


def build(bills_dir: Path, f: Fetcher) -> dict[str, list[dict]]:
    ids, found, missing, unread = index(bills_dir), {}, [], 0
    past = set(re.findall(r"xml/(\d{3})\.zip", f.get(f"{HOUSE}/XMLPastExports.html").text))

    def pdf(url: str, log: bool = True) -> bytes:
        """The PDF at url, or b"" for a dead link (the House answers some with HTTP 200 and an error page)."""
        r = f.get(url, ok404=True)
        if r is None or not r.content.startswith(b"%PDF"):
            missing.extend([url] if log else [])
            return b""
        return r.content

    def add(rid: str, org: str, pos: str, date: str | None, lobbyist: str | None, url: str) -> None:
        latest = found.setdefault(rid, {})
        for one in organizations(org):
            k = one.lower()
            if k not in latest or (date or "") >= (latest[k]["date"] or ""):
                latest[k] = {"organization": one, "position": pos, "date": date, "lobbyist": lobbyist, "source_url": url}

    for year in sorted({y for y, _, _ in ids}):
        for num, (urls, dates) in house_bills(f, year, sorted(f"{t}{n}" for y, t, n in ids if y == year), past).items():
            m = re.match(r"([A-Z]+)(\d+)$", num)
            rid, bill = m and ids.get((year, m.group(1), int(m.group(2)))), m and f"{m.group(1)} {m.group(2)}"
            for url in [u for u in urls if u and rid]:
                pdfs = [(url, pdf(url), None)]
                if not pdfs[0][1] and url.endswith("Testimony.pdf"):  # dateless Senate-bill link: see the docstring
                    alts = [f"{url[:-4]}{int(d[5:7])}-{int(d[8:10])}.pdf" for d in sorted(set(dates)) if d]
                    pdfs = [(a, body, bill) for a in alts if (body := pdf(a, log=False))]
                    if pdfs:
                        missing.remove(url)
                for u, body, only in [p for p in pdfs if p[1]]:
                    rows, bad = house_forms(body, only)
                    unread += bad
                    for org, pos, lobbyist, date in rows:
                        add(rid, org, pos, date, lobbyist, u)
        sbs = {n: ids[(year, "SB", n)] for y, t, n in ids if y == year and t == "SB"}
        page = f.get(f"{SENATE}/BillTracking/Bills/BillList?year={year}&session=R").text if sbs else ""
        billids = {int(n): b for b, n in re.findall(r"billid=(\d+)\"[^>]*>\s*SB (\d+)\s*</a>", page)}
        for n, rid in sorted((n, rid) for n, rid in sbs.items() if n in billids):
            html = f.get(f"{SENATE}/BillTracking/Bills/BillList?billId={billids[n]}&year={year}&handler=CommitteeMinutes").text
            if "Bill Witnesses" not in html and "No committee minutes data" not in html:
                raise SourceError(f"unexpected committee minutes page for SB {n} ({year})")
            for minute in sorted(set(re.findall(r"WitnessTestimonyReport&amp;year=\d+&amp;minuteId=(\d+)", html))):
                url = f"{SENATE}/BillTracking/Reports/Reports?handler=WitnessTestimonyReport&year={year}&minuteId={minute}"
                body = pdf(url)
                text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(body)).pages) if body else ""
                date, rows = senate_report(text)
                for org, pos in rows:
                    add(rid, org, pos, date, None, url)
    for msg in ([f"{unread} House witness forms skipped: the ticked box could not be read"] if unread else []) + \
            [f"no PDF at {u}; skipped" for u in missing]:
        print(f"Missouri: {msg}", file=sys.stderr)
    return {rid: sorted(v.values(), key=lambda r: r["organization"].lower()) for rid, v in sorted(found.items())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    try:
        by_bill = build(args.bills, Fetcher(requests.Session()))
    except (SourceError, PyPdfError, zipfile.BadZipFile, ET.ParseError, ValueError) as e:
        print(f"Missouri witness records unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    note = ("Positions are what witnesses marked at committee hearings: for, against or for information (neutral); "
            "people testifying for themselves are left out.")
    out = {"state": "MO", "source": "Missouri House witness appearance forms and Senate committee witness reports",
           "source_url": f"{HOUSE}/", "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"], "note": note, "by_bill": by_bill}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=args.out.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o644)  # mkstemp makes it owner-only
    os.replace(tmp, args.out)
    print(f"Missouri: {sum(len(v) for v in by_bill.values())} organization positions on {len(by_bill)} tracked bills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
