"""DOCX support ended in 6.0.0: new files are refused, books already stored are left alone."""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from mnemo.cli import app
from mnemo.mcp.tools_books import _add_book_impl, _reindex_all_books_impl
from mnemo.models import Book, Chunk, ContentType
from mnemo.parsing import hash_file, parse_book
from mnemo.services.book_service import intake, reindex
from mnemo.storage import (
    BookRepository,
    ChunkRepository,
    SummaryRepository,
    get_connection,
    init_db,
)
from mnemo.storage.summaries import new_position, new_section_summary
from mnemo.vectors import VectorConfig, VectorStore
from tests.fixtures.epub_factory import create_test_epub

runner = CliRunner()
DOCX_ID = "d0c000"
WORD = "zirconium"


class FakeEmbedder:
    """Embeds everything as one fixed vector, so no endpoint is needed."""

    def embed_one(self, text: str) -> list[float]:
        return self.embed_batch([text])[0]

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    monkeypatch.setenv("HOME", str(path))
    init_db()
    return path


@pytest.fixture
def docx_file(tmp_path: Path) -> Path:
    path = tmp_path / "manual.docx"
    path.write_bytes(b"PK\x03\x04 stands in for a Word file")
    return path


@pytest.fixture
def docx_book(home: Path, docx_file: Path) -> Book:
    """A DOCX book as 5.x left it: rows, a summary, a reading position and vectors."""
    book = Book(
        id=DOCX_ID,
        title="Word Manual",
        authors=["Ann"],
        file_hash=hash_file(docx_file),
        file_path=str(docx_file),
        structure_source="inferred",
    )
    chunks = [
        Chunk(
            book_id=DOCX_ID,
            content=f"{WORD} passage {i}",
            content_type=ContentType.TEXT,
            token_count=3,
            section_path=["One"],
            sequence=i,
        )
        for i in range(2)
    ]
    with closing(get_connection()) as conn:
        BookRepository(conn).add(book)
        ChunkRepository(conn).add_many(chunks)
        summaries = SummaryRepository(conn)
        summaries.add_section_summary(
            new_section_summary(
                book_id=DOCX_ID,
                kind="nonfiction",
                section_path=("One",),
                label="One",
                start_sequence=0,
                end_sequence=1,
                content_fingerprint="f",
                content="What One says.",
            )
        )
        summaries.add_position(
            new_position(
                book_id=DOCX_ID, kind="nonfiction", section_path=("One",), through_sequence=1
            )
        )
    with closing(VectorStore(VectorConfig())) as store:
        store.add(
            ids=[c.id for c in chunks],
            embeddings=[[0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            metadatas=[{"book_id": DOCX_ID, "content_type": "text"} for _ in chunks],
            documents=[c.content for c in chunks],
        )
    return book


def _stored() -> dict[str, Any]:
    """Everything the library holds for the DOCX book."""
    state: dict[str, Any] = {}
    with closing(get_connection()) as conn:
        state["books"] = [
            tuple(r) for r in conn.execute("SELECT * FROM books WHERE id = ?", (DOCX_ID,))
        ]
        for table in ("chunks", "section_summaries", "reading_progress"):
            rows = conn.execute(f"SELECT * FROM {table} WHERE book_id = ?", (DOCX_ID,))
            state[table] = sorted(tuple(r) for r in rows)
    with closing(VectorStore(VectorConfig())) as store:
        hits = store.query([0.0, 1.0, 0.0], n_results=10, book_id=DOCX_ID)
        state["vectors"] = sorted((h["id"], round(h["distance"], 4)) for h in hits)
    return state


def _assert_docx_message(message: str) -> None:
    assert "6.0.0" in message
    assert "EPUB" in message


class TestAdding:
    @pytest.mark.parametrize("name", ["new.docx", "NEW.DOCX"])
    def test_intake_says_support_ended(self, home: Path, tmp_path: Path, name: str) -> None:
        path = tmp_path / name
        path.write_bytes(b"PK")
        outcome = intake(path)
        assert (outcome.status, outcome.reason) == ("rejected", "unsupported_format")
        _assert_docx_message(outcome.message)

    def test_other_formats_keep_the_general_message(self, home: Path, tmp_path: Path) -> None:
        path = tmp_path / "notes.txt"
        path.write_text("plain")
        assert intake(path).message == "Unsupported format: .txt (supported: .epub, .pdf)"

    def test_parse_book_says_support_ended(self, docx_file: Path) -> None:
        with pytest.raises(ValueError) as caught:
            parse_book(docx_file)
        _assert_docx_message(str(caught.value))

    @pytest.mark.parametrize("flags", [[], ["--force"], ["--skip-existing"]])
    def test_cli_leaves_the_stored_book(
        self, docx_book: Book, docx_file: Path, flags: list[str]
    ) -> None:
        before = _stored()
        result = runner.invoke(app, ["add", str(docx_file), "--json", *flags])
        assert result.exit_code == 1
        _assert_docx_message(json.loads(result.stdout)["error"])
        assert _stored() == before

    def test_cli_prints_the_message(self, home: Path, docx_file: Path) -> None:
        result = runner.invoke(app, ["add", str(docx_file)])
        assert result.exit_code == 1
        _assert_docx_message(result.stdout)

    @pytest.mark.parametrize("flags", [{}, {"force": True}, {"skip_existing": True}])
    def test_mcp_leaves_the_stored_book(
        self, docx_book: Book, docx_file: Path, flags: dict[str, bool]
    ) -> None:
        before = _stored()
        text = _add_book_impl(str(docx_file), **flags)
        assert text.startswith("Error: ")
        _assert_docx_message(text)
        assert _stored() == before


@pytest.mark.parametrize("source_exists", [True, False], ids=["source", "source-missing"])
class TestReindex:
    @pytest.fixture(autouse=True)
    def _source(self, docx_book: Book, docx_file: Path, source_exists: bool) -> None:
        if not source_exists:
            docx_file.unlink()

    def test_full_reindex_skips_it_and_rebuilds_the_rest(self, tmp_path: Path) -> None:
        epub = intake(create_test_epub(output_path=tmp_path / "b.epub"), embed=False).book
        assert epub is not None
        before = _stored()
        with patch("mnemo.embeddings.Embedder", FakeEmbedder):
            report = reindex()
        rows = {r.book_id: r for r in report.rows}
        assert rows[epub.id].status == "success"
        assert rows[DOCX_ID].status == "skipped"
        assert "DOCX support ended in 6.0.0" in rows[DOCX_ID].message
        assert report.ok
        assert _stored() == before

    def test_selected_reindex_skips_it_without_an_endpoint(self) -> None:
        before = _stored()
        result = runner.invoke(app, ["reindex", "--book", DOCX_ID, "--json"])
        assert result.exit_code == 0, result.stdout
        (row,) = json.loads(result.stdout)["results"]
        assert row["status"] == "skipped"
        assert "DOCX support ended in 6.0.0" in row["error"]
        assert _stored() == before

    def test_plain_output_gives_the_reason(self) -> None:
        result = runner.invoke(app, ["reindex", "--book", DOCX_ID])
        assert result.exit_code == 0, result.stdout
        assert "SKIP 1 book(s): DOCX support ended in 6.0.0" in result.stdout

    def test_mcp_reindex_is_complete(self) -> None:
        before = _stored()
        text = _reindex_all_books_impl()
        assert text.startswith("Reindex complete")
        assert "skipped — DOCX support ended in 6.0.0" in text
        assert _stored() == before

    def test_reason_survives_a_run_stopped_by_an_embedding_failure(self, tmp_path: Path) -> None:
        # Two EPUBs, so one comes after the failure whatever the library order.
        for name in ("a", "b"):
            path = tmp_path / f"{name}.epub"
            body = f"<p>Prose only {name} has.</p>"
            create_test_epub(
                title=name, chapters=[{"title": name, "content": body}], output_path=path
            )
            assert intake(path, embed=False).status == "added"
        with (
            patch("mnemo.embeddings.Embedder", FakeEmbedder),
            patch("mnemo.ingest.embed_book", side_effect=RuntimeError("401")),
        ):
            rows = {r.book_id: r for r in reindex().rows}
        assert "DOCX support ended" in rows.pop(DOCX_ID).message
        assert sorted(r.status for r in rows.values()) == ["partial", "skipped"]


def test_a_stored_docx_book_is_listed_searchable_and_removable(docx_book: Book) -> None:
    listed = json.loads(runner.invoke(app, ["list", "--json"]).stdout)
    assert DOCX_ID in json.dumps(listed)
    found = runner.invoke(app, ["search", WORD])
    assert found.exit_code == 0
    assert f"{WORD} passage" in found.stdout
    shown = runner.invoke(app, ["summary", "show", DOCX_ID, "--kind", "nonfiction"])
    assert "What One says." in shown.stdout

    removed = runner.invoke(app, ["remove", DOCX_ID, "--json"])
    assert removed.exit_code == 0, removed.stdout
    assert not any(_stored().values())


@pytest.mark.usefixtures("docx_book")
def test_export_leaves_docx_out_so_the_list_can_be_added_again(tmp_path: Path) -> None:
    epub = create_test_epub(output_path=tmp_path / "other.epub")
    assert intake(epub, embed=False).status == "added"
    out = tmp_path / "paths.txt"

    result = runner.invoke(app, ["export", str(out)])

    assert result.exit_code == 0
    assert "Left out 1 DOCX" in result.stdout
    assert out.read_text().splitlines() == [str(Path(epub).resolve())]
