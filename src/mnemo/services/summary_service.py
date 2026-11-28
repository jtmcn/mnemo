"""Stored book summaries: coverage, staleness, reading position and recap.

Pure functions over the repositories passed in. MCP tools, the CLI and skills
render the `SummaryView` built here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import get_args

from mnemo.models import Book, SummaryKind
from mnemo.storage.repository import BookRepository, ChunkRepository, SectionRange
from mnemo.storage.summaries import (
    BookOverview,
    ReadingPosition,
    SectionSummary,
    SummaryRepository,
    new_overview,
    new_position,
    new_section_summary,
)

_KINDS: tuple[str, ...] = get_args(SummaryKind)


@dataclass(frozen=True)
class Unit:
    path: tuple[str, ...]
    label: str
    start: int
    end: int


@dataclass(frozen=True)
class SummaryEntry:
    summary: SectionSummary
    stale: bool


@dataclass(frozen=True)
class ResolvedPosition:
    section_path: tuple[str, ...]
    through_sequence: int | None
    uncertain: bool


@dataclass(frozen=True)
class SummaryView:
    book: Book
    kind: SummaryKind
    through: int | None
    overview: BookOverview | None
    entries: list[SummaryEntry]
    position: ResolvedPosition | None
    uncovered: list[Unit]
    stale: list[Unit]
    total_units: int


@dataclass(frozen=True)
class ReadingRow:
    book_id: str
    title: str
    kind: SummaryKind
    label: str
    percent: float | None
    mapped: int | None
    total: int | None
    last_activity: datetime


def units_at_depth(ranges: list[SectionRange], depth: int) -> list[Unit]:
    """Group consecutive ranges sharing `path[:depth]` into one unit each."""
    units: list[Unit] = []
    for r in ranges:
        key = r.path[:depth]
        if units and units[-1].path == key:
            last = units[-1]
            units[-1] = Unit(key, last.label, last.start, max(last.end, r.end))
        else:
            units.append(Unit(key, key[-1], r.start, r.end))
    return units


def _untitled(start: int, end: int) -> Unit:
    return Unit((), f"Untitled (seq {start}–{end})", start, end)


def _tile(units: list[Unit], last_sequence: int) -> list[Unit]:
    """Fill sequence spans no unit covers with Untitled units, in reading order."""
    covered: set[int] = set()
    for u in units:
        covered.update(range(u.start, u.end + 1))
    gaps: list[Unit] = []
    start: int | None = None
    for seq in range(last_sequence + 2):
        if seq <= last_sequence and seq not in covered:
            start = seq if start is None else start
        elif start is not None:
            gaps.append(_untitled(start, seq - 1))
            start = None
    return sorted(units + gaps, key=lambda u: (u.start, u.end))


def _truncate(unit: Unit, target: int) -> Unit:
    if unit.end <= target:
        return unit
    if not unit.path:
        return _untitled(unit.start, target)
    return Unit(unit.path, unit.label, unit.start, target)


def _is_stale(s: SectionSummary, chunk_repo: ChunkRepository) -> bool:
    current = chunk_repo.fingerprint_range(s.book_id, s.start_sequence, s.end_sequence)
    return current != s.content_fingerprint


def _last_sequence(chunk_repo: ChunkRepository, book_id: str) -> int:
    # The chunker numbers sequences 0..n-1 without gaps.
    return chunk_repo.count_by_book(book_id) - 1


def resolve_position(
    p: ReadingPosition, ranges: list[SectionRange], *, last_sequence: int | None = None
) -> ResolvedPosition:
    """Resolve a stored position against the current outline.

    An empty stored path has no heading to follow, so it trusts the stored sequence.
    """
    if not p.section_path:
        if last_sequence is not None and p.through_sequence > last_sequence:
            return ResolvedPosition((), None, True)
        return ResolvedPosition((), p.through_sequence, False)
    n = len(p.section_path)
    ends = [r.end for r in ranges if r.path[:n] == p.section_path]
    if not ends:
        return ResolvedPosition(p.section_path, None, True)
    return ResolvedPosition(p.section_path, max(ends), False)


def build_view(
    book_id: str,
    kind: SummaryKind,
    *,
    depth: int = 1,
    through: int | None = None,
    book_repo: BookRepository,
    chunk_repo: ChunkRepository,
    summary_repo: SummaryRepository,
) -> SummaryView:
    if depth < 1:
        raise ValueError("depth must be >= 1")
    book = book_repo.get(book_id)
    if book is None:
        raise LookupError(f"Book not found: {book_id}")
    ranges = chunk_repo.get_section_ranges(book_id)
    last = _last_sequence(chunk_repo, book_id)

    position: ResolvedPosition | None = None
    if kind != "reference":
        stored = summary_repo.latest_position(book_id, kind)
        if stored is not None:
            position = resolve_position(stored, ranges, last_sequence=last)

    units = _tile(units_at_depth(ranges, depth), last)
    if kind == "fiction" and through is None and position is not None and position.uncertain:
        # Guessing a fiction target could spoil; the caller must say where they are.
        return SummaryView(book, kind, through, None, [], position, [], [], len(units))

    bounded = through is not None or (position is not None and not position.uncertain)
    if through is not None:
        target = through
    elif position is not None and position.through_sequence is not None:
        target = position.through_sequence
    else:
        target = last

    # Unbounded views keep summaries past the book's end so they still show as stale.
    entries = [
        SummaryEntry(s, _is_stale(s, chunk_repo))
        for s in summary_repo.latest_section_summaries(book_id, kind)
        if not bounded or s.end_sequence <= target
    ]
    fresh: set[int] = set()
    spanned: set[int] = set()
    for e in entries:
        seqs = range(e.summary.start_sequence, e.summary.end_sequence + 1)
        spanned.update(seqs)
        if not e.stale:
            fresh.update(seqs)

    uncovered: list[Unit] = []
    stale: list[Unit] = []
    for unit in units:
        if unit.start > target:
            break
        window = range(unit.start, min(unit.end, target) + 1)
        if all(s in fresh for s in window):
            continue
        if all(s in spanned for s in window):
            stale.append(_truncate(unit, target))
        else:
            uncovered.append(_truncate(unit, target))

    return SummaryView(
        book=book,
        kind=kind,
        through=through,
        overview=summary_repo.latest_overview(book_id, kind, through=target),
        entries=entries,
        position=position,
        uncovered=uncovered,
        stale=stale,
        total_units=len(units),
    )


def _span(label: str, start: int, end: int) -> str:
    return f"{label} (seq {start}–{end})"


def _unit_line(u: Unit) -> str:
    # Untitled labels already carry their range.
    return f"- {u.label}" if not u.path else f"- {_span(u.label, u.start, u.end)}"


def _position_line(view: SummaryView) -> str | None:
    p = view.position
    if p is None:
        return None
    # Full path, since chapter names often repeat across Parts.
    where = " > ".join(p.section_path) if p.section_path else None
    if p.uncertain:
        line = f"Position uncertain (outline changed): {where or 'unknown'}"
        if view.kind == "fiction" and view.through is None:
            line += ". Pass through_sequence or set the reading position to see the recap."
        return line
    seq = f"through seq {p.through_sequence}"
    label = f"{where} ({seq})" if where else seq
    saved, through = p.through_sequence, view.through
    if saved is not None and through is not None and through < saved:
        # Naming a later fiction section would spoil the re-read.
        return None if view.kind == "fiction" else f"Saved position (ahead of this recap): {label}"
    return f"Position: {label}"


def render_recap(view: SummaryView) -> str:
    parts = [f"## {view.book.title} — {view.kind} recap"]
    if view.overview is not None:
        o = view.overview
        parts.append(f"### Overview (through seq {o.through_sequence})\n\n{o.content}")
    for e in view.entries:
        s = e.summary
        heading = _span(s.label, s.start_sequence, s.end_sequence)
        if s.label.endswith(heading[len(s.label) :]):
            heading = s.label
        if e.stale:
            heading += " — possibly stale"
        parts.append(f"### {heading}\n\n{s.content}")
    if view.uncovered:
        parts.append("### Not yet summarized\n\n" + "\n".join(map(_unit_line, view.uncovered)))
    if view.stale:
        parts.append("### Stale\n\n" + "\n".join(map(_unit_line, view.stale)))
    position_line = _position_line(view)
    if position_line is not None:
        parts.append(position_line)
    return "\n\n".join(parts) + "\n"


def _check_kind(kind: str) -> None:
    if kind not in _KINDS:
        raise ValueError(f"Unknown kind: {kind!r} (expected one of {', '.join(_KINDS)})")


def save_section_summary(
    book_id: str,
    kind: SummaryKind,
    section_path: list[str],
    label: str,
    start: int,
    end: int,
    content: str,
    *,
    chunk_repo: ChunkRepository,
    summary_repo: SummaryRepository,
) -> SectionSummary:
    _check_kind(kind)
    if not content.strip():
        raise ValueError("Summary content is blank")
    if end < start:
        raise ValueError(f"end_sequence {end} is before start_sequence {start}")
    fingerprint = chunk_repo.fingerprint_range(book_id, start, end)
    if fingerprint is None:
        raise ValueError(f"Range {start}–{end} is not in book {book_id}")
    summary = new_section_summary(
        book_id=book_id,
        kind=kind,
        section_path=tuple(section_path),
        label=label,
        start_sequence=start,
        end_sequence=end,
        content_fingerprint=fingerprint,
        content=content,
    )
    summary_repo.add_section_summary(summary)
    return summary


def save_overview(
    book_id: str,
    kind: SummaryKind,
    through_sequence: int,
    content: str,
    *,
    chunk_repo: ChunkRepository,
    summary_repo: SummaryRepository,
) -> BookOverview:
    """Save an overview covering the book through `through_sequence`."""
    _check_kind(kind)
    if not content.strip():
        raise ValueError("Overview content is blank")
    if chunk_repo.fingerprint_range(book_id, through_sequence, through_sequence) is None:
        raise ValueError(f"Sequence {through_sequence} is not in book {book_id}")
    overview = new_overview(
        book_id=book_id, kind=kind, through_sequence=through_sequence, content=content
    )
    summary_repo.add_overview(overview)
    return overview


def set_position(
    book_id: str,
    kind: SummaryKind,
    section_path: list[str],
    *,
    through_sequence: int | None = None,
    chunk_repo: ChunkRepository,
    summary_repo: SummaryRepository,
) -> ReadingPosition:
    """Save a reading position.

    A non-empty path wins over `through_sequence`; an empty path (headingless
    book) needs `through_sequence`.
    """
    _check_kind(kind)
    if kind == "reference":
        raise ValueError("Reference books track coverage, not a reading position")
    path = tuple(section_path)
    if path:
        ends = [
            r.end for r in chunk_repo.get_section_ranges(book_id) if r.path[: len(path)] == path
        ]
        if not ends:
            raise ValueError(f"No section matches {' > '.join(path)}")
        seq = max(ends)
    else:
        if through_sequence is None:
            raise ValueError("through_sequence is required when section_path is empty")
        if chunk_repo.fingerprint_range(book_id, through_sequence, through_sequence) is None:
            raise ValueError(f"Sequence {through_sequence} is not in book {book_id}")
        seq = through_sequence
    position = new_position(book_id=book_id, kind=kind, section_path=path, through_sequence=seq)
    summary_repo.add_position(position)
    return position


def reading_list(
    *,
    book_repo: BookRepository,
    chunk_repo: ChunkRepository,
    summary_repo: SummaryRepository,
) -> list[ReadingRow]:
    """Books in progress (fiction/non-fiction positions) and reference maps."""
    rows: list[ReadingRow] = []
    for p in summary_repo.latest_positions():
        if p.kind == "reference":
            continue
        book = book_repo.get(p.book_id)
        if book is None:
            continue
        count = chunk_repo.count_by_book(p.book_id)
        resolved = resolve_position(
            p, chunk_repo.get_section_ranges(p.book_id), last_sequence=count - 1
        )
        seq = resolved.through_sequence
        percent = (seq + 1) / count if seq is not None and count else None
        label = p.section_path[-1] if p.section_path else f"seq {p.through_sequence}"
        rows.append(
            ReadingRow(book.id, book.title, p.kind, label, percent, None, None, p.created_at)
        )

    for book in book_repo.list_all():
        summaries = summary_repo.latest_section_summaries(book.id, "reference")
        if not summaries:
            continue
        view = build_view(
            book.id,
            "reference",
            book_repo=book_repo,
            chunk_repo=chunk_repo,
            summary_repo=summary_repo,
        )
        mapped = view.total_units - len(view.uncovered) - len(view.stale)
        activity = max(s.created_at for s in summaries)
        if view.overview is not None:
            activity = max(activity, view.overview.created_at)
        label = f"{mapped} of {view.total_units} sections mapped"
        rows.append(
            ReadingRow(
                book.id, book.title, "reference", label, None, mapped, view.total_units, activity
            )
        )
    return rows
