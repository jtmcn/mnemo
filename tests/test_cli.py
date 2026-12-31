"""Tests for the CLI module."""

from __future__ import annotations

import json
import re
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from mnemo.cli import app
from mnemo.cli import console as cli_console
from mnemo.models import Book
from mnemo.services.book_service import (
    IntakeOutcome,
    IntakeStatus,
    Note,
    ReindexReport,
    ReindexRow,
    RejectReason,
)

runner = CliRunner()


def _book(**overrides) -> Book:
    fields = {
        "id": "abc123",
        "title": "Test",
        "authors": ["A"],
        "file_hash": "a" * 64,
        "structure_source": "toc",
    }
    return Book(**{**fields, **overrides})


def _outcome(
    status: IntakeStatus = "added",
    *,
    book: Book | None = None,
    chunks: int = 5,
    embedded: bool = True,
    notes: tuple[Note, ...] = (),
    reason: RejectReason | None = None,
    message: str = "",
) -> IntakeOutcome:
    """What intake() returns, for tests of how the CLI renders it."""
    return IntakeOutcome(
        status=status,
        book=book or _book(),
        chunks=chunks,
        embedded=embedded,
        notes=notes,
        reason=reason,
        message=message,
    )


def _intake(*outcomes: IntakeOutcome):
    """Patch the seam the CLI renders from."""
    return patch("mnemo.services.book_service.intake", side_effect=list(outcomes))


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    """Rich output with style escapes removed and wrapping collapsed.

    Rich splits styled runs mid-sentence and wraps at terminal width, so a
    substring assertion against raw stdout passes under NO_COLOR and fails in
    a real terminal.
    """
    return " ".join(_ANSI.sub("", text).split())


class TestHelp:
    """Tests for help output."""

    def test_main_help(self) -> None:
        """Main help shows all commands."""
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "add" in result.stdout
        assert "list" in result.stdout
        assert "remove" in result.stdout
        assert "search" in result.stdout
        assert "serve" in result.stdout
        assert "export" in result.stdout

    def test_add_help(self) -> None:
        """Add command help shows format info."""
        result = runner.invoke(app, ["add", "--help"])
        assert result.exit_code == 0
        assert ".epub" in result.stdout or ".docx" in result.stdout

    def test_list_help(self) -> None:
        """List command help shows description."""
        result = runner.invoke(app, ["list", "--help"])
        assert result.exit_code == 0
        assert "List" in result.stdout

    def test_remove_help(self) -> None:
        """Remove command help shows book ID info."""
        result = runner.invoke(app, ["remove", "--help"])
        assert result.exit_code == 0
        assert "book" in result.stdout.lower()

    def test_search_help(self) -> None:
        """Search command help shows query info."""
        result = runner.invoke(app, ["search", "--help"])
        assert result.exit_code == 0
        assert "query" in result.stdout.lower()

    def test_serve_help(self) -> None:
        """Serve command help shows MCP info."""
        result = runner.invoke(app, ["serve", "--help"])
        assert result.exit_code == 0
        assert "MCP" in result.stdout

    def test_export_help(self) -> None:
        """Export command help shows path info."""
        result = runner.invoke(app, ["export", "--help"])
        assert result.exit_code == 0
        assert "file paths" in result.stdout


