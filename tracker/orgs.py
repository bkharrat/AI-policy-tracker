"""Who lobbies on AI: one record per organization, joining federal lobbying reports with state records.

Organization names differ from source to source ("GOOGLE CLIENT SERVICES LLC" in federal reports,
"Google LLC" in Colorado, "Google, Inc." in California analyses). org_key() reduces a name to a
comparison key (case, punctuation and corporate suffixes dropped), and ALIASES joins the few large
organizations that file under unrelated names. Nothing is merged on a guess: names that reduce to
different keys stay separate organizations.

Inputs:  data/lobbying.json (federal, from tracker.lobbying), data/state_lobbying/<st>.json (one per state
         module), data/bills/*.json (titles, tiers, stages).
Output:  data/orgs.json, used by the site's Lobbying pages.
Usage:   python -m tracker.orgs
"""
from __future__ import annotations

import json
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path

from .files import write_atomic

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BILLS = DATA / "bills"
OUT = DATA / "orgs.json"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

_SUFFIX = re.compile(
    r"\b(AND (ITS )?(VARIOUS )?(AFFILIATES|SUBSIDIARIES|ENTERPRISE MEMBERS|MEMBERS)|INCORPORATED|INC|LLC|L L C|LLP|LP|L P|CORPORATION|CORP|"
    r"CO|COMPANY|LTD|LIMITED|PLC|PBC|HOLDINGS)$"
)
# "Colorado AFL-CIO" is the state federation, not "Colorado": the union suffix is dropped only when a name is left.
_PLACES = {
    "ALABAMA", "ALASKA", "ARIZONA", "ARKANSAS", "CALIFORNIA", "COLORADO", "CONNECTICUT", "DELAWARE", "FLORIDA", "GEORGIA",
    "HAWAII", "IDAHO", "ILLINOIS", "INDIANA", "IOWA", "KANSAS", "KENTUCKY", "LOUISIANA", "MAINE", "MARYLAND",
    "MASSACHUSETTS", "MICHIGAN", "MINNESOTA", "MISSISSIPPI", "MISSOURI", "MONTANA", "NEBRASKA", "NEVADA", "NEW HAMPSHIRE",
    "NEW JERSEY", "NEW MEXICO", "NEW YORK", "NORTH CAROLINA", "NORTH DAKOTA", "OHIO", "OKLAHOMA", "OREGON", "PENNSYLVANIA",
    "RHODE ISLAND", "SOUTH CAROLINA", "SOUTH DAKOTA", "TENNESSEE", "TEXAS", "UTAH", "VERMONT", "VIRGINIA", "WASHINGTON",
    "WEST VIRGINIA", "WISCONSIN", "WYOMING", "DISTRICT OF COLUMBIA", "PUERTO RICO",
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME",
    "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA",
    "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
}


def _drop_afl_cio(s: str) -> str:
    m = re.match(r"^(.*\S)\s+AFL CIO$", s)
    if not m:
        return s
    rest = m.group(1)
    return s if re.sub(r"\s+STATE$", "", rest) in _PLACES else rest


