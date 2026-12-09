"""Decide whether a bill is an AI policy, using the rules in scope.md.

Returns a tier and the reason, so every inclusion can be explained:
  1       AI is the main subject
  2       broader bill with a substantive AI section
  0       not an AI policy
  review  the rules can't settle it; kept off the site
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .terms import Features, extract

# Simple and ceremonial resolutions never count (scope.md).
# Code-cleanup bills restate existing law (including AI statutes) without making new policy.
CODE_CLEANUP = re.compile(r"\b(general revisory|revisory|technical corrections?|maintenance of the codes?|reviser'?s bill|statutory revision)\b", re.I)
# A definition that relies on AI counts only for bills about images, likeness or deception, where AI-made
# content is the point. Elsewhere such definitions are usually existing law reprinted in an amended section.
IMAGE_CONTEXT = re.compile(
    r"sexual|intimate|obscen|exploitation|pornograph|abuse material|depiction|image|likeness|voice|"
    r"impersonat|deceptive|deepfake|synthetic|grooming|extortion|election|campaign|advertis",
    re.I,
)
EXCLUDED_BILL_TYPES = {"resolution", "simple resolution", "memorial", "proclamation", "commemoration"}


def rules_version() -> str:
    """A fingerprint of the inclusion rules (terms and classifier). Changes when the rules change."""
    import hashlib
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    h = hashlib.sha256()
    for f in (root / "terms.yaml", root / "tracker" / "classify.py", root / "tracker" / "terms.py"):
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


@dataclass
class Decision:
    tier: int | str
    reason: str
    features: Features


def classify(
    title: str | None,
    summary: str | None = None,
    text: str | None = None,
    bill_type: str | None = None,
) -> Decision:
    f = extract(title, summary, text)

    if bill_type and bill_type.strip().lower() in EXCLUDED_BILL_TYPES:
        return Decision(0, "simple or ceremonial resolution", f)

    if not f.title_core and CODE_CLEANUP.search(title or ""):
        return Decision(0, "code revision or technical corrections bill (scope.md)", f)

    # An excluded topic in the title (drones, autonomous vehicles, data centers) rules a bill out,
    # unless the text has a real AI section, as omnibus and budget bills often do.
    if f.title_excluded_topic and not f.title_core and not (f.dense_stretch or f.has_definition):
        return Decision(0, "excluded topic in title (scope.md)", f)

    if f.title_core:
        if not f.has_text:
            return Decision(1, "AI term in title; no text available yet", f)
        if f.has_definition or f.text_core_count >= 1 or f.text_strong_count >= 1:
            return Decision(1, "AI term in title, confirmed by the text", f)
        return Decision("review", "AI term in title but the text never mentions AI", f)

    # Deepfake-type wording in the title ("computer-generated images", "digitally altered"),
    # backed by AI wording in the text.
    if f.title_strong and f.has_text and (f.text_core_count >= 1 or f.ai_in_definition or f.text_strong_count >= 2):
        return Decision(1, "deepfake or manipulated-media term in title, AI named in the text", f)

    if f.summary_core:
        if f.has_definition:
            return Decision(1, "AI term in official summary and an AI definition in the text", f)
        if f.dense_stretch:
            return Decision(2, "AI term in official summary and a dense AI section", f)
        if f.ai_in_definition and IMAGE_CONTEXT.search(f"{title or ''} {summary or ''}"):
            return Decision(2, "AI term in official summary and a definition that relies on AI", f)
        return Decision("review", "AI term in official summary only", f)

    # No AI term in the title or summary, but the whole bill is about AI
    # (common where states publish no summary): a definition plus AI terms throughout.
    if f.has_definition and f.text_core_count >= 3 and f.text_chars / f.text_core_count <= 1500:
        return Decision(1, "AI definition and AI terms throughout the text", f)

    if f.dense_stretch:
        return Decision(2, "dense AI section inside a broader bill", f)
    if f.has_definition:
        return Decision(2, "defines an AI term inside a broader bill", f)
    if f.ai_in_definition and IMAGE_CONTEXT.search(f"{title or ''} {summary or ''}") and (
            f.summary_strong or f.text_core_count >= 2 or f.text_strong_count >= 1):
        return Decision(2, "a definition in the bill relies on AI (e.g. AI-generated images)", f)

    if f.text_core_count >= 1 or f.text_strong_count >= 2:
        return Decision("review", "scattered AI terms only", f)

    return Decision(0, "no core AI terms (weak terms only, or none)", f)