class TestList:
    """Tests for the list command."""

    def test_list_works(self) -> None:
        """List command runs successfully (may have books or not)."""
        result = runner.invoke(app, ["list"])
        assert result.exit_code == 0

    def test_list_json_valid(self) -> None:
        """List with --json returns valid JSON array."""
        result = runner.invoke(app, ["list", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert isinstance(data, list)


class TestAdd:
    """Tests for the add command."""

    def test_add_missing_file(self) -> None:
        """Add command fails with missing file."""
        result = runner.invoke(app, ["add", "nonexistent.epub"])
        assert result.exit_code == 1
        assert "not found" in result.stdout.lower()

    def test_add_non_epub(self) -> None:
        """Add command fails with non-EPUB file."""
        result = runner.invoke(app, ["add", "somefile.txt"])
        assert result.exit_code == 1
        assert "not an epub" in result.stdout.lower() or "not found" in result.stdout.lower()


class TestAddCollection:
    """Tests for --collection flag on the add command."""

    def test_add_with_collection_flag_forwards_to_intake(self, tmp_path) -> None:
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")

        with _intake(_outcome()) as mock_intake:
            result = runner.invoke(
                app,
                ["add", str(epub), "--collection", "ERCOT Nodal Protocols", "--json"],
            )

        assert result.exit_code == 0
        assert mock_intake.call_args.kwargs["collection"] == "ERCOT Nodal Protocols"

    def test_add_multi_path_with_collection_applies_to_all(self, tmp_path) -> None:
        """Same --collection value is forwarded for every path in a multi-path invocation."""
        epub1 = tmp_path / "a.epub"
        epub2 = tmp_path / "b.epub"
        epub1.write_bytes(b"content a")
        epub2.write_bytes(b"content b")

        with _intake(_outcome(), _outcome(book=_book(id="def456"))) as mock_intake:
            result = runner.invoke(
                app,
                ["add", str(epub1), str(epub2), "--collection", "Group A", "--json"],
            )

        assert result.exit_code == 0
        assert mock_intake.call_count == 2
        for call in mock_intake.call_args_list:
            assert call.kwargs["collection"] == "Group A"

    def test_add_without_collection_passes_none(self, tmp_path) -> None:
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")

        with _intake(_outcome()) as mock_intake:
            result = runner.invoke(app, ["add", str(epub), "--json"])

        assert result.exit_code == 0
        assert mock_intake.call_args.kwargs["collection"] is None


class TestAddForceMetadata:
    """`--force-metadata` reaches intake."""

    def test_add_passes_force_metadata(self, tmp_path) -> None:
        from mnemo.models import Book
        from mnemo.services.book_service import IntakeOutcome

        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")
        book = Book(
            id="abc123", title="Test", authors=[], file_hash="a" * 64, structure_source="toc"
        )
        outcome = IntakeOutcome(
            status="replaced", book=book, chunks=3, embedded=True, notes=(), reason=None
        )

        with patch("mnemo.services.book_service.intake", return_value=outcome) as mock_intake:
            result = runner.invoke(app, ["add", str(epub), "--force", "--force-metadata", "--json"])

        assert result.exit_code == 0
        assert mock_intake.call_args.kwargs["force_metadata"] is True


class TestRemove:
    """Tests for the remove command."""

    def test_remove_nonexistent(self) -> None:
        """Remove command warns but succeeds for nonexistent book."""
        result = runner.invoke(app, ["remove", "abc123"])
        assert result.exit_code == 0
        assert "not found" in result.stdout.lower()

    def test_remove_json_nonexistent(self) -> None:
        """Remove with --json returns valid JSON with removed=false."""
        result = runner.invoke(app, ["remove", "abc123", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert data["removed"] is False
        assert data["book_id"] == "abc123"


class TestExport:
    """Tests for the export command."""

    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    @patch("mnemo.storage.BookRepository")
    def test_export_writes_paths(self, mock_repo_cls, mock_init, mock_conn, tmp_path) -> None:
        """Export writes one EPUB path per line."""
        mock_book_1 = MagicMock()
        mock_book_1.file_path = "/books/one.epub"
        mock_book_2 = MagicMock()
        mock_book_2.file_path = "/books/two.epub"
        mock_repo_cls.return_value.list_all.return_value = [mock_book_1, mock_book_2]

        out = tmp_path / "export.txt"
        result = runner.invoke(app, ["export", str(out)])

        assert result.exit_code == 0
        assert "2 paths" in _plain(result.stdout)
        lines = out.read_text().strip().splitlines()
        assert lines == ["/books/one.epub", "/books/two.epub"]

    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    @patch("mnemo.storage.BookRepository")
    def test_export_skips_books_without_path(
        self, mock_repo_cls, mock_init, mock_conn, tmp_path
    ) -> None:
        """Export skips books that have no file_path."""
        mock_book = MagicMock()
        mock_book.file_path = "/books/one.epub"
        mock_no_path = MagicMock()
        mock_no_path.file_path = None
        mock_repo_cls.return_value.list_all.return_value = [mock_book, mock_no_path]

        out = tmp_path / "export.txt"
        result = runner.invoke(app, ["export", str(out)])

        assert result.exit_code == 0
        assert "1 paths" in _plain(result.stdout)
        lines = out.read_text().strip().splitlines()
        assert lines == ["/books/one.epub"]

    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    @patch("mnemo.storage.BookRepository")
    def test_export_empty_library(self, mock_repo_cls, mock_init, mock_conn, tmp_path) -> None:
        """Export with no books exits with error."""
        mock_repo_cls.return_value.list_all.return_value = []

        out = tmp_path / "export.txt"
        result = runner.invoke(app, ["export", str(out)])

        assert result.exit_code == 1
        assert "no books" in result.stdout.lower()

    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    @patch("mnemo.storage.BookRepository")
    def test_export_default_filename(
        self, mock_repo_cls, mock_init, mock_conn, tmp_path, monkeypatch
    ) -> None:
        """Export defaults to book-paths.txt."""
        # export writes to CWD; chdir so it lands in tmp, not the repo root
        monkeypatch.chdir(tmp_path)
        mock_book = MagicMock()
        mock_book.file_path = "/books/one.epub"
        mock_repo_cls.return_value.list_all.return_value = [mock_book]

        result = runner.invoke(app, ["export"])

        assert result.exit_code == 0
        assert "book-paths.txt" in result.stdout


class TestMigrateCosine:
    """Tests for the migrate-cosine command."""

    def test_migrate_cosine_help(self) -> None:
        """migrate-cosine command help exists."""
        result = runner.invoke(app, ["migrate-cosine", "--help"])
        assert result.exit_code == 0
        assert "cosine" in result.stdout.lower()

    @patch("mnemo.vectors.migrate.migrate_to_cosine")
    @patch("chromadb.PersistentClient")
    def test_migrate_cosine_delegates(self, mock_client_cls, mock_migrate) -> None:
        """migrate-cosine delegates to migrate_to_cosine function."""
        mock_migrate.return_value = {"migrated": 10, "verified": True}
        mock_client_cls.return_value = MagicMock()

        result = runner.invoke(app, ["migrate-cosine"])

        assert result.exit_code == 0
        mock_migrate.assert_called_once()
        assert "10" in result.stdout

    @patch("mnemo.vectors.migrate.migrate_to_cosine")
    @patch("chromadb.PersistentClient")
    def test_migrate_cosine_json_output(self, mock_client_cls, mock_migrate) -> None:
        """migrate-cosine --json outputs JSON result."""
        mock_migrate.return_value = {"migrated": 5, "verified": True}
        mock_client_cls.return_value = MagicMock()

        result = runner.invoke(app, ["migrate-cosine", "--json"])

        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert data["migrated"] == 5

    @patch("mnemo.vectors.migrate.migrate_to_cosine")
    @patch("chromadb.PersistentClient")
    def test_migrate_cosine_already_cosine(self, mock_client_cls, mock_migrate) -> None:
        """migrate-cosine reports when already using cosine."""
        mock_migrate.return_value = {"migrated": 0, "already_cosine": True}
        mock_client_cls.return_value = MagicMock()

        result = runner.invoke(app, ["migrate-cosine"])

        assert result.exit_code == 0
        assert "already" in result.stdout.lower()

    def test_main_help_includes_migrate_cosine(self) -> None:
        """Main help shows migrate-cosine command."""
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "migrate-cosine" in result.stdout


class TestReindex:
    """Tests for the reindex command."""

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_book_flag_passes_ids(self, mock_init, mock_conn, mock_list, mock_reindex):
        """--book names the books to reindex."""
        mock_list.return_value = [MagicMock()]
        mock_reindex.return_value = ReindexReport(
            (ReindexRow("abc123", "Test Book", "success", 50),)
        )
        result = runner.invoke(app, ["reindex", "--book", "abc123", "-b", "def456"])
        assert mock_reindex.call_args.kwargs["book_ids"] == ["abc123", "def456"]
        assert "Reindexing 2 book(s)" in _plain(result.stdout)

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_book_flag_dedupes(self, mock_init, mock_conn, mock_list, mock_reindex):
        """A repeated id is reindexed once."""
        mock_list.return_value = [MagicMock()]
        mock_reindex.return_value = ReindexReport(
            (ReindexRow("abc123", "Test Book", "success", 50),)
        )
        runner.invoke(app, ["reindex", "-b", "abc123", "-b", "abc123"])
        assert mock_reindex.call_args.kwargs["book_ids"] == ["abc123"]

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_without_book_passes_none(self, mock_init, mock_conn, mock_list, mock_reindex):
        """Without --book the whole library is reindexed."""
        mock_list.return_value = [MagicMock()]
        mock_reindex.return_value = ReindexReport(
            (ReindexRow("abc123", "Test Book", "success", 50),)
        )
        runner.invoke(app, ["reindex"])
        assert mock_reindex.call_args.kwargs["book_ids"] is None

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_book_on_empty_library_errors(
        self, mock_init, mock_conn, mock_list, mock_reindex
    ):
        """A typo'd id on an empty library is an error, not "no books"."""
        mock_list.return_value = []
        mock_reindex.side_effect = ValueError("Unknown book id(s): zzz999")
        result = runner.invoke(app, ["reindex", "-b", "zzz999"])
        assert result.exit_code == 1
        assert "Unknown book id(s): zzz999" in _plain(result.stdout)
        assert "No books were changed" in _plain(result.stdout)

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_unknown_book_json(self, mock_init, mock_conn, mock_list, mock_reindex):
        """--json reports an unknown id as an error object."""
        mock_list.return_value = [MagicMock()]
        mock_reindex.side_effect = ValueError("Unknown book id(s): zzz999")
        result = runner.invoke(app, ["reindex", "-b", "zzz999", "--json"])
        assert result.exit_code == 1
        assert json.loads(result.stdout) == {"error": "Unknown book id(s): zzz999"}

    def test_reindex_help(self) -> None:
        """Reindex command help shows description."""
        result = runner.invoke(app, ["reindex", "--help"])
        assert result.exit_code == 0
        assert "re-index" in result.stdout.lower() or "reindex" in result.stdout.lower()

    def test_main_help_includes_reindex(self) -> None:
        """Main help shows reindex command."""
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "reindex" in result.stdout

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_no_books(self, mock_init, mock_conn, mock_list, mock_reindex) -> None:
        """Reindex with no books reports empty library."""
        mock_list.return_value = []
        result = runner.invoke(app, ["reindex"])
        assert result.exit_code == 0
        assert "no books" in result.stdout.lower()
        mock_reindex.assert_not_called()

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_no_books_json(self, mock_init, mock_conn, mock_list, mock_reindex) -> None:
        """Reindex --json with no books returns empty results."""
        mock_list.return_value = []
        result = runner.invoke(app, ["reindex", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert data["results"] == []
        assert data["success"] == 0

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_success(self, mock_init, mock_conn, mock_list, mock_reindex) -> None:
        """Reindex reports success count."""
        mock_book = MagicMock()
        mock_list.return_value = [mock_book]
        mock_reindex.return_value = ReindexReport(
            (ReindexRow("abc123", "Test Book", "success", 50),)
        )
        result = runner.invoke(app, ["reindex"])
        assert result.exit_code == 0
        assert "1 succeeded" in _plain(result.stdout)

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_json_output(self, mock_init, mock_conn, mock_list, mock_reindex) -> None:
        """Reindex --json returns structured results."""
        mock_book = MagicMock()
        mock_list.return_value = [mock_book]
        mock_reindex.return_value = ReindexReport(
            (
                ReindexRow("abc123", "Test", "success", 50),
                ReindexRow("def456", "Missing", "skipped", 0, "EPUB file not found"),
            )
        )
        result = runner.invoke(app, ["reindex", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert data["success"] == 1
        assert data["skipped"] == 1
        assert data["failed"] == 0
        assert len(data["results"]) == 2

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_json_shape_is_pinned(self, mock_init, mock_conn, mock_list, mock_reindex):
        """Scripts parse this JSON, so every key and value is pinned."""
        mock_list.return_value = [MagicMock()]
        mock_reindex.return_value = ReindexReport(
            (
                ReindexRow("aaa111", "A", "success", 5, figures=2, stale_summaries=1),
                ReindexRow("bbb222", "B", "partial", 4, "rate limited"),
                ReindexRow("ccc333", "C", "merged", 0, "same file as aaa111"),
                ReindexRow("ddd444", "D", "skipped", 0, "EPUB file not found"),
                ReindexRow("eee555", "E", "failed", 0, "parse error"),
            )
        )
        result = runner.invoke(app, ["reindex", "--json"])
        assert json.loads(result.stdout) == {
            "results": [
                {
                    "book_id": "aaa111",
                    "title": "A",
                    "status": "success",
                    "chunks": 5,
                    "figures": 2,
                    "stale_summaries": 1,
                    "error": None,
                },
                {
                    "book_id": "bbb222",
                    "title": "B",
                    "status": "partial",
                    "chunks": 4,
                    "figures": 0,
                    "stale_summaries": 0,
                    "error": "rate limited",
                },
                {
                    "book_id": "ccc333",
                    "title": "C",
                    "status": "merged",
                    "chunks": 0,
                    "figures": 0,
                    "stale_summaries": 0,
                    "error": "same file as aaa111",
                },
                {
                    "book_id": "ddd444",
                    "title": "D",
                    "status": "skipped",
                    "chunks": 0,
                    "figures": 0,
                    "stale_summaries": 0,
                    "error": "EPUB file not found",
                },
                {
                    "book_id": "eee555",
                    "title": "E",
                    "status": "failed",
                    "chunks": 0,
                    "figures": 0,
                    "stale_summaries": 0,
                    "error": "parse error",
                },
            ],
            "success": 1,
            "partial": 1,
            "merged": 1,
            "skipped": 1,
            "failed": 1,
        }

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_verbose_lines_are_pinned(self, mock_init, mock_conn, mock_list, mock_reindex):
        mock_list.return_value = [MagicMock()]
        mock_reindex.return_value = ReindexReport(
            (
                ReindexRow("aaa111", "A", "success", 5),
                ReindexRow("bbb222", "B", "partial", 4, "rate limited"),
                ReindexRow("eee555", "E", "failed", 0, "parse error"),
            )
        )
        result = runner.invoke(app, ["reindex", "--verbose"])
        out = _plain(result.stdout)
        assert out == (
            "Reindexing 1 book(s)... OK A (aaa111) - 5 chunks "
            "PARTIAL B (bbb222) - 4 chunks, no embeddings: rate limited "
            "FAIL E (eee555) - parse error "
            "1 succeeded, 1 without embeddings, 0 skipped, 1 failed"
        )
        assert result.exit_code == 1

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_reports_figures_and_stale_summaries(
        self, mock_init, mock_conn, mock_list, mock_reindex
    ):
        mock_list.return_value = [MagicMock()]
        mock_reindex.return_value = ReindexReport(
            (ReindexRow("aaa111", "A", "success", 5, figures=2, stale_summaries=1),)
        )
        verbose = _plain(runner.invoke(app, ["reindex", "--verbose"]).stdout)
        assert "OK A (aaa111) - 5 chunks, 2 figures " in verbose
        assert "A (aaa111): 1 summary no longer matches the text" in verbose
        quiet = _plain(runner.invoke(app, ["reindex"]).stdout)
        assert "A (aaa111): 1 summary no longer matches the text" in quiet

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_merged_exits_zero(self, mock_init, mock_conn, mock_list, mock_reindex) -> None:
        mock_list.return_value = [MagicMock(), MagicMock()]
        mock_reindex.return_value = ReindexReport(
            (
                ReindexRow("aaa111", "Old", "merged", 0, "same file as bbb222"),
                ReindexRow("bbb222", "New", "success", 3),
            )
        )
        result = runner.invoke(app, ["reindex", "--verbose"])
        assert result.exit_code == 0
        assert "1 merged" in result.stdout
        assert "same file as bbb222" in result.stdout

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_verbose(self, mock_init, mock_conn, mock_list, mock_reindex) -> None:
        """Reindex --verbose shows per-book details."""
        mock_book = MagicMock()
        mock_list.return_value = [mock_book]
        mock_reindex.return_value = ReindexReport(
            (
                ReindexRow("abc123", "Good Book", "success", 50),
                ReindexRow("def456", "Gone Book", "skipped", 0, "EPUB file not found"),
            )
        )
        result = runner.invoke(app, ["reindex", "--verbose"])
        assert result.exit_code == 0
        assert "Good Book" in result.stdout
        assert "Gone Book" in result.stdout

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_verbose_escapes_titles_and_errors(
        self, mock_init, mock_conn, mock_list, mock_reindex
    ) -> None:
        """Per-book verbose lines carry titles and provider errors verbatim."""
        mock_list.return_value = [MagicMock()]
        mock_reindex.return_value = ReindexReport(
            (ReindexRow("abc123", "Python [bold] Tricks", "partial", 50, "provider said [/b] no"),)
        )
        # partial exits 1 by design; the point here is the output, not the code.
        result = runner.invoke(app, ["reindex", "--verbose"])
        out = _plain(result.stdout)
        assert "[bold]" in out
        assert "[/b]" in out

    @patch("mnemo.services.book_service.reindex")
    @patch("mnemo.storage.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_failure_exits_nonzero(
        self, mock_init, mock_conn, mock_list, mock_reindex
    ) -> None:
        """Reindex exits with code 1 when any book fails."""
        mock_book = MagicMock()
        mock_list.return_value = [mock_book]
        mock_reindex.return_value = ReindexReport(
            (ReindexRow("abc123", "Bad Book", "failed", 0, "parse error"),)
        )
        result = runner.invoke(app, ["reindex"])
        assert result.exit_code == 1


class TestSearch:
    """Tests for the search command."""

    def test_search_runs(self) -> None:
        """Search command runs successfully (may return no results)."""
        result = runner.invoke(app, ["search", "test query"])
        assert result.exit_code == 0

    def test_search_json_valid(self) -> None:
        """Search with --json returns valid JSON array."""
        result = runner.invoke(app, ["search", "test query", "--json"])
        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert isinstance(data, list)

    def test_search_with_limit(self) -> None:
        """Search with --limit option works."""
        result = runner.invoke(app, ["search", "test", "--limit", "3"])
        assert result.exit_code == 0

    def test_search_with_book_filter(self) -> None:
        """Search with --book filter option works."""
        result = runner.invoke(app, ["search", "test", "--book", "abc123"])
        assert result.exit_code == 0


class TestBackupCLI:
    """Tests for the backup CLI command."""

    def test_backup_help(self) -> None:
        """backup --help shows help text."""
        result = runner.invoke(app, ["backup", "--help"])
        assert result.exit_code == 0
        assert "backup" in result.stdout.lower()


class TestRestoreCLI:
    """Tests for the restore CLI command."""

    def test_restore_help(self) -> None:
        """restore --help shows help text."""
        result = runner.invoke(app, ["restore", "--help"])
        assert result.exit_code == 0
        assert "restore" in result.stdout.lower()


class TestBookServiceSurface:
    """book_service exposes the intake seam and nothing that leaks its rules."""

    def test_intake_surface(self):
        from mnemo.services import book_service

        public = [n for n in dir(book_service) if not n.startswith("_")]
        assert "intake" in public
        assert "IntakeOutcome" in public
        # A pre-flight helper would put the duplicate rule back in the caller,
        # which is what intake() exists to prevent.
        assert "find_duplicate" not in public
        assert "validate_book_path" not in public


class TestSkipExisting:
    """--skip-existing keeps an unattended batch from stalling.

    Without it, a duplicate in the middle of `mnemo add *.epub` hits a
    blocking y/N prompt on a TTY and the run waits forever.
    """

    def test_skips_without_prompting(self, tmp_path) -> None:
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")
        skipped = _outcome("already_indexed", book=_book(title="Already Here"), chunks=0)

        with _intake(skipped) as mock_intake:
            result = runner.invoke(app, ["add", "--skip-existing", str(epub)])

        assert result.exit_code == 0
        assert "Skipped" in _plain(result.stdout)
        # The whole point: one skip-only intake, no replace retry.
        assert [c.kwargs["on_duplicate"] for c in mock_intake.call_args_list] == ["skip"]

    @patch("mnemo.cli.typer.confirm")
    def test_skips_without_prompting_on_a_tty(self, mock_confirm, tmp_path, monkeypatch) -> None:
        """The prompt only exists on a TTY, which is the case CliRunner never hits.

        Without forcing is_terminal, both other tests exercise the non-TTY
        error branch and would pass even if skipping never suppressed the
        blocking confirm.
        """
        monkeypatch.setattr(type(cli_console), "is_terminal", property(lambda self: True))
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")
        skipped = _outcome("already_indexed", book=_book(title="Already Here"), chunks=0)

        with _intake(skipped) as mock_intake:
            result = runner.invoke(app, ["add", "--skip-existing", str(epub)])

        assert result.exit_code == 0
        mock_confirm.assert_not_called()
        assert mock_intake.call_count == 1

    def test_force_with_skip_existing_is_rejected(self, tmp_path) -> None:
        """Contradictory flags must not silently re-embed the whole library."""
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")

        result = runner.invoke(app, ["add", "--force", "--skip-existing", str(epub)])

        assert result.exit_code == 1
        assert "mutually exclusive" in _plain(result.stdout)

    def test_skip_existing_still_adds_new_books(self, tmp_path) -> None:
        epub = tmp_path / "fresh.epub"
        epub.write_bytes(b"fake content")

        with _intake(_outcome(book=_book(id="def456", title="New"), chunks=12)):
            result = runner.invoke(app, ["add", "--skip-existing", str(epub)])

        assert result.exit_code == 0
        assert "Added" in _plain(result.stdout)


class TestDuplicateReporting:
    """Both kinds of duplicate must report identically in --json."""

    @pytest.mark.parametrize(
        ("reason", "message"),
        [
            ("duplicate", "Book already indexed (id: abc123)."),
            (
                "duplicate_content",
                "Book already indexed (id: abc123) with the same content "
                "but different file metadata.",
            ),
        ],
    )
    def test_json_duplicate_carries_existing_id(self, reason, message, tmp_path) -> None:
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")
        rejected = _outcome("rejected", chunks=0, embedded=False, reason=reason, message=message)

        with _intake(rejected):
            result = runner.invoke(app, ["add", str(epub), "--json"])

        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        assert payload["existing_id"] == "abc123"
        # One piece of advice, not two: intake's message must not already carry it.
        assert payload["error"].count("force") == 1


class TestRichMarkupEscaping:
    """User data must survive Rich's markup parser intact.

    Retail ebook filenames routinely contain square brackets, which Rich reads
    as style tags: "Book [retail].epub" printed as "Book .epub", so the
    `mnemo add --force <path>` hint it suggests was not a runnable command.
    """

    def test_bracketed_path_and_title_survive(self, tmp_path) -> None:
        epub = tmp_path / "Some Book [retail].epub"
        epub.write_bytes(b"fake content")
        partial = _outcome(
            book=_book(title="Clean Code [bold] Cookbook"),
            chunks=8,
            embedded=False,
            notes=(Note("embeddings_skipped", "nope"),),
        )

        with _intake(partial):
            result = runner.invoke(app, ["add", str(epub)])

        out = _plain(result.stdout)
        assert "[retail]" in out
        assert "[bold]" in out

    def test_missing_file_error_keeps_path(self, tmp_path) -> None:
        """The validation error embeds the path, so it needs escaping too."""
        missing = tmp_path / "Some Book [retail].epub"

        result = runner.invoke(app, ["add", str(missing)])

        assert result.exit_code == 1
        assert "[retail]" in _plain(result.stdout)

    def test_unclosed_tag_in_title_does_not_crash(self) -> None:
        """A stray closing tag raises MarkupError unescaped, killing the command."""
        from mnemo.models import Book

        with (
            patch("mnemo.storage.init_db"),
            patch("mnemo.storage.get_connection"),
            patch("mnemo.storage.repository.BookRepository.list_all") as mock_list,
        ):
            mock_list.return_value = [
                Book(
                    id="abc123",
                    title="C++ [/b] Guide",
                    authors=["A"],
                    file_hash="a" * 64,
                    structure_source="toc",
                )
            ]
            result = runner.invoke(app, ["list"])

        assert result.exit_code == 0
        assert "[/b]" in _plain(result.stdout)

    @patch("mnemo.storage.repository.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_list_table_cells_keep_markup(self, mock_init, mock_conn, mock_list) -> None:
        """Rich parses markup inside table cells too, not just console.print."""
        from mnemo.models import Book

        mock_list.return_value = [
            Book(
                id="abc123",
                title="Python [bold] Tricks",
                authors=["[red] Author"],
                file_hash="a" * 64,
                structure_source="toc",
            )
        ]

        result = runner.invoke(app, ["list"])

        out = _plain(result.stdout)
        assert "[bold]" in out
        assert "[red]" in out


class TestAddPartialEmbedding:
    """`mnemo add` reports a stored-but-unembedded book as partial success.

    Regression test for #6: an embedding failure used to print an error and
    exit 1 while leaving a durable book behind — and the retry then reported
    it as a duplicate.
    """

    def test_add_exits_zero_and_warns_when_embedding_fails(self, tmp_path) -> None:
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")
        partial = _outcome(
            chunks=8,
            embedded=False,
            notes=(Note("embeddings_skipped", "MNEMO_EMBED_BASE_URL must be set"),),
        )

        with _intake(partial):
            result = runner.invoke(app, ["add", str(epub)])

        assert result.exit_code == 0
        # Rich wraps at terminal width and injects style escapes, so compare
        # against the flattened text (see _plain).
        out = _plain(result.stdout)
        assert "Added" in out
        assert "Embeddings skipped" in out
        # The advice must point at the single-book path, not the whole-library
        # rebuild: mnemo reindex deletes every book's vectors before re-embedding.
        assert "mnemo add --force" in out
        assert "mnemo reindex" not in out

    def test_nothing_to_embed_gives_no_retry_advice(self, tmp_path) -> None:
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")
        boilerplate = _outcome(
            embedded=False, notes=(Note("nothing_to_embed", "Only front and back matter"),)
        )

        with _intake(boilerplate):
            result = runner.invoke(app, ["add", str(epub)])

        out = _plain(result.stdout)
        assert "Only front and back matter" in out
        assert "mnemo add --force" not in out

    def test_add_json_marks_book_unembedded(self, tmp_path) -> None:
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")
        partial = _outcome(
            chunks=8,
            embedded=False,
            notes=(Note("embeddings_skipped", "no credentials"),),
        )

        with _intake(partial):
            result = runner.invoke(app, ["add", str(epub), "--json"])

        assert result.exit_code == 0
        payload = json.loads(result.stdout)
        assert payload[0]["embedded"] is False
        assert payload[0]["chunks"] == 8
        assert payload[0]["status"] == "added"
        notes = payload[0]["notes"]
        assert [n["kind"] for n in notes] == ["embeddings_skipped"]
        assert "no credentials" in notes[0]["message"]

    def test_add_json_marks_book_embedded_on_success(self, tmp_path) -> None:
        epub = tmp_path / "book.epub"
        epub.write_bytes(b"fake content")

        with _intake(_outcome(chunks=8)):
            result = runner.invoke(app, ["add", str(epub), "--json"])

        assert result.exit_code == 0
        payload = json.loads(result.stdout)[0]
        assert payload["embedded"] is True
        assert payload["skipped"] is False
        assert payload["notes"] == []


class TestListCheckEmbeddings:
    """`mnemo list --check-embeddings` reports each book's vector count."""

    @staticmethod
    def _books():
        from mnemo.models import Book

        return [
            Book(id="abc123", title="Has", authors=[], file_hash="a" * 64, structure_source="toc"),
            Book(
                id="def456", title="Lacks", authors=[], file_hash="b" * 64, structure_source="toc"
            ),
        ]

    @patch("mnemo.cli._vector_counts")
    @patch("mnemo.storage.repository.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_list_flags_books_without_embeddings(
        self, mock_init, mock_conn, mock_list_all, mock_counts
    ) -> None:
        mock_list_all.return_value = self._books()
        mock_counts.return_value = {"abc123": 12, "def456": 0}

        result = runner.invoke(app, ["list", "--check-embeddings", "--json"])

        assert result.exit_code == 0
        payload = {b["id"]: (b["vectors"], b["embedded"]) for b in json.loads(result.stdout)}
        assert payload == {"abc123": (12, True), "def456": (0, False)}

    @patch("mnemo.cli._vector_counts")
    @patch("mnemo.storage.repository.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_list_reports_the_count_not_a_yes(
        self, mock_init, mock_conn, mock_list_all, mock_counts
    ) -> None:
        """A partly-embedded book must not be reported as simply embedded.

        embed_book writes in batches, so a run that dies partway leaves some
        vectors behind; a bare "yes" would hide exactly the book the flag
        exists to surface.
        """
        mock_list_all.return_value = self._books()
        mock_counts.return_value = {"abc123": 3, "def456": 0}

        result = runner.invoke(app, ["list", "--check-embeddings"])

        assert result.exit_code == 0
        assert "3" in result.stdout
        assert "none" in result.stdout
        # Rich injects style escapes between the count and the words and wraps
        # at terminal width, so assert on the wording only.
        assert "have no embeddings" in _plain(result.stdout)

    @patch("mnemo.cli._vector_counts")
    @patch("mnemo.storage.repository.BookRepository.list_all", return_value=[])
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_list_without_flag_never_touches_chromadb(
        self, mock_init, mock_conn, mock_list_all, mock_counts
    ) -> None:
        result = runner.invoke(app, ["list", "--json"])

        assert result.exit_code == 0
        mock_counts.assert_not_called()


class TestReindexCredentialPreflight:
    """`mnemo reindex` refuses to run without credentials rather than wiping vectors.

    store_book deletes a book's existing vectors before re-embedding, so
    reindexing with no credentials would strip the library one book at a time.
    """

    @patch("mnemo.storage.repository.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_aborts_without_credentials(
        self, mock_init, mock_conn, mock_list_all, monkeypatch
    ) -> None:
        from mnemo.models import Book

        monkeypatch.delenv("MNEMO_EMBED_BASE_URL", raising=False)
        monkeypatch.delenv("MNEMO_EMBED_API_KEY", raising=False)
        mock_list_all.return_value = [
            Book(id="abc123", title="A", authors=[], file_hash="a" * 64, structure_source="toc")
        ]

        with patch("mnemo.services.book_service.store_book") as mock_store:
            result = runner.invoke(app, ["reindex"])

        assert result.exit_code == 1
        assert "MNEMO_EMBED_BASE_URL" in result.stdout
        assert "No books were changed" in _plain(result.stdout)
        # Nothing was re-ingested, so no vectors were deleted.
        mock_store.assert_not_called()


class TestReindexPartial:
    """A book re-indexed but not re-embedded is reported as partial, not failed."""

    @patch("mnemo.storage.repository.BookRepository.list_all")
    @patch("mnemo.storage.get_connection")
    @patch("mnemo.storage.init_db")
    def test_reindex_reports_partial_books(self, mock_init, mock_conn, mock_list_all) -> None:
        from mnemo.models import Book

        mock_list_all.return_value = [
            Book(id="abc123", title="A", authors=[], file_hash="a" * 64, structure_source="toc")
        ]
        results = ReindexReport((ReindexRow("abc123", "A", "partial", 8, "no credentials"),))

        with patch("mnemo.services.book_service.reindex", return_value=results):
            result = runner.invoke(app, ["reindex", "--verbose"])

        assert result.exit_code == 1, "a run that embedded nothing must not exit 0"
        assert "PARTIAL" in result.stdout
        assert "without embeddings" in _plain(result.stdout)


class TestSummaryCli:
    """Tests for `mnemo summary` and `mnemo reading`."""

    @pytest.fixture(autouse=True)
    def home_db(self, tmp_path, monkeypatch):
        from mnemo.models import Chunk
        from mnemo.storage import BookRepository, ChunkRepository, get_connection, init_db
        from mnemo.storage.summaries import SummaryRepository, new_position

        monkeypatch.setenv("HOME", str(tmp_path))
        init_db()
        conn = get_connection()
        BookRepository(conn).add(Book(id="abc123", title="Dune", file_hash="a" * 64))
        ChunkRepository(conn).add_many(
            [
                Chunk(
                    book_id="abc123",
                    content=f"c{i}",
                    token_count=5,
                    section_path=["Ch 1"],
                    sequence=i,
                )
                for i in range(4)
            ]
        )
        self.summary_repo = SummaryRepository(conn)
        self.new_position = new_position
        yield
        conn.close()

    def _save(self, content: str = "Paul [sic] flees.") -> None:
        from mnemo.storage.summaries import new_section_summary

        self.summary_repo.add_section_summary(
            new_section_summary(
                book_id="abc123",
                kind="nonfiction",
                section_path=("Ch 1",),
                label="Ch 1",
                start_sequence=0,
                end_sequence=3,
                content_fingerprint="fp",
                content=content,
            )
        )

    def test_summary_show_prints_recap(self) -> None:
        self._save()
        result = runner.invoke(app, ["summary", "show", "abc123", "--kind", "nonfiction"])
        assert result.exit_code == 0
        assert "Paul [sic] flees." in result.stdout

    def test_summary_export_writes_file(self, tmp_path) -> None:
        self._save()
        out = tmp_path / "recap.md"
        result = runner.invoke(
            app, ["summary", "export", "abc123", "--kind", "nonfiction", "-o", str(out)]
        )
        assert result.exit_code == 0
        assert "Paul [sic] flees." in out.read_text()

    def test_summary_export_epub(self, tmp_path) -> None:
        from mnemo.epub.parser import EPUBParser

        self._save()
        out = tmp_path / "recap.epub"
        result = runner.invoke(
            app, ["summary", "export", "abc123", "--kind", "nonfiction", "-o", str(out)]
        )
        assert result.exit_code == 0
        book, blocks = EPUBParser().parse(out)
        assert book.title == "Dune — nonfiction recap"
        assert any("Paul [sic] flees." in b.content for b in blocks)

    def test_summary_export_epub_without_summaries_exits_1(self, tmp_path) -> None:
        out = tmp_path / "recap.epub"
        result = runner.invoke(
            app, ["summary", "export", "abc123", "--kind", "nonfiction", "-o", str(out)]
        )
        assert result.exit_code == 1
        assert "No summaries" in result.stderr
        assert not out.exists()

    def test_summary_export_epub_missing_dir_exits_1(self, tmp_path) -> None:
        self._save()
        out = tmp_path / "missing" / "recap.epub"
        result = runner.invoke(
            app, ["summary", "export", "abc123", "--kind", "nonfiction", "-o", str(out)]
        )
        assert result.exit_code == 1
        assert "Wrote" not in result.output
        assert not out.exists()

    def test_summary_export_epub_uncertain_fiction_position_exits_1(self, tmp_path) -> None:
        self.summary_repo.add_position(
            self.new_position(
                book_id="abc123", kind="fiction", section_path=("Gone",), through_sequence=1
            )
        )
        out = tmp_path / "recap.epub"
        result = runner.invoke(
            app, ["summary", "export", "abc123", "--kind", "fiction", "-o", str(out)]
        )
        assert result.exit_code == 1
        assert not out.exists()

    def test_summary_export_stdout(self) -> None:
        self._save()
        result = runner.invoke(app, ["summary", "export", "abc123", "--kind", "nonfiction"])
        assert result.exit_code == 0
        assert "Paul [sic] flees." in result.stdout

    def test_summary_show_unknown_book_exits_1(self) -> None:
        result = runner.invoke(app, ["summary", "show", "nope00", "--kind", "nonfiction"])
        assert result.exit_code == 1
        assert "nope00" in result.output

    def test_summary_show_bad_depth_exits_1(self) -> None:
        result = runner.invoke(
            app, ["summary", "show", "abc123", "--kind", "nonfiction", "--depth", "0"]
        )
        assert result.exit_code == 1

    def test_summary_show_bad_kind_exits_1(self) -> None:
        result = runner.invoke(app, ["summary", "show", "abc123", "--kind", "poetry"])
        assert result.exit_code == 1
        assert "fiction" in result.output

    def test_summary_export_through(self, tmp_path) -> None:
        self._save()
        out = tmp_path / "recap.md"
        args = ["summary", "export", "abc123", "--kind", "nonfiction", "--through", "1"]
        result = runner.invoke(app, [*args, "-o", str(out)])
        assert result.exit_code == 0
        # Ch 1 runs to seq 3, so a recap through seq 1 leaves it out.
        assert "Paul [sic] flees." not in out.read_text()

    def test_summary_export_uncertain_fiction_position_exits_1(self, tmp_path) -> None:
        self.summary_repo.add_position(
            self.new_position(
                book_id="abc123", kind="fiction", section_path=("Gone",), through_sequence=1
            )
        )
        out = tmp_path / "recap.md"
        result = runner.invoke(
            app, ["summary", "export", "abc123", "--kind", "fiction", "-o", str(out)]
        )
        assert result.exit_code == 1
        assert "Position uncertain" in result.stderr
        assert result.stdout == ""
        assert not out.exists()

    def test_summary_show_error_goes_to_stderr(self) -> None:
        result = runner.invoke(app, ["summary", "show", "nope00", "--kind", "nonfiction"])
        assert result.exit_code == 1
        assert "nope00" in result.stderr and result.stdout == ""

    def test_reading_json_lists_positions(self) -> None:
        self.summary_repo.add_position(
            self.new_position(
                book_id="abc123", kind="fiction", section_path=("Ch 1",), through_sequence=1
            )
        )
        result = runner.invoke(app, ["reading", "--json"])
        assert result.exit_code == 0
        rows = json.loads(result.stdout)
        assert rows[0]["book_id"] == "abc123"
        assert rows[0]["kind"] == "fiction"
        assert rows[0]["label"] == "Ch 1"
        assert rows[0]["summarized_kinds"] == []

    def test_reading_table(self) -> None:
        self.summary_repo.add_position(
            self.new_position(
                book_id="abc123", kind="fiction", section_path=("Ch 1",), through_sequence=1
            )
        )
        result = runner.invoke(app, ["reading"])
        assert result.exit_code == 0
        assert "Dune" in result.stdout


class TestServe:
    def test_serve_defaults_to_stdio(self) -> None:
        with patch("mnemo.mcp.server.run") as run:
            result = runner.invoke(app, ["serve"])
        assert result.exit_code == 0
        run.assert_called_once_with()

    def test_serve_http_passes_settings(self, monkeypatch) -> None:
        from mnemo.mcp.http import HttpSettings

        monkeypatch.setenv("MNEMO_AUTH_TOKEN", "abc")
        with patch("mnemo.mcp.server.run") as run:
            result = runner.invoke(app, ["serve", "--http", "--port", "9000"])
        assert result.exit_code == 0, result.output
        run.assert_called_once_with(HttpSettings("127.0.0.1", 9000, "abc"))

    def test_serve_http_without_token_exits_2(self) -> None:
        with patch("mnemo.mcp.server.run") as run:
            result = runner.invoke(app, ["serve", "--http"])
        assert result.exit_code == 2
        assert "MNEMO_AUTH_TOKEN" in _plain(result.stderr)
        assert result.stdout == ""
        run.assert_not_called()

    def test_serve_http_bad_port_env_exits_2(self, monkeypatch) -> None:
        monkeypatch.setenv("MNEMO_AUTH_TOKEN", "abc")
        monkeypatch.setenv("MNEMO_HTTP_PORT", "abc")
        with patch("mnemo.mcp.server.run") as run:
            result = runner.invoke(app, ["serve", "--http"])
        assert result.exit_code == 2
        assert "MNEMO_HTTP_PORT" in _plain(result.stderr)
        assert result.stdout == ""
        run.assert_not_called()

    @pytest.mark.parametrize("args", [["--port", "9000"], ["--host", "0.0.0.0"]])
    def test_http_flags_without_http_exit_2(self, args) -> None:
        with patch("mnemo.mcp.server.run") as run:
            result = runner.invoke(app, ["serve", *args])
        assert result.exit_code == 2
        assert "--http" in _plain(result.stderr)
        assert result.stdout == ""
        run.assert_not_called()

    def test_serve_help_lists_http(self) -> None:
        result = runner.invoke(app, ["serve", "--help"])
        assert "--http" in _plain(result.stdout)
