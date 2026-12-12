"""Group a displayed equation, set as scattered text boxes, into one passage."""

from __future__ import annotations

import re
import unicodedata

from pdfminer.layout import LTChar, LTTextBox, LTTextLine

from mnemo.parsing.text import is_monospace_font
from mnemo.pdf.glyphs import is_math_pi

_MAX_LINES = 3
_MAX_LINE_CHARS = 40
_FRACTION_PART_CHARS = 6
_EQUATION_NUMBER = re.compile(r"\(\d+(\.\d+)*\)")
_GREEK = range(0x0370, 0x0400)
_WHITESPACE = re.compile(r"\s+")

# (x0, x1) of a text column.
Span = tuple[float, float]


def is_math_char(char: LTChar) -> bool:
    """A glyph only math sets: a recovered Pi glyph, a non-ASCII math symbol, or Greek."""
    if is_monospace_font(char.fontname):
        return False
    text = char.get_text()
    if is_math_pi(char.fontname) and text.strip():
        return True
    # ASCII = + < > also fill tables and prose, so they never count.
    return any((ord(c) > 127 and unicodedata.category(c) == "Sm") or ord(c) in _GREEK for c in text)


def is_display_box(box: LTTextBox) -> bool:
    """A short box holding a piece of a displayed equation."""
    lines = _lines(box)
    if len(lines) > _MAX_LINES or any(len(_text(line)) > _MAX_LINE_CHARS for line in lines):
        return False
    return (
        _has_math(box)
        or is_fraction(box)
        or _EQUATION_NUMBER.fullmatch(box.get_text().strip()) is not None
    )


def is_fraction(box: LTTextBox) -> bool:
    """Two short lines stacked on one x-range, such as d over dt."""
    lines = _lines(box)
    if len(lines) != 2:
        return False
    top, bottom = lines
    short = all(len(_text(line)) <= _FRACTION_PART_CHARS for line in lines)
    return short and top.x0 < bottom.x1 and bottom.x0 < top.x1


def is_math_region(boxes: list[LTTextBox]) -> bool:
    """Whether a run of display boxes holds math, not only equation numbers."""
    return any(_has_math(box) or is_fraction(box) for box in boxes)


def in_span(box: LTTextBox, span: Span | None) -> bool:
    """Whether at least half the box's width lies inside span; any box does without one."""
    if span is None:
        return True
    overlap = min(box.x1, span[1]) - max(box.x0, span[0])
    return overlap >= (box.x1 - box.x0) / 2


def column_of(box: LTTextBox, body: list[LTTextBox]) -> Span | None:
    """The x-span of the latest body paragraph the box sits in; short boxes make no column."""
    for paragraph in reversed(body):
        span = (paragraph.x0, paragraph.x1)
        if len(_lines(paragraph)) > _MAX_LINES and in_span(box, span):
            return span
    return None


def render_region(boxes: list[LTTextBox]) -> str:
    """The boxes as rows top to bottom, each read left to right, fractions as num/den."""
    rows: list[tuple[float, float, list[LTTextBox]]] = []
    for box in sorted(boxes, key=lambda box: -box.y1):
        for i, (y0, y1, row) in enumerate(rows):
            if box.y0 < y1 and y0 < box.y1:
                rows[i] = (min(y0, box.y0), max(y1, box.y1), [*row, box])
                break
        else:
            rows.append((box.y0, box.y1, [box]))
    return "\n".join(
        " ".join(_piece(box) for box in sorted(row, key=lambda box: box.x0)) for _, _, row in rows
    )


def _piece(box: LTTextBox) -> str:
    if is_fraction(box):
        return "/".join(_text(line) for line in _lines(box))
    return _WHITESPACE.sub(" ", box.get_text()).strip()


def _has_math(box: LTTextBox) -> bool:
    return any(
        isinstance(char, LTChar) and is_math_char(char) for line in _lines(box) for char in line
    )


def _lines(box: LTTextBox) -> list[LTTextLine]:
    return [line for line in box if isinstance(line, LTTextLine)]


def _text(line: LTTextLine) -> str:
    return line.get_text().strip()
