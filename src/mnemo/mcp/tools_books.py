"""Book management domain MCP tools for mnemo.

Registers: add_book, remove_book, reindex_all_books
"""

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from fastmcp import Context
from fastmcp.dependencies import CurrentContext
from mcp.types import ToolAnnotations

from mnemo.mcp._deps import (
    make_book_repo,
    make_chunk_repo,
    make_search_service,
    make_summary_repo,
)
from mnemo.mcp.server import mcp
from mnemo.search import SearchService
from mnemo.storage import (
    BookRepository,
    ChunkRepository,
    SchemaTooNewError,
    SummaryRepository,
    get_connection,
    init_db,
)

if TYPE_CHECKING:
    from mnemo.services.book_service import IntakeOutcome

logger = logging.getLogger(__name__)

# Implementation functions (testable directly via DI)


def _add_book_impl(
    file_path: str,
    force: bool = False,
    chunk_min_tokens: int | None = None,
    chunk_max_tokens: int | None = None,
    collection: str | None = None,
    skip_existing: bool = False,
    force_metadata: bool = False,
) -> str:
    """Add book implementation - see add_book for docs.

    Every decision here (validation, duplicate handling, partial success,
    cleanup) belongs to intake(); this function only renders the outcome as
    markdown. intake opens its own DB connection, which keeps this safe to run
    under asyncio.to_thread.
    """
    logger.info(f"add_book: file_path={file_path!r}, force={force}, collection={collection!r}")

    from mnemo.chunking.chunker import ChunkerConfig
    from mnemo.services.book_service import DuplicatePolicy, intake

    validation_error = ChunkerConfig.validate_params(chunk_min_tokens, chunk_max_tokens)
    if validation_error:
        return f"Error: {validation_error}"

    if force and skip_existing:
        return "Error: force and skip_existing are mutually exclusive."

    chunker_config = None
    if chunk_min_tokens is not None or chunk_max_tokens is not None:
        defaults = ChunkerConfig()
        chunker_config = ChunkerConfig(
            min_tokens=defaults.min_tokens if chunk_min_tokens is None else chunk_min_tokens,
            max_tokens=defaults.max_tokens if chunk_max_tokens is None else chunk_max_tokens,
        )

    policy: DuplicatePolicy = "replace" if force else "skip" if skip_existing else "reject"
    try:
        outcome = intake(
            Path(file_path),
            on_duplicate=policy,
            collection=collection,
            chunker_config=chunker_config,
            force_metadata=force_metadata,
        )
    except SchemaTooNewError as e:
        return f"Error: {e}"

    if outcome.status in ("added", "replaced"):
        make_search_service().invalidate_cache()

    return _render_intake(outcome)


def _render_intake(outcome: "IntakeOutcome") -> str:
    """Turn an IntakeOutcome into the markdown the MCP client sees."""
    book = outcome.book

    if outcome.status == "rejected":
        if outcome.reason in ("duplicate", "duplicate_content") and book is not None:
            authors = ", ".join(book.authors) if book.authors else "Unknown"
            what = (
                "Book with the same content but different file metadata already exists"
                if outcome.reason == "duplicate_content"
                else "Book already exists"
            )
            return (
                f'Error: {what} - "{book.title}" '
                f"by {authors} (ID: `{book.id}`). "
                f"Use force=true to re-index."
            )
        return f"Error: {outcome.message}"

    assert book is not None, "a non-rejected outcome always carries its book"

    if outcome.status == "already_indexed":
        return f'Skipped (already indexed): "{book.title}" (ID: `{book.id}`)'

    authors = ", ".join(book.authors) if book.authors else "Unknown"
    lines = [f"Added: {book.title} by {authors} (ID: `{book.id}`) - {outcome.chunks} chunks"]
    for note in outcome.notes:
        if note.kind == "embeddings_skipped":
            lines.append(
                f"Note: embeddings were skipped ({note.message}). "
                f"Keyword search works; run reindex_all_books to add semantic search."
            )
        elif note.kind == "suspect_isbn":
            lines.append(f"Note: {note.message}. Use enrich_book to look up the correct ISBN.")
        elif note.kind == "suspect_metadata":
            lines.append(f"Note: {note.message}. Use update_book_metadata to correct it.")
        else:
            lines.append(f"Note: {note.message}")
    return "\n".join(lines)


