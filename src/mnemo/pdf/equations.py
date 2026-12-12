"""Group a displayed equation, set as scattered text boxes, into one passage."""

from __future__ import annotations

import re
import unicodedata

from pdfminer.layout import LTChar, LTPage, LTTextBox, LTTextLine

from mnemo.parsing.text import is_monospace_font
from mnemo.pdf.glyphs import is_math_pi

_MAX_LINES = 3
_MAX_LINE_CHARS = 40
_FRACTION_PART_CHARS = 6
_EQUATION_NUMBER = re.compile(r"\(\d+(\.\d+)*\)")
_ENDS_NUMBERED = re.compile(r"\(\d+(\.\d+)+\)$")
_SECTION_HEADING = re.compile(r"\d+(\.\d+)+\s+[A-Z]")
_PROSE_WORD = re.compile(r"\b[a-z][A-Za-z]{3,}\b")
# ASCII operators, digits, brackets and one- or two-letter variables ("=", "+ u", "dt").
_ASCII_FRAGMENT = re.compile(r"(?:[\s\d=+\-*/<>()\[\]{}.,]|\b[A-Za-z]{1,2}\b)+")
# The only math a number column holds: bounds, signs and approximations ("≤ 25%", "≈ 22").
_NUMBER_COLUMN_MATH = "<>≤≥±−≈∼~"
_TO = re.compile(r"\bto\b")
# Not "-" or "/": "θ-axis" and "θ/s" are labels and units.
_RELATIONS = "=+<>*"
# A micro sign before a unit letter is a unit ("μm"), not a variable.
_MICRO = "μµ"
_UNIT_LETTERS = "mgslLM"
_GRID_ROWS = 3
_GRID_PIECES = 3
_GREEK = range(0x0370, 0x0400)
_WHITESPACE = re.compile(r"\s+")

# (x0, x1) of a text column.
Span = tuple[float, float]


def is_math_char(char: LTChar) -> bool:
    """A glyph only math sets: a non-ASCII Pi glyph, a non-ASCII math symbol, or Greek."""
    if is_monospace_font(char.fontname):
        return False
    # ASCII = + < > also fill tables and prose, so they never count, even from a Pi font.
    pi = is_math_pi(char.fontname)
    return any(
        ord(c) > 127 and (pi or unicodedata.category(c) == "Sm" or ord(c) in _GREEK)
        for c in char.get_text()
    )


