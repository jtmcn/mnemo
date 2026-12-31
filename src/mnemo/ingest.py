"""End-to-end book ingestion pipeline.

Wires together the parser, chunker, storage, and optionally embedding
components to provide a simple API for adding and removing books.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from typing import Any, Literal

from mnemo.chunking import Chunker, ChunkerConfig
from mnemo.figures.cache import remove_images, write_image
from mnemo.figures.carry import apply_saved, build_figures, merge_previous
from mnemo.figures.context import figure_contexts
from mnemo.models import Book, Chunk, is_boilerplate_section
from mnemo.parsing import ContentBlock
from mnemo.storage import (
    BookRepository,
    ChunkRepository,
    Figure,
    FigureRepository,
    SummaryRepository,
    get_connection,
    init_db,
)

logger = logging.getLogger(__name__)


class NothingToEmbed(ValueError):
    """The book has no chunks worth embedding (all front/back matter).

    Re-running the embedding step can never produce vectors for this book,
    so callers must not advise a retry.
    """


def vector_metadata(chunk: Chunk) -> dict[str, Any]:
    """The metadata stored with a chunk's vector."""
    return {
        "book_id": chunk.book_id,
        "content_type": chunk.content_type.value,
        "section_path": " > ".join(chunk.section_path) if chunk.section_path else "",
        "sequence": chunk.sequence,
    }


def embed_book(
    book_id: str,
    db_path: Path | None = None,
    chroma_path: Path | None = None,
    batch_size: int = 50,
) -> int:
    """Generate and store embeddings for an already-ingested book.

    Retrieves chunks from SQLite, generates embeddings via the configured provider,
    and stores vectors in ChromaDB.

    Args:
        book_id: 6-char hex book identifier
        db_path: SQLite database path (default: ~/.mnemo/mnemo.db)
        chroma_path: ChromaDB path (default: ~/.mnemo/chroma)
        batch_size: Chunks per embed_batch call and vector-store write (default: 50);
            the embedder splits each batch into requests by token budget

    Returns:
        Number of chunks embedded

    Raises:
        ValueError: Book not found or embedding credentials not configured
    """
    # Lazy imports to avoid hard dependency on embedding modules
    from mnemo.embeddings import Embedder
    from mnemo.vectors import VectorConfig
    from mnemo.vectors.backend import open_store

    # Load chunks from SQLite
    init_db(db_path)
    conn = get_connection(db_path)
    chunk_repo = ChunkRepository(conn)
    chunks = chunk_repo.get_by_book(book_id)
    conn.close()

    if not chunks:
        raise ValueError(f"No chunks found for book: {book_id}")

    # Filter out boilerplate (front/backmatter) — keep in SQLite for FTS5
    # but don't waste embeddings on index pages, copyright notices, etc.
    total = len(chunks)
    chunks = [c for c in chunks if not is_boilerplate_section(c.section_path)]
    skipped = total - len(chunks)
    if skipped:
        logger.info("Skipped %d boilerplate chunks (of %d total) for embedding", skipped, total)

    if not chunks:
        raise NothingToEmbed(f"No embeddable chunks for book: {book_id} (all boilerplate)")

    # Initialize embedder (will raise if no credentials)
    embedder = Embedder()

    # Initialize vector store
    vector_config = VectorConfig(persist_path=chroma_path)
    store = open_store(vector_config)

    # Delete any existing vectors for this book (re-embedding case)
    store.delete_by_book(book_id)

    # Process in batches
    embedded_count = 0
    for batch in batched(chunks, batch_size, strict=False):
        texts = [chunk.content for chunk in batch]
        embeddings = embedder.embed_batch(texts)

        ids = [chunk.id for chunk in batch]
        metadatas = [vector_metadata(chunk) for chunk in batch]

        store.add(
            ids=ids,
            embeddings=embeddings,
            metadatas=metadatas,
            documents=texts,  # Store original text for debugging
        )
        embedded_count += len(batch)

    store.close()
    return embedded_count


# Fields a user may have corrected with update_book_metadata or enrich_book.
_EDITABLE_FIELDS = ("title", "authors", "isbn", "publisher", "year", "description")


def carry_over(parsed: Book, previous: Book, force_metadata: bool) -> Book:
    """The parsed book under the previous one's id, keeping its edited metadata."""
    updates: dict[str, object] = {"id": previous.id, "added_at": previous.added_at}
    for name in _EDITABLE_FIELDS:
        if not (force_metadata and getattr(parsed, name)):
            updates[name] = getattr(previous, name)
    if not parsed.collection:
        updates["collection"] = previous.collection
    return parsed.model_copy(update=updates)


def _delete_vectors(book_ids: set[str], chroma_path: Path | None) -> None:
    try:
        from mnemo.vectors import VectorConfig
        from mnemo.vectors.backend import open_store
    except ImportError:
        return  # Vectors module not available
    store = open_store(VectorConfig(persist_path=chroma_path))
    # close() releases Chroma's file descriptors, so it runs even when a delete fails.
    try:
        for book_id in book_ids:
            store.delete_by_book(book_id)
    finally:
        store.close()


EmbedStatus = Literal["embedded", "nothing_to_embed", "failed", "not_requested"]


@dataclass(frozen=True)
class Stored:
    """What the pipeline did with a book it was told to store."""

    book: Book
    chunks: int
    embedding: EmbedStatus
    embed_error: str | None = None
    figures: int = 0


