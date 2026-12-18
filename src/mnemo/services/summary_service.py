"""Stored book summaries: coverage, staleness, reading position and recap.

Pure functions over the repositories passed in. MCP tools, the CLI and skills
render the `SummaryView` built here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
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
    overview_stale: bool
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
    summarized_kinds: tuple[SummaryKind, ...]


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


def stale_count(book_id: str, conn: sqlite3.Connection) -> int:
    """How many of the book's latest section summaries no longer match their chunks."""
    chunk_repo, summary_repo = ChunkRepository(conn), SummaryRepository(conn)
    return sum(
        _is_stale(s, chunk_repo)
        for kind in summary_repo.kinds_with_summaries(book_id)
        for s in summary_repo.latest_section_summaries(book_id, kind)
    )


def _last_sequence(chunk_repo: ChunkRepository, book_id: str) -> int:
    # The chunker numbers sequences 0..n-1 without gaps.
    return chunk_repo.count_by_book(book_id) - 1


def _section_runs(ranges: list[SectionRange], path: tuple[str, ...]) -> list[Unit]:
    """Contiguous runs of the section at `path`; a heading can repeat in the outline."""
    return [u for u in units_at_depth(ranges, len(path)) if u.path == path]


def _fingerprint_at(chunk_repo: ChunkRepository, book_id: str) -> Callable[[int], str | None]:
    return lambda seq: chunk_repo.fingerprint_range(book_id, seq, seq)


def _nearest(runs: list[Unit], seq: int) -> Unit:
    # Ties go to the earlier run, which can't overshoot a fiction reader.
    return min(runs, key=lambda u: (abs(u.end - seq), u.end))


def _run_list(runs: list[Unit]) -> str:
    return ", ".join(f"seq {u.start}–{u.end}" for u in runs)


def resolve_position(
    p: ReadingPosition,
    ranges: list[SectionRange],
    *,
    fingerprint_at: Callable[[int], str | None],
) -> ResolvedPosition:
    """Resolve a stored position against the current outline.

    A unique heading resolves to its section's end. With no heading, or a heading
    that repeats, only a chunk matching the saved fingerprint is trusted; sequences
    shift on re-chunk, so anything else is uncertain.
    """

    def matches(seq: int) -> bool:
        return p.through_fingerprint != "" and fingerprint_at(seq) == p.through_fingerprint

    if not p.section_path:
        if matches(p.through_sequence):
            return ResolvedPosition((), p.through_sequence, False)
        return ResolvedPosition((), None, True)
    runs = _section_runs(ranges, p.section_path)
    if len(runs) == 1:
        # Accepted gap: a heading that repeated at save time but is unique now.
        return ResolvedPosition(p.section_path, runs[0].end, False)
    hits = [u for u in runs if matches(u.end)]
    if len(hits) == 1:
        return ResolvedPosition(p.section_path, hits[0].end, False)
    return ResolvedPosition(p.section_path, None, True)


def _same_section(stale: SectionSummary, fresh: SectionSummary, ranges: list[SectionRange]) -> bool:
    """Whether `fresh` redoes `stale`'s section, not just another part of it."""
    if not stale.section_path or fresh.section_path != stale.section_path:
        return False
    if fresh.start_sequence <= stale.end_sequence and stale.start_sequence <= fresh.end_sequence:
        return True
    runs = _section_runs(ranges, stale.section_path)
    if not runs:
        return False
    run = _nearest(runs, stale.end_sequence)
    return fresh.start_sequence <= run.start and fresh.end_sequence >= run.end


def _drop_superseded(entries: list[SummaryEntry], ranges: list[SectionRange]) -> list[SummaryEntry]:
    """Drop stale entries redone since: after a re-chunk the redo has a new range key."""
    fresh = [e.summary for e in entries if not e.stale]

    def superseded(s: SectionSummary) -> bool:
        return any(
            f.created_at > s.created_at
            and (
                _same_section(s, f, ranges)
                or (f.start_sequence <= s.start_sequence and f.end_sequence >= s.end_sequence)
            )
            for f in fresh
        )

    return [e for e in entries if not (e.stale and superseded(e.summary))]


