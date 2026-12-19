"""The book's own sentences about a figure: those citing it, then the one after it."""

from __future__ import annotations

import re
from collections.abc import Iterable

from mnemo.figures.credit import is_prose_credit
from mnemo.models import ContentType
from mnemo.parsing import ContentBlock

CONTEXT_CAP = 600
_NUMBERED = re.compile(r"^(?:Figure|Fig\.?)\s+(\S+)$")
_CITATION = re.compile(r"\bfig(?:ure|\.)?\s+([\w.-]*\d[\w-]*|(?-i:[IVXLC]+)\b)", re.IGNORECASE)
_END = re.compile(r"[.?!][\"”’')\]]*\s+")
_ABBREVIATIONS = frozenset(
    ["mr", "mrs", "ms", "dr", "st", "no", "vol", "vs", "etc", "e.g", "i.e", "cf", "fig"]
)


def _key(number: str) -> str:
    return number.rstrip(".-").lower()


def _abbreviation(words: list[str]) -> bool:
    """Whether the period after words[-1] ends an abbreviation or an initial."""
    word = words[-1].lstrip("\"“‘'([") if words else ""
    if word.lower() in _ABBREVIATIONS:
        return True
    # "K. Gypsy" is an initial; "the key of C. Play" ends a sentence.
    return len(word) == 1 and word.isupper() and not (len(words) > 1 and words[-2][0].islower())


def _sentences(content: str) -> list[str]:
    """Sentences of content, credit lines dropped; a period after "Mr" or "K" ends none."""
    parts: list[str] = []
    start = 0
    for end in _END.finditer(content):
        after = content[end.end() : end.end() + 1]
        if not after or not (after.isupper() or after.isdigit() or after in "\"“‘'"):
            continue
        bare_period = end.group(0)[0] == "." and end.group(0)[1].isspace()
        if bare_period and _abbreviation(content[start : end.start()].rsplit(None, 2)[-2:]):
            continue
        parts.append(content[start : end.end()])
        start = end.end()
    parts.append(content[start:])
    return [s for s in (p.strip() for p in parts) if s and not is_prose_credit(s)]


def figure_contexts(blocks: Iterable[ContentBlock]) -> dict[str, str]:
    """Image href to its context; a repeated image keeps its first occurrence's."""
    blocks = list(blocks)
    cited: dict[str, list[str]] = {}
    for block in blocks:
        if block.content_type != ContentType.TEXT:
            continue
        for sentence in _sentences(block.content):
            for number in {_key(m.group(1)) for m in _CITATION.finditer(sentence)}:
                cited.setdefault(number, []).append(sentence)
    first_label: dict[str, str] = {}
    following: dict[str, str] = {}
    for i, block in enumerate(blocks):
        if block.figure is not None:
            first_label.setdefault(block.figure.href, block.figure.label)
            following.setdefault(block.figure.href, _following(blocks, i))
    out: dict[str, str] = {}
    for href, label in first_label.items():
        match = _NUMBERED.match(label)
        citing = cited.get(_key(match.group(1)), []) if match else []
        found = list(dict.fromkeys([*citing, *filter(None, [following[href]])]))
        if found:
            out[href] = _capped(found)
    return out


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
    """Whole sentences in order while they fit; a first one too long is cut at a word."""
    if len(sentences[0]) > CONTEXT_CAP:
        cut = sentences[0][: CONTEXT_CAP + 1]
        return cut.rsplit(" ", 1)[0] if " " in cut else cut[:CONTEXT_CAP]
    kept: list[str] = []
    for sentence in sentences:
        if len(" ".join([*kept, sentence])) <= CONTEXT_CAP:
            kept.append(sentence)
    return " ".join(kept)
