"""Metadata domain MCP tools for mnemo.

Registers: list_available_books, get_book_info, update_book_metadata, enrich_book
"""

import asyncio
import logging
import re
from pathlib import Path

from fastmcp import Context
from fastmcp.dependencies import CurrentContext
from mcp.types import ToolAnnotations

from mnemo.epub.enrich import EnrichmentResult, same_text, validate_isbn
from mnemo.mcp._deps import make_book_repo, make_chunk_repo, make_search_service
from mnemo.mcp.server import mcp
from mnemo.models import Book
from mnemo.search import SearchService
from mnemo.storage import (
    BookRepository,
    ChunkRepository,
    SchemaTooNewError,
    get_connection,
    init_db,
)

logger = logging.getLogger(__name__)

_YEAR = re.compile(r"\d{4}")


def _same_authors(a: list[str], b: list[str]) -> bool:
    return len(a) == len(b) and all(any(same_text(x, y) for y in b) for x in a)


# Implementation functions (testable directly via DI)


def _list_available_books_impl(book_repo: BookRepository | None = None) -> str:
    """List implementation - see list_available_books for docs."""
    logger.info("list_available_books called")

    assert book_repo is not None, "book_repo is required"

    try:
        books = book_repo.list_all()

        if not books:
            return "No books indexed yet. Use `mnemo add <path>` to add books."

        lines = [
            "| ID | Title | Authors | Collection | Description |",
            "|---|---|---|---|---|",
        ]
        for book in books:
            authors = ", ".join(book.authors) if book.authors else "Unknown"
            coll = book.collection or ""
            desc = ""
            if book.description:
                desc = (
                    book.description[:80] + "..."
                    if len(book.description) > 80
                    else book.description
                )
            lines.append(f"| `{book.id}` | {book.title} | {authors} | {coll} | {desc} |")

        return "\n".join(lines)

    except Exception as e:
        logger.exception("list_available_books failed")
        return f"Error: Failed to list books: {e}"


def _get_book_info_impl(
    book_id: str,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
) -> str:
    """Get book info implementation - see get_book_info for docs."""
    logger.info(f"get_book_info: book_id={book_id}")

    if not book_id or len(book_id) != 6:
        return "Error: book_id must be a 6-character identifier"

    assert book_repo is not None, "book_repo is required"
    assert chunk_repo is not None, "chunk_repo is required"

    try:
        book = book_repo.get(book_id)

        if not book:
            return f"Error: Book not found: {book_id}"

        chunk_count = chunk_repo.count_by_book(book_id)

        lines = [
            f"## {book.title}",
            "",
            f"**ID:** `{book.id}`",
            f"**Authors:** {', '.join(book.authors) if book.authors else 'Unknown'}",
            f"**ISBN:** {book.isbn or 'Not available'}",
        ]

        if book.publisher:
            lines.append(f"**Publisher:** {book.publisher}")
        if book.year:
            lines.append(f"**Year:** {book.year}")
        if book.collection:
            lines.append(f"**Collection:** {book.collection}")

        lines.extend(
            [
                f"**Chunks:** {chunk_count}",
                f"**Added:** {book.added_at.strftime('%Y-%m-%d %H:%M')}",
                f"**Structure:** {book.structure_source}",
                f"**File Path:** {book.file_path or 'Not available'}",
            ]
        )

        if book.default_language:
            lines.append(f"**Default language:** {book.default_language}")
        if book.description:
            lines.append(f"\n**Description:** {book.description}")

        return "\n".join(lines)

    except Exception as e:
        logger.exception("get_book_info failed")
        return f"Error: {e}"