# Organizations that report under names that don't reduce to the same key. Keys on the left are the
# reduced forms of names actually seen in the sources; values are the key everything is filed under.
ALIASES = {
    "GOOGLE CLIENT SERVICES": "GOOGLE", "ALPHABET": "GOOGLE", "GOOGLE AND ITS AFFILIATES": "GOOGLE",
    "META PLATFORMS": "META", "FACEBOOK": "META",
    "AMAZON COM SERVICES": "AMAZON", "AMAZON COM": "AMAZON", "AMAZON WEB SERVICES": "AMAZON",
    "MICROSOFT CORPORATION": "MICROSOFT",
    "APPLE": "APPLE",
    "OPENAI OPCO": "OPENAI", "OPENAI GLOBAL": "OPENAI", "OPEN AI": "OPENAI",
    "ANTHROPIC": "ANTHROPIC",
    "NVIDIA": "NVIDIA",
    "INTERNATIONAL BUSINESS MACHINES": "IBM",
    "INTUIT FORMERLY INTUIT": "INTUIT",
    "CHAMBER OF COMMERCE OF THE UNITED STATES OF AMERICA": "U S CHAMBER OF COMMERCE",
    "CHAMBER OF COMMERCE OF THE U S A": "U S CHAMBER OF COMMERCE", "US CHAMBER OF COMMERCE": "U S CHAMBER OF COMMERCE",
    "CHAMBER OF COMMERCE OF THE UNITED STATES": "U S CHAMBER OF COMMERCE",
    "UNITED STATES CHAMBER OF COMMERCE": "U S CHAMBER OF COMMERCE",
    "BSA THE SOFTWARE ALLIANCE": "BSA THE SOFTWARE ALLIANCE", "BSA": "BSA THE SOFTWARE ALLIANCE",
    "THE SOFTWARE ALLIANCE": "BSA THE SOFTWARE ALLIANCE",
    "TECHNET": "TECHNET", "TECH NET": "TECHNET", "TECHNET TECHNOLOGY NETWORK": "TECHNET", "TECHNOLOGY NETWORK": "TECHNET",
    "AMAZON CORPORATE": "AMAZON", "SALESFORCE COM": "SALESFORCE",
    "BSA BUSINESS SOFTWARE ALLIANCE": "BSA THE SOFTWARE ALLIANCE", "BUSINESS SOFTWARE ALLIANCE": "BSA THE SOFTWARE ALLIANCE",
    "ACLU CAL ACTION": "ACLU CALIFORNIA ACTION", "ACLU MD": "ACLU OF MARYLAND", "SEIU CALIFONIA": "SEIU CALIFORNIA",
    "COMPUTER AND COMMUNICATIONS INDUSTRY ASSOCIATION": "CCIA", "COMPUTER COMMUNICATIONS INDUSTRY ASSOCIATION": "CCIA",
    "SOFTWARE AND INFORMATION INDUSTRY ASSOCIATION": "SIIA", "CONSUMER TECHNOLOGY ASSOCIATION": "CONSUMER TECHNOLOGY ASSOCIATION",
    # Misspellings, abbreviations and renamed organizations seen on the same bill as their usual names.
    "IL AFL CIO": "ILLINOIS AFL CIO",
    "TOWARDS JUSTICE OF COLORADO": "TOWARDS JUSTICE",
    "COLORADO CABLE TELEVISION ASSOCIATION": "COLORADO CABLE TELECOMMUNICATIONS ASSOCIATION",
    "MARYLAND BUILDING INDUSTRY ASSOC": "MARYLAND BUILDING INDUSTRY ASSOCIATION",
    "HERITAGE INTERNAL MEDICINE ASSOC": "HERITAGE INTERNAL MEDICINE",
    "COLO BEHAVIORAL HEALTHCARE COUNCIL": "COLORADO BEHAVIORAL HEALTHCARE COUNCIL",
    "NATIONAL ELECTRIC CONTRACTORS ASSOCIATION": "NATIONAL ELECTRICAL CONTRACTORS ASSOCIATION",
    "ASSOCIAITON OF CALIFORNIA SCHOOL ADMINISTRATORS": "ASSOCIATION OF CALIFORNIA SCHOOL ADMINISTRATORS",
    "CALIFORNIA MANUFACTURES AND TECHNOLOGY ASSOCIATION": "CALIFORNIA MANUFACTURERS AND TECHNOLOGY ASSOCIATION",
    "CALIFORNIA LANDSCAPE CONTRACTOR S ASSOCIATION": "CALIFORNIA LANDSCAPE CONTRACTORS ASSOCIATION",
    "GREATER CONEJO CHAMBER OF COMMERCE": "GREATER CONEJO VALLEY CHAMBER OF COMMERCE",
    "COLORADO PROFESSIONAL FIREFIGHTERS": "COLORADO PROFESSIONAL FIRE FIGHTERS",
    "SHE VOTES IL": "SHE VOTES ILLINOIS",
    "SHOWING UP FOR RACIAL JUSTICE BALTIMORE CHAPTER": "SHOWING UP FOR RACIAL JUSTICE BALTIMORE",
    "COMMUNICATION WORKERS OF AMERICA DISTRICT 9": "COMMUNICATIONS WORKERS OF AMERICA DISTRICT 9",
    "COLORADO TRIAL LAWYERS ASSCOCIATION": "COLORADO TRIAL LAWYERS ASSOCIATION",
    "ACLU OF IL": "ACLU OF ILLINOIS", "ACLU IL": "ACLU OF ILLINOIS",
    "IL ASSOCIATION FOR BEHAVIORAL HEALTH": "ILLINOIS ASSOCIATION FOR BEHAVIORAL HEALTH",
    "ECONOMIC SECURITY IL ACTION": "ECONOMIC SECURITY ILLINOIS ACTION",
    "IL COALITION AGAINST DOMESTIC VIOLENCE": "ILLINOIS COALITION AGAINST DOMESTIC VIOLENCE",
    "OFFICE OF THE ILLINOIS ATTORNEY GENERAL": "ILLINOIS ATTORNEY GENERAL",
    "AMERICAN ASSOCIATION OF UNIVERISTY WOMEN": "AMERICAN ASSOCIATION OF UNIVERSITY WOMEN",
    "FOREST VIEW RESIDENT ASSOCIATION": "FOREST VIEW RESIDENTS ASSOCIATION",
    "TEACHPLUS": "TEACH PLUS",
    "DEPARTMENT OF THE PROSECUTING ATTORNEY FOR THE CITY AND COUNTY OF HONOLULU": "DEPARTMENT OF THE PROSECUTING ATTORNEY OF THE CITY AND COUNTY OF HONOLULU",
    "PATH PEOPLE FOR ACTIVE TRANSPORTATION HAWAII": "PEOPLE FOR ACTIVE TRANSPORTATION HAWAII",
    "ENTERPRISE TECHNOLOGY SERVICES": "OFFICE OF ENTERPRISE TECHNOLOGY SERVICES",
    "RETIRED STATE EMPLOYEES ASSOCIATION PRES": "RETIRED STATE EMPLOYEES ASSOCIATION",
    "RETIRED STATE EMPLOYEES ASSOCIATION PRESIDENT": "RETIRED STATE EMPLOYEES ASSOCIATION",
    "DAWES ELEMENTARY": "DAWES ELEMENTARY SCHOOL",
    "METROPOLITAN PANNING COUNCIL": "METROPOLITAN PLANNING COUNCIL",
    "STATE COMMISSION ON THE STATUS OF WOMEN": "HAWAII STATE COMMISSION ON THE STATUS OF WOMEN",
    "HAWAI I STATE COMMISSION ON THE STATUS OF WOMEN": "HAWAII STATE COMMISSION ON THE STATUS OF WOMEN",
    "CT STATE BOARD OF ACCOUNTANCY": "STATE BOARD OF ACCOUNTANCY",
    "SOFTWARE AND INDUSTRY INFORMATION ASSOCIATION": "SIIA",
    "CALIFORNIA STATE LEGISLATIVE BOARD OF THE SHEET METAL AIR RAIL AND TRANSPORTATION WORKERS TRANSPORTATION DIVISION": "CALIFORNIA STATE LEGISLATIVE BOARD OF THE SMART TRANSPORTATION DIVISION",
    "STAMFORD HOSP STAMFORD HEALTH": "STAMFORD HEALTH",
    "CALIFORNIA HISPANIC CHAMBER OF COMMERCE": "CALIFORNIA HISPANIC CHAMBERS OF COMMERCE",
    "DISTRICT 97": "OAK PARK DISTRICT 97",
    "HAWAI I GOVERNMENT EMPLOYEE ASSOCIATION AFSCME LOCAL 152": "HAWAII GOVERNMENT EMPLOYEES ASSOCIATION AFSCME LOCAL 152",
    "CALIFORNIA FEDERATION LABOR UNIONS": "CALIFORNIA FEDERATION OF LABOR UNIONS",
    "CFT A UNION OF EDUCATORS AND CLASSIFIED PROFESSIONS": "CFT A UNION OF EDUCATORS AND CLASSIFIED PROFESSIONALS AFT",
    "CENTRAL LABOR COUNCIL FRESNO MADERA TULARE KINGS COUNTIES": "FRESNO MADERA TULARE KINGS CENTRAL LABOR COUNCIL",
    "TRANSPARENCY COALITION": "TRANSPARENCY COALITION AI", "ENCODE": "ENCODE AI", "INSTACART": "MAPLEBEAR",
    "COMCAST CABLE": "COMCAST", "MOMS AGAINST MEDIA ADDICTION": "MOTHERS AGAINST MEDIA ADDICTION",
    "MO COALITION AGAINST DOMESTIC AND SEXUAL VIOLENCE": "MISSOURI COALITION AGAINST DOMESTIC AND SEXUAL VIOLENCE",
    "MO COALITION AGAINST DOMESTIC SEXUAL VIOLENCE": "MISSOURI COALITION AGAINST DOMESTIC AND SEXUAL VIOLENCE",
    "AFSCME 31": "AFSCME COUNCIL 31", "COMMON CAUSE MD": "COMMON CAUSE MARYLAND",
    "CALIFORNIA FEDERATION OF TEACHERS": "CFT A UNION OF EDUCATORS AND CLASSIFIED PROFESSIONALS AFT",
    "CFT A UNION OF EDUCATORS AND CLASSIFIED PROFESSIONALS": "CFT A UNION OF EDUCATORS AND CLASSIFIED PROFESSIONALS AFT",
    "CALIFORNIA FOOD PRODUCERS": "CALIFORNIA LEAGUE OF FOOD PRODUCERS",
    **{k: "FRIENDS AND FAMILY OF KAITLYNN NICHOLE ELLER" for k in ("FRIENDS OF THE ELLER FAMILY",)},
    **{k: "FRIENDS AND FAMILY OF KAITLYNN NICHOLE ELLER" for k in (
        "FAMILY FRIEND OF KAITLYN ELLER", "FAMILY AND FRIENDS OF KAITLYNN NICHOLE ELLER", "FAMILY AND FRIENDS OF KAITLYNN ELLER",
        "FAMILY OF KAITLYNN ELLER", "FRIEND OF KAITLYNN NICHOLE ELLER", "FRIENDS AND FAMILY OF KAITLYN ELLER",
        "FRIENDS AND FAMILY OF KAITLYNN NICOLE ELLER", "FRIENDS AND FAMILY OF KAITLYNN ELLER", "FRIENDS AND FAMILY OF KATELYN ELLER",
        "MOTHER OF KAITLYNN NICHOLE ELLER", "KAITLYNN ELLERS FAMILY")},
}


