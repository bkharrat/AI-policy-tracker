"""Assign topics with fixed keyword rules (scope.md). Overrides in data/overrides.json win.

Topics describe a bill's AI content, so the keywords are looked for where the bill talks about AI:
- A bill whose main subject is AI (tier 1): its title, its official summary and the passages of its text
  around each AI term.
- A broader bill with an AI section (tier 2): only the passages around each AI term, in the summary and the
  text. A defense bill is not a health-care AI bill because another title of it covers military hospitals.
"""
from __future__ import annotations

import re

from .terms import clean, load_terms

_AI_MEDIA = r"(deep[\s-]?fakes?|synthetic media|synthetic content|digitally (altered|manipulated|fabricated|forged)|digital (replicas?|depictions?|likeness|forger(y|ies))|(ai|artificially|computer)[\s-]generated|materially deceptive|fabricated depictions?|altered sexual depictions?|artificial sexual material|created (by|with|using|through the use of) (artificial intelligence|ai))"

# topic -> (pattern, extra pattern that must also match or None)
RULES: dict[str, tuple[str, str | None]] = {
    "frontier-models": (r"frontier (artificial intelligence|ai|models?|developers?)|foundation models?|large developers?|catastrophic risk|critical safety incident|covered models?", None),
    # "employee" alone is too common in law ("officer, employee, or agent of the United States"), so the rule
    # looks for employers, hiring, applicants and workers, or employment named as the thing being decided.
    "employment": (r"\b(employers?|hiring|job applicants?|applicants? for employment|workplaces?|workers?|"
                   r"employment (decisions?|discrimination|practices?|screening|opportunit\w+|agenc\w+|related)|"
                   r"(prospective|current|its|their) employees?|employees? (or|and) (job )?applicants?|terms of employment)\b", None),
    "consequential-decisions": (r"consequential decisions?|algorithmic discrimination|automated decision|high[\s-]risk (artificial intelligence|ai)", None),
    "election-deepfakes": (r"\b(elections?|candidates?|political|campaigns?|electioneering)\b", _AI_MEDIA),
    "sexual-deepfakes": (r"\b(intimate|sexual(ly)?|explicit|nonconsensual|child sexual abuse|obscen\w+|pornograph\w+)\b", _AI_MEDIA),
    "chatbots-minors": (r"chatbots?|(ai|artificial intelligence) compan(ion|ions)|companion (chatbots?|ai)|conversational (ai|artificial intelligence)", None),
    "disclosure-labeling": (r"watermarks?|provenance|content credentials?|\blabel(s|ed|ing)?\b|clear and conspicuous|"
                            r"disclos(e|es|ed|ing|ure)s? (to \w+ (\w+ )?)?(that|the use of|of the use of|(its|their|any) use of)|"
                            r"(notice|notif\w+|inform\w*|disclos\w+) .{0,80}interacting with an? (artificial intelligence|ai\b|chatbot|bot\b)", None),
    "government-use": (r"state agenc(y|ies)|government(al)? (use|entit(y|ies))|public entit(y|ies)|procurement|agency use|federal agenc(y|ies)|"
                       r"chief (artificial intelligence|ai) officers?|"
                       r"use of (artificial intelligence|ai)( systems?| tools?| technolog\w+| models?)? (by|in|within|across|at) (the |an? |each )?"
                       r"(department|agenc\w+|administration|commission|bureau|office|government|intelligence community|armed forces|secretary|service)|"
                       r"(department|agenc\w+|administration|commission|bureau|government|intelligence community|secretary)(['’]s)? "
                       r"(use|deployment|adoption|acquisition) of (artificial intelligence|ai)\b", None),
    "health-care": (r"\b(health care|healthcare|medical|patients?|clinical|utilization review|prior authorization|mental health|therap(y|ist|ists)|health services)\b", None),
    "insurance": (r"\binsur(er|ers|ance)\b", None),
    "algorithmic-pricing": (r"algorithmic pricing|pricing algorithms?|surveillance pric(e|ing)|rent[\s-]setting|rental pricing|algorithmic device", None),
    "facial-recognition": (r"facial recognition|face recognition|biometric surveillance", None),
    "task-forces-studies": (r"task force|working group|advisory (council|committee|board)|commission (on|to study)|\bstudy\b(?! area)|"
                            r"(artificial intelligence|ai|technology|innovation|oversight|policy) council|council (on|for) (artificial intelligence|ai|technology)|"
                            r"(conduct|carry out|complete|commission|perform|undertake)s? (a|an|the) (\w+ ){0,3}(study|assessment|review|evaluation)|"
                            r"(submit|deliver|provide)s? (to (the )?[\w ,]{3,80} )?(a|an) (\w+ ){0,2}report (on|assessing|describing|evaluating|that)", None),
}
_COMPILED = {k: (re.compile(a, re.I), re.compile(b, re.I) if b else None) for k, (a, b) in RULES.items()}
WINDOW = 300  # characters on each side of an AI term
MAX_CONTEXT = 60000


def _match(text: str) -> list[str]:
    return [topic for topic, (pat, also) in _COMPILED.items() if pat.search(text) and (also is None or also.search(text))]


def ai_passages(text: str | None, width: int = WINDOW) -> str:
    """The stretches of text within width characters of an AI term, joined."""
    if not text:
        return ""
    terms = load_terms()
    t = clean(text, terms)
    spans: list[list[int]] = []
    hits = sorted([m.span() for m in terms.core.finditer(t)] + [m.span() for m in terms.strong.finditer(t)])
    for a, b in hits:
        lo, hi = max(0, a - width), min(len(t), b + width)
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], hi)
        else:
            spans.append([lo, hi])
    return " ... ".join(t[a:b] for a, b in spans)[:MAX_CONTEXT]


def assign(title: str, summary: str | None, text: str | None, tier: int | str | None = 1) -> list[str]:
    passages = f"{ai_passages(summary)} ... {ai_passages(text)}"
    if tier == 2:
        context = f"{ai_passages(title, 10 ** 6)} ... {passages}"
    else:
        context = f"{title or ''}. {(summary or '')[:3000]} ... {passages}"
    return _match(context)
