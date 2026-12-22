"""Texas: who testified or registered for, against or neutral ("on") on each tracked AI bill.

Source: committee witness lists, published by the Texas Legislature on its anonymous FTP site (the
bulk channel it names for automated use; its web pages disallow robots):
  ftp://ftp.legis.state.tx.us/bills/<session>/witlistbill/html/<house_bills|senate_bills|...>/
      <HB00100_HB00199>/HB00149H.htm   (House committee hearing; ...S.htm for the Senate committee)
Sessions: 89R is the 2025 regular session, 891 and 892 the 2025 special sessions. Each file lists
"For", "Against" and "On" witnesses, for those who testified, those "Registering, but not testifying" and, in
the Senate, those "Providing written testimony". The two chambers write an entry differently:
  House:   Hunt, Ray (Self; Houston Police Officers’ Union)
  Senate:  Reed, Cyrus   Legislative and Conservation Director  (also providing written testimony)
           (Lone Star Chapter Sierra Club), Austin, TX              (one entry, wrapped over two paragraphs)
These lists come with a committee report, so a bill that was heard and never voted out of committee has none.
FTP needs a network that allows it (GitHub Actions does). Elsewhere, --input reads lists already downloaded, as
DIR/<session>/HB00149H.htm.

An organization heard more than once keeps its latest position; `earlier` holds the last hearing at which it was
for or against, when it has since only testified "on" the bill.

Output: data/state_lobbying/tx.json (contract: docs/state-lobbying-module-spec.md).
Usage: python -m tracker.lobbying_tx [--bills data/bills] [--out data/state_lobbying/tx.json] [--input DIR]
"""
from __future__ import annotations

import argparse
import ftplib
import io
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
HOST = "ftp.legis.state.tx.us"
WEB = "https://capitol.texas.gov/tlodocs"
OUT = ROOT / "data" / "state_lobbying" / "tx.json"
DIRS = {"HB": "house_bills", "SB": "senate_bills", "HJR": "house_joint_resolutions", "SJR": "senate_joint_resolutions",
        "HCR": "house_concurrent_resolutions", "SCR": "senate_concurrent_resolutions"}
POSITIONS = {"for": "support", "against": "oppose", "on": "neutral"}
SIDES = ("support", "oppose")
NOT_ORGS = re.compile(r"^(self|myself|none|n/?a|retired|citizen|private citizen|individual)$", re.I)
MONTH_DATE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}), (\d{4})")
WRITTEN = re.compile(r"\(also providing written testimony\)", re.I)
NEW_ENTRY = re.compile(r"^[^(),]+, [^()]+\(")  # "Shelley, Adrian Texas Director (": the start of another witness
# The office a witness holds, typed after the organization: "Retired State Employees Association, Pres."
OFFICE = re.compile(r",\s*(vice )?(president|pres|chair(man|woman|person)?|(executive )?director|ceo|treasurer|secretary|member)\.?$", re.I)
# Witnesses who speak for an organization, by the title the Senate prints; they count over its other people.
HEAD = re.compile(r"\b(president|ceo|chief|director|counsel|government(al)? (affairs|relations)|legislative)\b", re.I)
NOTE = ("For, against or neutral (\"on\") as recorded on the Legislature's witness lists, by people who testified, registered or "
        "sent written testimony for an organization at a House or Senate committee hearing. A bill's list comes out with the "
        "committee's report, so a bill that was heard but never voted out of committee shows no positions here.")