def _bounded_end(e: SummaryEntry, ranges: list[SectionRange], *, fiction: bool) -> int | None:
    """Where an entry ends for a bounded view; None hides it.

    A stale entry's stored range may predate a re-chunk, so follow its heading.
    """
    s = e.summary
    if not e.stale:
        return s.end_sequence
    if not s.section_path:
        # No heading to follow: its stored end may now sit past the reader's point.
        return None if fiction else s.end_sequence
    runs = _section_runs(ranges, s.section_path)
    if not runs:
        return None if fiction else s.end_sequence
    if fiction:
        # Old sequences can sit nearest an earlier repeat of the heading; take the last.
        return runs[-1].end
    run = _nearest(runs, s.end_sequence)
    # A partial summary still inside its section keeps its own end.
    if run.start <= s.start_sequence and s.end_sequence <= run.end:
        return s.end_sequence
    return run.end


def _stale_span(
    s: SectionSummary, seqs: set[int], ranges: list[SectionRange], units: list[Unit]
) -> set[int]:
    """Where a stale summary's section sits now: its heading's runs if it still
    exists (it may have moved), else its stored range (it may have been renamed)."""
    if not s.section_path:
        # Untitled text a new heading has claimed isn't this summary's any more.
        untitled = {seq for u in units if not u.path for seq in range(u.start, u.end + 1)}
        return seqs & untitled
    runs = _section_runs(ranges, s.section_path)
    if not runs:
        return seqs
    return {seq for u in runs for seq in range(u.start, u.end + 1)}