def _remove_book_impl(
    book_id: str,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
    search_service: SearchService | None = None,
    summary_repo: SummaryRepository | None = None,
) -> str:
    """Remove book implementation - see remove_book for docs."""
    logger.info(f"remove_book: book_id={book_id}")

    if not book_id or len(book_id) != 6:
        return "Error: book_id must be a 6-character identifier"

    assert book_repo is not None, "book_repo is required"
    assert chunk_repo is not None, "chunk_repo is required"

    try:
        # Fetch book info BEFORE deletion (for the response message)
        book = book_repo.get(book_id)

        if not book:
            return f"Error: Book not found: {book_id}"

        # Get chunk count before deletion
        chunk_count = chunk_repo.count_by_book(book_id)
        summary_count = summary_repo.count_book_summaries(book_id) if summary_repo else 0

        # Perform deletion via existing pipeline
        from mnemo.ingest import remove_book as pipeline_remove

        pipeline_remove(book_id)

        # Invalidate search cache
        if search_service is not None:
            search_service.invalidate_cache()

        # Return success message with deleted book info
        authors_str = ", ".join(book.authors) if book.authors else "Unknown"
        summaries = f", {summary_count} saved summaries deleted" if summary_count else ""
        return (
            f"Removed: {book.title} by {authors_str} "
            f"(ID: `{book.id}`) - {chunk_count} chunks deleted{summaries}"
        )

    except Exception as e:
        logger.exception("remove_book failed")
        return f"Error: {e}"


def _reindex_all_books_impl(search_service: SearchService | None = None) -> str:
    """Reindex implementation - see reindex_all_books for docs."""
    logger.info("reindex_all_books called")

    try:
        from mnemo.services.book_service import reindex

        report = reindex(embed=True)

        if not report.rows:
            return "No books in library to reindex."

        # Invalidate search cache
        if search_service is not None:
            search_service.invalidate_cache()

        headline = ", ".join(text for _, text in report.summary())
        outcome = "complete" if report.ok else "incomplete"
        lines = [f"Reindex {outcome}: {headline}\n"]
        labels = {"merged": "merged", "skipped": "skipped", "failed": "FAILED"}
        for r in report.rows:
            entry = f"- **{r.title}** (`{r.book_id}`): "
            if r.status == "success":
                entry += f"{r.chunks} chunks"
            elif r.status == "partial":
                entry += f"{r.chunks} chunks, no embeddings — {r.message}"
            else:
                entry += f"{labels[r.status]} — {r.message}"
            if r.figures:
                entry += f"; {r.figures} figures"
            if r.stale_summaries:
                noun = "summary" if r.stale_summaries == 1 else "summaries"
                entry += f"; {r.stale_summaries} {noun} now stale"
            lines.append(entry)

        return "\n".join(lines)

    except Exception as e:
        logger.exception("reindex_all_books failed")
        return f"Error: {e}"


def _discard_timed_out_book(file_hash: str) -> None:
    """Best-effort removal of a book left behind by a timed-out ingest."""
    try:
        init_db()
        conn = get_connection()
        try:
            partial = BookRepository(conn).get_by_hash(file_hash)
        finally:
            conn.close()
        if partial:
            from mnemo.ingest import remove_book as pipeline_remove

            pipeline_remove(partial.id)
    except Exception:
        logger.exception("Cleanup after a timed-out add_book did not complete")


# MCP tool registrations (delegate to implementations)


