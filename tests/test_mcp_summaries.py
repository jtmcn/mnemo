"""Tests for the summary MCP tools, using real SQLite repositories."""

from __future__ import annotations

from pathlib import Path

import pytest

from mnemo.mcp.tools_summaries import (
    _delete_summaries_impl,
    _get_summaries_impl,
    _list_reading_impl,
    _save_book_overview_impl,
    _save_section_summary_impl,
    _set_reading_position_impl,
)
from mnemo.models import Book, Chunk
from mnemo.storage import SummaryRepository
from mnemo.storage.database import get_connection, init_db
from mnemo.storage.repository import BookRepository, ChunkRepository

BOOK = "abc123"


@pytest.fixture
def conn(tmp_path: Path):
    init_db(tmp_path / "m.db")
    connection = get_connection(tmp_path / "m.db")
    yield connection
    connection.close()


@pytest.fixture
def repos(conn) -> dict:
    books = BookRepository(conn)
    books.add(Book(id=BOOK, title="Dune", file_hash="a" * 64))
    chunks = ChunkRepository(conn)
    spans = {"Ch 1": range(0, 4), "Ch 2": range(4, 7), "Ch 3": range(7, 10)}
    chunks.add_many(
        [
            Chunk(book_id=BOOK, content=f"c{i}", token_count=5, section_path=[n], sequence=i)
            for n, seqs in spans.items()
            for i in seqs
        ]
    )
    return {"book_repo": books, "chunk_repo": chunks, "summary_repo": SummaryRepository(conn)}


def _save(repos, label="Ch 1", start=0, end=3, content="Atreides arrive.", book=BOOK):
    return _save_section_summary_impl(
        book,
        "nonfiction",
        [label],
        label,
        start,
        end,
        content,
        chunk_repo=repos["chunk_repo"],
        summary_repo=repos["summary_repo"],
    )


def _count(conn) -> int:
    return sum(
        conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("section_summaries", "book_overviews", "reading_progress")
    )


@pytest.mark.asyncio
async def test_tools_registered_with_annotations() -> None:
    from mnemo.mcp.server import mcp

    names = (
        "save_section_summary",
        "save_book_overview",
        "get_summaries",
        "set_reading_position",
        "list_reading",
        "delete_summaries",
    )
    tools = {n: await mcp.get_tool(n) for n in names}
    for n in ("get_summaries", "list_reading"):
        assert tools[n].annotations.read_only_hint is True
    assert tools["delete_summaries"].annotations.destructive_hint is True
    assert tools["set_reading_position"].annotations.idempotent_hint is True
    assert tools["save_section_summary"].annotations.idempotent_hint is False


def test_save_then_get_round_trip(repos) -> None:
    out = _save(repos)
    assert out == "Saved nonfiction summary for Ch 1 (seq 0–3) in abc123"
    recap = _get_summaries_impl(BOOK, "nonfiction", **repos)
    assert "### Ch 1" in recap and "Atreides arrive." in recap


def test_skip_front_matter_hides_it_from_not_yet_summarized(repos) -> None:
    out = _save_section_summary_impl(
        BOOK,
        "nonfiction",
        [],
        "Front matter",
        0,
        3,
        "",
        skipped=True,
        chunk_repo=repos["chunk_repo"],
        summary_repo=repos["summary_repo"],
    )
    assert out == "Marked skipped Front matter (seq 0–3) in abc123"
    recap = _get_summaries_impl(BOOK, "nonfiction", **repos)
    assert "Skipped: Front matter (seq 0–3)" in recap
    assert "### Front matter" not in recap and "- Ch 1 (seq 0–3)" not in recap


def test_save_overview_then_get(repos) -> None:
    out = _save_book_overview_impl(
        BOOK,
        "nonfiction",
        9,
        "Big picture.",
        chunk_repo=repos["chunk_repo"],
        summary_repo=repos["summary_repo"],
    )
    assert "through seq 9" in out and BOOK in out
    assert "Big picture." in _get_summaries_impl(BOOK, "nonfiction", **repos)


def test_save_errors_write_nothing(conn, repos) -> None:
    assert _save(repos, end=99).startswith("Error:")
    assert _save(repos, content="  ").startswith("Error:")
    assert _save(repos, book="zzz999").startswith("Error:")
    assert _save(repos, book="abc").startswith("Error: book_id must be a 6-character")
    bad = _save_book_overview_impl(
        BOOK,
        "nonfiction",
        99,
        "x",
        chunk_repo=repos["chunk_repo"],
        summary_repo=repos["summary_repo"],
    )
    assert bad.startswith("Error:")
    assert _count(conn) == 0