def _pick_overview(
    book_id: str,
    kind: SummaryKind,
    target: int,
    *,
    strict: bool,
    chunk_repo: ChunkRepository,
    summary_repo: SummaryRepository,
) -> tuple[BookOverview | None, bool]:
    """Newest overview within `target` and whether it's possibly stale; strict skips stale."""
    for o in summary_repo.overviews(book_id, kind, through=target):
        current = chunk_repo.fingerprint_range(book_id, o.through_sequence, o.through_sequence)
        # Rows from before migration 010 have '' and can't be verified.
        if o.through_fingerprint and current == o.through_fingerprint:
            return o, False
        if not strict:
            return o, True
    return None, False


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
            position = resolve_position(
                stored, ranges, fingerprint_at=_fingerprint_at(chunk_repo, book_id)
            )

    units = _tile(units_at_depth(ranges, depth), last)
    if kind == "fiction" and through is None and position is not None and position.uncertain:
        # Guessing a fiction target could spoil; the caller must say where they are.
        return SummaryView(book, kind, through, None, False, [], position, [], [], len(units))

    bounded = through is not None or (position is not None and not position.uncertain)
    if through is not None:
        target = through
    elif position is not None and position.through_sequence is not None:
        target = position.through_sequence
    else:
        target = last

    judged = _drop_superseded(
        [
            SummaryEntry(s, _is_stale(s, chunk_repo))
            for s in summary_repo.latest_section_summaries(book_id, kind)
        ],
        ranges,
    )
    # Unbounded views keep summaries past the book's end so they still show as stale.
    entries: list[SummaryEntry] = []
    for e in judged:
        end = _bounded_end(e, ranges, fiction=kind == "fiction") if bounded else None
        if not bounded or (end is not None and end <= target):
            entries.append(e)
    fresh: set[int] = set()
    spanned: set[int] = set()
    for e in entries:
        seqs = set(range(e.summary.start_sequence, e.summary.end_sequence + 1))
        if e.stale:
            spanned.update(_stale_span(e.summary, seqs, ranges, units))
        else:
            spanned.update(seqs)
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
    if kind == "fiction" and not bounded and position is None:
        # With no reader point, chapter titles past it could spoil.
        uncovered = []

    overview, overview_stale = _pick_overview(
        book_id,
        kind,
        target,
        strict=kind == "fiction" and bounded,
        chunk_repo=chunk_repo,
        summary_repo=summary_repo,
    )
    return SummaryView(
        book=book,
        kind=kind,
        through=through,
        overview=overview,
        overview_stale=overview_stale,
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
        note = " — possibly stale" if view.overview_stale else ""
        parts.append(f"### Overview (through seq {o.through_sequence}){note}\n\n{o.content}")
    for e in view.entries:
        if not e.summary.skipped:
            parts.append(f"### {entry_heading(e)}\n\n{e.summary.content}")
    parts.extend(recap_notes(view))
    return "\n\n".join(parts) + "\n"


def entry_heading(e: SummaryEntry) -> str:
    s = e.summary
    a, b = s.start_sequence, s.end_sequence
    heading = s.label if s.label.endswith(f"(seq {a}–{b})") else _span(s.label, a, b)
    return heading + " — possibly stale" if e.stale else heading


def recap_notes(view: SummaryView) -> list[str]:
    """Markdown blocks after the summaries: skipped, uncovered and stale units, position."""
    notes: list[str] = []
    skipped = [entry_heading(e) for e in view.entries if e.summary.skipped]
    if skipped:
        notes.append("Skipped: " + "; ".join(skipped))
    if view.uncovered:
        notes.append("### Not yet summarized\n\n" + "\n".join(map(_unit_line, view.uncovered)))
    if view.stale:
        notes.append("### Stale\n\n" + "\n".join(map(_unit_line, view.stale)))
    position_line = _position_line(view)
    if position_line is not None:
        notes.append(position_line)
    return notes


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
    skipped: bool = False,
    chunk_repo: ChunkRepository,
    summary_repo: SummaryRepository,
) -> SectionSummary:
    """Save a section summary; `skipped` marks the range covered with no summary."""
    _check_kind(kind)
    if skipped:
        content = ""
    elif not content.strip():
        raise ValueError("Summary content is blank (pass skipped to mark it skipped)")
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
    fingerprint = chunk_repo.fingerprint_range(book_id, through_sequence, through_sequence)
    if fingerprint is None:
        raise ValueError(f"Sequence {through_sequence} is not in book {book_id}")
    overview = new_overview(
        book_id=book_id,
        kind=kind,
        through_sequence=through_sequence,
        through_fingerprint=fingerprint,
        content=content,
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

    A non-empty path saves the end of its section; if the heading repeats,
    `through_sequence` picks the run holding it. An empty path (headingless
    book) needs `through_sequence`.
    """
    _check_kind(kind)
    if kind == "reference":
        raise ValueError("Reference books track coverage, not a reading position")
    path = tuple(section_path)
    if path:
        name = " > ".join(path)
        runs = _section_runs(chunk_repo.get_section_ranges(book_id), path)
        if not runs:
            raise ValueError(f"No section matches {name}")
        if through_sequence is not None:
            hits = [u for u in runs if u.start <= through_sequence <= u.end]
            if not hits:
                raise ValueError(
                    f"through_sequence {through_sequence} is not inside {name} ({_run_list(runs)})"
                )
            seq = hits[0].end
        elif len(runs) > 1:
            raise ValueError(
                f"{name} appears more than once ({_run_list(runs)}); "
                "pass through_sequence to pick one"
            )
        else:
            seq = runs[0].end
    else:
        if through_sequence is None:
            raise ValueError("through_sequence is required when section_path is empty")
        if chunk_repo.fingerprint_range(book_id, through_sequence, through_sequence) is None:
            raise ValueError(f"Sequence {through_sequence} is not in book {book_id}")
        seq = through_sequence
    position = new_position(
        book_id=book_id,
        kind=kind,
        section_path=path,
        through_sequence=seq,
        through_fingerprint=chunk_repo.fingerprint_range(book_id, seq, seq) or "",
    )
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
            p,
            chunk_repo.get_section_ranges(p.book_id),
            fingerprint_at=_fingerprint_at(chunk_repo, p.book_id),
        )
        seq = resolved.through_sequence
        percent = (seq + 1) / count if seq is not None and count else None
        label = " > ".join(p.section_path) if p.section_path else f"seq {p.through_sequence}"
        if resolved.uncertain:
            label += " (uncertain)"
        rows.append(
            ReadingRow(
                book.id,
                book.title,
                p.kind,
                label,
                percent,
                None,
                None,
                p.created_at,
                tuple(summary_repo.kinds_with_summaries(book.id)),
            )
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
                book.id,
                book.title,
                "reference",
                label,
                None,
                mapped,
                view.total_units,
                activity,
                tuple(summary_repo.kinds_with_summaries(book.id)),
            )
        )
    return rows
