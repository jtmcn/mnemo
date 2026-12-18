"""Tests for EPUB export of stored summaries."""

from __future__ import annotations

from pathlib import Path

import ebooklib
import pytest
from ebooklib import epub

from mnemo.epub.parser import EPUBParser
from mnemo.models import Book, Chunk
from mnemo.services.summary_epub import build_epub, write_epub
from mnemo.services.summary_service import (
    build_view,
    save_overview,
    save_section_summary,
    set_position,
)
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
def repos(conn):
    books = BookRepository(conn)
    books.add(Book(id=BOOK, title="Dune", authors=["Frank Herbert"], file_hash="a" * 64))
    chunks = ChunkRepository(conn)
    # Ch 1: 0-3, Ch 2: 4-6, Ch 3: 7-9
    spans = {"Ch 1": range(0, 4), "Ch 2": range(4, 7), "Ch 3": range(7, 10)}
    chunks.add_many(
        [
            Chunk(book_id=BOOK, content=f"c{i}", token_count=5, section_path=[name], sequence=i)
            for name, seqs in spans.items()
            for i in seqs
        ]
    )
    return {"book_repo": books, "chunk_repo": chunks, "summary_repo": SummaryRepository(conn)}


def _save(repos, name: str, start: int, end: int, content: str) -> None:
    save_section_summary(
        BOOK,
        "fiction",
        [name],
        name,
        start,
        end,
        content,
        skipped=not content,
        chunk_repo=repos["chunk_repo"],
        summary_repo=repos["summary_repo"],
    )


def _docs(path: Path) -> list[str]:
    book = epub.read_epub(str(path))
    return [
        bytes(item.get_content()).decode()
        for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT)
        if item.get_name() != "nav.xhtml"
    ]


def test_round_trip_order_and_metadata(repos, tmp_path: Path) -> None:
    _save(repos, "Ch 2", 4, 6, "Paul *fights*.")
    _save(repos, "Ch 1", 0, 3, "Paul & Jessica flee <at night>.")
    save_overview(
        BOOK,
        "fiction",
        6,
        "Desert politics.",
        chunk_repo=repos["chunk_repo"],
        summary_repo=repos["summary_repo"],
    )
    out = tmp_path / "recap.epub"
    write_epub(build_view(BOOK, "fiction", through=6, **repos), out)

    book, blocks = EPUBParser().parse(out)
    assert book.title == "Dune — fiction recap"
    assert book.authors == ["Frank Herbert"]
    sections = list(dict.fromkeys(b.section_path[0] for b in blocks))
    assert sections == ["Overview (through seq 6)", "Ch 1", "Ch 2"]
    text = "\n".join(b.content for b in blocks)
    assert "Paul & Jessica flee <at night>." in text
    assert "<em>fights</em>" in "\n".join(_docs(out))


def test_skipped_left_out_and_notes_appended(repos, tmp_path: Path) -> None:
    _save(repos, "Ch 1", 0, 3, "")
    _save(repos, "Ch 2", 4, 6, "Paul fights.")
    out = tmp_path / "recap.epub"
    view = build_view(BOOK, "fiction", through=9, **repos)
    toc = [c.title for c in build_epub(view).toc]
    assert toc == ["Ch 2", "Coverage notes"]
    write_epub(view, out)
    notes = _docs(out)[-1]
    assert "Skipped: Ch 1" in notes
    assert "Ch 3 (seq 7–9)" in notes


def test_fiction_position_cuts_off_later_chapters(repos) -> None:
    _save(repos, "Ch 1", 0, 3, "early")
    _save(repos, "Ch 2", 4, 6, "spoiler")
    set_position(
        BOOK,
        "fiction",
        ["Ch 1"],
        chunk_repo=repos["chunk_repo"],
        summary_repo=repos["summary_repo"],
    )
    book = build_epub(build_view(BOOK, "fiction", **repos))
    bodies = [c.content for c in book.toc]
    assert not any("spoiler" in b for b in bodies)
    assert any("early" in b for b in bodies)


def test_stale_marked_in_heading(conn, repos) -> None:
    _save(repos, "Ch 1", 0, 3, "old")
    conn.execute("UPDATE chunks SET content = 'rewritten' WHERE sequence = 2")
    page = build_epub(build_view(BOOK, "fiction", through=3, **repos)).toc[0]
    assert page.title == "Ch 1"
    assert "possibly stale" in page.content


def test_no_summaries_raises(repos) -> None:
    # Uncovered units alone would still make a notes page; that is not an e-book.
    with pytest.raises(ValueError, match="No summaries"):
        build_epub(build_view(BOOK, "fiction", through=9, **repos))


def test_failed_write_raises_and_keeps_old_file(repos, tmp_path: Path) -> None:
    _save(repos, "Ch 1", 0, 3, "early")
    view = build_view(BOOK, "fiction", through=3, **repos)
    with pytest.raises(OSError):
        write_epub(view, tmp_path / "missing" / "recap.epub")
    out = tmp_path / "recap.epub"
    out.write_bytes(b"previous export")
    with pytest.raises(OSError):
        write_epub(view, tmp_path / "recap.epub" / "nested.epub")
    assert out.read_bytes() == b"previous export"
    write_epub(view, out)
    assert not list(tmp_path.glob("*.tmp"))


def test_summary_headings_sit_below_chapter_title(repos) -> None:
    _save(repos, "Ch 1", 0, 3, "## Who appears\n\nPaul.")
    page = build_epub(build_view(BOOK, "fiction", through=3, **repos)).toc[0]
    assert page.content.startswith("<h1>Ch 1</h1>")
    assert "<h2>Who appears</h2>" in page.content
