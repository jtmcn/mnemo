"""Figure domain MCP tools for mnemo.

Registers: list_figures, get_figure, save_figure_transcription
"""

import logging
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from fastmcp.utilities.types import Image
from mcp.types import ToolAnnotations

from mnemo.mcp._deps import make_connection
from mnemo.mcp.server import mcp
from mnemo.models import Confidence, FigureKind, SavableKind
from mnemo.services import figure_service
from mnemo.services.figure_service import FigureStatus
from mnemo.storage import Figure
from mnemo.storage.database import get_db_path

logger = logging.getLogger(__name__)

_BAD_ID = "Error: book_id must be a 6-character identifier"
_INVALID = "Invalid transcription: "


def _condense(message: str) -> str:
    """Fold pydantic's multi-line report into `location: problem; ...` on one line."""
    if not message.startswith(_INVALID):
        return " ".join(message.split())
    parts: list[str] = []
    where = ""
    for line in message.removeprefix(_INVALID).splitlines()[1:]:
        if line.startswith("    For further information"):
            continue
        if not line.startswith(" "):
            where = line.strip()
            continue
        problem = re.sub(r" \[type=.*$", "", line.strip()).removeprefix("Value error, ")
        parts.append(f"{where}: {problem}")
    return f"invalid transcription: {'; '.join(parts) or message.removeprefix(_INVALID)}"


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _list_figures_impl(
    book_id: str,
    kind: FigureKind | None = None,
    status: FigureStatus | None = None,
    section: str | None = None,
    *,
    conn: sqlite3.Connection,
) -> str:
    """List implementation - see list_figures for docs."""
    logger.info(f"list_figures: book_id={book_id}")
    if not book_id or len(book_id) != 6:
        return _BAD_ID
    figures = figure_service.list_figures(conn, book_id, kind, status, section)
    if not figures:
        return "No figures found."
    lines = [
        "| ID | Label | Seq | Section | Kind | Status | Confidence |",
        "|---|---|---|---|---|---|---|",
    ]
    for f in figures:
        seq = ",".join(str(s) for s in f.sequences)
        where = _cell(" > ".join(f.section_path))
        lines.append(
            f"| {f.id} | {_cell(f.label)} | {seq} | {where} | {f.kind} "
            f"| {figure_service.status_of(f)} | {f.confidence or '—'} |"
        )
    kinds = Counter(f.kind for f in figures)
    states = Counter(figure_service.status_of(f) for f in figures)
    by_kind = ", ".join(f"{n} {k}" for k, n in kinds.items())
    by_status = ", ".join(f"{states[s]} {s}" for s in ("transcribed", "untranscribed", "stale"))
    noun = "figure" if len(figures) == 1 else "figures"
    lines.append(f"\n{len(figures)} {noun}: {by_kind}; {by_status}")
    return "\n".join(lines)


def _header(f: Figure, rows: int) -> str:
    seqs = ", ".join(str(s) for s in f.sequences)
    lines = [
        f"**{f.label}** (id {f.id})",
        f"Section: {' > '.join(f.section_path) or '—'}",
        f"Sequences: {seqs}",
        f"Kind: {f.kind}",
        f"Status: {figure_service.status_of(f)}",
    ]
    if f.caption:
        lines.append(f"Caption: {f.caption}")
    if f.rendered:
        lines += ["", "Saved transcription:", f.rendered]
    if rows:
        lines += ["", f"Images follow: the whole figure, then {rows} enlarged row(s)."]
    else:
        lines += ["", "Images follow: the whole figure; no music rows found."]
    return "\n".join(lines)


def _get_figure_impl(
    book_id: str,
    figure: str,
    *,
    conn: sqlite3.Connection,
    db_path: Path | None = None,
) -> list[str | Image]:
    """Get implementation - see get_figure for docs."""
    logger.info(f"get_figure: book_id={book_id}, figure={figure}")
    if not book_id or len(book_id) != 6:
        return [_BAD_ID]
    try:
        f = figure_service.resolve(conn, book_id, figure)
        images = figure_service.figure_images(f, db_path)
    except (ValueError, LookupError) as e:
        return [f"Error: {e}"]
    return [_header(f, len(images) - 1), *(Image(data=b, format="png") for b in images)]