# Initials and short names that mean one organization only inside one state's records ("IEA" in Illinois is the
# Illinois Education Association). Keys are (state, key after ALIASES).
STATE_ALIASES = {
    ("IL", "IEA"): "ILLINOIS EDUCATION ASSOCIATION", ("IL", "IFT"): "ILLINOIS FEDERATION OF TEACHERS",
    ("IL", "CMS"): "CENTRAL MANAGEMENT SERVICES",
    **{("IL", k): "NATIONAL ASSOCIATION OF SOCIAL WORKERS ILLINOIS CHAPTER" for k in ("NASW", "NASW IL", "NATIONAL ASSOCIATION OF SOCIAL WORKERS")},
    **{("IL", k): "ILLINOIS RENTAL PROPERTY OWNERS ASSOCIATION" for k in (
        "IRPOA", "CCIA IRPOA", "SELF CCIA IRPOA", "CCIA ILLINOIS RENTAL PROPERTY OWNERS ASSOCIATION SELF")},
    **{("MD", k): "SHOWING UP FOR RACIAL JUSTICE BALTIMORE" for k in ("SURJ", "SURJ BALTIMORE", "SHOWING UP FOR RACIAL JUSTICE")},
    ("MD", "OFFICE OF THE PUBLIC DEFENDER"): "MARYLAND OFFICE OF THE PUBLIC DEFENDER",
    ("MD", "OFFICE OF THE STATE PROSECUTOR"): "MARYLAND OFFICE OF THE STATE PROSECUTOR",
    ("CT", "IAC"): "INSURANCE ASSOCIATION OF CT", ("CT", "NAMI"): "NAMI CONNECTICUT", ("IL", "NAMI"): "NAMI ILLINOIS",
    ("IL", "IASSW"): "ILLINOIS ASSOCIATION OF SCHOOL SOCIAL WORKERS", ("IL", "ILAIMH ORG"): "ILAIMH",
    ("IL", "ACLU"): "ACLU OF ILLINOIS", ("IL", "IBCA"): "ILLINOIS BROADBAND AND CABLE ASSOCIATION",
    ("IL", "DHS"): "IL DEPT HUMAN SERVICES", ("IL", "SIU SYSTEM"): "SOUTHERN ILLINOIS UNIVERSITY",
    ("IL", "TEACH PLUS"): "TEACH PLUS ILLINOIS", ("CO", "NEW ERA"): "NEW ERA COLORADO",
    ("MD", "COMMON CAUSE"): "COMMON CAUSE MARYLAND",
    ("CT", "CSMS"): "CT STATE MEDICAL SOCIETY", ("CT", "FCMA"): "FAIRFIELD COUNTY MED ASSN",
    ("CT", "PAWC"): "PEDIATRIC ASSOC WESTREN CT", ("CT", "EPIC"): "ELECTRONIC PRIVACY INFORMATION CENTER",
}
# Names that can mean a different body in each state ("Office of the Governor", "El Paso County"). When one of these
# appears in more than one state and never in a federal report, each state's is kept apart and named with its state.
GENERIC = re.compile(r"^(OFFICE OF THE|DEPARTMENT OF|COUNTY OF) |\bCOUNTY$|^(ALLIANCE|EPIC)$")
STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine",
    "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri",
    "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee",
    "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}


