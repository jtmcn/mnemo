"""The book's own sentences about a figure: those citing it, then the one after it."""

from __future__ import annotations

import re
from collections.abc import Iterable

from mnemo.models import ContentType
from mnemo.parsing import ContentBlock

CONTEXT_CAP = 600
_NUMBERED = re.compile(r"^(?:Figure|Fig\.?)\s+(\S+)$")
# "Fig. 7-2" mustn't end a sentence.
_SENTENCE_END = re.compile(r"(?<=[.?!])(?<![Ff][Ii][Gg]\.) ")


def _sentences(content: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(content) if s.strip()]


def figure_contexts(blocks: Iterable[ContentBlock]) -> dict[str, str]:
    """Image href to its context; a repeated image keeps its first occurrence's."""
    blocks = list(blocks)
    text = [s for b in blocks if b.content_type == ContentType.TEXT for s in _sentences(b.content)]
    cited: dict[str, list[str]] = {}
    first_label: dict[str, str] = {}
    following: dict[str, str] = {}
    for i, block in enumerate(blocks):
        image = block.figure
        if image is None:
            continue
        first_label.setdefault(image.href, image.label)
        if image.label not in cited:
            cited[image.label] = _citing(image.label, text)
        following.setdefault(image.href, _following(blocks, i))
    out: dict[str, str] = {}
    for href, label in first_label.items():
        found = list(dict.fromkeys([*cited[label], *filter(None, [following[href]])]))
        if found:
            out[href] = _capped(found)
    return out


def _citing(label: str, sentences: list[str]) -> list[str]:
    match = _NUMBERED.match(label)
    if not match:
        return []
    number = re.escape(match.group(1))
    cites = re.compile(rf"\bfig(?:ure|\.)?\s+{number}\b(?!\d|-\d)", re.IGNORECASE)
    return [s for s in sentences if cites.search(s)]


def _following(blocks: list[ContentBlock], i: int) -> str:
    """The first sentence of the TEXT block after the run holding blocks[i], if close by."""
    figure = blocks[i]
    label = figure.figure.label if figure.figure else ""
    end = i
    # The images of one figure share the sentence after the last of them.
    while end + 1 < len(blocks) and (nxt := blocks[end + 1].figure) and nxt.label == label:
        end += 1
    for block in blocks[end + 1 : end + 3]:
        if block.figure is not None or block.section_path != figure.section_path:
            return ""
        if block.content_type == ContentType.TEXT:
            sentences = _sentences(block.content)
            return sentences[0] if sentences else ""
    return ""


def _capped(sentences: list[str]) -> str:
    kept: list[str] = []
    for sentence in sentences:
        if len(" ".join([*kept, sentence])) > CONTEXT_CAP:
            break
        kept.append(sentence)
    return " ".join(kept) if kept else sentences[0][:CONTEXT_CAP]
