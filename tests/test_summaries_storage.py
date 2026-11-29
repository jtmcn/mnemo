"""Tests for section ranges, fingerprints and SummaryRepository."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mnemo.models import Book, Chunk, SummaryKind
from mnemo.storage import SectionRange, SummaryRepository
from mnemo.storage.database import get_connection, init_db
from mnemo.storage.repository import BookRepository, ChunkRepository
from mnemo.storage.summaries import (
    new_overview,
    new_position,
    new_section_summary,
)

BOOK = "abc123"
OTHER = "def456"


@pytest.fixture
def conn(tmp_path: Path):
    init_db(tmp_path / "m.db")
    connection = get_connection(tmp_path / "m.db")
    yield connection
    connection.close()


@pytest.fixture
def chunk_repo(conn) -> ChunkRepository:
    books = BookRepository(conn)
    books.add(Book(id=BOOK, title="T", file_hash="a" * 64))
    return ChunkRepository(conn)


@pytest.fixture
def repo(conn) -> SummaryRepository:
    return SummaryRepository(conn)


def _chunk(seq: int, path: list[str], content: str | None = None) -> Chunk:
    return Chunk(
        book_id=BOOK,
        content=content or f"content {seq}",
        token_count=5,
        section_path=path,
        sequence=seq,
    )


def _section(start: int, end: int, content: str, kind: SummaryKind = "nonfiction"):
    return new_section_summary(
        book_id=BOOK,
        kind=kind,
        section_path=("Ch",),
        label="Ch",
        start_sequence=start,
        end_sequence=end,
        content_fingerprint="f",
        content=content,
    )


def test_section_ranges_in_reading_order(chunk_repo: ChunkRepository) -> None:
    chunks = [_chunk(i, ["Ch 1"]) for i in range(3)]
    chunks += [_chunk(i, ["Ch 2"]) for i in (3, 4)]
    chunk_repo.add_many(chunks)
    assert chunk_repo.get_section_ranges(BOOK) == [
        SectionRange(("Ch 1",), 0, 2, 3),
        SectionRange(("Ch 2",), 3, 4, 2),
    ]


def test_section_ranges_split_repeated_path_into_runs(chunk_repo: ChunkRepository) -> None:
    chunk_repo.add_many([_chunk(0, ["A"]), _chunk(1, ["A"]), _chunk(2, ["B"]), _chunk(3, ["A"])])
    assert chunk_repo.get_section_ranges(BOOK) == [
        SectionRange(("A",), 0, 1, 2),
        SectionRange(("B",), 2, 2, 1),
        SectionRange(("A",), 3, 3, 1),
    ]


def test_fingerprint_changes_with_content_and_none_when_missing(
    conn, chunk_repo: ChunkRepository
) -> None:
    chunk_repo.add_many([_chunk(0, ["A"]), _chunk(1, ["A"])])
    first = chunk_repo.fingerprint_range(BOOK, 0, 1)
    assert first == chunk_repo.fingerprint_range(BOOK, 0, 1)
    conn.execute("UPDATE chunks SET content = 'edited' WHERE sequence = 1")
    assert chunk_repo.fingerprint_range(BOOK, 0, 1) != first
    assert chunk_repo.fingerprint_range(BOOK, 0, 99) is None


def test_latest_section_summary_wins_per_range(repo: SummaryRepository) -> None:
    repo.add_section_summary(_section(0, 2, "old"))
    repo.add_section_summary(_section(0, 2, "new"))
    repo.add_section_summary(_section(3, 4, "other"))
    got = repo.latest_section_summaries(BOOK, "nonfiction")
    assert [(s.start_sequence, s.content) for s in got] == [(0, "new"), (3, "other")]
    assert got[0].section_path == ("Ch",)


def test_latest_overview_respects_through(repo: SummaryRepository) -> None:
    for through in (4, 9):
        repo.add_overview(
            new_overview(
                book_id=BOOK,
                kind="fiction",
                through_sequence=through,
                through_fingerprint="f",
                content=str(through),
            )
        )
    latest = repo.latest_overview(BOOK, "fiction")
    assert latest is not None and latest.through_sequence == 9
    at_six = repo.latest_overview(BOOK, "fiction", through=6)
    assert at_six is not None and at_six.through_sequence == 4
    assert repo.latest_overview(BOOK, "fiction", through=3) is None


def test_latest_positions_one_per_book_and_kind(repo: SummaryRepository) -> None:
    def pos(book: str, kind: SummaryKind, through: int):
        return new_position(book_id=book, kind=kind, section_path=("Ch",), through_sequence=through)

    repo.add_position(pos(BOOK, "fiction", 1))
    repo.add_position(pos(BOOK, "fiction", 5))
    repo.add_position(pos(BOOK, "nonfiction", 2))
    repo.add_position(pos(OTHER, "fiction", 3))
    got = {(p.book_id, p.kind): p.through_sequence for p in repo.latest_positions()}
    assert got == {(BOOK, "fiction"): 5, (BOOK, "nonfiction"): 2, (OTHER, "fiction"): 3}
    latest = repo.latest_position(BOOK, "fiction")
    assert latest is not None and latest.through_sequence == 5
    assert repo.latest_position(BOOK, "reference") is None


def _seed_all(repo: SummaryRepository) -> None:
    repo.add_section_summary(_section(0, 2, "a"))
    repo.add_section_summary(_section(0, 2, "b"))
    repo.add_overview(
        new_overview(
            book_id=BOOK,
            kind="nonfiction",
            through_sequence=1,
            through_fingerprint="f",
            content="x",
        )
    )
    repo.add_overview(
        new_overview(
            book_id=BOOK,
            kind="nonfiction",
            through_sequence=2,
            through_fingerprint="f",
            content="y",
        )
    )
    repo.add_position(
        new_position(book_id=BOOK, kind="nonfiction", section_path=("Ch",), through_sequence=1)
    )
    repo.add_position(
        new_position(book_id=BOOK, kind="nonfiction", section_path=("Ch",), through_sequence=2)
    )


def test_delete_older_versions_keeps_latest(repo: SummaryRepository) -> None:
    _seed_all(repo)
    assert repo.delete(BOOK, "nonfiction", older_versions_only=True) == 2
    got = repo.latest_section_summaries(BOOK, "nonfiction")
    assert [s.content for s in got] == ["b"]
    overview = repo.latest_overview(BOOK, "nonfiction")
    assert overview is not None and overview.content == "y"
    assert repo.latest_position(BOOK, "nonfiction") is not None


def test_delete_all_for_kind(repo: SummaryRepository) -> None:
    _seed_all(repo)
    repo.add_overview(
        new_overview(
            book_id=BOOK, kind="fiction", through_sequence=1, through_fingerprint="f", content="f"
        )
    )
    assert repo.delete(BOOK, "nonfiction", older_versions_only=False) == 6
    assert repo.kinds_with_summaries(BOOK) == ["fiction"]
    assert repo.delete(BOOK, None, older_versions_only=False) == 1
    assert repo.kinds_with_summaries(BOOK) == []


def _count(conn, book: str) -> int:
    return sum(
        conn.execute(f"SELECT COUNT(*) FROM {t} WHERE book_id = ?", (book,)).fetchone()[0]
        for t in ("section_summaries", "book_overviews", "reading_progress")
    )


def test_repoint_moves_all_three_tables(conn, repo: SummaryRepository) -> None:
    _seed_all(repo)
    repo.repoint(BOOK, OTHER)
    assert _count(conn, BOOK) == 0
    assert _count(conn, OTHER) == 6


def test_delete_book_clears_all_three_tables(conn, repo: SummaryRepository) -> None:
    _seed_all(repo)
    repo.delete_book(BOOK)
    assert _count(conn, BOOK) == 0


def test_created_at_is_utc_and_roundtrips(repo: SummaryRepository) -> None:
    s = _section(0, 1, "c")
    repo.add_section_summary(s)
    (got,) = repo.latest_section_summaries(BOOK, "nonfiction")
    assert got == s
    assert abs(datetime.now(UTC) - got.created_at) < timedelta(minutes=1)


def test_prune_keeps_overviews_at_distinct_through(repo: SummaryRepository) -> None:
    for through, content in ((4, "old4"), (4, "new4"), (9, "nine")):
        repo.add_overview(
            new_overview(
                book_id=BOOK,
                kind="fiction",
                through_sequence=through,
                through_fingerprint="f",
                content=content,
            )
        )
    assert repo.delete(BOOK, "fiction", older_versions_only=True) == 1
    at_six = repo.latest_overview(BOOK, "fiction", through=6)
    assert at_six is not None and at_six.content == "new4"
    latest = repo.latest_overview(BOOK, "fiction")
    assert latest is not None and latest.content == "nine"


def test_identical_created_at_ties_break_by_insertion(repo: SummaryRepository) -> None:
    first = _section(0, 2, "first")
    second = replace(_section(0, 2, "second"), created_at=first.created_at)
    repo.add_section_summary(first)
    repo.add_section_summary(second)
    (got,) = repo.latest_section_summaries(BOOK, "nonfiction")
    assert got.content == "second"