# Illinois witness slips that name the rental owners' association among others ("CCIA, IRPOA", "I.R.P.O.A.").
STATE_PATTERNS = [("IL", re.compile(r"\bIRPOA\b|^I R P O A$"), "ILLINOIS RENTAL PROPERTY OWNERS ASSOCIATION")]


def state_key(name: str, st: str) -> str:
    """The key for a name in one state's records, before any split of generic names."""
    k = org_key(name)
    k = STATE_ALIASES.get((st, k), k)
    for s_, pat, to in STATE_PATTERNS:
        if s_ == st and pat.search(k):
            k = to
    # The state's own initials mean the state: "AARP CT" in Connecticut's records is AARP Connecticut.
    return re.sub(rf"\b{st}\b", STATE_NAMES[st].upper(), k) if st in STATE_NAMES else k


# Legislators and legislative offices sign up to testify too; they are not lobbying organizations.
NOT_ORGS = re.compile(
    r"^(the )?(?!(academic|faculty|student) )(\w+ )?(state )?(senate|house of (delegates|representatives)|general assembly|legislature)\b|"
    r"\b(office of|offices of) (delegate|senator|representative|assemblymember)|^(senator|delegate|representative|"
    r"assemblymember|speaker|president of the senate)\b|^(self|none|n/?a|retired|concerned citizen|individual)$|"
    r"^state public advoca(cy|te)$|"
    r"^[\d\s.,#-]+$|"  # a ZIP code or a number typed into the organization box
    r"^please\b|"  # a comment typed into the organization box
    # A person, not an organization: "Mr", "Mr & Mrs Chris Wells", "My own practice", "Student at Calvert High School".
    r"^(mr|mrs|ms|dr)\.?(\s*(&|and)\s*(mr|mrs|ms)\.?\b.*)?$|^(home|sefl|law firm|law office)$|\bmy (own|employees)\b|"
    r"^myself\b|^individuals? with\b|^individual \w+ supporter$|^student at\b|^i am\b|^representing\b|\bvolunteer$|"
    r"\blcsw\b|\bschool parent$|^not applicable$|"
    r"^sdo$",  # Connecticut: filed by a legislator's office
    re.I,
)


