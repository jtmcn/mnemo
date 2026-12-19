"""Credit lines: copyright and photo credits, never a caption or a sentence about a figure."""

from __future__ import annotations

import re

CREDIT_RE = re.compile(
    r"^(copyright|©|\(c\)|courtesy|photo(?:graph)?\s*(?:©|\(c\)|by\b|credit|courtesy)"
    r"|used by permission)|all rights reserved|used by permission",
    re.IGNORECASE,
)
# In prose only a sentence opening with a photo/© credit, or made of a credit, is one.
_PROSE_CREDIT = re.compile(
    r"^(?:(?:[A-Z][\w’'-]*\s+){0,2}(?i:photo(?:graph)?)\s*(?:©|\((?i:c)\)|(?i:by)\b)"
    r"|©|\((?i:c)\)|(?i:copyright)\s*(?:©\s*)?\d{4}"
    r"|(?i:(?:all rights reserved|used by permission|international copyright secured)[.!]?$))"
)


def is_prose_credit(sentence: str) -> bool:
    """Whether a sentence of running text is a credit line, not prose about a figure."""
    return bool(_PROSE_CREDIT.match(sentence))
