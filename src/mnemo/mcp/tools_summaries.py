"""Summary domain MCP tools for mnemo.

Registers: save_section_summary, save_book_overview, get_summaries,
set_reading_position, list_reading, delete_summaries
"""

import logging

from mcp.types import ToolAnnotations

from mnemo.mcp._deps import make_book_repo, make_chunk_repo, make_summary_repo
from mnemo.mcp.server import mcp
from mnemo.models import SummaryKind
from mnemo.services import summary_service
from mnemo.storage import BookRepository, ChunkRepository, SummaryRepository

logger = logging.getLogger(__name__)

_BAD_ID = "Error: book_id must be a 6-character identifier"


def _save_section_summary_impl(
    book_id: str,
    kind: SummaryKind,
    section_path: list[str],
    label: str,
    start_sequence: int,
    end_sequence: int,
    content: str,
    *,
    skipped: bool = False,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
    summary_repo: SummaryRepository | None = None,
) -> str:
    """Save implementation - see save_section_summary for docs."""
    logger.info(f"save_section_summary: book_id={book_id}, kind={kind}")
    if not book_id or len(book_id) != 6:
        return _BAD_ID
    assert chunk_repo is not None, "chunk_repo is required"
    assert summary_repo is not None, "summary_repo is required"
    try:
        s = summary_service.save_section_summary(
            book_id,
            kind,
            section_path,
            label,
            start_sequence,
            end_sequence,
            content,
            skipped=skipped,
            chunk_repo=chunk_repo,
            summary_repo=summary_repo,
        )
    except (ValueError, LookupError) as e:
        return f"Error: {e}"
    what = "Marked skipped" if s.skipped else f"Saved {kind} summary for"
    return f"{what} {label} (seq {s.start_sequence}–{s.end_sequence}) in {book_id}"


def _save_book_overview_impl(
    book_id: str,
    kind: SummaryKind,
    through_sequence: int,
    content: str,
    *,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
    summary_repo: SummaryRepository | None = None,
) -> str:
    """Overview implementation - see save_book_overview for docs."""
    logger.info(f"save_book_overview: book_id={book_id}, kind={kind}")
    if not book_id or len(book_id) != 6:
        return _BAD_ID
    assert chunk_repo is not None, "chunk_repo is required"
    assert summary_repo is not None, "summary_repo is required"
    try:
        o = summary_service.save_overview(
            book_id,
            kind,
            through_sequence,
            content,
            chunk_repo=chunk_repo,
            summary_repo=summary_repo,
        )
    except (ValueError, LookupError) as e:
        return f"Error: {e}"
    return f"Saved {kind} overview through seq {o.through_sequence} in {book_id}"


def _get_summaries_impl(
    book_id: str,
    kind: SummaryKind,
    depth: int = 1,
    through_sequence: int | None = None,
    *,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
    summary_repo: SummaryRepository | None = None,
) -> str:
    """Get implementation - see get_summaries for docs."""
    logger.info(f"get_summaries: book_id={book_id}, kind={kind}, depth={depth}")
    if not book_id or len(book_id) != 6:
        return _BAD_ID
    assert book_repo is not None, "book_repo is required"
    assert chunk_repo is not None, "chunk_repo is required"
    assert summary_repo is not None, "summary_repo is required"
    try:
        view = summary_service.build_view(
            book_id,
            kind,
            depth=depth,
            through=through_sequence,
            book_repo=book_repo,
            chunk_repo=chunk_repo,
            summary_repo=summary_repo,
        )
    except (ValueError, LookupError) as e:
        return f"Error: {e}"
    return summary_service.render_recap(view)


def _set_reading_position_impl(
    book_id: str,
    kind: SummaryKind,
    section_path: list[str],
    through_sequence: int | None = None,
    *,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
    summary_repo: SummaryRepository | None = None,
) -> str:
    """Position implementation - see set_reading_position for docs."""
    logger.info(f"set_reading_position: book_id={book_id}, kind={kind}")
    if not book_id or len(book_id) != 6:
        return _BAD_ID
    assert chunk_repo is not None, "chunk_repo is required"
    assert summary_repo is not None, "summary_repo is required"
    try:
        p = summary_service.set_position(
            book_id,
            kind,
            section_path,
            through_sequence=through_sequence,
            chunk_repo=chunk_repo,
            summary_repo=summary_repo,
        )
    except (ValueError, LookupError) as e:
        return f"Error: {e}"
    where = " > ".join(p.section_path) if p.section_path else f"seq {p.through_sequence}"
    return f"Reading position set to {where} (through seq {p.through_sequence}) in {book_id}"


