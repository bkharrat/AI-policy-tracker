"""Load terms.yaml and measure how strongly a piece of text is about AI.

Everything here is deterministic: the same text always gives the same features.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TERMS_FILE = ROOT / "terms.yaml"

_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})
_WHEREAS = re.compile(r"(?im)^\s*whereas\b.*?(?=^\s*whereas\b|^\s*(now,?\s+)?therefore\b|\Z)", re.S)


def _phrase_pattern(phrase: str) -> str:
    """Escape a phrase and let spaces or hyphens between words match either."""
    words = [re.escape(w) for w in re.split(r"[\s-]+", phrase.strip()) if w]
    # Optional plural ending: "deepfakes", "chatbots", "automated decision tools".
    # Between words, also allow a printed line number ("artificial 9 intelligence" in bills with numbered lines).
    return r"\b" + r"[\s-]+(?:\d{1,3}\s+)?".join(words) + r"(?:s|es)?\b"


@dataclass(frozen=True)
class Terms:
    core: re.Pattern
    strong: re.Pattern
    weak: re.Pattern
    standalone_ai: re.Pattern
    excluded_phrases: re.Pattern
    excluded_title_topics: re.Pattern
    definitions: re.Pattern
    window_chars: int
    min_core_terms: int


def _alternation(phrases: list[str], flags=re.I) -> re.Pattern:
    # Longest first, so "automated decision tool" wins over "automated decision".
    phrases = sorted(set(phrases), key=len, reverse=True)
    return re.compile("|".join(_phrase_pattern(p) for p in phrases), flags)


@lru_cache(maxsize=1)
def load_terms(path: str | None = None) -> Terms:
    cfg = yaml.safe_load(Path(path or TERMS_FILE).read_text())
    sa = cfg["standalone_ai"]
    defined = "|".join(_phrase_pattern(t)[2:-11] for t in cfg["definition_terms"])
    # "<term ...>" [or "<alias>"] means | has the meaning | includes | refers to
    defs = (
        r'"[^"\n]{0,60}?\b(?:' + defined + r')[^"\n]{0,40}"'
        r'(?:\s*,?\s*(?:or|and)\s*"[^"\n]{0,30}")?'
        r"\s*,?\s*(?:means|has\s+the\s+(?:same\s+)?meaning|includes|refers\s+to)"
    )
    return Terms(
        core=_alternation(cfg["core"]),
        strong=_alternation(cfg["strong"]),
        weak=_alternation(cfg["weak"]),
        standalone_ai=re.compile(sa["pattern"], 0 if sa.get("case_sensitive") else re.I),
        excluded_phrases=_alternation(cfg["excluded_phrases"]),
        excluded_title_topics=_alternation(cfg["excluded_title_topics"]),
        definitions=re.compile(defs, re.I),
        window_chars=cfg["dense_stretch"]["window_chars"],
        min_core_terms=cfg["dense_stretch"]["min_core_terms"],
    )


def clean(text: str | None, terms: Terms) -> str:
    """Normalize quotes, drop whereas clauses, and blank out excluded phrases."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")  # PDF ligatures (ﬁ) and soft hyphens
    text = re.sub("[\u2010-\u2015\u2212]", "-", text)  # typeset hyphens and dashes ("artificial‑intelligence‑generated")
    text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", text)  # words hyphenated across a line break
    text = text.translate(_QUOTES)
    text = _WHEREAS.sub(" ", text)
    return terms.excluded_phrases.sub(" ", text)


@dataclass
class Features:
    title_core: bool = False
    summary_core: bool = False
    title_excluded_topic: bool = False
    has_text: bool = False
    text_chars: int = 0
    text_core_count: int = 0
    text_strong_count: int = 0
    text_weak_count: int = 0
    has_definition: bool = False
    dense_stretch: bool = False
    title_strong: bool = False
    summary_strong: bool = False
    ai_in_definition: bool = False
    matched_terms: list[str] = field(default_factory=list)


def _core_positions(text: str, terms: Terms, ai_spelled_out: bool) -> list[int]:
    positions = [m.start() for m in terms.core.finditer(text)]
    if ai_spelled_out:
        positions += [m.start() for m in terms.standalone_ai.finditer(text)]
    return sorted(positions)


def _has_dense_stretch(positions: list[int], window: int, need: int) -> bool:
    for i in range(len(positions) - need + 1):
        if positions[i + need - 1] - positions[i] <= window:
            return True
    return False


def _title_has_core(title: str, terms: Terms) -> bool:
    if terms.core.search(title):
        return True
    # "AI" in a title almost always means artificial intelligence; the
    # artificial-insemination phrase was already removed by clean().
    return bool(terms.standalone_ai.search(title))


_DEF_START = re.compile(r'["\u201c][^"\u201d\n]{2,80}["\u201d]\s*(?:means|includes|shall mean|has the meaning)', re.I)


def _ai_in_definition(body: str, terms: Terms) -> bool:
    """True when a defined term's definition relies on AI, e.g. '"Computer-generated image" means an
    image created through the use of artificial intelligence'. That makes AI part of what the bill
    regulates, even if AI is named only once."""
    starts = [m.start() for m in _DEF_START.finditer(body)]
    for i, st in enumerate(starts):
        end = min(st + 700, starts[i + 1] if i + 1 < len(starts) else len(body))
        if terms.core.search(body, st, end):
            return True
    return False


def extract(title: str | None, summary: str | None, text: str | None, terms: Terms | None = None) -> Features:
    terms = terms or load_terms()
    t = clean(title, terms)
    s = clean(summary, terms)
    body = clean(text, terms)
    f = Features()
    f.title_core = _title_has_core(t, terms)
    f.summary_core = bool(terms.core.search(s))
    f.title_excluded_topic = bool(terms.excluded_title_topics.search(t))
    f.title_strong = bool(terms.strong.search(t))
    f.summary_strong = bool(terms.strong.search(s))
    f.has_text = bool(body.strip())
    f.text_chars = len(body)
    if f.has_text:
        spelled = re.search(r"\bartificial\s+intelligence\b", body, re.I) is not None
        positions = _core_positions(body, terms, spelled)
        f.text_core_count = len(positions)
        f.text_strong_count = len(terms.strong.findall(body))
        f.text_weak_count = len(terms.weak.findall(body))
        f.has_definition = bool(terms.definitions.search(body))
        f.ai_in_definition = _ai_in_definition(body, terms)
        f.dense_stretch = _has_dense_stretch(positions, terms.window_chars, terms.min_core_terms)
        f.matched_terms = sorted({m.group(0).lower() for m in terms.core.finditer(body)})[:20]
    return f
