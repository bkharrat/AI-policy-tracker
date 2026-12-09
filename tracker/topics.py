"""Assign topics with fixed keyword rules (scope.md). Overrides in data/overrides.json win."""
from __future__ import annotations

import re

_AI_MEDIA = r"(deep[\s-]?fakes?|synthetic media|synthetic content|digitally (altered|manipulated|fabricated)|digital (replicas?|depictions?|likeness)|(ai|artificially|computer)[\s-]generated|materially deceptive|fabricated depictions?|altered sexual depictions?|artificial sexual material)"

# topic -> (pattern, extra pattern that must also match or None)
RULES: dict[str, tuple[str, str | None]] = {
    "frontier-models": (r"frontier (artificial intelligence|ai|models?)|foundation models?|large developers?|catastrophic risk|critical safety incident|covered models?", None),
    "employment": (r"\b(employ(er|ee|ment)s?|hiring|job applicants?|workplace|workers?)\b", None),
    "consequential-decisions": (r"consequential decisions?|algorithmic discrimination|automated decision|high[\s-]risk (artificial intelligence|ai)", None),
    "election-deepfakes": (r"\b(elections?|candidates?|political|campaigns?|electioneering)\b", _AI_MEDIA),
    "sexual-deepfakes": (r"\b(intimate|sexual(ly)?|explicit|nonconsensual|child sexual abuse)\b", _AI_MEDIA),
    "chatbots-minors": (r"chatbots?|(ai|artificial intelligence) compan(ion|ions)|companion (chatbots?|ai)|conversational ai", None),
    "disclosure-labeling": (r"watermarks?|provenance|content credentials?|\blabel(s|ed|ing)?\b|disclos(e|ure) that", None),
    "government-use": (r"state agenc(y|ies)|government(al)? (use|entit(y|ies))|public entit(y|ies)|procurement|agency use", None),
    "health-care": (r"\b(health care|healthcare|medical|patients?|clinical|utilization review|prior authorization|mental health|therap(y|ist|ists)|health services)\b", None),
    "insurance": (r"\binsur(er|ers|ance)\b", None),
    "algorithmic-pricing": (r"algorithmic pricing|pricing algorithms?|surveillance pricing|rent[\s-]setting|rental pricing", None),
    "facial-recognition": (r"facial recognition|face recognition|biometric surveillance", None),
    "task-forces-studies": (r"task force|working group|advisory (council|committee|board)|commission (on|to study)|\bstudy\b|\bcouncil\b", None),
}
_COMPILED = {k: (re.compile(a, re.I), re.compile(b, re.I) if b else None) for k, (a, b) in RULES.items()}


def _match(text: str, min_hits: int = 1) -> list[str]:
    found = []
    for topic, (pat, also) in _COMPILED.items():
        if len(pat.findall(text)) >= min_hits and (also is None or also.search(text)):
            found.append(topic)
    return found


def assign(title: str, summary: str | None, text: str | None) -> list[str]:
    head = f"{title or ''}. {summary or ''}"
    topics = _match(head)
    if not topics and text:
        topics = _match(text[:40000], min_hits=2)
    return topics
