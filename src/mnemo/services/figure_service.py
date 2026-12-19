"""Figures of a book: list them, fetch their images, and save transcriptions.

MCP tools and skills call these; each raises `FigureError` with a message fit to show.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from PIL import Image
from pydantic import ValidationError
from pydantic_core import ErrorDetails

from mnemo.chunking import count_tokens
from mnemo.figures.cache import image_path
from mnemo.figures.drum_grid import DrumGridTranscription, lowest_grid_confidence
from mnemo.figures.rows import figure_rows, fit
from mnemo.figures.text import chunk_text, content_type_for, render_text
from mnemo.figures.transcription import Transcription, lowest_confidence
from mnemo.ingest import vector_metadata
from mnemo.models import (
    Confidence,
    FigureKind,
    SavableKind,
    is_boilerplate_section,
)
from mnemo.storage import ChunkRepository, Figure, FigureRepository

logger = logging.getLogger(__name__)

FigureStatus = Literal["untranscribed", "transcribed", "stale"]


class FigureError(ValueError):
    """A figure request that can't be met; the message says why."""

    def __init__(self, message: str, errors: list[ErrorDetails] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or []


def _problems(errors: list[ErrorDetails]) -> str:
    """Pydantic errors as `loc: msg; ...` on one line."""
    return "; ".join(
        f"{'.'.join(str(part) for part in e['loc'])}: {e['msg'].removeprefix('Value error, ')}"
        for e in errors
    )


def status_of(f: Figure) -> FigureStatus:
    # A stale row still holds its old transcription, so check stale first.
    if f.stale:
        return "stale"
    return "transcribed" if f.transcribed_at is not None else "untranscribed"


def list_figures(
    conn: sqlite3.Connection,
    book_id: str,
    kind: FigureKind | None = None,
    status: FigureStatus | None = None,
    section: str | None = None,
) -> list[Figure]:
    """The book's figures in reading order; `section` matches any path element, any case."""
    needle = section.casefold() if section else None
    return [
        f
        for f in FigureRepository(conn).list_by_book(book_id)
        if (kind is None or f.kind == kind)
        and (status is None or status_of(f) == status)
        and (needle is None or any(needle in part.casefold() for part in f.section_path))
    ]


def resolve(conn: sqlite3.Connection, book_id: str, ref: str) -> Figure:
    """The figure `ref` names, by id or by label."""
    repo = FigureRepository(conn)
    by_id = repo.get(ref)
    if by_id is not None and by_id.book_id == book_id:
        return by_id
    matches = repo.find_by_label(book_id, ref)
    if len(matches) == 1:
        return matches[0]
    if matches:
        listed = ", ".join(f"{f.id} (sequence {f.sequences[0]})" for f in matches)
        raise FigureError(f"{len(matches)} figures are labelled {ref}: {listed}; pass an id")
    raise FigureError(f"No figure {ref} in book {book_id}")


def figure_images(f: Figure, db_path: Path | None) -> list[bytes]:
    """The whole figure, then one enlarged image per row of music."""
    path = image_path(f.book_id, f.image_hash, f.media_type, db_path)
    hint = f"run mnemo reindex --book {f.book_id}"
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        raise FigureError(f"image for {f.label} is missing from the cache; {hint}") from None
    try:
        return [fit(original), *figure_rows(original)]
    except (OSError, Image.DecompressionBombError) as e:
        raise FigureError(f"image for {f.label} in the cache can't be read ({e}); {hint}") from None


def _validated(
    kind: SavableKind,
    description: str,
    transcription: dict[str, Any] | None,
    confidence: Confidence | None,
) -> tuple[Transcription | DrumGridTranscription | None, Confidence]:
    # Callers may pass any string; a bad literal in the row would break loading the book's figures.
    kinds = get_args(SavableKind)
    if kind not in kinds:
        raise FigureError(f"Unknown kind: {kind!r} (expected one of {', '.join(kinds)})")
    if confidence is not None and confidence not in get_args(Confidence):
        raise FigureError(f"Unknown confidence: {confidence!r} (expected high, medium or low)")
    if kind == "notation":
        if transcription is None:
            raise FigureError("A notation figure needs a transcription")
        try:
            parsed = Transcription.model_validate(transcription)
        except ValidationError as e:
            errors = e.errors()
            raise FigureError(f"invalid transcription: {_problems(errors)}", errors) from None
        return parsed, confidence or lowest_confidence(parsed)
    if kind == "drum_grid":
        if transcription is None:
            raise FigureError("A drum_grid figure needs a transcription with grids")
        try:
            grids = DrumGridTranscription.model_validate(transcription)
        except ValidationError as e:
            errors = e.errors()
            raise FigureError(f"invalid drum grids: {_problems(errors)}", errors) from None
        return grids, confidence or lowest_grid_confidence(grids)
    if not description.strip():
        raise FigureError(f"A {kind} figure needs a description")
    if confidence is None:
        raise FigureError(f"A {kind} figure needs a confidence")
    return None, confidence


def save_transcription(
    conn: sqlite3.Connection,
    book_id: str,
    figure_id: str,
    *,
    kind: SavableKind,
    description: str,
    transcription: dict[str, Any] | None,
    confidence: Confidence | None,
    transcribed_by: str,
    prompt_version: str,
    embed: bool,
    chroma_path: Path | None,
) -> str:
    """Save a figure's transcription and rewrite its chunks in place; returns one line."""
    fig = FigureRepository(conn).get(figure_id)
    if fig is None or fig.book_id != book_id:
        raise FigureError(f"Figure {figure_id} not found in book {book_id}")
    parsed, conf = _validated(kind, description, transcription, confidence)
    rendered = render_text(fig.label, kind, description.strip(), parsed, conf, fig.caption)
    content_type = content_type_for(kind)
    # rendered is what get_figure shows; only the chunk carries the citing sentences.
    content = chunk_text(rendered, fig.context)

    try:
        FigureRepository(conn).save_transcription(
            fig.id,
            kind=kind,
            transcription=parsed.model_dump() if parsed is not None else None,
            rendered=rendered,
            confidence=conf,
            transcribed_by=transcribed_by,
            prompt_version=prompt_version,
            transcribed_at=datetime.now(UTC).isoformat(),
            commit=False,
        )
        # Sequences never change: summaries and positions key on them.
        conn.executemany(
            "UPDATE chunks SET content = ?, content_type = ?, token_count = ? "
            "WHERE book_id = ? AND sequence = ?",
            [
                (content, content_type.value, count_tokens(content), book_id, seq)
                for seq in fig.sequences
            ],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    n = len(fig.sequences)
    saved = f"Saved {fig.label} as {kind} (confidence {conf}) to {n} chunk{'s' * (n != 1)}"
    if not embed:
        return f"{saved}; vector not updated (embedding not requested)."
    return f"{saved}; {_replace_vectors(conn, fig, content, chroma_path)}."


def _replace_vectors(
    conn: sqlite3.Connection, fig: Figure, text: str, chroma_path: Path | None
) -> str:
    from mnemo.embeddings import Embedder
    from mnemo.embeddings.config import EmbeddingsNotConfigured
    from mnemo.vectors import VectorConfig
    from mnemo.vectors.backend import open_store

    chunk_repo = ChunkRepository(conn)
    chunks = [
        c
        for seq in fig.sequences
        for c in chunk_repo.get_chunk_range(fig.book_id, seq, seq, limit=1)
    ]
    try:
        # Embed before deleting, so a failed embed leaves the old vector in place.
        vector = Embedder().embed_one(text)
    except EmbeddingsNotConfigured:
        return "vector not updated (no embedding endpoint configured; run mnemo reindex later)"
    except Exception as e:
        logger.info("Embedding %s failed: %s", fig.id, e)
        return f"vector not updated (embedding failed: {e})"
    # embed_book leaves front and back matter out of the vector store.
    keep = [c for c in chunks if not is_boilerplate_section(c.section_path)]
    try:
        store = open_store(VectorConfig(persist_path=chroma_path))
        try:
            # A vector here would make an unembedded book look embedded.
            if store.count(fig.book_id) == 0:
                return "vector not updated (book not embedded)"
            store.delete_ids([c.id for c in chunks])
            if keep:
                store.add(
                    ids=[c.id for c in keep],
                    embeddings=[vector] * len(keep),
                    metadatas=[vector_metadata(c) for c in keep],
                    documents=[c.content for c in keep],
                )
        finally:
            store.close()
    except Exception as e:
        logger.info("Replacing vectors of %s failed: %s", fig.id, e)
        return f"vector not updated (vector store failed: {e})"
    return "vector replaced"
