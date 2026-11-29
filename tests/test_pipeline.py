"""store_book executes a decided plan: it never looks up duplicates or raises for policy."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from mnemo.ingest import NothingToEmbed, Stored, remove_book, store_book
from mnemo.parsing import hash_file, parse_book
from mnemo.storage import (
    BookRepository,
    ChunkRepository,
    SummaryRepository,
    get_connection,
    init_db,
)
from mnemo.storage.summaries import new_position, new_section_summary
from tests.fixtures.docx_factory import create_test_docx
from tests.fixtures.pdf_factory import create_test_pdf

SAMPLE = Path("tests/fixtures/sample.epub")


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


def _books(db: Path) -> list[tuple[str, str]]:
    init_db(db)
    conn = get_connection(db)
    try:
        return [(b.id, b.title) for b in BookRepository(conn).list_all()]
    finally:
        conn.close()


@pytest.mark.parametrize(
    "make",
    [
        lambda d: SAMPLE,
        lambda d: create_test_pdf(d / "book.pdf"),
        lambda d: create_test_docx(d / "book.docx"),
    ],
    ids=["epub", "pdf", "docx"],
)
def test_hash_file_matches_the_parsers_file_hash(tmp_path: Path, make):
    path = make(tmp_path)
    book, _ = parse_book(path)
    assert hash_file(path) == book.file_hash


def test_stores_the_book_it_is_given(db: Path):
    book, blocks = parse_book(SAMPLE)
    stored = store_book(book, blocks, db_path=db)

    assert isinstance(stored, Stored)
    assert stored.embedding == "not_requested"
    assert stored.chunks > 0
    assert _books(db) == [(book.id, book.title)]


def test_replaces_the_ids_it_is_told_to(db: Path):
    """The pipeline stores what it is told; deciding what to replace is the caller's job."""
    book, blocks = parse_book(SAMPLE)
    store_book(book, blocks, db_path=db)
    edited = book.model_copy(update={"title": "Edited"})

    stored = store_book(edited, blocks, replaces=frozenset({book.id}), db_path=db)

    assert stored.book.title == "Edited"
    assert _books(db) == [(book.id, "Edited")]


def test_chunker_failure_changes_nothing(db: Path):
    book, blocks = parse_book(SAMPLE)
    store_book(book, blocks, db_path=db)
    renamed = book.model_copy(update={"title": "New"})

    with (
        patch("mnemo.ingest.Chunker.chunk", side_effect=RuntimeError("chunker broke")),
        pytest.raises(RuntimeError, match="chunker broke"),
    ):
        store_book(renamed, blocks, replaces=frozenset({book.id}), db_path=db)

    assert _books(db) == [(book.id, book.title)]


def test_stale_vector_failure_after_commit_is_partial_success(db: Path):
    book, blocks = parse_book(SAMPLE)
    store_book(book, blocks, db_path=db)
    renamed = book.model_copy(update={"title": "New"})

    with patch("mnemo.vectors.store.VectorStore", side_effect=RuntimeError("chroma down")):
        stored = store_book(renamed, blocks, replaces=frozenset({book.id}), db_path=db)

    assert stored.embedding == "failed"
    assert stored.embed_error is not None and "chroma down" in stored.embed_error
    assert _books(db) == [(book.id, "New")]
    conn = get_connection(db)
    try:
        orphans = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE book_id NOT IN (SELECT id FROM books)"
        ).fetchone()[0]
        assert ChunkRepository(conn).count_by_book(book.id) == stored.chunks
    finally:
        conn.close()
    assert orphans == 0


@pytest.mark.parametrize(
    ("side_effect", "status"),
    [
        (None, "embedded"),
        (NothingToEmbed("all boilerplate"), "nothing_to_embed"),
        (ValueError("no key"), "failed"),
    ],
)
def test_embedding_outcome_is_returned_not_raised(db: Path, side_effect, status):
    book, blocks = parse_book(SAMPLE)

    with patch("mnemo.ingest.embed_book", side_effect=side_effect, return_value=3):
        stored = store_book(book, blocks, embed=True, db_path=db)

    assert stored.embedding == status
    assert _books(db) == [(book.id, book.title)]


def _summarise(db: Path, book_id: str, content: str = "s") -> None:
    init_db(db)
    conn = get_connection(db)
    try:
        repo = SummaryRepository(conn)
        repo.add_section_summary(
            new_section_summary(
                book_id=book_id,
                kind="nonfiction",
                section_path=("Ch",),
                label="Ch",
                start_sequence=0,
                end_sequence=1,
                content_fingerprint="f",
                content=content,
            )
        )
        repo.add_position(
            new_position(
                book_id=book_id, kind="nonfiction", section_path=("Ch",), through_sequence=1
            )
        )
    finally:
        conn.close()


def _summary_state(db: Path, book_id: str):
    conn = get_connection(db)
    try:
        repo = SummaryRepository(conn)
        return (
            repo.latest_section_summaries(book_id, "nonfiction"),
            repo.latest_position(book_id, "nonfiction"),
        )
    finally:
        conn.close()


def test_store_book_replacing_same_id_keeps_summaries(db: Path):
    book, blocks = parse_book(SAMPLE)
    store_book(book, blocks, db_path=db)
    _summarise(db, book.id)

    store_book(book, blocks, replaces=frozenset({book.id}), db_path=db)

    sections, position = _summary_state(db, book.id)
    assert len(sections) == 1
    assert position is not None


def test_store_book_replacing_other_id_repoints_summaries(db: Path):
    book, blocks = parse_book(SAMPLE)
    old_id = "aaaaaa"
    assert old_id != book.id
    store_book(book.model_copy(update={"id": old_id}), blocks, db_path=db)
    _summarise(db, old_id)

    store_book(book, blocks, replaces=frozenset({old_id}), db_path=db)

    assert len(_summary_state(db, book.id)[0]) == 1
    assert _summary_state(db, book.id)[1] is not None
    assert _summary_state(db, old_id) == ([], None)


def test_twin_merge_keeps_both_versions(db: Path):
    book, blocks = parse_book(SAMPLE)
    old_id = "aaaaaa"
    twin = book.model_copy(update={"id": old_id, "file_hash": "b" * 64})
    store_book(twin, blocks, db_path=db)
    store_book(book, blocks, db_path=db)
    _summarise(db, old_id, "older")
    _summarise(db, book.id, "newer")

    store_book(book, blocks, replaces=frozenset({old_id, book.id}), db_path=db)

    conn = get_connection(db)
    try:
        rows = conn.execute("SELECT COUNT(*) FROM section_summaries").fetchone()[0]
    finally:
        conn.close()
    assert rows == 2
    assert [s.content for s in _summary_state(db, book.id)[0]] == ["newer"]


def test_remove_book_deletes_summaries_and_readd_is_clean(db: Path):
    book, blocks = parse_book(SAMPLE)
    store_book(book, blocks, db_path=db)
    _summarise(db, book.id)

    assert remove_book(book.id, db_path=db, chroma_path=db.parent / "chroma")
    store_book(book, blocks, db_path=db)

    assert _summary_state(db, book.id) == ([], None)