@mcp.tool(
    annotations=ToolAnnotations(
        open_world_hint=False,
    )
)
async def add_book(
    file_path: str,
    force: bool = False,
    chunk_min_tokens: int | None = None,
    chunk_max_tokens: int | None = None,
    collection: str | None = None,
    skip_existing: bool = False,
    force_metadata: bool = False,
    ctx: Context = CurrentContext(),  # noqa: B008
) -> str:
    """Add a book to your library.

    Parses the book, chunks the content, generates embeddings, and makes it
    searchable. Supports EPUB and PDF formats. May take 1-5 minutes for
    large books due to embedding generation. Detects duplicates by file hash
    and by parsed content, so a copy with edited metadata is recognised;
    use force=true to re-index.

    Returns book details (ID, title, authors, chunk count) on success, or an error
    message starting with "Error:".

    Args:
        file_path: Absolute path to the book file (.epub, .pdf) on the
            machine running the mnemo server, not the client's machine
        force: If true, re-indexes even if the book already exists
        chunk_min_tokens: Minimum tokens per chunk (default 400, min 100)
        chunk_max_tokens: Maximum tokens per chunk (default 800, max 2000);
            must exceed chunk_min_tokens, defaulted or not
        collection: Optional collection name to group this book with related
            ones (e.g., "ERCOT Nodal Protocols"). With force=True it replaces
            the existing book's collection; when omitted, that one is kept. A
            rejected or skipped duplicate is unchanged. Use
            update_book_metadata to retag an existing book.
        skip_existing: If true, an already-indexed book is reported as skipped
            instead of an error. For unattended batches. Cannot be combined
            with force.
        force_metadata: With force, take title/authors from the file instead
            of keeping the library's values
    """
    await ctx.report_progress(0, message=f"Adding book from {file_path}...")

    # Hash the file before the thread starts: a timeout leaves no return value
    # to clean up from, so the hash has to be captured up front. Validation
    # itself belongs to intake, which reports a bad path as a rejection.
    from mnemo.parsing import hash_file

    try:
        file_hash: str | None = hash_file(Path(file_path))
    except Exception:
        file_hash = None

    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(
                _add_book_impl,
                file_path,
                force,
                chunk_min_tokens,
                chunk_max_tokens,
                collection,
                skip_existing,
                force_metadata,
            ),
            timeout=300,  # 5 minutes
        )
    except TimeoutError:
        # With force=True the hash may resolve to the book that was already
        # there, or to its replacement carrying that book's id and edits. Without
        # force, intake rejects a duplicate before ingesting, so anything at this
        # hash is ours to remove.
        if file_hash is not None and not force:
            _discard_timed_out_book(file_hash)
        return (
            "Error: Book ingestion timed out after 5 minutes. "
            "The book may be too large or the embedding service may be slow. "
            "Please try again."
        )
    return result


@mcp.tool(
    annotations=ToolAnnotations(
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def remove_book(book_id: str) -> str:
    """Remove a book from your library.

    Permanently deletes the book, all its chunks, search vectors, and its saved
    summaries and reading positions. Summaries can't be rebuilt from the file, so
    warn the user before removing a book that has them (see list_reading).
    This action cannot be undone. The original EPUB file on disk is not affected.

    Returns confirmation with deleted book details, or an error message starting with
    "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
    """
    return _remove_book_impl(
        book_id,
        make_book_repo(),
        make_chunk_repo(),
        make_search_service(),
        make_summary_repo(),
    )


@mcp.tool(
    annotations=ToolAnnotations(
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
async def reindex_all_books(
    ctx: Context = CurrentContext(),  # noqa: B008
) -> str:
    """Re-index all books in the library.

    Re-parses every book, re-chunks content, and regenerates embeddings.
    Use this after upgrading mnemo to pick up improved chunking or embedding
    changes. Source files are read from the server's disk; books whose
    files are missing there are skipped, and so are DOCX books, which mnemo can
    no longer read. Skipped books stay in the library unchanged.
    This is a long-running operation (may take several minutes).

    Returns a summary of results per book (success/skipped/failed counts and details),
    headed "Reindex incomplete" if any book failed or lost its embeddings,
    or an error message starting with "Error:".
    """
    await ctx.report_progress(0, message="Reindexing all books...")

    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(
                _reindex_all_books_impl,
                make_search_service(),
            ),
            timeout=900,  # 15 minutes
        )
    except TimeoutError:
        return (
            "Error: Reindex timed out after 15 minutes. "
            "Some books may have been partially reindexed."
        )
    return result
