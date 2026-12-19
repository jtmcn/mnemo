"""Search domain MCP tools for mnemo.

Registers: search_books, get_book_structure, get_book_chunks
"""

import logging
from typing import Literal, cast

from mcp.types import ToolAnnotations

from mnemo.mcp._deps import make_book_repo, make_chunk_repo, make_search_service
from mnemo.mcp.formatters import (
    _format_enriched_results,
    _format_mixed_results,
    _format_search_results,
)
from mnemo.mcp.server import mcp
from mnemo.search import ExpandedResult, SearchResult, SearchService
from mnemo.storage import BookRepository, ChunkRepository

logger = logging.getLogger(__name__)

# The client caps tokens, not chars: dense text overflowed at 52.5k chars, so keep a margin.
CHUNK_RANGE_BUDGET = 40_000

# Implementation functions (testable directly via DI)


def _search_books_impl(
    query: str,
    book_id: str | None = None,
    content_type: Literal["text", "code", "table", "diagram", "math", "figure", "notation"]
    | None = None,
    top_k: int = 10,
    mode: Literal["hybrid", "semantic", "keyword"] = "hybrid",
    section: str | None = None,
    context_window: int = 0,
    max_chars: int = 2000,
    collection: str | None = None,
    *,
    search_service: SearchService | None = None,
) -> str:
    """Search implementation - see search_books for docs."""
    logger.info(f"search_books: query={query!r}, book_id={book_id}, top_k={top_k}")

    # Validate inputs
    if not query or not query.strip():
        return "Error: Query cannot be empty"

    top_k = min(max(1, top_k), 50)  # Clamp to 1-50
    context_window = min(max(0, context_window), 3)  # Clamp to 0-3
    max_chars = min(max(100, max_chars), 10000)  # Clamp to 100-10000

    assert search_service is not None, "search_service is required"

    try:
        response = search_service.search(
            query=query,
            top_k=top_k,
            book_id=book_id,
            content_type=content_type,
            mode=mode,
            section=section,
            context_window=context_window,
            collection=collection,
        )

        if response.empty_reason is not None:
            return response.empty_reason.message

        if context_window >= 1:
            # context_window >= 1 is exactly when search() returns expanded results.
            return _format_enriched_results(
                cast("list[ExpandedResult]", response.results), max_chars, context_window
            )

        plain = cast("list[SearchResult]", response.results)
        if response.context:
            expanded_map = {
                i: response.context[r.chunk_id]
                for i, r in enumerate(plain)
                if r.chunk_id in response.context
            }
            return _format_mixed_results(plain, expanded_map, max_chars)

        return _format_search_results(plain, max_chars)

    except Exception as e:
        logger.exception("search_books failed")
        return f"Error: Search failed: {e}"


def _get_book_structure_impl(
    book_id: str,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
) -> str:
    """Get book structure implementation - see get_book_structure for docs."""
    logger.info(f"get_book_structure: book_id={book_id}")

    if not book_id or len(book_id) != 6:
        return "Error: book_id must be a 6-character identifier"

    assert book_repo is not None, "book_repo is required"
    assert chunk_repo is not None, "chunk_repo is required"

    try:
        book = book_repo.get(book_id)
        if not book:
            return f"Error: Book not found: {book_id}"

        rows = chunk_repo.get_section_ranges(book_id)

        if not rows:
            return f"## {book.title}\n\nNo sections found."

        # One node per contiguous run of a prefix: a repeated heading is a new node.
        node_at: list[list[list[int]]] = []  # per range: [start, end, chunks] per depth
        previous: tuple[str, ...] = ()
        open_nodes: list[list[int]] = []
        for r in rows:
            sp = r.path
            shared = 0
            while shared < min(len(sp), len(previous)) and sp[shared] == previous[shared]:
                shared += 1
            open_nodes = open_nodes[:shared]
            for _ in range(shared, len(sp)):
                node = [r.start, r.end, 0]
                open_nodes.append(node)
            for node in open_nodes:
                node[1] = max(node[1], r.end)
                node[2] += r.chunk_count
            node_at.append(list(open_nodes))
            previous = sp

        lines = [f"## {book.title}", ""]
        previous = ()
        for r, depth_nodes in zip(rows, node_at, strict=True):
            sp = r.path
            # Print the ancestors this path doesn't share with the last one: a
            # chapter whose text all sits in subsections has no row of its own.
            shared = 0
            while shared < min(len(sp), len(previous)) and sp[shared] == previous[shared]:
                shared += 1
            shared = min(shared, len(sp) - 1)
            for depth in range(shared, len(sp)):
                lo, hi, n = depth_nodes[depth]
                noun = "chunk" if n == 1 else "chunks"
                lines.append(f"{'  ' * depth}- {sp[depth]} (seq {lo}\u2013{hi}, {n} {noun})")
            previous = sp

        return "\n".join(lines)

    except Exception as e:
        logger.exception("get_book_structure failed")
        return f"Error: {e}"


