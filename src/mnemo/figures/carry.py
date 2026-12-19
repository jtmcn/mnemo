"""Figure rows for a book being stored, carrying saved transcriptions over a re-ingest."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import replace

from mnemo.figures.cache import image_hash
from mnemo.figures.text import chunk_text
from mnemo.models import Chunk, ContentType
from mnemo.parsing import ContentBlock
from mnemo.storage.figures import Figure

_FIGURE_TYPES = (ContentType.FIGURE, ContentType.NOTATION)
_SAVED_FIELDS = (
    "id",
    "kind",
    "transcription",
    "rendered",
    "confidence",
    "transcribed_by",
    "prompt_version",
    "transcribed_at",
)


def merge_previous(rows: Iterable[Figure], survivor_id: str) -> dict[str, Figure]:
    """One previous row per href: transcribed, then current, then newer, then the survivor's."""
    kept: dict[str, Figure] = {}
    for row in rows:
        old = kept.get(row.href)
        if old is None or _rank(row, survivor_id) > _rank(old, survivor_id):
            kept[row.href] = row
    return kept


def _rank(f: Figure, survivor_id: str) -> tuple[bool, bool, str, bool, str]:
    return (
        f.rendered is not None,
        not f.stale,
        f.transcribed_at or "",
        f.book_id == survivor_id,
        f.id,
    )


def apply_saved(
    blocks: list[ContentBlock], kept: dict[str, Figure], contexts: dict[str, str]
) -> list[ContentBlock]:
    """Blocks with each still-valid saved transcription in place of its placeholder.

    Every figure's text gets the current citing sentences appended.
    """
    out: list[ContentBlock] = []
    # A row takes its first block's label, so a saved reading cites that label in every chunk.
    first_label: dict[str, str] = {}
    for block in blocks:
        if block.figure is None:
            out.append(block)
            continue
        first = first_label.setdefault(block.figure.href, block.figure.label)
        row = kept.get(block.figure.href)
        content, kind, label = block.content, block.content_type, block.figure.label
        if (
            block.content_type == ContentType.FIGURE
            and row is not None
            and row.rendered is not None
            and row.rendered.strip()
            and not row.stale
            and row.image_hash == image_hash(block.figure.data)
        ):
            kind = ContentType.NOTATION if row.kind == "notation" else ContentType.FIGURE
            content, label = row.rendered, first
        context = contexts.get(label, "")
        out.append(replace(block, content=chunk_text(content, context), content_type=kind))
    return out


def build_figures(
    book_id: str,
    blocks: list[ContentBlock],
    chunks: list[Chunk],
    kept: dict[str, Figure],
    contexts: dict[str, str],
) -> list[Figure]:
    """One row per href, owning every chunk that shows it; kept rows keep id and transcription."""
    # The chunker gives each non-blank figure block exactly one chunk, in order.
    figure_blocks = [b for b in blocks if b.content_type in _FIGURE_TYPES and b.content.strip()]
    figure_chunks = [c for c in chunks if c.content_type in _FIGURE_TYPES]
    rows: dict[str, Figure] = {}
    for block, chunk in zip(figure_blocks, figure_chunks, strict=True):
        image = block.figure
        if image is None:
            continue
        if image.href in rows:
            rows[image.href].sequences.append(chunk.sequence)
            continue
        digest = image_hash(image.data)
        row = Figure(
            id=str(uuid.uuid4()),
            book_id=book_id,
            href=image.href,
            image_hash=digest,
            width=image.width,
            height=image.height,
            media_type=image.media_type,
            label=image.label,
            caption=image.caption,
            context=contexts.get(image.label, ""),
            section_path=block.section_path,
            sequences=[chunk.sequence],
        )
        old = kept.get(image.href)
        if old is not None:
            saved = {name: getattr(old, name) for name in _SAVED_FIELDS}
            # A changed image keeps its old reading, flagged, until someone re-transcribes it.
            stale = old.stale or (old.rendered is not None and old.image_hash != digest)
            row = row.model_copy(update={**saved, "stale": stale})
        rows[image.href] = row
    return list(rows.values())