# Texas organizations that the lists spell in more than one way, by the name to show. Each spelling was read in the
# lists; where two could be different bodies, the witness named beside them gives both.
SAME_ORG = {
    "AARP Texas": ["AARP TX"],  # Andrea Earl, on both lists for SB 2373
    "Coalition For The Future": ["Coaliton For The Future"],
    "Dallas County Criminal District Attorney's Office": ["Dallas Criminal District Attorney John Creuzot"],  # sent an assistant
    "Dallas Police Association": ["Dallas Police Assoc"],
    "Harris County Ballot Security": [],  # an empty list only fixes the capitals or drops initials
    "Harris County Deputies' Organization FOP #39": ["Harris County Deputies Organization FOP #39", "Harris County Deputies' Organization FOP#39"],
    "Harris County District Attorney's Office": ["Office of Harris County District Attorney Sean Teare"],
    "Health and Human Services Commission": [],
    "Houston Police Officers' Union": ["Hoston Police Officers' Union"],  # Ray Hunt
    "Not On Our Watch Texas": ["Not On Our Watch"],  # Andrea Sparks, HB 449 and SB 441
    "Office of the Attorney General": ["Attorney General"],  # Brody Burks, SB 441 and SB 442
    "Sheriffs' Association of Texas": ["Sheriffs Association of Texas"],  # Brian Hawthorne
    "Texas Association of Community Schools": ["Texas Association Community Schools"],
    "Texas Association of School Boards": ["TASB"],
    "Texas Catholic Conference of Bishops": [],
    "Texas Coalition for Patients": [],
    "Texas College of Emergency Physicians": [],
    "Texas Council of Administrators of Special Education": ["TCASE", "Texas Council of Administrators of Special Education, Amarillo ISD"],
    "Texas Department of Information Resources": ["Department of Informatin Resources", "Department of Information Resources",
                                                  "Dept of Information Resources", "Texas Dept of Information Resources", "Texas DIR"],
    "Texas Department of Public Safety": ["Department of Public Safety"],  # David Dixon, HB 366 and HB 421
    "Texas Education Agency": ["TEA"],
    "Texas Family Project": ["Texad Family Project"],  # Brady Gray, HB 581 and SB 747
    "Texas Health Resources": [],
    "Texas Medical Association": ["Texas medical assoc"],
    "Texas Municipal Police Association (TMPA)": ["TMPA"],  # John Wilkerson
    "Texas Police Chiefs Association": ["Texas Police Chiefs Assosciation"],
    "Texas Public Employees Association": ["(TPEA) Texas Public Employees Assoc."],
    "Texas Radiological Society": [],
    "Texas Retired Teachers Association": [],
    "Texas Society of Pathologists": [],
    "Texas Unitarian Universalist Justice Ministry": ["Texas UU Justice Ministry", "TXUUJM"],
    "True Texas Project": [],
}


class SourceError(Exception):
    """The lists could not be read, or do not look as they should; the previous output is kept."""


def same(name: str) -> str:
    """One key for one organization: "The Texas Catholic Conference of Bishops", "Children’s Hospital ..." and
    "Texas Health Resources (THR)" match their plain spellings."""
    k = " ".join(name.lower().replace("’", "'").split())
    return re.sub(r"^the | \([a-z]+\)$", "", k)


NAMES = {same(n): shown for shown, others in SAME_ORG.items() for n in [shown, *others]}


def session_dir(record: dict) -> str | None:
    """'89R' for tx-2025-..., '891' / '892' for the 2025 special sessions, '90R' for 2027 prefiles."""
    m = re.match(r"tx-(\d{4})(?:s(\d))?-", record["id"])
    if not m:
        return None
    leg = 89 + (int(m.group(1)) - 2025) // 2
    return f"{leg}{m.group(2)}" if m.group(2) else f"{leg}R"


def bill_parts(identifier: str) -> tuple[str, int] | None:
    m = re.fullmatch(r"([A-Z]+)\s*0*(\d+)", identifier.replace(" ", "").upper())
    return (m.group(1), int(m.group(2))) if m and m.group(1) in DIRS else None