def _update_book_metadata_impl(
    book_id: str,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
    search_service: SearchService | None = None,
    title: str | None = None,
    authors: list[str] | None = None,
    isbn: str | None = None,
    collection: str | None = None,
    publisher: str | None = None,
    year: str | None = None,
    description: str | None = None,
) -> str:
    """Update book metadata implementation - see update_book_metadata for docs."""
    logger.info(
        f"update_book_metadata: book_id={book_id}, title={title!r}, "
        f"authors={authors!r}, isbn={isbn!r}, collection={collection!r}, "
        f"publisher={publisher!r}, year={year!r}, description={description!r}"
    )

    # Validate book_id
    if not book_id or len(book_id) != 6:
        return "Error: book_id must be a 6-character identifier"

    # Validate at least one field (before normalization so isbn="" counts)
    fields = (title, authors, isbn, collection, publisher, year, description)
    if all(f is None for f in fields):
        return (
            "Error: At least one of title, authors, isbn, collection, publisher, "
            "year, or description must be provided"
        )

    # Validate title not empty
    if title is not None and not title.strip():
        return "Error: title cannot be empty"

    if publisher is not None:
        publisher = publisher.strip()
    if description is not None:
        description = description.strip()
    if year is not None:
        year = year.strip()
        if year and not _YEAR.fullmatch(year):
            return f"Error: Invalid year: {year!r}. Expected four digits, e.g. 2021."

    # Normalize empty isbn: treat "" as "clear ISBN" (store NULL in DB)
    if isbn is not None and isbn.strip() == "":
        isbn = ""  # Keep as empty string; repository will store as NULL
    elif isbn is not None:
        from mnemo.epub.metadata import normalize_isbn

        normalized = normalize_isbn(isbn)
        if normalized is None:
            return f"Error: Invalid ISBN format: {isbn!r}. Expected ISBN-10 or ISBN-13."
        isbn = normalized

    assert book_repo is not None, "book_repo is required"
    assert chunk_repo is not None, "chunk_repo is required"

    try:
        updated = book_repo.update(
            book_id=book_id,
            title=title,
            authors=authors,
            isbn=isbn,
            publisher=publisher,
            year=year,
            description=description,
            collection=collection,
        )

        if updated is None:
            return f"Error: Book not found: {book_id}"

        # Invalidate search cache so search_books reflects changes
        if search_service is not None:
            search_service.invalidate_cache()

        return _get_book_info_impl(book_id, book_repo, chunk_repo)

    except Exception as e:
        logger.exception("update_book_metadata failed")
        return f"Error: {e}"


_FRONT_MATTER_CHUNKS = 8  # copyright pages sit within the first few chunks
_MIN_DESCRIPTION_CHARS = 40  # catalogue stubs like "2nd edition" aren't descriptions


def plan_updates(book: Book, result: EnrichmentResult) -> dict[str, str]:
    """Fields enrich_book would write: only empty ones, plus an ISBN that fails its checksum."""
    plan: dict[str, str] = {}
    isbn_ok, _ = validate_isbn(book.isbn)
    if result.validated_isbn and result.validated_isbn != book.isbn and not isbn_ok:
        plan["isbn"] = result.validated_isbn
    if not result.metadata_trusted:
        return plan
    if result.publisher and result.publisher_confirmed and not book.publisher:
        plan["publisher"] = result.publisher
    if result.year and not book.year:
        plan["year"] = result.year
    if (
        result.description
        and len(result.description) >= _MIN_DESCRIPTION_CHARS
        and not book.description
    ):
        plan["description"] = result.description
    return plan


def _enrich_book_impl(book_id: str, apply: bool = False) -> str:
    """Enrich a book's metadata via external lookup.

    Args:
        book_id: 6-char hex book identifier
        apply: If True, automatically apply found metadata
    """
    logger.info(f"enrich_book: book_id={book_id}, apply={apply}")

    if not book_id or len(book_id) != 6:
        return "Error: book_id must be a 6-character identifier"

    # Get own DB connection (thread safe — not shared with async caller)
    try:
        init_db()
        conn = get_connection()
    except SchemaTooNewError as e:
        return f"Error: {e}"
    try:
        book_repo = BookRepository(conn)
        book = book_repo.get(book_id)
        if not book:
            return f"Error: Book not found: {book_id}"

        from mnemo.epub.enrich import enrich_book_metadata

        chunks = ChunkRepository(conn).get_chunk_range(
            book_id, 0, _FRONT_MATTER_CHUNKS - 1, limit=_FRONT_MATTER_CHUNKS
        )
        result = enrich_book_metadata(
            book.isbn,
            book.title,
            book.authors,
            file_name=Path(book.file_path).name if book.file_path else None,
            front_matter="\n".join(c.content for c in chunks),
        )

        # Format output
        lines = [f"## Enrichment: {book.title}", ""]

        # Current state
        if book.isbn:
            status = "valid" if result.isbn_valid else "invalid checksum"
            lines.append(f"**Current ISBN:** {book.isbn} ({status})")
        else:
            lines.append("**Current ISBN:** none")

        # Result
        if result.error:
            lines.append(f"**Lookup:** {result.error}")
            lines.extend(f"Note: {note}" for note in result.notes)
            return "\n".join(lines)

        if result.validated_isbn and result.isbn_source != "stored":
            origin = result.isbn_source or result.source
            lines.append(f"**Found ISBN:** {result.validated_isbn} (from {origin})")
        if result.title and not same_text(result.title, book.title):
            lines.append(f"**Found title:** {result.title} (never applied)")
        if result.authors and not _same_authors(result.authors, book.authors):
            lines.append(f"**Found authors:** {', '.join(result.authors)} (never applied)")
        if result.publisher:
            unconfirmed = (
                "" if result.publisher_confirmed else " (not named in the book, so not applied)"
            )
            lines.append(f"**Publisher:** {result.publisher}{unconfirmed}")
        if result.year:
            lines.append(f"**Year:** {result.year}")
        if result.description:
            desc_preview = result.description[:200]
            if len(result.description) > 200:
                desc_preview += "..."
            lines.append(f"**Description:** {desc_preview}")
        if not result.metadata_trusted:
            lines.append(
                f"Note: publisher, year and description come from a title-search match "
                f"({result.source}) for another ISBN, so they are not applied."
            )
        lines.extend(f"Note: {note}" for note in result.notes)

        plan = plan_updates(book, result)
        lines.append("")
        if not plan:
            lines.append("All metadata is up to date — no changes needed.")
        elif apply:
            # update() treats None as "leave alone".
            book_repo.update(
                book_id=book_id,
                isbn=plan.get("isbn"),
                publisher=plan.get("publisher"),
                year=plan.get("year"),
                description=plan.get("description"),
            )
            make_search_service().invalidate_cache()
            lines.append(f"Updated: {', '.join(plan)}.")
        else:
            lines.append(
                f"Would update: {', '.join(plan)}. Use `enrich_book` with `apply=true` "
                "to update, or `update_book_metadata` to set manually."
            )

        return "\n".join(lines)

    except Exception as e:
        logger.exception("enrich_book failed")
        return f"Error: {e}"
    finally:
        conn.close()


