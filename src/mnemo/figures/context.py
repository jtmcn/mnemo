"""The book's own sentences that cite a numbered figure."""

from __future__ import annotations

import re
from collections.abc import Iterable

from mnemo.models import ContentType
from mnemo.parsing import ContentBlock

CONTEXT_CAP = 600
_NUMBERED = re.compile(r"^(?:Figure|Fig\.?)\s+(\S+)$")
# "Fig. 7-2" mustn't end a sentence.
_SENTENCE_END = re.compile(r"(?<=[.?!])(?<![Ff][Ii][Gg]\.) ")


def figure_contexts(blocks: Iterable[ContentBlock]) -> dict[str, str]:
    """Label to the TEXT sentences citing it, for "Figure N" labels with any."""
    blocks = list(blocks)
    numbers = {
        b.figure.label: m.group(1)
        for b in blocks
        if b.figure is not None and (m := _NUMBERED.match(b.figure.label))
    }
    if not numbers:
        return {}
    sentences = [
        s.strip()
        for b in blocks
        if b.content_type == ContentType.TEXT
        for s in _SENTENCE_END.split(b.content)
        if s.strip()
    ]
    out: dict[str, str] = {}
    for label, number in numbers.items():
        cites = re.compile(rf"\bfig(?:ure|\.)?\s+{re.escape(number)}\b(?!\d|-\d)", re.IGNORECASE)
        found = list(dict.fromkeys(s for s in sentences if cites.search(s)))
        if found:
            out[label] = _capped(found)
    return out


def _capped(sentences: list[str]) -> str:
    kept: list[str] = []
    for sentence in sentences:
        if len(" ".join([*kept, sentence])) > CONTEXT_CAP:
            break
        kept.append(sentence)
    return " ".join(kept) if kept else sentences[0][:CONTEXT_CAP]
