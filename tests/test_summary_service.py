"""Tests for summary_service: units, coverage, staleness, position and recap."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mnemo.models import Book, Chunk
from mnemo.services.summary_service import (
    ResolvedPosition,
    Unit,
    build_view,
    reading_list,
    render_recap,
    resolve_position,
    save_overview,
    save_section_summary,
    set_position,
    units_at_depth,
)
from mnemo.storage import SectionRange, SummaryRepository
from mnemo.storage.database import get_connection, init_db
from mnemo.storage.repository import BookRepository, ChunkRepository
from mnemo.storage.summaries import new_overview, new_position

BOOK = "abc123"


@pytest.fixture
def conn(tmp_path: Path):
    init_db(tmp_path / "m.db")
    connection = get_connection(tmp_path / "m.db")
    yield connection
    connection.close()


@pytest.fixture
def book_repo(conn) -> BookRepository:
    books = BookRepository(conn)
    books.add(Book(id=BOOK, title="Dune", file_hash="a" * 64))
    return books


@pytest.fixture
def chunk_repo(conn, book_repo: BookRepository) -> ChunkRepository:
    return ChunkRepository(conn)


@pytest.fixture
def summary_repo(conn) -> SummaryRepository:
    return SummaryRepository(conn)


def _chunk(seq: int, path: list[str]) -> Chunk:
    return Chunk(
        book_id=BOOK, content=f"content {seq}", token_count=5, section_path=path, sequence=seq
    )


def _three_chapters(chunk_repo: ChunkRepository) -> None:
    # Ch 1: 0-3, Ch 2: 4-6, Ch 3: 7-9
    spans = {"Ch 1": range(0, 4), "Ch 2": range(4, 7), "Ch 3": range(7, 10)}
    chunk_repo.add_many([_chunk(i, [name]) for name, seqs in spans.items() for i in seqs])


def _repos(book_repo, chunk_repo, summary_repo) -> dict:
    return {"book_repo": book_repo, "chunk_repo": chunk_repo, "summary_repo": summary_repo}


def _save(chunk_repo, summary_repo, path, start, end, content="summary", kind="nonfiction"):
    return save_section_summary(
        BOOK,
        kind,
        list(path),
        path[-1] if path else "Untitled",
        start,
        end,
        content,
        chunk_repo=chunk_repo,
        summary_repo=summary_repo,
    )


def _overview(chunk_repo, summary_repo, kind, through, content):
    return save_overview(
        BOOK, kind, through, content, chunk_repo=chunk_repo, summary_repo=summary_repo
    )


def test_units_at_depth_groups_parts_and_chapters() -> None:
    ranges = [
        SectionRange(("Part I", "Ch 1"), 0, 3, 4),
        SectionRange(("Part I", "Ch 2"), 4, 6, 3),
        SectionRange(("Part II", "Ch 3"), 7, 9, 3),
    ]
    assert units_at_depth(ranges, 1) == [
        Unit(("Part I",), "Part I", 0, 6),
        Unit(("Part II",), "Part II", 7, 9),
    ]
    assert [u.label for u in units_at_depth(ranges, 2)] == ["Ch 1", "Ch 2", "Ch 3"]


def test_units_at_depth_uses_last_element_when_path_shorter() -> None:
    ranges = [SectionRange(("Intro",), 0, 1, 2), SectionRange(("Part I", "Ch 1"), 2, 3, 2)]
    assert units_at_depth(ranges, 2) == [
        Unit(("Intro",), "Intro", 0, 1),
        Unit(("Part I", "Ch 1"), "Ch 1", 2, 3),
    ]


def test_uncovered_stops_at_target_and_truncates(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3)
    view = build_view(BOOK, "nonfiction", through=5, **_repos(book_repo, chunk_repo, summary_repo))
    assert view.uncovered == [Unit(("Ch 2",), "Ch 2", 4, 5)]
    assert view.stale == []
    assert view.total_units == 3


def test_stale_summary_listed_not_covered(conn, book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3)
    conn.execute("UPDATE chunks SET content = 'rewritten' WHERE sequence = 2")
    view = build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert [e.stale for e in view.entries] == [True]
    assert view.stale == [Unit(("Ch 1",), "Ch 1", 0, 3)]
    assert [u.label for u in view.uncovered] == ["Ch 2", "Ch 3"]
    assert "### Ch 1 (seq 0–3) — possibly stale" in render_recap(view)


def test_checkpoint_uses_older_overview(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3)
    _save(chunk_repo, summary_repo, ("Ch 2",), 4, 6)
    for through, text in ((6, "at six"), (9, "at nine")):
        _overview(chunk_repo, summary_repo, "nonfiction", through, text)
    repos = _repos(book_repo, chunk_repo, summary_repo)
    view7 = build_view(BOOK, "nonfiction", through=7, **repos)
    assert view7.overview is not None and view7.overview.content == "at six"
    view3 = build_view(BOOK, "nonfiction", through=3, **repos)
    assert view3.overview is None
    assert [e.summary.start_sequence for e in view3.entries] == [0]


def test_position_targets_uncovered(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    set_position(BOOK, "fiction", ["Ch 2"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    view = build_view(BOOK, "fiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert view.position == ResolvedPosition(("Ch 2",), 6, False)
    assert [u.label for u in view.uncovered] == ["Ch 1", "Ch 2"]
    assert render_recap(view).rstrip().endswith("Position: Ch 2 (through seq 6)")


def test_position_line_names_full_path(book_repo, chunk_repo, summary_repo) -> None:
    # Chapter numbering restarts per Part, so the bare label would be ambiguous.
    paths = [["Part One", "Chapter 1"]] * 3 + [["Part Two", "Chapter 1"]] * 3
    chunk_repo.add_many([_chunk(i, p) for i, p in enumerate(paths)])
    repos = _repos(book_repo, chunk_repo, summary_repo)
    set_position(BOOK, "fiction", ["Part One", "Chapter 1"], **repos_without_book(repos))
    text = render_recap(build_view(BOOK, "fiction", depth=2, **repos))
    assert text.rstrip().endswith("Position: Part One > Chapter 1 (through seq 2)")


def test_headingless_position_line(book_repo, chunk_repo, summary_repo) -> None:
    chunk_repo.add_many([_chunk(i, []) for i in range(5)])
    repos = _repos(book_repo, chunk_repo, summary_repo)
    set_position(BOOK, "fiction", [], through_sequence=3, **repos_without_book(repos))
    text = render_recap(build_view(BOOK, "fiction", **repos))
    assert text.rstrip().endswith("Position: through seq 3")


def test_overview_heading_shows_through(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    repos = _repos(book_repo, chunk_repo, summary_repo)
    save_overview(BOOK, "fiction", 3, "so far", **repos_without_book(repos))
    text = render_recap(build_view(BOOK, "fiction", through=9, **repos))
    assert "### Overview (through seq 3)\n\nso far" in text


def repos_without_book(repos: dict) -> dict:
    return {k: v for k, v in repos.items() if k != "book_repo"}


def test_position_uncertain_when_path_gone(conn, book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    set_position(BOOK, "nonfiction", ["Ch 2"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    conn.execute(
        "UPDATE chunks SET section_path = ? WHERE section_path = ?",
        (json.dumps(["Chapter Two"]), json.dumps(["Ch 2"])),
    )
    view = build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert view.position == ResolvedPosition(("Ch 2",), None, True)
    # Non-fiction falls back to the end of the book.
    assert [u.label for u in view.uncovered] == ["Ch 1", "Chapter Two", "Ch 3"]
    assert "Position uncertain (outline changed): Ch 2" in render_recap(view)


def test_reference_view_has_no_position(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    summary_repo.add_position(
        new_position(book_id=BOOK, kind="reference", section_path=("Ch 1",), through_sequence=3)
    )
    view = build_view(BOOK, "reference", **_repos(book_repo, chunk_repo, summary_repo))
    assert view.position is None
    assert len(view.uncovered) == 3


def test_set_position_rejects_reference(chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    with pytest.raises(ValueError):
        set_position(BOOK, "reference", ["Ch 1"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    with pytest.raises(ValueError):
        set_position(BOOK, "fiction", ["Nope"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    assert summary_repo.latest_positions() == []


def test_set_position_by_prefix_stores_last_chunk(chunk_repo, summary_repo) -> None:
    chunk_repo.add_many(
        [_chunk(i, ["Part I", "Ch 1"]) for i in range(3)]
        + [_chunk(i, ["Part I", "Ch 2"]) for i in range(3, 5)]
    )
    kw = {"chunk_repo": chunk_repo, "summary_repo": summary_repo}
    p = set_position(BOOK, "fiction", ["Part I"], through_sequence=0, **kw)
    assert (p.section_path, p.through_sequence) == (("Part I",), 4)


def test_set_position_empty_path_needs_valid_sequence(chunk_repo, summary_repo) -> None:
    chunk_repo.add_many([_chunk(i, []) for i in range(5)])
    kw = {"chunk_repo": chunk_repo, "summary_repo": summary_repo}
    with pytest.raises(ValueError):
        set_position(BOOK, "fiction", [], **kw)
    with pytest.raises(ValueError):
        set_position(BOOK, "fiction", [], through_sequence=5, **kw)
    p = set_position(BOOK, "fiction", [], through_sequence=2, **kw)
    assert (p.section_path, p.through_sequence) == ((), 2)


def test_resolve_empty_path_trusts_only_a_matching_fingerprint(
    conn, chunk_repo, summary_repo
) -> None:
    chunk_repo.add_many([_chunk(i, []) for i in range(20)])
    kw = {"chunk_repo": chunk_repo, "summary_repo": summary_repo}
    p = set_position(BOOK, "fiction", [], through_sequence=9, **kw)
    fp = {"fingerprint_at": lambda s: chunk_repo.fingerprint_range(BOOK, s, s)}
    assert resolve_position(p, [], **fp) == ResolvedPosition((), 9, False)
    legacy = new_position(book_id=BOOK, kind="fiction", section_path=(), through_sequence=9)
    assert resolve_position(legacy, [], **fp) == ResolvedPosition((), None, True)
    # Coarser re-chunk: seq 9 is now the book's end, far past the reader.
    conn.execute("DELETE FROM chunks")
    chunk_repo.add_many(
        [_chunk(i, []).model_copy(update={"content": f"coarse {i}"}) for i in range(10)]
    )
    assert resolve_position(p, [], **fp) == ResolvedPosition((), None, True)


def test_headingless_book_is_one_untitled_unit(book_repo, chunk_repo, summary_repo) -> None:
    chunk_repo.add_many([_chunk(i, []) for i in range(10)])
    repos = _repos(book_repo, chunk_repo, summary_repo)
    view = build_view(BOOK, "nonfiction", **repos)
    assert view.uncovered == [Unit((), "Untitled (seq 0–9)", 0, 9)]
    assert view.total_units == 1
    view = build_view(BOOK, "nonfiction", through=4, **repos)
    assert view.uncovered == [Unit((), "Untitled (seq 0–4)", 0, 4)]
    assert "- Untitled (seq 0–4)\n" in render_recap(view) + "\n"


def test_front_matter_gap_is_tiled(book_repo, chunk_repo, summary_repo) -> None:
    chunk_repo.add_many(
        [_chunk(0, []), _chunk(1, [])]
        + [_chunk(i, ["Ch 1"]) for i in range(2, 5)]
        + [_chunk(5, [])]
    )
    _save(chunk_repo, summary_repo, ("Ch 1",), 2, 4)
    view = build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert view.uncovered == [
        Unit((), "Untitled (seq 0–1)", 0, 1),
        Unit((), "Untitled (seq 5–5)", 5, 5),
    ]
    assert view.total_units == 3


def test_build_view_missing_book_raises(book_repo, chunk_repo, summary_repo) -> None:
    with pytest.raises(LookupError):
        build_view("ffffff", "fiction", **_repos(book_repo, chunk_repo, summary_repo))


def test_save_rejects_blank_and_out_of_range(conn, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    for start, end, content, kind in (
        (0, 3, "   ", "nonfiction"),
        (3, 0, "text", "nonfiction"),
        (7, 10, "text", "nonfiction"),
        (0, 3, "text", "poetry"),
    ):
        with pytest.raises(ValueError):
            _save(chunk_repo, summary_repo, ("Ch 1",), start, end, content, kind)
    assert conn.execute("SELECT COUNT(*) FROM section_summaries").fetchone()[0] == 0


def test_save_stores_fingerprint(chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    s = _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3)
    assert s.content_fingerprint == chunk_repo.fingerprint_range(BOOK, 0, 3)
    assert summary_repo.latest_section_summaries(BOOK, "nonfiction") == [s]


def test_reading_list_reports_mapped_for_reference(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3, kind="reference")
    rows = reading_list(**_repos(book_repo, chunk_repo, summary_repo))
    assert len(rows) == 1
    row = rows[0]
    assert (row.kind, row.title, row.mapped, row.total) == ("reference", "Dune", 1, 3)


def test_reading_list_reports_percent_for_fiction(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    set_position(BOOK, "fiction", ["Ch 2"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    summary_repo.add_position(
        new_position(book_id="ffffff", kind="fiction", section_path=("X",), through_sequence=1)
    )
    rows = reading_list(**_repos(book_repo, chunk_repo, summary_repo))
    assert len(rows) == 1
    assert (rows[0].kind, rows[0].label, rows[0].percent) == ("fiction", "Ch 2", 0.7)


def test_render_recap_order(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 2",), 4, 6, "second")
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3, "first")
    _overview(chunk_repo, summary_repo, "nonfiction", 9, "big picture")
    text = render_recap(
        build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    )
    assert text.startswith("## Dune — nonfiction recap")
    marks = [
        "big picture",
        "### Ch 1 (seq 0–3)",
        "first",
        "### Ch 2 (seq 4–6)",
        "second",
        "Not yet summarized",
        "- Ch 3 (seq 7–9)",
    ]
    positions = [text.index(m) for m in marks]
    assert positions == sorted(positions)
    assert "Stale" not in text


def test_reference_row_activity_and_ignores_positions(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3, kind="reference")
    summary_repo.add_position(
        new_position(book_id=BOOK, kind="reference", section_path=("Ch 1",), through_sequence=3)
    )
    overview = _overview(chunk_repo, summary_repo, "reference", 9, "map")
    rows = reading_list(**_repos(book_repo, chunk_repo, summary_repo))
    assert [(r.kind, r.last_activity) for r in rows] == [("reference", overview.created_at)]


def test_straddling_entry_hidden_at_through(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3, kind="fiction")
    _save(chunk_repo, summary_repo, ("Ch 2",), 4, 6, "spoiler", "fiction")
    view = build_view(BOOK, "fiction", through=5, **_repos(book_repo, chunk_repo, summary_repo))
    assert [e.summary.start_sequence for e in view.entries] == [0]
    assert view.uncovered == [Unit(("Ch 2",), "Ch 2", 4, 5)]
    assert "spoiler" not in render_recap(view)


def test_entries_bounded_by_saved_position(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3, kind="fiction")
    _save(chunk_repo, summary_repo, ("Ch 2",), 4, 6, kind="fiction")
    set_position(BOOK, "fiction", ["Ch 1"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    view = build_view(BOOK, "fiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert [e.summary.start_sequence for e in view.entries] == [0]
    assert view.uncovered == []


def test_fiction_uncertain_position_shows_nothing(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3, kind="fiction")
    _overview(chunk_repo, summary_repo, "fiction", 3, "cast")
    set_position(BOOK, "fiction", ["Ch 2"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    conn.execute(
        "UPDATE chunks SET section_path = ? WHERE section_path = ?",
        (json.dumps(["Chapter Two"]), json.dumps(["Ch 2"])),
    )
    repos = _repos(book_repo, chunk_repo, summary_repo)
    view = build_view(BOOK, "fiction", **repos)
    assert (view.entries, view.overview, view.uncovered, view.stale) == ([], None, [], [])
    text = render_recap(view)
    assert "Position uncertain (outline changed): Ch 2" in text
    assert "through_sequence" in text and "reading position" in text
    assert "Not yet summarized" not in text
    # An explicit through still works.
    assert len(build_view(BOOK, "fiction", through=3, **repos).entries) == 1


def test_build_view_rejects_depth_below_one(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    with pytest.raises(ValueError, match="depth"):
        build_view(BOOK, "nonfiction", depth=0, **_repos(book_repo, chunk_repo, summary_repo))


def test_stale_unit_truncated_to_target(conn, book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 2",), 4, 5)
    _save(chunk_repo, summary_repo, ("Ch 2",), 6, 6)
    conn.execute("UPDATE chunks SET content = 'rewritten' WHERE sequence = 5")
    view = build_view(BOOK, "nonfiction", through=5, **_repos(book_repo, chunk_repo, summary_repo))
    assert view.stale == [Unit(("Ch 2",), "Ch 2", 4, 5)]


def test_untitled_entry_heading_not_doubled(book_repo, chunk_repo, summary_repo) -> None:
    chunk_repo.add_many([_chunk(i, []) for i in range(10)])
    save_section_summary(
        BOOK,
        "nonfiction",
        [],
        "Untitled (seq 0–9)",
        0,
        9,
        "text",
        chunk_repo=chunk_repo,
        summary_repo=summary_repo,
    )
    text = render_recap(
        build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    )
    assert "### Untitled (seq 0–9)\n" in text


def test_saved_position_ahead_of_through(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    repos = _repos(book_repo, chunk_repo, summary_repo)
    for kind in ("nonfiction", "fiction"):
        set_position(BOOK, kind, ["Ch 3"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    nonfiction = render_recap(build_view(BOOK, "nonfiction", through=3, **repos))
    assert "Saved position (ahead of this recap): Ch 3 (through seq 9)" in nonfiction
    fiction = render_recap(build_view(BOOK, "fiction", through=3, **repos))
    assert "Ch 3" not in fiction and "Position" not in fiction


def test_save_overview_stores_latest(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    o = save_overview(
        BOOK, "nonfiction", 9, "the whole book", chunk_repo=chunk_repo, summary_repo=summary_repo
    )
    assert o.through_sequence == 9
    stored = summary_repo.latest_overview(BOOK, "nonfiction", through=9)
    assert stored is not None and stored.content == "the whole book"


@pytest.mark.parametrize(
    ("kind", "through", "content"),
    [("nonfiction", 9, "  "), ("poetry", 9, "x"), ("nonfiction", 10, "x"), ("nonfiction", -1, "x")],
)
def test_save_overview_rejects_bad_input(
    book_repo, chunk_repo, summary_repo, kind, through, content
) -> None:
    _three_chapters(chunk_repo)
    with pytest.raises(ValueError):
        save_overview(
            BOOK, kind, through, content, chunk_repo=chunk_repo, summary_repo=summary_repo
        )
    assert summary_repo.latest_overview(BOOK, "nonfiction", through=9) is None


def _interludes(chunk_repo: ChunkRepository) -> None:
    # Ch 1: 0-2, Interlude: 3-4, Ch 2: 5-7, Interlude: 8-9, Ch 3: 10-12
    layout = [("Ch 1", 3), ("Interlude", 2), ("Ch 2", 3), ("Interlude", 2), ("Ch 3", 3)]
    names = [name for name, n in layout for _ in range(n)]
    chunk_repo.add_many([_chunk(i, [name]) for i, name in enumerate(names)])


def test_set_position_repeated_heading_needs_through_sequence(chunk_repo, summary_repo) -> None:
    _interludes(chunk_repo)
    repos = {"chunk_repo": chunk_repo, "summary_repo": summary_repo}
    with pytest.raises(ValueError, match="seq 3–4, seq 8–9"):
        set_position(BOOK, "fiction", ["Interlude"], **repos)
    with pytest.raises(ValueError, match="not inside Interlude"):
        set_position(BOOK, "fiction", ["Interlude"], through_sequence=6, **repos)
    assert summary_repo.latest_position(BOOK, "fiction") is None
    p = set_position(BOOK, "fiction", ["Interlude"], through_sequence=3, **repos)
    assert p.through_sequence == 4
    p = set_position(BOOK, "fiction", ["Interlude"], through_sequence=9, **repos)
    assert p.through_sequence == 9


def test_set_position_chapter_with_subsections_is_one_run(chunk_repo, summary_repo) -> None:
    paths = [["Ch 1", "A"], ["Ch 1", "A"], ["Ch 1", "B"], ["Ch 2"]]
    chunk_repo.add_many([_chunk(i, p) for i, p in enumerate(paths)])
    p = set_position(BOOK, "fiction", ["Ch 1"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    assert p.through_sequence == 2


def test_resolve_repeated_heading_by_fingerprint(conn, chunk_repo, summary_repo) -> None:
    _interludes(chunk_repo)
    kw = {"chunk_repo": chunk_repo, "summary_repo": summary_repo}
    fp = {"fingerprint_at": lambda s: chunk_repo.fingerprint_range(BOOK, s, s)}
    for inside, end in ((3, 4), (9, 9)):
        p = set_position(BOOK, "fiction", ["Interlude"], through_sequence=inside, **kw)
        ranges = chunk_repo.get_section_ranges(BOOK)
        assert resolve_position(p, ranges, **fp) == ResolvedPosition(("Interlude",), end, False)
    # After a re-chunk neither run's end matches: ask rather than guess a later run.
    p = set_position(BOOK, "fiction", ["Interlude"], through_sequence=3, **kw)
    conn.execute("UPDATE chunks SET content = 'rechunked ' || sequence")
    ranges = chunk_repo.get_section_ranges(BOOK)
    assert resolve_position(p, ranges, **fp) == ResolvedPosition(("Interlude",), None, True)


def test_bounded_view_asks_after_headingless_rechunk(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    chunk_repo.add_many([_chunk(i, []) for i in range(20)])
    set_position(
        BOOK, "fiction", [], through_sequence=9, chunk_repo=chunk_repo, summary_repo=summary_repo
    )
    conn.execute("DELETE FROM chunks")
    chunk_repo.add_many(
        [_chunk(i, []).model_copy(update={"content": f"coarse {i}"}) for i in range(10)]
    )
    repos = _repos(book_repo, chunk_repo, summary_repo)
    view = build_view(BOOK, "fiction", **repos)
    assert view.position is not None and view.position.uncertain
    assert view.uncovered == [] and "Position uncertain" in render_recap(view)
    (row,) = reading_list(**repos)
    assert row.label.endswith("(uncertain)") and row.percent is None


def test_new_heading_inside_stale_section_reads_uncovered(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    chunk_repo.add_many([_chunk(i, ["Ch 1"]) for i in range(10)])
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 9)
    conn.execute(
        "UPDATE chunks SET section_path = ?, content = 'x' || sequence WHERE sequence >= 5",
        (json.dumps(["Ch 2"]),),
    )
    view = build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert [(u.label, u.start, u.end) for u in view.stale] == [("Ch 1", 0, 4)]
    assert [(u.label, u.start, u.end) for u in view.uncovered] == [("Ch 2", 5, 9)]


def test_skipped_range_counts_as_covered_and_renders_one_line(
    book_repo, chunk_repo, summary_repo
) -> None:
    _three_chapters(chunk_repo)
    kw = {"chunk_repo": chunk_repo, "summary_repo": summary_repo}
    with pytest.raises(ValueError, match="blank"):
        save_section_summary(BOOK, "fiction", [], "Front", 0, 6, "  ", **kw)
    s = save_section_summary(BOOK, "fiction", [], "Front", 0, 6, "ignored", skipped=True, **kw)
    assert s.skipped and s.content == ""
    _save(chunk_repo, summary_repo, ("Ch 3",), 7, 9, "events 3", kind="fiction")
    view = build_view(BOOK, "fiction", through=9, **_repos(book_repo, chunk_repo, summary_repo))
    assert view.uncovered == [] and view.stale == []
    text = render_recap(view)
    assert "Skipped: Front (seq 0–6)" in text and "### Front" not in text
    assert "### Ch 3 (seq 7–9)\n\nevents 3" in text


def test_renamed_heading_stays_stale(conn, book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 2",), 4, 6)
    conn.execute(
        "UPDATE chunks SET section_path = ?, content = 'x' || sequence"
        " WHERE sequence BETWEEN 4 AND 6",
        (json.dumps(["Chapter Two"]),),
    )
    view = build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert [(u.label, u.start, u.end) for u in view.stale] == [("Chapter Two", 4, 6)]
    assert ("Chapter Two", 4, 6) not in [(u.label, u.start, u.end) for u in view.uncovered]


def test_moved_heading_stays_stale(conn, book_repo, chunk_repo, summary_repo) -> None:
    spans = {"Ch 1": range(0, 10), "Ch 2": range(10, 20)}
    chunk_repo.add_many([_chunk(i, [name]) for name, seqs in spans.items() for i in seqs])
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 9)
    _save(chunk_repo, summary_repo, ("Ch 2",), 10, 19)
    # Coarser re-chunk: Ch 1 is 0-4, Ch 2 is 5-9.
    conn.execute("DELETE FROM chunks")
    coarse = [_chunk(i, ["Ch 1" if i < 5 else "Ch 2"]) for i in range(10)]
    chunk_repo.add_many([c.model_copy(update={"content": f"coarse {c.sequence}"}) for c in coarse])
    view = build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert [(u.label, u.start, u.end) for u in view.stale] == [("Ch 1", 0, 4), ("Ch 2", 5, 9)]
    assert view.uncovered == []


def test_reading_list_label_is_full_path(book_repo, chunk_repo, summary_repo) -> None:
    chunk_repo.add_many([_chunk(i, ["Part I", f"Ch {i}"]) for i in range(2)])
    set_position(
        BOOK, "fiction", ["Part I", "Ch 1"], chunk_repo=chunk_repo, summary_repo=summary_repo
    )
    (row,) = reading_list(**_repos(book_repo, chunk_repo, summary_repo))
    assert row.label == "Part I > Ch 1"


def _old_four(chunk_repo, summary_repo) -> None:
    """Four 3-chunk chapters, all summarized, overview and position through Ch 4."""
    names = [f"Ch {c}" for c in range(1, 5) for _ in range(3)]
    chunk_repo.add_many(
        [
            Chunk(book_id=BOOK, content=f"old {i}", token_count=5, section_path=[n], sequence=i)
            for i, n in enumerate(names)
        ]
    )
    for c in range(4):
        _save(
            chunk_repo,
            summary_repo,
            (f"Ch {c + 1}",),
            c * 3,
            c * 3 + 2,
            f"events {c + 1}",
            "fiction",
        )
    _overview(chunk_repo, summary_repo, "fiction", 11, "overview through Ch 4")


def _rechunk_five(conn, chunk_repo) -> None:
    """Re-chunk into four 5-chunk chapters, shifting later sequences."""
    conn.execute("DELETE FROM chunks WHERE book_id = ?", (BOOK,))
    names = [f"Ch {c}" for c in range(1, 5) for _ in range(5)]
    chunk_repo.add_many(
        [
            Chunk(book_id=BOOK, content=f"new {i}", token_count=5, section_path=[n], sequence=i)
            for i, n in enumerate(names)
        ]
    )


def test_fiction_checkpoint_after_rechunk_hides_later_sections(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    _old_four(chunk_repo, summary_repo)
    _rechunk_five(conn, chunk_repo)
    repos = _repos(book_repo, chunk_repo, summary_repo)
    view = build_view(BOOK, "fiction", through=14, **repos)
    assert [e.summary.label for e in view.entries] == ["Ch 1", "Ch 2", "Ch 3"]
    assert view.overview is None
    text = render_recap(view)
    assert "events 4" not in text and "overview through Ch 4" not in text
    set_position(BOOK, "fiction", ["Ch 3"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    by_position = build_view(BOOK, "fiction", **repos)
    assert [e.summary.label for e in by_position.entries] == ["Ch 1", "Ch 2", "Ch 3"]
    assert by_position.overview is None


def test_bounded_fiction_hides_stale_entry_whose_heading_is_gone(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3, kind="fiction")
    conn.execute(
        "UPDATE chunks SET section_path = ?, content = 'x' WHERE sequence < 4",
        (json.dumps(["Chapter One"]),),
    )
    repos = _repos(book_repo, chunk_repo, summary_repo)
    assert build_view(BOOK, "fiction", through=9, **repos).entries == []
    (kept,) = build_view(BOOK, "fiction", **repos).entries
    assert kept.stale


def test_bounded_fiction_hides_stale_headingless_entry_after_rechunk(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    chunk_repo.add_many([_chunk(i, []) for i in range(10)])
    _save(chunk_repo, summary_repo, (), 0, 9, "ENDING SPOILER", kind="fiction")
    conn.execute("DELETE FROM chunks")
    finer = [_chunk(i, []) for i in range(20)]
    chunk_repo.add_many([c.model_copy(update={"content": f"finer {c.sequence}"}) for c in finer])
    repos = _repos(book_repo, chunk_repo, summary_repo)
    view = build_view(BOOK, "fiction", through=9, **repos)
    assert view.entries == [] and "ENDING SPOILER" not in render_recap(view)
    (kept,) = build_view(BOOK, "fiction", **repos).entries
    assert kept.stale


def test_stale_overview_flagged_outside_bounded_fiction(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    _three_chapters(chunk_repo)
    saved = _overview(chunk_repo, summary_repo, "nonfiction", 9, "big picture")
    assert saved.through_fingerprint == chunk_repo.fingerprint_range(BOOK, 9, 9)
    _overview(chunk_repo, summary_repo, "fiction", 9, "cast")
    conn.execute("UPDATE chunks SET content = 'rewritten' WHERE sequence = 9")
    repos = _repos(book_repo, chunk_repo, summary_repo)
    view = build_view(BOOK, "nonfiction", **repos)
    assert view.overview is not None and view.overview_stale
    assert "### Overview (through seq 9) — possibly stale" in render_recap(view)
    assert build_view(BOOK, "fiction", through=9, **repos).overview is None
    unbounded = build_view(BOOK, "fiction", **repos)
    assert unbounded.overview is not None and unbounded.overview_stale


def test_stale_overview_does_not_mask_older_valid_one(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    _three_chapters(chunk_repo)
    _overview(chunk_repo, summary_repo, "fiction", 6, "through six")
    _overview(chunk_repo, summary_repo, "fiction", 9, "through nine")
    conn.execute("UPDATE chunks SET content = 'rewritten' WHERE sequence = 9")
    view = build_view(BOOK, "fiction", through=9, **_repos(book_repo, chunk_repo, summary_repo))
    assert view.overview is not None and view.overview.content == "through six"
    assert not view.overview_stale


def test_redone_stale_section_replaces_old_entry(conn, book_repo, chunk_repo, summary_repo) -> None:
    _old_four(chunk_repo, summary_repo)
    _rechunk_five(conn, chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 4, "redo 1", "fiction")
    _save(chunk_repo, summary_repo, ("Ch 4",), 15, 19, "redo 4", "fiction")
    view = build_view(BOOK, "fiction", **_repos(book_repo, chunk_repo, summary_repo))
    got = [(e.summary.label, e.summary.content, e.stale) for e in view.entries]
    assert got == [
        ("Ch 1", "redo 1", False),
        ("Ch 2", "events 2", True),
        ("Ch 3", "events 3", True),
        ("Ch 4", "redo 4", False),
    ]


def test_stale_part_not_superseded_by_later_part(conn, book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 1, "part a")
    _save(chunk_repo, summary_repo, ("Ch 1",), 2, 3, "part b")
    conn.execute("UPDATE chunks SET content = 'rewritten' WHERE sequence = 0")
    view = build_view(BOOK, "nonfiction", **_repos(book_repo, chunk_repo, summary_repo))
    assert [(e.summary.content, e.stale) for e in view.entries] == [
        ("part a", True),
        ("part b", False),
    ]


def test_fiction_without_position_omits_unsummarized(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    repos = _repos(book_repo, chunk_repo, summary_repo)
    view = build_view(BOOK, "fiction", **repos)
    assert view.uncovered == []
    assert "Not yet summarized" not in render_recap(view)
    assert [u.label for u in build_view(BOOK, "fiction", through=5, **repos).uncovered] == [
        "Ch 1",
        "Ch 2",
    ]


def test_reading_list_reports_summarized_kinds(book_repo, chunk_repo, summary_repo) -> None:
    _three_chapters(chunk_repo)
    _save(chunk_repo, summary_repo, ("Ch 1",), 0, 3, kind="reference")
    _overview(chunk_repo, summary_repo, "fiction", 3, "cast")
    set_position(BOOK, "fiction", ["Ch 1"], chunk_repo=chunk_repo, summary_repo=summary_repo)
    rows = reading_list(**_repos(book_repo, chunk_repo, summary_repo))
    assert {r.kind: r.summarized_kinds for r in rows} == {
        "fiction": ("fiction", "reference"),
        "reference": ("fiction", "reference"),
    }


def test_bounded_fiction_stale_repeated_heading_uses_last_run(
    conn, book_repo, chunk_repo, summary_repo
) -> None:
    _interludes(chunk_repo)
    _save(chunk_repo, summary_repo, ("Interlude",), 3, 4, "first interlude", "fiction")
    _save(chunk_repo, summary_repo, ("Interlude",), 8, 9, "second interlude", "fiction")
    conn.execute("DELETE FROM chunks WHERE book_id = ?", (BOOK,))
    # Doubled: Ch 1 0-5, Interlude 6-9, Ch 2 10-15, Interlude 16-19, Ch 3 20-25
    layout = [("Ch 1", 6), ("Interlude", 4), ("Ch 2", 6), ("Interlude", 4), ("Ch 3", 6)]
    names = [name for name, n in layout for _ in range(n)]
    chunk_repo.add_many(
        [
            Chunk(book_id=BOOK, content=f"new {i}", token_count=5, section_path=[n], sequence=i)
            for i, n in enumerate(names)
        ]
    )
    view = build_view(BOOK, "fiction", through=9, **_repos(book_repo, chunk_repo, summary_repo))
    assert "second interlude" not in render_recap(view)


def test_overview_without_fingerprint_is_possibly_stale(
    book_repo, chunk_repo, summary_repo
) -> None:
    _three_chapters(chunk_repo)
    summary_repo.add_overview(
        new_overview(
            book_id=BOOK, kind="fiction", through_sequence=6, through_fingerprint="", content="old"
        )
    )
    repos = _repos(book_repo, chunk_repo, summary_repo)
    assert build_view(BOOK, "fiction", through=9, **repos).overview is None
    view = build_view(BOOK, "fiction", **repos)
    assert view.overview is not None and view.overview_stale