def _refresh_cache(
    book_id: str,
    blocks: list[ContentBlock],
    figures: list[Figure],
    replaces: frozenset[str],
    db_path: Path | None,
) -> None:
    """Cache the book's images and drop files no current figure uses."""
    # A missing file is rewritten, so reindex repairs a hand-deleted cache.
    try:
        for block in blocks:
            if block.figure is not None:
                write_image(book_id, block.figure.data, block.figure.media_type, db_path)
        for old_id in replaces - {book_id}:
            remove_images(old_id, None, db_path)
        remove_images(book_id, {f.image_hash for f in figures}, db_path)
    except OSError as e:
        logger.warning("Updating the figure cache failed for %s: %s", book_id, e)


def _saved_state(rows: list[Figure]) -> list[tuple[str, str | None, bool, str | None]]:
    return sorted((f.id, f.transcribed_at, f.stale, f.rendered) for f in rows)


def store_book(
    book: Book,
    blocks: list[ContentBlock],
    *,
    replaces: frozenset[str] = frozenset(),
    chunker_config: ChunkerConfig | None = None,
    embed: bool = False,
    db_path: Path | None = None,
    chroma_path: Path | None = None,
) -> Stored:
    """Chunk, store and optionally embed `book`, removing the books in `replaces`.

    Executes a decision intake already made: no duplicate lookups, no policy.
    Raises only before the commit, when nothing has changed. Saved figure
    transcriptions of the replaced books carry over by image href.
    """
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        book_repo = BookRepository(conn)
        chunk_repo = ChunkRepository(conn)
        summary_repo = SummaryRepository(conn)
        figure_repo = FigureRepository(conn)
        parsed = blocks
        contexts = figure_contexts(parsed)

        def previous() -> list[Figure]:
            # Read before the delete: the cascade takes the figure rows with the book.
            return [f for old_id in sorted(replaces) for f in figure_repo.list_by_book(old_id)]

        def prepare(rows: list[Figure]) -> tuple[list[ContentBlock], list[Chunk], list[Figure]]:
            kept = merge_previous(rows, book.id)
            out = apply_saved(parsed, kept, contexts)
            chunks = Chunker(chunker_config).chunk(book.id, out)
            return out, chunks, build_figures(book.id, out, chunks, kept, contexts)

        first = previous()
        blocks, chunks, figures = prepare(first)
        # Chunk unlocked; redo under the lock only if a save landed meanwhile.
        conn.execute("BEGIN IMMEDIATE")
        current = previous()
        if _saved_state(current) != _saved_state(first):
            blocks, chunks, figures = prepare(current)
        for stale_id in replaces:
            book_repo.delete(stale_id, commit=False)
            # Summaries have no FK; move them in the same transaction.
            summary_repo.repoint(stale_id, book.id, commit=False)
        book_repo.add(book, commit=False)
        chunk_repo.add_many(chunks, commit=False)
        figure_repo.add_many(figures, commit=False)
        conn.commit()
    finally:
        conn.close()

    _refresh_cache(book.id, blocks, figures, replaces, db_path)
    n_figures = len(figures)

    # Past the commit the book is durable, so vector trouble is partial success.
    if replaces:
        try:
            _delete_vectors(set(replaces), chroma_path)
        except Exception as e:
            logger.info("Removing old vectors failed for %s: %s", book.id, e)
            return Stored(
                book,
                len(chunks),
                "failed",
                f"Old vectors could not be removed: {e}",
                n_figures,
            )

    if not embed:
        return Stored(book, len(chunks), "not_requested", figures=n_figures)
    try:
        embed_book(book.id, db_path=db_path, chroma_path=chroma_path)
    except NothingToEmbed:
        return Stored(book, len(chunks), "nothing_to_embed", figures=n_figures)
    except Exception as e:
        logger.info("Embedding failed for %s (%s): %s", book.id, book.title, e)
        return Stored(book, len(chunks), "failed", str(e), n_figures)
    return Stored(book, len(chunks), "embedded", figures=n_figures)


def remove_book(
    book_id: str,
    db_path: Path | None = None,
    chroma_path: Path | None = None,
) -> bool:
    """Remove a book and all its chunks and vectors.

    Uses cascade delete in SQLite and deletes vectors from ChromaDB.

    Args:
        book_id: 6-char hex book identifier
        db_path: Database path (default: ~/.mnemo/mnemo.db)
        chroma_path: ChromaDB path (default: ~/.mnemo/chroma)

    Returns:
        True if book was found and removed, False if not found
    """
    # Delete from SQLite
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        result = BookRepository(conn).delete(book_id, commit=False)
        SummaryRepository(conn).delete_book(book_id, commit=False)
        conn.commit()
    finally:
        conn.close()

    try:
        remove_images(book_id, None, db_path)
    except OSError as e:
        logger.warning("Removing cached figures failed for %s: %s", book_id, e)

    # Delete vectors (if any)
    try:
        from mnemo.vectors import VectorConfig
        from mnemo.vectors.backend import open_store

        vector_config = VectorConfig(persist_path=chroma_path)
        store = open_store(vector_config)
        store.delete_by_book(book_id)
        store.close()
    except ImportError:
        pass  # Vectors module not available

    return result
