"""Credit lines: copyright and photo credits, never a caption or a sentence about a figure."""

from __future__ import annotations

import re

CREDIT_RE = re.compile(
    r"^(copyright|©|\(c\)|courtesy|photo(?:graph)?\s*(?:©|\(c\)|by\b|credit|courtesy)"
    r"|used by permission)|all rights reserved|used by permission",
    re.IGNORECASE,
)
# A photo credit merged into the next paragraph: "[Name] Photo © [year] [by] [K.] First Last".
_LEADING_CREDIT = re.compile(
    r"^(?:[A-Z][\w’'-]*\s+){0,2}(?i:photo(?:graph)?)\s*(?:©|\((?i:c)\))\s*(?:\d{4}\s*)?"
    r"(?:(?i:by)\s+)?(?:(?:[A-Z]\.\s+)?[A-Z][\w’'-]+\s+[A-Z][\w’'-]+\b)?"
    r"(?:\s+(?i:all rights reserved))?\s*"
)


def without_credit(sentence: str) -> str:
    """sentence less a leading photo credit, or "" if it is all credit."""
    rest = _LEADING_CREDIT.sub("", sentence, count=1).strip()
    return "" if CREDIT_RE.search(rest) else rest