def test_get_errors(repos) -> None:
    assert _get_summaries_impl("zzz999", "nonfiction", **repos).startswith("Error:")
    assert _get_summaries_impl(BOOK, "nonfiction", depth=0, **repos).startswith("Error:")
    assert _get_summaries_impl("x", "nonfiction", **repos).startswith("Error: book_id")


def test_set_position_reference_errors(conn, repos) -> None:
    kw = {"chunk_repo": repos["chunk_repo"], "summary_repo": repos["summary_repo"]}
    assert _set_reading_position_impl(BOOK, "reference", ["Ch 1"], **kw).startswith("Error:")
    assert _set_reading_position_impl(BOOK, "fiction", ["Nope"], **kw).startswith("Error:")
    assert _set_reading_position_impl(BOOK, "fiction", [], **kw).startswith("Error:")
    assert _count(conn) == 0
    ok = _set_reading_position_impl(BOOK, "fiction", ["Ch 2"], **kw)
    assert not ok.startswith("Error:") and "Ch 2" in ok
    assert _set_reading_position_impl(BOOK, "fiction", [], through_sequence=5, **kw)[:6] != "Error:"


def test_delete_summaries_older_only_reports_count(conn, repos) -> None:
    _save(repos, content="v1")
    _save(repos, content="v2")
    kw = {"summary_repo": repos["summary_repo"]}
    assert _delete_summaries_impl(BOOK, **kw).startswith("Deleted 1 row (older versions")
    assert _count(conn) == 1
    assert "v2" in _get_summaries_impl(BOOK, "nonfiction", **repos)
    out = _delete_summaries_impl(BOOK, "nonfiction", older_versions_only=False, **kw)
    assert out == "Deleted 1 row (all versions of nonfiction summaries) in abc123"
    recap = _get_summaries_impl(BOOK, "nonfiction", **repos)
    assert "### Ch 1" not in recap and "v2" not in recap
    assert _count(conn) == 0
    assert "summaries of all kinds" in _delete_summaries_impl(BOOK, **kw)
    assert _delete_summaries_impl("x", **kw).startswith("Error: book_id")


def test_delete_all_also_removes_reading_position(conn, repos) -> None:
    kw = {"chunk_repo": repos["chunk_repo"], "summary_repo": repos["summary_repo"]}
    _set_reading_position_impl(BOOK, "fiction", ["Ch 2"], **kw)
    assert _count(conn) == 1
    out = _delete_summaries_impl(
        BOOK, "fiction", older_versions_only=False, summary_repo=repos["summary_repo"]
    )
    assert out.startswith("Deleted 1 row")
    assert _count(conn) == 0
    assert _list_reading_impl(**repos) == "No books in progress."


def test_list_reading_empty_and_populated(repos) -> None:
    assert _list_reading_impl(**repos) == "No books in progress."
    kw = {"chunk_repo": repos["chunk_repo"], "summary_repo": repos["summary_repo"]}
    _set_reading_position_impl(BOOK, "fiction", ["Ch 2"], **kw)
    table = _list_reading_impl(**repos)
    assert table.startswith("|") and "Dune" in table and "Ch 2" in table and "70%" in table


def test_set_position_reply_and_list_show_full_path(conn, repos) -> None:
    conn.execute('UPDATE chunks SET section_path = \'["Part I", "Ch 2"]\' WHERE sequence = 9')
    kw = {"chunk_repo": repos["chunk_repo"], "summary_repo": repos["summary_repo"]}
    ok = _set_reading_position_impl(BOOK, "fiction", ["Part I", "Ch 2"], **kw)
    assert ok == "Reading position set to Part I > Ch 2 (through seq 9) in abc123"
    _save(repos)
    table = _list_reading_impl(**repos)
    assert "| Summaries |" in table.splitlines()[0]
    assert "| Part I > Ch 2 | 100% | nonfiction |" in table


def test_set_position_repeated_heading_error_lists_runs(conn, repos) -> None:
    conn.execute("UPDATE chunks SET section_path = '[\"Ch 1\"]' WHERE sequence = 9")
    kw = {"chunk_repo": repos["chunk_repo"], "summary_repo": repos["summary_repo"]}
    err = _set_reading_position_impl(BOOK, "fiction", ["Ch 1"], **kw)
    assert err.startswith("Error: Ch 1 appears more than once (seq 0–3, seq 9–9)")
    ok = _set_reading_position_impl(BOOK, "fiction", ["Ch 1"], through_sequence=2, **kw)
    assert "(through seq 3)" in ok
