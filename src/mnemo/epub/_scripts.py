"""Superscript and subscript markup rewritten as ^x / _x text before extraction."""

from __future__ import annotations

import re
from collections.abc import Iterable

from bs4 import Tag
from bs4.element import NavigableString

_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_ALIGN = re.compile(r"vertical-align\s*:\s*(super|sub)\b", re.IGNORECASE)
_SIMPLE_CLASS = re.compile(r"^\.([\w-]+)$")
_ALIGN_MARKS = {"super": "^", "sub": "_"}
_TAG_MARKS = {"sup": "^", "sub": "_"}
_INLINE = frozenset(
    {"span", "em", "strong", "b", "i", "u", "s", "small", "font", "abbr", "cite", "var", "a"}
    | _TAG_MARKS.keys()
)
# Code keeps its text verbatim; heading text becomes section_path, which summaries key on.
_SKIP_ANCESTORS = ["pre", "code", "math", "h1", "h2", "h3", "h4", "h5", "h6"]


def script_classes(css_texts: Iterable[str]) -> dict[str, str]:
    """Map each simple `.class` rule that sets vertical-align super/sub to "^" or "_"."""
    classes: dict[str, str] = {}
    for css in css_texts:
        for selectors, declarations in _RULE.findall(_COMMENT.sub("", css)):
            align = _ALIGN.search(declarations)
            if not align:
                continue
            for selector in selectors.split(","):
                simple = _SIMPLE_CLASS.match(selector.strip())
                if simple:
                    classes[simple.group(1)] = _ALIGN_MARKS[align.group(1).lower()]
    return classes


def inline_scripts(body: Tag, classes: dict[str, str]) -> None:
    """Rewrite super/subscripts in body as "^x"/"_x" text glued to their neighbours."""
    targets = [el for el in body.find_all(True) if _mark(el, classes)]
    # Innermost first, so an outer script reads its inner ones already rewritten.
    for el in reversed(targets):
        mark = _mark(el, classes)
        if not mark or _skipped(el):
            continue
        text = el.get_text().strip()
        # Punctuation between footnote references (<sup>,</sup>) is no exponent.
        if not any(c.isalnum() for c in text):
            continue
        marker = f"{mark}{text}" if text.isalnum() else f"{mark}({text})"
        block = _block(el)

        prev = _neighbour(el, block, forward=False)
        if prev is not None and not prev[-1].isspace():
            anchor = NavigableString(str(prev) + marker)
            el.decompose()
            prev.replace_with(anchor)
        else:
            anchor = NavigableString(marker)
            el.replace_with(anchor)

        nxt = _neighbour(anchor, block, forward=True)
        if nxt is not None and not nxt[0].isspace():
            merged = NavigableString(str(anchor) + str(nxt))
            nxt.extract()
            anchor.replace_with(merged)


def _mark(el: Tag, classes: dict[str, str]) -> str | None:
    # A block styled as a script (a td or p) is layout, not an exponent.
    if el.name not in _INLINE:
        return None
    if el.name in _TAG_MARKS:
        return _TAG_MARKS[el.name]
    for name in el.get_attribute_list("class"):
        if name in classes:
            return classes[name]
    style = el.get("style")
    if isinstance(style, str):
        align = _ALIGN.search(style)
        if align:
            return _ALIGN_MARKS[align.group(1).lower()]
    return None


def _skipped(el: Tag) -> bool:
    """Footnote links and code, math or heading text stay as they are."""
    if el.name == "a" or el.find("a") is not None:
        return True
    link = el.find_parent("a")
    if link is not None and link.get_text().strip() == el.get_text().strip():
        return True
    return el.find_parent(_SKIP_ANCESTORS) is not None


def _block(el: Tag) -> Tag:
    for parent in el.parents:
        if parent.name not in _INLINE:
            return parent
    return el


def _neighbour(
    start: Tag | NavigableString, block: Tag, *, forward: bool
) -> NavigableString | None:
    """The nearest non-empty plain string beside start, with only inline tags between."""
    elements = start.next_elements if forward else start.previous_elements
    for item in elements:
        if isinstance(item, Tag):
            # A <br>, heading, pre or cell boundary ends the run of text.
            if item.name not in _INLINE:
                return None
            continue
        if type(item) is not NavigableString or not item:
            continue
        return item if _inline_path(item, block) else None
    return None


def _inline_path(s: NavigableString, block: Tag) -> bool:
    """s sits in block with only inline tags between (not inside a heading or cell)."""
    for parent in s.parents:
        if parent is block:
            return True
        if parent.name not in _INLINE:
            return False
    return False