def _get_book_chunks_impl(
    book_id: str,
    start_sequence: int,
    end_sequence: int,
    chunk_repo: ChunkRepository | None = None,
    max_chars: int = CHUNK_RANGE_BUDGET,
) -> str:
    """Get book chunks implementation - see get_book_chunks for docs."""
    logger.info(f"get_book_chunks: book_id={book_id}, start={start_sequence}, end={end_sequence}")

    if not book_id or len(book_id) != 6:
        return "Error: book_id must be a 6-character identifier"

    range_size = end_sequence - start_sequence + 1
    if range_size > 20:
        return "Error: Range too large (max 20 chunks)"

    if start_sequence < 0:
        return "Error: start_sequence must be >= 0"

    if end_sequence < start_sequence:
        return "Error: end_sequence must be >= start_sequence"

    assert chunk_repo is not None, "chunk_repo is required"

    try:
        chunks = chunk_repo.get_chunk_range(book_id, start_sequence, end_sequence)

        if not chunks:
            return "Error: No chunks found in range"

        parts: list[str] = []
        used = 0
        for chunk in chunks:
            section = " > ".join(chunk.section_path) if chunk.section_path else "Unknown"
            header = f"**[Seq {chunk.sequence}] {chunk.content_type.value} | {section}**"
            part = f"{header}\n\n{chunk.content}\n"
            if parts and used + len(part) + 1 > max_chars:
                break
            parts.append(part)
            used += len(part) + 1

        body = "\n".join(parts)
        if len(parts) == len(chunks):
            return body
        last = chunks[len(parts) - 1].sequence
        nxt = chunks[len(parts)].sequence
        return (
            f"[Partial: seq {start_sequence}–{last} of {start_sequence}–{end_sequence}. "
            f"Continue from seq {nxt}.]\n\n{body}\n"
            f"[Stopped before seq {nxt} to stay under ~{max_chars} chars. Continue with "
            f'get_book_chunks(book_id="{book_id}", start_sequence={nxt}, '
            f"end_sequence={end_sequence}).]"
        )

    except Exception as e:
        logger.exception("get_book_chunks failed")
        return f"Error: {e}"


# MCP tool registrations (delegate to implementations)


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def search_books(
    query: str,
    book_id: str | None = None,
    content_type: Literal["text", "code", "table", "diagram", "math", "figure", "notation"]
    | None = None,
    top_k: int = 10,
    mode: Literal["hybrid", "semantic", "keyword"] = "hybrid",
    section: str | None = None,
    context_window: int = 0,
    max_chars: int = 2000,
    collection: str | None = None,
) -> str:
    """Search your book library for relevant content.

    Finds passages, code examples, and explanations from your indexed books
    using hybrid search (combines keyword matching with semantic understanding).
    Use this when the user asks about a topic, concept, API, or code pattern
    that might be covered in their books.

    Returns markdown-formatted search results with source attribution, or an error
    message starting with "Error:".

    Args:
        query: Search query - can be natural language questions, specific terms,
            or code patterns
        book_id: Optional 6-char book ID to search within one book only
        content_type: Optional filter - "text", "code", "table", "diagram", "math",
            "figure" (images not transcribed as music: placeholders, diagrams,
            photos) or "notation" (transcribed music and
            drum grids)
        top_k: Maximum results to return (default 10, max 50)
        mode: Search mode - hybrid (default, recommended), semantic, or keyword
        section: Optional section name to filter results (e.g., 'Chapter 3',
            'Generators'). Case-insensitive substring match against section
            hierarchy.
        context_window: Number of neighboring chunks to include around each
            match (default 0, max 3). Short code, diagram, and math matches
            get one neighbor each side even at 0. Use 1-2 for reading in
            context; larger windows produce more verbose output. Neighbors
            stop at the match's section boundary; the output says so and
            gives the get_book_chunks call that reads across it.
        max_chars: Maximum characters per chunk in output (default 2000, max 10000).
            Truncated results include a hint to use get_book_chunks for full text.
        collection: Optional collection name to search within (e.g.,
            'ERCOT Nodal Protocols'). Restricts results to books in that
            collection. Use list_available_books to see collection names.
    """
    return _search_books_impl(
        query,
        book_id,
        content_type,
        top_k,
        mode,
        section,
        context_window,
        max_chars,
        collection,
        search_service=make_search_service(),
    )


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def get_book_structure(book_id: str) -> str:
    """Get the section hierarchy for a book.

    Returns an indented markdown outline of all sections in a book,
    ordered by reading sequence. Use this before searching to understand
    what chapters or sections exist, then pass a section name to
    search_books to filter results. Use the seq ranges with get_book_chunks
    and the summary tools.

    Returns an indented markdown section outline, or an error message starting
    with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
    """
    return _get_book_structure_impl(book_id, make_book_repo(), make_chunk_repo())


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def get_book_chunks(
    book_id: str,
    start_sequence: int,
    end_sequence: int,
) -> str:
    """Fetch contiguous chunks from a book for deep reading.

    Returns up to 20 consecutive chunks ordered by sequence number, as markdown
    with content, section path, content type, and sequence number, or an error
    message starting with "Error:". Use after search_books to read surrounding
    context. A long range may stop early; its first and last lines then say so
    and name the call that continues it.

    Args:
        book_id: 6-character book identifier (from list_available_books)
        start_sequence: First chunk sequence number to fetch (0-indexed)
        end_sequence: Last chunk sequence number to fetch (inclusive)
    """
    return _get_book_chunks_impl(book_id, start_sequence, end_sequence, make_chunk_repo())