def range_dir(kind: str, n: int) -> str:
    lo = max(1, n // 100 * 100)
    hi = n // 100 * 100 + 99
    return f"{kind}{lo:05d}_{kind}{hi:05d}"


def paragraphs(html: str) -> list[str]:
    """The text of each paragraph on one line. Word breaks a paragraph's text and tags anywhere, even inside a date."""
    out = [" ".join(p.get_text("").split()) for p in BeautifulSoup(html, "html.parser").find_all("p")]
    return [p for p in out if p]


def groups(text: str) -> list[str]:
    """What stands in the outermost parentheses, without the written testimony mark."""
    out, depth, start = [], 0, 0
    for i, c in enumerate(WRITTEN.sub("", text)):
        if c == "(":
            start, depth = (i if depth == 0 else start), depth + 1
        elif c == ")" and depth:
            depth -= 1
            if depth == 0:
                out.append(WRITTEN.sub("", text)[start + 1:i])
    return out


def balanced(text: str) -> bool:
    return text.count("(") == text.count(")")


def is_whole(entry: str) -> bool:
    """True when an entry has its organization, and its city and state if it has begun to give them."""
    return balanced(entry) and bool(groups(entry)) and bool(re.search(r"\)$|,\s*[A-Z]{2}$", entry))


def entries(lines: list[str]) -> list[tuple[str, str]]:
    """[(position, one witness's entry)], with wrapped entries joined and the headings of later pages left out."""
    start = next((i for i, l in enumerate(lines) if re.match(r"(for|against|on)\s*:$|(registering|providing)\b.*:$", l, re.I)), len(lines))
    furniture, out, pos, part = set(lines[:start]), [], None, ""
    for l in lines[start:]:
        if l.isdigit() or l in furniture:  # a page number, or the title block repeated on the next page
            continue
        heading = l.rstrip(" :").lower() if l.endswith(":") and "(" not in l else None
        # An entry without a city ends with its paragraph. One with an odd city, or a parenthesis that never closes, ends
        # where the next witness starts.
        starts = NEW_ENTRY.match(l) and (balanced(l) or (balanced(part) and groups(part)))
        if part and (heading is not None or is_whole(part) or starts):
            out.append((pos, part))
            part = ""
        if heading is not None:
            pos = POSITIONS.get(heading)  # any other heading starts a block whose own For, Against or On follows
        elif pos:
            part = f"{part} {l}".strip()
    return out + ([(pos, part)] if part else [])


def parse(html: str, name: str = "witness list") -> tuple[str, list[tuple[str, str, bool]]]:
    """(hearing date, [(organization, position, whether its head spoke)]) from one witness list, in the list's order: those
    who testified first. People who speak for themselves are left out. A list that cannot be read raises SourceError."""
    lines = paragraphs(html)
    m = next((m for m in map(MONTH_DATE.search, lines[:12]) if m), None)
    if not m:
        raise SourceError(f"no hearing date on {name}")
    date = datetime.strptime(" ".join(m.groups()), "%B %d %Y").date().isoformat()
    found, unread, rows = entries(lines), [], []
    for pos, entry in found:
        orgs = groups(entry)
        if len(orgs) != 1:
            unread.append(entry)
            continue
        title = WRITTEN.sub("", entry).split("(")[0]
        for org in re.split(r";\s*(?:also representing\s+)?|,\s*also representing\s+", orgs[0]):
            org = OFFICE.sub("", " ".join(org.split()))
            if org and not NOT_ORGS.match(org):
                rows.append((NAMES.get(same(org), org), pos, bool(HEAD.search(title))))
    # The Senate's lists once gave no rows for weeks without a word. One odd entry is skipped; more mean a new layout.
    if found and (len(unread) == len(found) or len(unread) > max(1, len(found) // 5)):
        raise SourceError(f"{len(unread)} of {len(found)} witnesses could not be read on {name}, e.g. {unread[0]!r}")
    if not found and any(map(NEW_ENTRY.match, lines)):
        raise SourceError(f"witnesses on {name} stand under no For, Against or On heading")
    for entry in unread:
        print(f"Texas: skipped on {name}: {entry}", file=sys.stderr)
    return date, rows


def merge(hearings: list[tuple[str, list[tuple[str, str, bool]], str]]) -> list[dict]:
    """One row per organization from [(date, parse()'s rows, url)]: its position at its latest hearing. When its people
    disagree on one list its head counts, then whoever is listed first."""
    latest: dict[str, dict] = {}
    for date, rows, url in sorted(hearings, key=lambda h: h[0]):
        heard: dict[str, tuple[str, str]] = {}
        for org, pos, _ in sorted(rows, key=lambda r: not r[2]):
            heard.setdefault(same(org), (org, pos))
        for k, (org, pos) in heard.items():
            row, old = {"organization": org, "position": pos, "date": date, "lobbyist": None, "source_url": url}, latest.get(k)
            if old and pos not in SIDES:
                if old["position"] in SIDES:
                    row["earlier"] = {"position": old["position"], "until": old["date"]}
                elif "earlier" in old:
                    row["earlier"] = old["earlier"]
            latest[k] = row
    return sorted(latest.values(), key=lambda r: r["organization"].lower())


def decode(raw: bytes) -> str:
    """House lists are UTF-8; the Senate's are Windows-1252, with its curly apostrophes ("Officers’")."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


class Ftp:
    def __init__(self):
        self.f = ftplib.FTP(HOST, timeout=60)
        self.f.login()
        self._ls: dict[str, list[str]] = {}

    def ls(self, path: str) -> list[str]:
        if path not in self._ls:
            try:
                self._ls[path] = [p.rsplit("/", 1)[-1] for p in self.f.nlst(path)]
            except ftplib.error_perm:
                self._ls[path] = []
            time.sleep(0.5)
        return self._ls[path]

    def get(self, path: str) -> str:
        buf = io.BytesIO()
        self.f.retrbinary(f"RETR {path}", buf.write)
        time.sleep(0.5)
        return decode(buf.getvalue())


class Folder:
    """Lists already downloaded, read in place of the FTP site: DIR/<session>/HB00149H.htm."""

    def __init__(self, root: Path):
        self.root, self.newest = root, 0.0

    def ls(self, path: str) -> list[str]:
        d = self.root / path.split("/")[2]
        return [p.name for p in d.iterdir()] if d.is_dir() else []

    def get(self, path: str) -> str:
        p = self.root / path.split("/")[2] / path.rsplit("/", 1)[-1]
        self.newest = max(self.newest, p.stat().st_mtime)
        return decode(p.read_bytes())


def build(bills_dir: Path, ftp) -> dict[str, list[dict]]:
    by_bill: dict[str, list[dict]] = {}
    for p in sorted(Path(bills_dir).glob("tx-*.json")):
        rec = json.loads(p.read_text())
        sess, parts = session_dir(rec), bill_parts(rec.get("identifier") or "")
        if not sess or not parts:
            continue
        kind, n = parts
        folder = f"/bills/{sess}/witlistbill/html/{DIRS[kind]}/{range_dir(kind, n)}"
        stem = f"{kind}{n:05d}"
        files = [f for f in ftp.ls(folder) if f.upper().startswith(stem) and f.upper()[len(stem):len(stem) + 1] in "HS"]
        # Read over FTP, but link readers to the same file on the web: browsers no longer open ftp:// links. The web server
        # answers either case of ".HTM", so one spelling keeps the links from changing.
        hearings = [(*parse(ftp.get(f"{folder}/{fname}"), fname), f"{WEB}/{sess}/witlistbill/html/{Path(fname).stem}.htm")
                    for fname in sorted(files)]
        if rows := merge(hearings):
            by_bill[rec["id"]] = rows
    return by_bill


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--input", type=Path, help="read lists already downloaded, as DIR/<session>/HB00149H.htm, not the FTP site")
    args = ap.parse_args(argv)
    try:
        site = Folder(args.input) if args.input else Ftp()
        by_bill = build(args.bills, site)
        saved = json.loads(args.out.read_text())["by_bill"] if args.out.exists() else {}
        # Published lists stay up, so a tracked bill that has lost all of its rows means part of the site was not read.
        lost = sorted(b for b in saved if b not in by_bill and (args.bills / f"{b}.json").exists())
        if lost or not by_bill:
            raise SourceError(f"no positions now on {', '.join(lost) or 'any bill'}, which had some; if that is right, take them out of {args.out}")
    except (OSError, EOFError, ftplib.Error, SourceError) as e:
        print(f"Texas witness lists unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    read_at = datetime.fromtimestamp(site.newest, timezone.utc) if args.input else datetime.now(timezone.utc)
    out = {"state": "TX", "source": "Texas Legislature committee witness lists",
           "source_url": "https://capitol.texas.gov/", "retrieved_at": read_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"], "note": NOTE, "by_bill": by_bill}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=args.out.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o644)
    os.replace(tmp, args.out)
    print(f"Texas: {sum(len(v) for v in by_bill.values())} organization positions on {len(by_bill)} tracked bills")
    return 0


if __name__ == "__main__":
    sys.exit(main())