_SIDE = {"support": 2, "oppose": 2, "amend": 1}


def is_org(name: str) -> bool:
    return bool((name or "").strip()) and not NOT_ORGS.search(name.strip())


def org_key(name: str) -> str:
    """'Google LLC' and 'GOOGLE, L.L.C.' share a key; 'Google Fiber' does not."""
    s = _reduce(name)
    return ALIASES.get(s, s)


def _reduce(name: str) -> str:
    """The comparison key before ALIASES: case, punctuation and corporate suffixes dropped."""
    s = (name or "").upper().replace("&", " AND ")
    s = re.sub(r"\(.*?\)", " ", s)  # "(FORMERLY ...)", "(AMD)"
    s = re.sub(r"\bD/?B/?A\b.*$", " ", s)  # "X dba Y": keep X
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # "Firm on behalf of Client" and "Client c/o Firm" name the client; "X aka Y" and "Y fka X" the current name.
    s = re.sub(r"^.*\b(ON BEHALF OF|OBO)\s+", "", s)
    s = re.sub(r"\s+(C O|CARE OF)\s+.*$", "", s)
    s = re.sub(r"\s+FKA\s+.*$", "", s)
    s = re.sub(r"^.*\s+AKA\s+", "", s)
    s = re.sub(r"^THE ", "", s)
    prev = None
    while prev != s:  # drop stacked suffixes: "Holdings, Inc." -> ""
        prev = s
        s = _drop_afl_cio(re.sub(r"\s+", " ", _SUFFIX.sub(" ", s)).strip())
    return s or re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper()).strip()


