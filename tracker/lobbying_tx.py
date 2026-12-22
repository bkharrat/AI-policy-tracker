"""Texas: who testified or registered for, against or neutral ("on") on each tracked AI bill.

Source: committee witness lists, published by the Texas Legislature on its anonymous FTP site (the
bulk channel it names for automated use; its web pages disallow robots):
  ftp://ftp.legis.state.tx.us/bills/<session>/witlistbill/html/<house_bills|senate_bills|...>/
      <HB00100_HB00199>/HB00149H.htm   (House committee hearing; ...S.htm for the Senate committee)
Sessions: 89R is the 2025 regular session, 891 and 892 the 2025 special sessions. Each file lists
"For :", "Against :" and "On :" witnesses as "Last, First (Organization)", for those who testified and
those "Registering, but not testifying". FTP needs a network that allows it (GitHub Actions does).

Output: data/state_lobbying/tx.json (contract: docs/state-lobbying-module-spec.md).
Usage: python -m tracker.lobbying_tx [--bills data/bills] [--out data/state_lobbying/tx.json]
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
NOT_ORGS = re.compile(r"^(self|myself|none|n/?a|retired|citizen|private citizen|individual)$", re.I)
MONTH_DATE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2}), (\d{4})")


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


def parse(html: str) -> tuple[str | None, list[tuple[str, str]]]:
    """(hearing date, [(organization, position)]) from one witness list. Individuals are left out."""
    text = BeautifulSoup(html, "html.parser").get_text("\n")
    lines = [" ".join(l.split()) for l in text.splitlines()]
    lines = [l for l in lines if l]
    date = None
    for l in lines[:12]:
        m = MONTH_DATE.search(l)
        if m:
            date = datetime.strptime(" ".join(m.groups()), "%B %d %Y").date().isoformat()
            break
    rows, pos = [], None
    for l in lines:
        head = l.rstrip(" :").strip().lower()
        if head in POSITIONS:
            pos = POSITIONS[head]
            continue
        if pos is None:
            continue
        m = re.match(r"^[^()]+\((.+)\)\s*$", l)  # "Last, First (Organization)"
        if not m:
            continue
        for org in re.split(r";\s*(?:also representing\s+)?|,\s*also representing\s+", m.group(1)):
            org = org.strip()
            if org and not NOT_ORGS.match(org):
                rows.append((org, pos))
    return date, rows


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
        raw = buf.getvalue()
        # Most witness lists are Latin-1, but some are UTF-8 ("Officers’"); read those as UTF-8.
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("latin-1")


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
        latest: dict[str, dict] = {}
        for fname in sorted(files):
            date, rows = parse(ftp.get(f"{folder}/{fname}"))
            # Read over FTP, but link readers to the same file on the web: browsers no longer open ftp:// links.
            url = f"{WEB}/{sess}/witlistbill/html/{fname}"
            for org, pos in rows:
                k = " ".join(org.lower().split())
                if k not in latest or (date or "") >= (latest[k]["date"] or ""):
                    latest[k] = {"organization": org, "position": pos, "date": date, "lobbyist": None, "source_url": url}
        if latest:
            by_bill[rec["id"]] = sorted(latest.values(), key=lambda r: r["organization"].lower())
    return by_bill


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bills", type=Path, default=ROOT / "data" / "bills")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    try:
        by_bill = build(args.bills, Ftp())
    except (OSError, EOFError, ftplib.Error) as e:
        print(f"Texas witness lists unavailable ({e}); previous output kept", file=sys.stderr)
        return 1
    out = {"state": "TX", "source": "Texas Legislature committee witness lists",
           "source_url": "https://capitol.texas.gov/", "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "kinds": ["positions"],
           "note": "Texas records are incomplete at the moment: they come from the Legislature's committee witness lists and have not yet been checked by hand against them. For, against or neutral (\"on\") as recorded by witnesses who testified or registered at a committee hearing.",  # remove the first sentence once the sample check is done
           "by_bill": by_bill}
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