# MCP tool registrations (delegate to implementations)


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def list_available_books() -> str:
    """List all books in your library.

    Shows all indexed books with their IDs, titles, authors, collection,
    and a short description. Call this first to discover book IDs for
    filtering searches or looking up details with get_book_info.

    Returns a markdown table of available books, or a message if the library is empty.
    """
    return _list_available_books_impl(make_book_repo())


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def get_book_info(book_id: str) -> str:
    """Get detailed information about a specific book.

    Returns title, authors, ISBN, chunk count, structure info, and language
    for one book. Use this to inspect a book's metadata before updating it
    or to check how many chunks a book was split into.

    Returns markdown-formatted book details, or an error message starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
    """
    return _get_book_info_impl(book_id, make_book_repo(), make_chunk_repo())


@mcp.tool(
    annotations=ToolAnnotations(
        idempotent_hint=True,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def update_book_metadata(
    book_id: str,
    title: str | None = None,
    authors: list[str] | None = None,
    isbn: str | None = None,
    collection: str | None = None,
    publisher: str | None = None,
    year: str | None = None,
    description: str | None = None,
) -> str:
    """Update a book's metadata (title, authors, ISBN, collection, publisher, year, description).

    Changes are saved immediately and reflected in search results and book info
    lookups. Pass isbn, publisher, year or description as an empty string to
    clear it. Pass collection as an empty string to remove a book from its
    collection. At least one field must be provided.

    Use this to set publisher, year or description when enrich_book finds them
    but won't apply them.

    For new ingests, prefer passing `collection` directly to `add_book` instead
    of ingesting first and then updating here.

    Returns updated book details, or an error message starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
        title: New title for the book
        authors: New list of author names (replaces all existing authors)
        isbn: New ISBN for the book (empty string clears ISBN)
        collection: Collection name to group related books (empty string removes from collection)
        publisher: Publisher name (empty string clears it)
        year: Four-digit publication year, e.g. "2021" (empty string clears it)
        description: Short description of the book (empty string clears it)
    """
    return _update_book_metadata_impl(
        book_id,
        make_book_repo(),
        make_chunk_repo(),
        make_search_service(),
        title,
        authors,
        isbn,
        collection,
        publisher,
        year,
        description,
    )


@mcp.tool(
    annotations=ToolAnnotations(
        open_world_hint=True,
    )
)
async def enrich_book(
    book_id: str,
    apply: bool = False,
    ctx: Context = CurrentContext(),  # noqa: B008
) -> str:
    """Enrich a book's metadata via Google Books and Open Library.

    Validates the ISBN checksum, reads the ISBN printed on the book's copyright
    page when the stored one is missing or invalid, and otherwise searches by
    title, rejecting hits that don't confirm an edition the title or filename
    states. The preview lists exactly the fields apply would change.

    apply=true never replaces a valid ISBN, never overwrites a non-empty
    publisher, year or description, and never changes title or authors.

    Returns enrichment results showing current vs. found ISBN, or an error message.

    Args:
        book_id: 6-character book identifier (from list_available_books)
        apply: If true, write the changes the preview lists
    """
    await ctx.report_progress(0, message=f"Enriching metadata for book {book_id}...")
    return await asyncio.to_thread(_enrich_book_impl, book_id, apply)
