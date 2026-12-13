"""Find which tracked bills a news article names, and only when that is certain.

An article is linked to a bill when its text has the bill's number in a form a reporter would write
("SB 53", "S.B. 53", "Senate Bill 53", "SB53"), or the bill's own name when it has a distinctive one
("Children's Artificial Intelligence Toy Safety Act", four words or more), AND the bill's place (the
state's name, or Congress for a federal bill) within a few hundred characters of it. Numbers repeat across states and sessions, so:
  - a number with no place nearby is ignored ("SB 53" alone could be any of 30 states);
  - when one state reused a number in two sessions, the article's date picks the session; if the date
    fits both, the match is dropped as uncertain;
  - single-letter prefixes (New York's "S 9408", Florida's "H 1") need the state close by, as above.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming",
}
# Words that place a federal bill: Congress, or the chambers named as federal ones.
FEDERAL_PLACE = r"Congress|congressional|U\.S\. (?:Senate|House)|federal|Capitol Hill|Washington"

# How each prefix is spelled out in news copy. Keys are the letters of the bill identifier.
SPELLED = {
    "SB": ["Senate Bill", "S.B.", "SB", "S"], "HB": ["House Bill", "H.B.", "HB", "H"],
    "AB": ["Assembly Bill", "A.B.", "AB", "A"], "S": ["Senate Bill", "S.B.", "SB", "S.", "S"],
    "H": ["House Bill", "H.B.", "HB", "H.", "H"], "A": ["Assembly Bill", "A.B.", "AB", "A.", "A"],
    "HF": ["House File", "H.F.", "HF"], "SF": ["Senate File", "S.F.", "SF"],
    "LD": ["Legislative Document", "L.D.", "LD"], "LB": ["Legislative Bill", "L.B.", "LB"],
    "HSB": ["House Study Bill", "HSB"], "SSB": ["Senate Study Bill", "SSB"],
    "ACA": ["Assembly Constitutional Amendment", "ACA"],
    "HCR": ["House Concurrent Resolution", "H.C.R.", "HCR"], "SCR": ["Senate Concurrent Resolution", "S.C.R.", "SCR"],
    "HJR": ["House Joint Resolution", "H.J.R.", "HJR"], "SJR": ["Senate Joint Resolution", "S.J.R.", "SJR"],
    "AJR": ["Assembly Joint Resolution", "A.J.R.", "AJR"], "HJ": ["House Joint Resolution", "HJ"],
    "HJM": ["House Joint Memorial", "HJM"],
    # Congress
    "H.R.": ["H.R.", "HR", "H. R."], "S.": ["S.", "S"], "H.J.Res.": ["H.J.Res.", "H.J. Res.", "HJRes", "H.J.R."],
    "S.J.Res.": ["S.J.Res.", "S.J. Res.", "SJRes"],
}
NEAR = 300  # characters between a bill number and its place
LEGISCAN_LINK = re.compile(r"legiscan\.com/([A-Za-z]{2})/bill/([A-Za-z]+\d+)/(\d{4})", re.I)
CONGRESS_LINK = re.compile(r"congress\.gov/bill/(\d+)(?:st|nd|rd|th)-congress/(house-bill|senate-bill|house-joint-resolution|senate-joint-resolution)/(\d+)", re.I)
CONGRESS_KINDS = {"house-bill": "H.R.", "senate-bill": "S.", "house-joint-resolution": "H.J.Res.", "senate-joint-resolution": "S.J.Res."}
FINAL = {"enacted", "vetoed", "dead", "adopted", "failed", "withdrawn"}


@dataclass(frozen=True)
class Target:
    id: str
    place: str          # "CA" or "US"
    prefix: str         # "SB", "H.R."
    number: int
    start: date         # earliest date an article could be about this session's bill
    end: date           # latest
    name: str | None = None  # the bill's own name, when distinctive
    enacted: bool = False


def split_identifier(identifier: str) -> tuple[str, int] | None:
    m = re.match(r"^\s*([A-Za-z][A-Za-z.\s]*?)\s*0*(\d+)\s*$", identifier)
    if not m:
        return None
    return m.group(1).replace(" ", ""), int(m.group(2))


GENERIC_NAMES = re.compile(r"^(?:the )?(?:artificial intelligence|AI|technology|consumer protection|budget|appropriations?|revenue)\b.{0,12}\bact$", re.I)


def act_name(title: str) -> str | None:
    """A bill's own name, if its title gives a distinctive one: a quoted name ("the ... Act") or a title
    that is itself a name ("Children's Artificial Intelligence Toy Safety Act of 2026")."""
    t = re.sub(r"\s+", " ", title or "").strip()
    m = re.search(r'["\u201c]([^"\u201d]{8,90}? Act)["\u201d]', t, re.I)
    name = m.group(1) if m else None
    if not name:
        m = re.match(r"^((?:[A-Z][\w'\u2019.-]*|of|the|and|for|in|on|to|a)(?: (?:[A-Z][\w'\u2019.-]*|of|the|and|for|in|on|to|a))* Act)(?: of \d{4})?$", t)
        name = m.group(1) if m else None
    if not name or len(name.split()) < 4 or GENERIC_NAMES.match(name):
        return None
    return name


def targets(bills: list[dict]) -> list[Target]:
    out = []
    for b in bills:
        parts = split_identifier(b["identifier"])
        if not parts or parts[0] not in SPELLED:
            continue
        d = b.get("dates") or {}
        first = d.get("introduced") or (b.get("stage_history") or [{}])[0].get("date") or d.get("last_action")
        last = d.get("last_action") or first
        if not first:
            continue
        place = "US" if b["jurisdiction"]["level"] == "federal" else b["jurisdiction"]["code"]
        end = date.fromisoformat(last[:10]) + timedelta(days=180)
        if b.get("stage") == "enacted":
            end = max(end, date.fromisoformat(last[:10]) + timedelta(days=730))  # laws are cited for years
        elif b.get("stage") not in FINAL:
            # A bill still alive can be written about long after its last action: through the end of its
            # session when that is known, otherwise for up to two years (the longest session).
            ends = d.get("session_ends")
            end = max(end, date.fromisoformat(ends[:10]) + timedelta(days=60) if ends
                      else date.fromisoformat(first[:10]) + timedelta(days=730))
        out.append(Target(b["id"], place, parts[0], parts[1],
                          date.fromisoformat(first[:10]) - timedelta(days=45), end, act_name(b.get("title", "")),
                          b.get("stage") == "enacted"))
    return out


def _number_re(prefix: str, number: int) -> re.Pattern:
    forms = sorted(SPELLED[prefix], key=len, reverse=True)
    alts = "|".join(re.escape(f).replace(r"\ ", r"\s?") for f in forms)
    # The number must not run on into another digit ("SB 53" is not "SB 530"),
    # and the prefix must not be the tail of a longer word ("JOBS 53").
    return re.compile(rf"(?<![A-Za-z0-9.])(?:{alts})\s?[-.]?\s?0*{number}(?![0-9])")


def _place_re(place: str) -> re.Pattern:
    if place == "US":
        return re.compile(FEDERAL_PLACE)
    name = STATE_NAMES[place]
    before = {"Virginia": r"(?<!West )", "Kansas": r"(?<!Ar)"}.get(name, "")
    return re.compile(rf"{before}\b{re.escape(name)}\b")


class Matcher:
    def __init__(self, bills: list[dict]):
        self.targets = targets(bills)
        self._num = {t: _number_re(t.prefix, t.number) for t in self.targets}
        self._name = {t: re.compile(re.escape(t.name).replace(r"\ ", r"\s+").replace("'", "['\u2019]"), re.I) for t in self.targets if t.name}
        self._place = {p: _place_re(p) for p in {t.place for t in self.targets}}
        # Index by number so each article is only tested against bills with a number it contains.
        self._by_number: dict[int, list[Target]] = {}
        for t in self.targets:
            self._by_number.setdefault(t.number, []).append(t)

    def match_links(self, links: list[str]) -> list[str]:
        """Bills an article links to on LegiScan or Congress.gov: a link names the state, the session and
        the bill, so it needs no nearby state name."""
        out = set()
        for link in links:
            m = LEGISCAN_LINK.search(link)
            if m:
                parts = split_identifier(m.group(2).upper())
                if parts:
                    head = f"{m.group(1).lower()}-{m.group(3)}-"
                    hits = [t for t in self._by_number.get(parts[1], [])
                            if t.place == m.group(1).upper() and t.prefix == parts[0] and t.id.startswith(head)]
                    if len(hits) == 1:
                        out.add(hits[0].id)
                continue
            m = CONGRESS_LINK.search(link)
            if m:
                prefix = CONGRESS_KINDS[m.group(2).lower()]
                hits = [t for t in self._by_number.get(int(m.group(3)), [])
                        if t.place == "US" and t.prefix == prefix and t.id.startswith(f"us-{m.group(1)}-")]
                if len(hits) == 1:
                    out.add(hits[0].id)
        return sorted(out)

    def match(self, text: str, when: date) -> list[str]:
        """Bill ids the text certainly names, given the article's publication date."""
        numbers = {int(n) for n in re.findall(r"(?<![0-9])0*(\d{1,5})(?![0-9])", text)}
        found: dict[tuple[str, str, int], list[Target]] = {}
        for n in numbers:
            for t in self._by_number.get(n, []):
                hits = [m.start() for m in self._num[t].finditer(text)]
                if not hits:
                    continue
                places = [m.start() for m in self._place[t.place].finditer(text)]
                if not any(abs(h - p) <= NEAR for h in hits for p in places):
                    continue
                if not (t.start <= when <= t.end):
                    continue
                found.setdefault((t.place, t.prefix, t.number), []).append(t)
        # The bill's own name, near its place.
        for t, rx in self._name.items():
            hits = [m.start() for m in rx.finditer(text)]
            if not hits or not (t.start <= when <= t.end):
                continue
            places = [m.start() for m in self._place[t.place].finditer(text)]
            if t.place == "US" or any(abs(h - p) <= NEAR for h in hits for p in places):
                found.setdefault((t.place, "name", t.name.lower()), [])
                if t not in found[(t.place, "name", t.name.lower())]:
                    found[(t.place, "name", t.name.lower())].append(t)
        # Companion bills share a name; when one of them became law, an article using the name means the law.
        for key, ts in found.items():
            if key[1] == "name" and len(ts) > 1 and sum(t.enacted for t in ts) == 1:
                found[key] = [t for t in ts if t.enacted]
        # A number or name that fits two bills (one state reusing it in two sessions that both fit the
        # date, or two bills with the same name): not certain, so drop it.
        return sorted({ts[0].id for ts in found.values() if len(ts) == 1})
