"""Names for PDF bookmarks that carry a typesetter's file name instead of a title."""

from __future__ import annotations

import os
import re

_MACHINE_MADE = re.compile(r"[\w.-]+")
_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]*$")
_BOOKMARK_CHAPTER = re.compile(r"(?:^|[-_])Ch(?:apter)?0*(\d+)$", re.IGNORECASE)
_TITLE_NUMBER = re.compile(r"(?:chapter\s+)?(\d+)\b", re.IGNORECASE)
_BARE_SECTION_NUMBER = re.compile(r"\d+(?:\.\d+)*")


def is_machine_made(title: str) -> bool:
    """A file name such as "X123-Ch01": one token of word characters with a digit or "_"."""
    return (
        not any(c.isspace() for c in title)
        and _MACHINE_MADE.fullmatch(title) is not None
        and any(c.isdigit() or c == "_" for c in title)
    )


def is_section_bookmark(title: str) -> bool:
    """A child bookmark that lists a section: a bare number such as "2.1", or not a file name."""
    return _BARE_SECTION_NUMBER.fullmatch(title) is not None or not is_machine_made(title)


def shared_prefix(titles: list[str]) -> str:
    """The job-code prefix, up to a "-" or "_", that two or more machine-made titles share."""
    machine = [t for t in titles if is_machine_made(t)]
    if len(machine) < 2:
        return ""
    common = os.path.commonprefix(machine)
    prefix = common[: max(common.rfind("-"), common.rfind("_")) + 1]
    # A letters-only prefix ("Lab-") belongs to the title; a job code carries a digit.
    return prefix if any(c.isdigit() for c in prefix) else ""


def bookmark_chapter(title: str) -> str | None:
    """The chapter number a bookmark such as "X123-Ch02.qxd" names."""
    match = _BOOKMARK_CHAPTER.search(_EXTENSION.sub("", title))
    return match.group(1) if match else None


def clean_bookmark(title: str, prefix: str) -> str:
    """A chapter bookmark as "Chapter N"; anything else without its prefix and extension."""
    number = bookmark_chapter(title)
    if number:
        return f"Chapter {number}"
    if not prefix:
        return title
    return _EXTENSION.sub("", title.removeprefix(prefix)) or title


def display_title(
    bookmark: str, prefix: str, printed_number: str | None, printed_title: str | None
) -> str:
    """The printed chapter title, numbered, when the bookmark names a chapter."""
    number = bookmark_chapter(bookmark)
    if number and printed_title:
        return f"{printed_number or number}. {printed_title}"
    return clean_bookmark(bookmark, prefix)


def chapter_number(title: str, printed_number: str | None) -> str | None:
    """The printed bare number, else a leading number in the title."""
    if printed_number:
        return printed_number
    match = _TITLE_NUMBER.match(title)
    return match.group(1) if match else None


def numbered_heading(text: str, chapter: str) -> int | None:
    """2 for a "c.n Title" heading in chapter c, 3 for "c.n.n Title"; else None."""
    match = re.match(rf"{re.escape(chapter)}\.\d+(\.\d+)?\s+(\w)", text)
    if match is None or not match.group(2).isupper():
        return None
    return 3 if match.group(1) else 2