def _list_reading_impl(
    *,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
    summary_repo: SummaryRepository | None = None,
) -> str:
    """List implementation - see list_reading for docs."""
    logger.info("list_reading")
    assert book_repo is not None, "book_repo is required"
    assert chunk_repo is not None, "chunk_repo is required"
    assert summary_repo is not None, "summary_repo is required"
    try:
        rows = summary_service.reading_list(
            book_repo=book_repo, chunk_repo=chunk_repo, summary_repo=summary_repo
        )
    except (ValueError, LookupError) as e:
        return f"Error: {e}"
    if not rows:
        return "No books in progress."
    lines = [
        "| Book | ID | Kind | Position | Progress | Summaries | Last activity |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        progress = f"{r.percent:.0%}" if r.percent is not None else "—"
        # Pipes in titles or labels would break the table.
        title, label = r.title.replace("|", "\\|"), r.label.replace("|", "\\|")
        lines.append(
            f"| {title} | {r.book_id} | {r.kind} | {label} | {progress} "
            f"| {', '.join(r.summarized_kinds) or '—'} | {r.last_activity:%Y-%m-%d %H:%M} |"
        )
    return "\n".join(lines)


def _delete_summaries_impl(
    book_id: str,
    kind: SummaryKind | None = None,
    older_versions_only: bool = True,
    *,
    book_repo: BookRepository | None = None,
    chunk_repo: ChunkRepository | None = None,
    summary_repo: SummaryRepository | None = None,
) -> str:
    """Delete implementation - see delete_summaries for docs."""
    logger.info(f"delete_summaries: book_id={book_id}, kind={kind}")
    if not book_id or len(book_id) != 6:
        return _BAD_ID
    assert summary_repo is not None, "summary_repo is required"
    try:
        count = summary_repo.delete(book_id, kind, older_versions_only=older_versions_only)
    except (ValueError, LookupError) as e:
        return f"Error: {e}"
    scope = "older versions" if older_versions_only else "all versions"
    target = f"{kind} summaries" if kind else "summaries of all kinds"
    noun = "row" if count == 1 else "rows"
    return f"Deleted {count} {noun} ({scope} of {target}) in {book_id}"


# MCP tool registrations (delegate to implementations)


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def save_section_summary(
    book_id: str,
    kind: SummaryKind,
    section_path: list[str],
    label: str,
    start_sequence: int,
    end_sequence: int,
    content: str = "",
    skipped: bool = False,
) -> str:
    """Store your summary of one section of a book.

    Use this after you have read a section (get_book_chunks) and written a
    summary the user will want again, so later recaps need not re-read it.
    Call get_summaries first to see which sections are not yet summarized.
    Saving the same section again adds a newer version; the latest wins.
    Write only from the book's text, never from outside knowledge of the book.
    For a range not worth summarizing (copyright page, contents list), pass
    skipped=True and no content: it stops being listed as not yet summarized.

    Returns one confirmation line, or an error message starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
        kind: "fiction" (spoiler-safe recaps), "nonfiction", or "reference"
        section_path: Heading path from get_book_structure, e.g. ["Part I", "Ch 3"].
            Use [] for text without headings.
        label: Short display name for the section, e.g. "Ch 3"
        start_sequence: First chunk sequence the summary covers (from get_book_structure)
        end_sequence: Last chunk sequence the summary covers (inclusive)
        content: The summary text (markdown); empty when skipped
        skipped: Mark the range covered without a summary
    """
    return _save_section_summary_impl(
        book_id,
        kind,
        section_path,
        label,
        start_sequence,
        end_sequence,
        content,
        skipped=skipped,
        chunk_repo=make_chunk_repo(),
        summary_repo=make_summary_repo(),
    )


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def save_book_overview(
    book_id: str,
    kind: SummaryKind,
    through_sequence: int,
    content: str,
) -> str:
    """Store a whole-book overview covering the text up to a point.

    Use this to roll section summaries into one short overview. Recaps that
    stop earlier use the newest overview that does not reach past their stopping
    point, so set through_sequence to the last chunk the overview draws on (never
    include text beyond what the reader has finished for fiction).
    Write only from the book's text, never from outside knowledge of the book.

    Returns one confirmation line, or an error message starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
        kind: "fiction", "nonfiction", or "reference"
        through_sequence: Last chunk sequence the overview covers (inclusive)
        content: The overview text (markdown)
    """
    return _save_book_overview_impl(
        book_id,
        kind,
        through_sequence,
        content,
        chunk_repo=make_chunk_repo(),
        summary_repo=make_summary_repo(),
    )


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def get_summaries(
    book_id: str,
    kind: SummaryKind,
    depth: int = 1,
    through_sequence: int | None = None,
) -> str:
    """Get stored summaries and what is still unsummarized for a book.

    Call this first, both when the user wants a recap ("remind me what
    happened", "where was I") and before summarizing new sections, so you
    only write what is missing. For fiction, the recap stops at the saved
    reading position (see set_reading_position) so it never spoils what the
    user has not read; with no saved position and no through_sequence it
    omits the unsummarized list, so ask the reader where they are first.

    Returns markdown with the overview, section summaries (marked "possibly
    stale" if the book text changed), sections not yet summarized, and the
    reading position, or an error message starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
        kind: "fiction", "nonfiction", or "reference"
        depth: Heading level to group sections by (1 = top level, default 1)
        through_sequence: Optional chunk sequence to stop at instead of the saved
            position. Required for fiction when the saved position is uncertain.
    """
    return _get_summaries_impl(
        book_id,
        kind,
        depth,
        through_sequence,
        book_repo=make_book_repo(),
        chunk_repo=make_chunk_repo(),
        summary_repo=make_summary_repo(),
    )


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def set_reading_position(
    book_id: str,
    kind: SummaryKind,
    section_path: list[str],
    through_sequence: int | None = None,
) -> str:
    """Record how far the user has read in a book.

    Use this when the user says where they stopped ("I finished chapter 5").
    Fiction recaps then stop there. Not for reference books, which track
    coverage instead.

    Returns one confirmation line, or an error message starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
        kind: "fiction" or "nonfiction"
        section_path: Heading path of the last section finished, from
            get_book_structure, e.g. ["Part I", "Ch 5"]
        through_sequence: Last chunk sequence read. Needed when section_path is
            empty (books without headings), or when the heading appears more
            than once in the outline: pass a seq inside the run you mean.
    """
    return _set_reading_position_impl(
        book_id,
        kind,
        section_path,
        through_sequence,
        chunk_repo=make_chunk_repo(),
        summary_repo=make_summary_repo(),
    )


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def list_reading() -> str:
    """List books the user is partway through and reference books being mapped.

    Use this when the user asks what they are reading or where they left off,
    to find the book_id before calling get_summaries. The Summaries column
    lists the kinds with stored summaries for each book.

    Returns a markdown table, "No books in progress.", or an error message
    starting with "Error:".
    """
    return _list_reading_impl(
        book_repo=make_book_repo(),
        chunk_repo=make_chunk_repo(),
        summary_repo=make_summary_repo(),
    )


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def delete_summaries(
    book_id: str,
    kind: SummaryKind | None = None,
    older_versions_only: bool = True,
) -> str:
    """Delete stored summaries for a book.

    Use this only when the user asks to clear or redo summaries. By default
    it removes superseded versions and keeps the latest of each. With
    older_versions_only=False it removes everything for the book, including
    reading positions. Both modes delete permanently; confirm with the user first.

    Returns a line with the number of rows deleted, or an error message
    starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
        kind: Limit to "fiction", "nonfiction", or "reference"; omit for all kinds
        older_versions_only: Keep the latest versions (default True)
    """
    return _delete_summaries_impl(
        book_id, kind, older_versions_only, summary_repo=make_summary_repo()
    )