def is_display_box(box: LTTextBox) -> bool:
    """A short box holding a piece of a displayed equation."""
    lines = _lines(box)
    if len(lines) > _MAX_LINES or any(len(_text(line)) > _MAX_LINE_CHARS for line in lines):
        return False
    text = box.get_text().strip()
    # A section heading or a phrase of words is text, whatever symbol it holds.
    if _SECTION_HEADING.match(text) or len(_PROSE_WORD.findall(text)) >= 2:
        return False
    return (
        _has_math(box)
        or _has_pi(box)
        or _ASCII_FRAGMENT.fullmatch(text) is not None
        or is_fraction(box)
        or _EQUATION_NUMBER.fullmatch(text) is not None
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
    """Whether a run of display boxes holds math, not a table, a number column or a lone glyph.

    Fractions and ASCII operators count only once a non-ASCII math glyph is there.
    """
    math = [char.get_text() for box in boxes for char in _math_chars(box)]
    if not math:
        return False
    text = " ".join(box.get_text() for box in boxes)
    if _is_number_column(math, text) or _is_grid(boxes):
        return False
    # A lone glyph needs another operator: "Client → Server" is a label, "y = αx" is math.
    rest = text.replace(math[0], "", 1)
    # An equation number stands in for it beside a relation: "a ≡ b (3.84)".
    numbered = any(unicodedata.category(c) == "Sm" for c in math[0]) and any(
        _ENDS_NUMBERED.search(box.get_text().strip()) for box in boxes
    )
    return (
        len(math) >= 2
        or any(is_fraction(box) for box in boxes)
        or any(c in _RELATIONS or unicodedata.category(c) == "Sm" for c in rest)
        or numbered
    )


def in_span(box: LTTextBox, span: Span | None) -> bool:
    """Whether at least half the box's width lies inside span; any box does without one."""
    if span is None:
        return True
    overlap = min(box.x1, span[1]) - max(box.x0, span[0])
    return overlap >= (box.x1 - box.x0) / 2


def column_of(box: LTTextBox, body: list[LTTextBox], page: LTPage) -> Span:
    """The x-span of the body column a display run starting at box sits in.

    That is the latest paragraph above it holding it, else any on the page, else the
    page half when text sits in both halves, else the whole page.
    """
    paragraphs = [b for b in page if isinstance(b, LTTextBox) and len(_lines(b)) > _MAX_LINES]
    for paragraph in [*reversed(body), *paragraphs]:
        span = (paragraph.x0, paragraph.x1)
        if len(_lines(paragraph)) > _MAX_LINES and in_span(box, span):
            return span
    middle = (page.x0 + page.x1) / 2
    if any(p.x1 <= middle for p in paragraphs) and any(p.x0 >= middle for p in paragraphs):
        return (page.x0, middle) if (box.x0 + box.x1) / 2 < middle else (middle, page.x1)
    return (page.x0, page.x1)


def render_region(boxes: list[LTTextBox]) -> str:
    """The boxes as rows top to bottom, each read left to right, fractions as num/den."""
    return "\n".join(" ".join(_piece(box) for box in row) for row in _rows(boxes))


def _rows(boxes: list[LTTextBox]) -> list[list[LTTextBox]]:
    """Boxes clustered into rows by vertical overlap, top to bottom, each ordered by x."""
    rows: list[tuple[float, float, list[LTTextBox]]] = []
    for box in sorted(boxes, key=lambda box: -box.y1):
        for i, (y0, y1, row) in enumerate(rows):
            if box.y0 < y1 and y0 < box.y1:
                rows[i] = (min(y0, box.y0), max(y1, box.y1), [*row, box])
                break
        else:
            rows.append((box.y0, box.y1, [box]))
    return [sorted(row, key=lambda box: box.x0) for _, _, row in rows]


def _is_grid(boxes: list[LTTextBox]) -> bool:
    """Rows of several separate cells are a table, such as a truth table."""
    return sum(len(row) >= _GRID_PIECES for row in _rows(boxes)) >= _GRID_ROWS


def _is_number_column(math: list[str], text: str) -> bool:
    """Bounded, signed or approximate numbers ("> 5 to ≤ 25%", "78% ≈ 22") with nothing else."""
    return all(c in _NUMBER_COLUMN_MATH for c in math) and all(
        c in _NUMBER_COLUMN_MATH
        or c.isdigit()
        or c.isspace()
        or c == "%"
        or unicodedata.category(c)[0] == "P"
        for c in _TO.sub("", text)
    )


def _piece(box: LTTextBox) -> str:
    if is_fraction(box):
        return "/".join(_text(line) for line in _lines(box))
    return _WHITESPACE.sub(" ", box.get_text()).strip()


def _has_math(box: LTTextBox) -> bool:
    return bool(_math_chars(box))


def _math_chars(box: LTTextBox) -> list[LTChar]:
    found: list[LTChar] = []
    for line in _lines(box):
        items = list(line)
        for char, after in zip(items, [*items[1:], None], strict=True):
            unit = after is not None and after.get_text() in _UNIT_LETTERS
            if not isinstance(char, LTChar) or (char.get_text() in _MICRO and unit):
                continue
            if is_math_char(char):
                found.append(char)
    return found


def _has_pi(box: LTTextBox) -> bool:
    # A Pi "=" or "+" between fragments joins a region, though it can't qualify one.
    return any(
        isinstance(char, LTChar) and is_math_pi(char.fontname) and char.get_text().strip()
        for line in _lines(box)
        for char in line
    )


def _lines(box: LTTextBox) -> list[LTTextLine]:
    return [line for line in box if isinstance(line, LTTextLine)]


def _text(line: LTTextLine) -> str:
    return line.get_text().strip()