def slug(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")[:80] or "org"


_SMALL = {"AND", "THE", "FOR", "OF", "IN", "ON", "TO", "AT", "BY"}
_WORDS = {"INC", "CO", "ACT", "NEW", "ONE", "OUR", "ALL", "AIR", "ART", "CAR", "LAW", "OIL", "GAS", "TAX", "SEA", "SKY",
          "SUN", "BIG", "BAY", "RED", "WAY", "CAN", "HOME", "NET", "WEB", "BOX", "KEY", "USE", "ELI", "DOW", "JOE", "ANN",
          "BAR", "FAN", "FUN", "INN", "LAB", "MAP", "PET", "TOP", "TEA", "ICE", "ST", "EL"}
_KNOWN = {"AARP": "AARP", "CTIA": "CTIA", "FEDEX": "FedEx", "PHRMA": "PhRMA", "NCTA": "NCTA", "SIIA": "SIIA", "CCIA": "CCIA",
          "AHIP": "AHIP", "USTELECOM": "USTelecom", "TECHNET": "TechNet", "OPENAI": "OpenAI", "NVIDIA": "NVIDIA",
          "PAYPAL": "PayPal", "LINKEDIN": "LinkedIn", "YOUTUBE": "YouTube", "TIKTOK": "TikTok", "SPACEX": "SpaceX",
          "BYTEDANCE": "ByteDance", "MASTERCARD": "Mastercard", "JPMORGAN": "JPMorgan", "SALESFORCE": "Salesforce"}


def display_name(names: list[str], key: str | None = None) -> str:
    """The best spelling among those seen: a spelling of the key itself beats a misspelling joined to it by ALIASES;
    mixed case beats ALL CAPS; initials kept in capitals beat initials in title case ("NRDC" over "Nrdc"), and a word
    in title case beats the same word shouting ("Common Cause" over "Common CAUSE"); then the tidiest, the shortest."""
    caps = {w for n in names for w in re.findall(r"[A-Za-z0-9]+", n) if w == w.upper() and re.search("[A-Z]", w) and len(w) <= 4}
    titled = {w.upper() for n in names for w in re.findall(r"[A-Za-z]+", n) if w != w.upper()}

    def odd_case(n: str) -> int:
        ws = re.findall(r"[A-Za-z0-9]+", n)
        return sum(1 for w in ws if w != w.upper() and w.upper() in caps and w.upper() not in _WORDS | _SMALL) + sum(
            1 for w in ws if n != n.upper() and w == w.upper() and (len(w) >= 4 or w == "ST") and w in titled)
    mixed = [n for n in names if n != n.upper()]
    pool = mixed or names
    if key:
        own = [n for n in pool if _reduce(n) == key]
        pool = own or pool
    best = min(pool, key=lambda n: (odd_case(n), bool(re.search(r"\.\s+(Inc|LLC)\b|,\s*$", n)), len(n), n))
    if best == best.upper():  # every source shouts: soften it, keeping acronyms (AARP, CTIA, IBM) and brand spellings
        def fmt(part: str, lower_small: bool) -> str:
            core = re.sub(r"[^A-Z]", "", part)
            if core in _KNOWN:
                return part.replace(core, _KNOWN[core])
            if part in _SMALL:
                return part.lower() if lower_small else part.capitalize()
            if core and len(core) <= 3 and core not in _WORDS:
                return part
            return part.capitalize()
        best = " ".join("-".join(fmt(p, i > 0 and j == 0) for j, p in enumerate(w.split("-")))
                        for i, w in enumerate(best.split()))
    # Title-cased acronyms in some sources ("Anthropic Pbc", "Ai Futures Project", "Seiu California").
    return re.sub(r"\b(Pbc|Llc|Llp|Ai|Usa|Ibm|Aarp|Ctia|Seiu|Aclu|Afl-Cio|Afscme|Naacp|Ccia|Siia|Bsa|Iti|Cta|Nfib|Hr|Nrdc|Tasb|Cbia|"
                  r"Surj|Acli|Rainn|Nascar|Shrm|Irpoa|Nasw|Csms|Bcrw|Adp|32bj)\b",
                  lambda m: m.group(0).upper(), best)


def _bills_index() -> dict[str, dict]:
    out = {}
    for p in BILLS.glob("*.json"):
        r = json.loads(p.read_text())
        if r.get("tier") in (1, 2):
            out[r["id"]] = {"tier": r["tier"], "stage": r["stage"], "title": r["title"], "identifier": r["identifier"],
                            "state": r["jurisdiction"]["code"]}
    return out


def build() -> dict:
    bills = _bills_index()
    orgs: dict[str, dict] = {}

    fed = json.loads((DATA / "lobbying.json").read_text()) if (DATA / "lobbying.json").exists() else {}
    state_files = [(p, json.loads(p.read_text())) for p in sorted((DATA / "state_lobbying").glob("*.json"))]
    # Generic names seen in more than one state and in no federal report: one organization per state.
    fed_keys = {org_key(f["name"]) for f in (fed.get("orgs") or {}).values()}
    seen_in: dict[str, set] = {}
    for p, s in state_files:
        st = s.get("state") or p.stem.upper()
        for rows in (s.get("by_bill") or {}).values():
            for row in rows:
                if is_org(row["organization"]):
                    seen_in.setdefault(state_key(row["organization"], st), set()).add(st)
    split = {k for k, sts in seen_in.items() if len(sts) > 1 and k not in fed_keys and GENERIC.search(k)}
    qualified: dict[str, str] = {}  # key -> the state it was split off for
    in_state: dict[tuple[str, str], str] = {}  # (state, name as filed) -> key, for the site's state-scoped links

    def org(name: str, st: str | None = None) -> dict:
        k = org_key(name)
        if st:
            k = state_key(name, st)
            if k in split:
                k = f"{k} {st}"
                qualified[k] = st
            in_state[(st, " ".join(name.split()))] = k
        o = orgs.setdefault(k, {"key": k, "names": set(), "federal": None, "states": {}})
        o["names"].add(" ".join(name.split()))
        return o

    for name, f in (fed.get("orgs") or {}).items():
        o = org(f["name"])
        o["names"].update(f.get("names", []))
        prev = o["federal"]
        if prev:  # two federal spellings that reduce to one key: add them up
            for k in ("ai_spend", "ai_reports"):
                prev[k] = (prev.get(k) or 0) + (f.get(k) or 0)
            for y, v in (f.get("total_by_year") or {}).items():
                prev.setdefault("total_by_year", {})[y] = prev["total_by_year"].get(y, 0) + v
            for p, v in (f.get("ai_spend_by_period") or {}).items():
                prev["ai_spend_by_period"][p] = prev["ai_spend_by_period"].get(p, 0) + v
            merged = {b["id"]: dict(b) for b in prev["bills"]}
            for b in f["bills"]:
                if b["id"] in merged:
                    merged[b["id"]]["reports"] = (merged[b["id"]].get("reports") or 0) + (b.get("reports") or 0)
                else:
                    merged[b["id"]] = dict(b)
            prev["bills"] = sorted(merged.values(), key=lambda b: -(b.get("reports") or 0))
            prev["firms"] = sorted(set(prev["firms"]) | set(f["firms"]))
            prev["activities"] = (prev["activities"] + f["activities"])[:12]
            prev["latest"] = max(prev["latest"] or "", f["latest"] or "") or None
            prev["ai_reports"] = prev.get("ai_reports") or 0
        else:
            o["federal"] = {k: v for k, v in f.items() if k not in ("name", "names")}

    sources = {}
    aliases = json.loads((DATA / "aliases.json").read_text()) if (DATA / "aliases.json").exists() else {}
    for p, s in state_files:
        st = s.get("state") or p.stem.upper()
        sources[st] = {k: s.get(k) for k in ("source", "source_url", "retrieved_at", "kinds", "note")}
        spending = s.get("spending") or {}
        for rid, rows in (s.get("by_bill") or {}).items():
            rid = aliases.get(rid, rid)  # a bill carried over between sessions has one record
            if rid not in bills:
                continue
            for row in rows:
                if not is_org(row["organization"]):
                    continue
                o = org(row["organization"], st)
                stt = o["states"].setdefault(st, {"bills": {}, "spend": None})
                cur = stt["bills"].get(rid)
                new = {"position": row.get("position", "lobbied"), "date": row.get("date")}
                # The newest record wins. Two records from the same day (two lobbyists for one organization, one
                # filing "support" and the other "monitor") keep the one that takes a side.
                if not cur or (new["date"] or "") > (cur["date"] or "") or (
                        (new["date"] or "") == (cur["date"] or "") and _SIDE.get(new["position"], 0) >= _SIDE.get(cur["position"], 0)):
                    stt["bills"][rid] = new
        for name, sp in spending.items():
            k = in_state.get((st, " ".join(name.split()))) or org_key(name)
            if k in orgs and st in orgs[k]["states"]:
                cur = orgs[k]["states"][st]["spend"]
                orgs[k]["states"][st]["spend"] = {**sp, "amount": (cur or {}).get("amount", 0) + (sp.get("amount") or 0)}

    out = []
    for k, o in orgs.items():
        fedb = [b for b in (o["federal"] or {}).get("bills", []) if b["id"] in bills]
        state_bills = {rid: v for st in o["states"].values() for rid, v in st["bills"].items()}
        positions = [v["position"] for v in state_bills.values()]
        rec = {
            "key": k, "slug": slug(k), "aka": sorted(o["names"])[:8],
            "name": display_name(sorted(o["names"]), k[: -len(qualified[k]) - 1] if k in qualified else k)
            + (f" ({STATE_NAMES.get(qualified[k], qualified[k])})" if k in qualified else ""),
            "federal": ({**o["federal"], "bills": fedb} if o["federal"] else None),
            "states": {st: {"bills": [{"id": rid, **v} for rid, v in sorted(d["bills"].items())], "spend": d["spend"]}
                       for st, d in sorted(o["states"].items())},
            "bill_count": len({b["id"] for b in fedb} | set(state_bills)),
            "state_count": len(o["states"]),
            "supports": positions.count("support"), "opposes": positions.count("oppose"),
            "state_spend": sum((d["spend"] or {}).get("amount") or 0 for d in o["states"].values()),
        }
        f = rec["federal"] or {}
        total = sum((f.get("total_by_year") or {}).values()) if f.get("total_by_year") else None
        rec["federal_total"] = total
        rec["federal_ai_spend"] = f.get("ai_spend")
        # Ranked by federal spending in the quarters the organization lobbied on AI, plus state spending where
        # the state reports it. Federal all-issue totals are shown for context, not ranked on.
        rec["rank_spend"] = (f.get("ai_spend") or 0) + rec["state_spend"]
        if rec["bill_count"] or (f.get("ai_reports") or 0):
            out.append(rec)

    # Slugs must be unique: a later duplicate gets the key's hash tail.
    seen = set()
    for r in sorted(out, key=lambda r: -r["rank_spend"]):
        if r["slug"] in seen:
            r["slug"] = f"{r['slug']}-{zlib.crc32(r['key'].encode()) % 10000}"
        seen.add(r["slug"])
    out.sort(key=lambda r: (-r["rank_spend"], -r["bill_count"], r["name"]))
    names = {n: r["slug"] for r in out for n in r["aka"]}
    for r in out:
        for n in orgs[r["key"]]["names"]:
            names.setdefault(n, r["slug"])
    # A name filed in one state that leads somewhere else than the same name does overall ("IEA" in Illinois,
    # "Office of the Governor" in Hawaii).
    slug_of = {r["key"]: r["slug"] for r in out}
    state_slugs: dict[str, dict[str, str]] = {}
    for (st, n), k in in_state.items():
        if k in slug_of and names.get(n) != slug_of[k]:
            state_slugs.setdefault(st, {})[n] = slug_of[k]
    return {"generated": NOW, "slugs": names, "state_slugs": state_slugs, "federal": {k: fed.get(k) for k in ("retrieved_at", "complete", "totals_complete", "disclaimer", "spend_note")},
            "states": sources, "orgs": out}


def main() -> None:
    data = build()
    write_atomic(OUT, json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    print(f"Organizations: {len(data['orgs'])} lobbying on AI; states with records: {', '.join(data['states']) or 'none'}")


if __name__ == "__main__":
    main()