def _save_figure_transcription_impl(
    book_id: str,
    figure_id: str,
    kind: SavableKind,
    description: str,
    confidence: Confidence | None = None,
    transcription: dict[str, Any] | None = None,
    transcribed_by: str = "",
    prompt_version: str = "",
    *,
    conn: sqlite3.Connection,
    embed: bool = False,
    chroma_path: Path | None = None,
) -> str:
    """Save implementation - see save_figure_transcription for docs."""
    logger.info(f"save_figure_transcription: book_id={book_id}, figure_id={figure_id}")
    if not book_id or len(book_id) != 6:
        return _BAD_ID
    try:
        return figure_service.save_transcription(
            conn,
            book_id,
            figure_id,
            kind=kind,
            description=description,
            transcription=transcription,
            confidence=confidence,
            transcribed_by=transcribed_by,
            prompt_version=prompt_version,
            embed=embed,
            chroma_path=chroma_path,
        )
    except (ValueError, LookupError) as e:
        return f"Error: {_condense(str(e))}"
    except sqlite3.OperationalError as e:
        # Usually a reindex holding the write lock past sqlite's timeout.
        return f"Error: could not save ({e}); try again"


# MCP tool registrations (delegate to implementations)


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def list_figures(
    book_id: str,
    kind: FigureKind | None = None,
    status: FigureStatus | None = None,
    section: str | None = None,
) -> str:
    """List the figures (images) of an EPUB book and whether each is transcribed.

    Use this to find figures worth reading, such as music notation to
    transcribe (status "untranscribed") or ones the book changed under
    ("stale"). Then call get_figure to see one.

    Returns a markdown table plus a summary line, "No figures found.", or an
    error message starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
        kind: Only "unknown", "notation", "diagram", "photo" or "other" figures
        status: Only "untranscribed", "transcribed" or "stale" figures
        section: Case-insensitive substring of a heading in the figure's section path
    """
    return _list_figures_impl(book_id, kind, status, section, conn=make_connection())


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def get_figure(book_id: str, figure: str) -> list[str | Image]:
    """Look at one figure: its details, the whole image, then each row of music enlarged.

    Use this before transcribing a figure, and to check a saved transcription
    against the image. Enlarged rows make small notation legible.

    Returns a markdown header (id, label, section, kind, status, caption, any
    saved transcription) followed by the images, or one string that is an error
    message starting with "Error:". A figure without staves has no row images.

    Args:
        book_id: 6-character book identifier (from list_available_books)
        figure: Figure id or label (from list_figures), e.g. "Figure 3-2"
    """
    return _get_figure_impl(book_id, figure, conn=make_connection(), db_path=get_db_path())


@mcp.tool(
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
    run_in_thread=False,
)
def save_figure_transcription(
    book_id: str,
    figure_id: str,
    kind: SavableKind,
    description: str,
    confidence: Confidence | None = None,
    transcription: dict[str, Any] | None = None,
    transcribed_by: str = "",
    prompt_version: str = "",
) -> str:
    """Save what you read from a figure so search can find it.

    Use this after looking at a figure with get_figure. The figure's text in
    search results is replaced, and its vector too when an embedding endpoint
    is configured. Saving again overwrites the earlier transcription. Write
    only what the image shows.

    Returns one confirmation line, or an error message starting with "Error:".

    Args:
        book_id: 6-character book identifier (from list_available_books)
        figure_id: Figure id (from list_figures)
        kind: "notation", "diagram", "photo" or "other"
        description: What the figure shows, in prose; required unless kind is "notation"
        confidence: "high", "medium" or "low"; required unless kind is "notation",
            where it defaults to the lowest confidence among the events
        transcription: For notation, an object with "staves" and "events" (each event
            has bar, symbol, chord_notes and confidence; note names like "C4", middle C = C4)
        transcribed_by: Name of the model or person transcribing
        prompt_version: Version of the transcription instructions followed
    """
    return _save_figure_transcription_impl(
        book_id,
        figure_id,
        kind,
        description,
        confidence,
        transcription,
        transcribed_by,
        prompt_version,
        conn=make_connection(),
        embed=True,
    )
