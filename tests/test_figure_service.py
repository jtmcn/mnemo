"""The figure service: listing, fetching and saving figure transcriptions."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from mnemo.figures.cache import image_path
from mnemo.figures.rows import figure_rows, fit
from mnemo.models import Book, Chunk, ContentType
from mnemo.services.figure_service import (
    FigureError,
    figure_images,
    list_figures,
    resolve,
    save_transcription,
    status_of,
)
from mnemo.services.summary_service import save_section_summary, stale_count
from mnemo.storage import (
    ChunkRepository,
    Figure,
    FigureRepository,
    SummaryRepository,
    get_connection,
)
from tests.fixtures.epub_factory import create_test_epub
from tests.fixtures.library import FixedEmbedder, MemoryVectors
from tests.test_figures_ingest import TWO_FIGURES, TWO_IMAGES, figure_html, ingest, png

NOTES = {
    "staves": [{"clef": "treble", "key_signature": "C"}],
    "events": [
        {"bar": 1, "symbol": "D-7", "chord_notes": ["F3", "A3", "C4", "E4"], "confidence": "high"},
        {"bar": 2, "symbol": "G7", "chord_notes": ["F3", "B3", "D4"], "confidence": "medium"},
    ],
}


@dataclass
class Lib:
    path: Path
    book: Book

    def conn(self) -> sqlite3.Connection:
        return get_connection(self.path)

    def chunks(self) -> list[Chunk]:
        conn = self.conn()
        try:
            return ChunkRepository(conn).get_by_book(self.book.id)
        finally:
            conn.close()


def build(tmp_path: Path, content: str, images: dict[str, bytes]) -> Lib:
    db_path = tmp_path / "m.db"
    epub = create_test_epub(
        title="Jazz",
        chapters=[{"title": "Chapter 3", "content": content}],
        output_path=tmp_path / "b.epub",
        images=images,
    )
    return Lib(db_path, ingest(epub, db_path))


@pytest.fixture
def db(tmp_path: Path) -> Lib:
    return build(tmp_path, TWO_FIGURES, TWO_IMAGES)


@pytest.fixture
def memory_vectors(monkeypatch: pytest.MonkeyPatch) -> MemoryVectors:
    store = MemoryVectors()
    monkeypatch.setattr("mnemo.vectors.backend.open_store", lambda config: store)
    return store


@pytest.fixture
def fixed_embedder(monkeypatch: pytest.MonkeyPatch) -> FixedEmbedder:
    embedder = FixedEmbedder()
    monkeypatch.setattr("mnemo.embeddings.Embedder", lambda: embedder)
    return embedder


def save_notes(lib: Lib, figure_id: str, **overrides: Any) -> str:
    args: dict[str, Any] = {
        "kind": "notation",
        "description": "ii-V voicings",
        "transcription": NOTES,
        "confidence": None,
        "transcribed_by": "claude-test",
        "prompt_version": "transcribe-figures/1",
        "embed": False,
        "chroma_path": lib.path.parent / "chroma",
    }
    args.update(overrides)
    conn = lib.conn()
    try:
        return save_transcription(conn, lib.book.id, figure_id, **args)
    finally:
        conn.close()


def first_figure(lib: Lib) -> Figure:
    conn = lib.conn()
    try:
        return FigureRepository(conn).list_by_book(lib.book.id)[0]
    finally:
        conn.close()


def test_save_rewrites_chunk_in_place_and_keeps_sequences(db: Lib) -> None:
    fig = first_figure(db)
    chunks_before = db.chunks()

    save_notes(db, fig.id)

    chunks_after = db.chunks()
    assert [c.sequence for c in chunks_after] == [c.sequence for c in chunks_before]
    assert [c.id for c in chunks_after] == [c.id for c in chunks_before]
    [seq] = fig.sequences
    chunk = chunks_after[seq]
    assert chunk.content_type == ContentType.NOTATION and "D-7: F3 A3 C4 E4" in chunk.content
    assert chunk.token_count != chunks_before[seq].token_count
    saved = first_figure(db)
    assert status_of(saved) == "transcribed"
    assert saved.confidence == "medium"  # lowest of the events
    assert saved.rendered is not None
    assert chunk.content == f"{saved.rendered}\nIn the text: Prose after Figure 3-1."


def test_saved_notes_are_found_by_keyword_search(db: Lib) -> None:
    fig = first_figure(db)
    save_notes(db, fig.id)
    fig_chunk = db.chunks()[fig.sequences[0]]

    conn = db.conn()
    try:
        hits = ChunkRepository(conn).search_fts("F3 A3 C4 E4", book_id=db.book.id, match_all=True)
    finally:
        conn.close()
    assert any(r.id == fig_chunk.id for r in hits)


def test_save_replaces_vector(
    db: Lib, memory_vectors: MemoryVectors, fixed_embedder: FixedEmbedder
) -> None:
    fig = first_figure(db)
    chunk_id = db.chunks()[fig.sequences[0]].id
    old = {"content_type": "figure", "book_id": db.book.id}
    memory_vectors.add([chunk_id], [[0.0, 1.0]], [old], ["old"])

    line = save_notes(db, fig.id, embed=True)

    [hit] = [h for h in memory_vectors.query([1.0, 0.0], n_results=50) if h["id"] == chunk_id]
    assert hit["metadata"]["content_type"] == "notation"
    assert hit["metadata"]["book_id"] == db.book.id
    assert hit["document"] is not None and "D-7: F3 A3 C4 E4" in hit["document"]
    assert "vector replaced" in line


def test_save_to_unembedded_book_adds_no_vector(
    db: Lib, memory_vectors: MemoryVectors, fixed_embedder: FixedEmbedder
) -> None:
    line = save_notes(db, first_figure(db).id, embed=True)

    assert memory_vectors.count() == 0
    assert "vector not updated (book not embedded)" in line


def test_save_without_endpoint_leaves_vector(db: Lib, memory_vectors: MemoryVectors) -> None:
    line = save_notes(db, first_figure(db).id, embed=True)

    assert memory_vectors.count() == 0
    assert "vector not updated" in line and "no embedding endpoint" in line
    assert first_figure(db).rendered is not None


def test_embedding_failure_keeps_db_change(
    db: Lib, memory_vectors: MemoryVectors, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken:
        def embed_one(self, text: str) -> list[float]:
            raise RuntimeError("endpoint down")

    monkeypatch.setattr("mnemo.embeddings.Embedder", Broken)
    fig = first_figure(db)
    chunk_id = db.chunks()[fig.sequences[0]].id
    memory_vectors.add([chunk_id], [[0.0, 1.0]], [{"content_type": "figure"}], ["old"])

    line = save_notes(db, fig.id, embed=True)

    assert "vector not updated" in line and "endpoint down" in line
    assert memory_vectors.count() == 1  # the old vector stays
    assert db.chunks()[fig.sequences[0]].content_type == ContentType.NOTATION


def test_save_makes_covering_summary_stale(db: Lib) -> None:
    conn = db.conn()
    try:
        chunk_repo = ChunkRepository(conn)
        save_section_summary(
            db.book.id,
            "nonfiction",
            [],
            "Whole book",
            0,
            len(chunk_repo.get_by_book(db.book.id)) - 1,
            "A summary.",
            chunk_repo=chunk_repo,
            summary_repo=SummaryRepository(conn),
        )
        assert stale_count(db.book.id, conn) == 0
    finally:
        conn.close()

    save_notes(db, first_figure(db).id)

    conn = db.conn()
    try:
        assert stale_count(db.book.id, conn) == 1
    finally:
        conn.close()


def test_repeated_image_save_updates_both_chunks(tmp_path: Path) -> None:
    html = figure_html(("Figure 3-1", "graphics/a.png"), ("Figure 3-9", "graphics/a.png"))
    lib = build(tmp_path, html, {"graphics/a.png": png(200, 120)})
    fig = first_figure(lib)
    assert len(fig.sequences) == 2

    line = save_notes(lib, fig.id)

    chunks = lib.chunks()
    for seq in fig.sequences:
        assert chunks[seq].content_type == ContentType.NOTATION
        assert "D-7: F3 A3 C4 E4" in chunks[seq].content
        # The row's label is Figure 3-1, as a reindex of this saved reading gives.
        assert chunks[seq].content.endswith("\nIn the text: Prose after Figure 3-1.")
    assert "2 chunks" in line


def test_invalid_note_is_rejected_and_nothing_changes(db: Lib) -> None:
    fig = first_figure(db)
    before = db.chunks()
    bad = {**NOTES, "events": [{"bar": 1, "chord_notes": ["H3"], "confidence": "high"}]}

    with pytest.raises(FigureError, match="H3"):
        save_notes(db, fig.id, transcription=bad)

    assert db.chunks() == before
    assert status_of(first_figure(db)) == "untranscribed"


def test_invalid_transcription_error_carries_pydantic_errors(db: Lib) -> None:
    bad = {**NOTES, "events": [{"bar": 1, "chord_notes": ["H3"], "confidence": "high"}]}

    with pytest.raises(FigureError) as raised:
        save_notes(db, first_figure(db).id, transcription=bad)

    assert [e["loc"] for e in raised.value.errors] == [("events", 0)]
    assert str(raised.value) == "invalid transcription: events.0: not a note name: 'H3'"


def test_notation_without_transcription_is_rejected(db: Lib) -> None:
    with pytest.raises(FigureError, match="transcription"):
        save_notes(db, first_figure(db).id, transcription=None)


def test_other_kind_requires_description_and_confidence(db: Lib) -> None:
    fig_id = first_figure(db).id
    with pytest.raises(FigureError, match="description"):
        save_notes(db, fig_id, kind="photo", transcription=None, description=" ", confidence="high")
    with pytest.raises(FigureError, match="confidence"):
        save_notes(db, fig_id, kind="photo", transcription=None, description="A trio")
    with pytest.raises(FigureError, match="kind"):
        save_notes(db, fig_id, kind="painting")


def test_photo_save_writes_figure_chunk(db: Lib) -> None:
    fig = first_figure(db)
    save_notes(
        db, fig.id, kind="photo", transcription=NOTES, description="The trio", confidence="high"
    )

    chunk = db.chunks()[fig.sequences[0]]
    assert chunk.content_type == ContentType.FIGURE
    assert chunk.content == "Figure 3-1 [photo] The trio\nIn the text: Prose after Figure 3-1."
    assert first_figure(db).transcription is None


def test_save_rejects_figure_of_another_book(db: Lib) -> None:
    with pytest.raises(FigureError, match="not found"):
        save_notes(db, "no-such-figure")
    conn = db.conn()
    try:
        with pytest.raises(FigureError, match="not found"):
            save_transcription(
                conn,
                "ffffff",
                first_figure(db).id,
                kind="notation",
                description="x",
                transcription=NOTES,
                confidence=None,
                transcribed_by="t",
                prompt_version="p",
                embed=False,
                chroma_path=None,
            )
    finally:
        conn.close()


def test_ambiguous_label_lists_matching_ids(tmp_path: Path) -> None:
    html = '<p>Intro.</p><p><img src="graphics/a.png"/></p><p>Between.</p>'
    epub = create_test_epub(
        title="Jazz",
        chapters=[
            {"title": "Chapter 1", "content": html},
            {"title": "Chapter 2", "content": html.replace("a.png", "b.png")},
        ],
        output_path=tmp_path / "b.epub",
        images={"graphics/a.png": png(200, 120), "graphics/b.png": png(300, 150)},
    )
    lib = Lib(tmp_path / "m.db", ingest(epub, tmp_path / "m.db"))
    conn = lib.conn()
    try:
        figs = FigureRepository(conn).list_by_book(lib.book.id)
        assert [f.label for f in figs] == ["Image 1", "Image 1"]
        with pytest.raises(FigureError) as err:
            resolve(conn, lib.book.id, "Image 1")
        assert all(f.id in str(err.value) for f in figs)
        assert resolve(conn, lib.book.id, figs[1].id).id == figs[1].id
        with pytest.raises(FigureError, match="Image 9"):
            resolve(conn, lib.book.id, "Image 9")
        with pytest.raises(FigureError):
            resolve(conn, "ffffff", figs[0].id)
    finally:
        conn.close()


def test_resolve_by_label(db: Lib) -> None:
    conn = db.conn()
    try:
        assert resolve(conn, db.book.id, "Figure 3-2").label == "Figure 3-2"
    finally:
        conn.close()


def test_missing_cache_file_gives_reindex_hint(db: Lib) -> None:
    fig = first_figure(db)
    image_path(db.book.id, fig.image_hash, fig.media_type, db.path).unlink()

    with pytest.raises(FigureError) as err:
        figure_images(fig, db.path)
    assert str(err.value) == (
        f"image for Figure 3-1 is missing from the cache; run mnemo reindex --book {db.book.id}"
    )


def test_list_filters_by_status_and_section(db: Lib) -> None:
    first, second = (f.id for f in list_figures_of(db))
    save_notes(db, first)

    conn = db.conn()
    try:
        assert [f.id for f in list_figures(conn, db.book.id, status="transcribed")] == [first]
        assert [f.id for f in list_figures(conn, db.book.id, status="untranscribed")] == [second]
        assert [f.id for f in list_figures(conn, db.book.id, kind="notation")] == [first]
        assert len(list_figures(conn, db.book.id, section="chapter 3")) == 2
        assert len(list_figures(conn, db.book.id, section="APTER")) == 2
        assert list_figures(conn, db.book.id, section="Chapter 9") == []
        conn.execute("UPDATE figures SET stale = 1 WHERE id = ?", (first,))
        conn.commit()
        assert [f.id for f in list_figures(conn, db.book.id, status="stale")] == [first]
        assert list_figures(conn, db.book.id, status="transcribed") == []
    finally:
        conn.close()


def list_figures_of(lib: Lib) -> list[Figure]:
    conn = lib.conn()
    try:
        return list_figures(conn, lib.book.id)
    finally:
        conn.close()


def test_figure_images_first_is_original_then_rows(db: Lib) -> None:
    fig = first_figure(db)
    original = TWO_IMAGES["graphics/a.png"]

    images = figure_images(fig, db.path)

    assert images == [fit(original), *figure_rows(original)]


CAPTIONED = (
    '<p>Intro.</p><p class="figure"><strong>Figure 3-1</strong></p>'
    '<p class="image"><img src="graphics/a.png"/></p>'
    '<p class="caption">Shell voicings in C</p><p>After.</p>'
)


def test_caption_kept_in_saved_text_and_searchable(tmp_path: Path) -> None:
    lib = build(tmp_path, CAPTIONED, {"graphics/a.png": png(200, 120)})
    fig = first_figure(lib)
    assert fig.caption == "Shell voicings in C"
    save_notes(lib, fig.id, kind="diagram", description="Four chords.", confidence="high")
    chunk = lib.chunks()[fig.sequences[0]]
    assert (
        chunk.content
        == "Figure 3-1 [diagram] Four chords. Shell voicings in C\nIn the text: After."
    )
    conn = lib.conn()
    try:
        hits = ChunkRepository(conn).search_fts("voicings", book_id=lib.book.id)
    finally:
        conn.close()
    assert any(r.id == chunk.id for r in hits)
    save_notes(lib, fig.id)
    lines = lib.chunks()[fig.sequences[0]].content.splitlines()
    assert lines[1] == "Shell voicings in C" and lines[2].startswith("D-7:")


def test_unreadable_cache_file_gives_reindex_hint(db: Lib) -> None:
    fig = first_figure(db)
    image_path(db.book.id, fig.image_hash, fig.media_type, db.path).write_bytes(b"garbage")

    with pytest.raises(FigureError) as err:
        figure_images(fig, db.path)
    assert "Figure 3-1" in str(err.value)
    assert str(err.value).endswith(f"run mnemo reindex --book {db.book.id}")


def test_save_rejects_kind_unknown(db: Lib) -> None:
    fig = first_figure(db)
    with pytest.raises(FigureError, match="unknown"):
        save_notes(db, fig.id, kind="unknown", description="x", confidence="low")
    assert first_figure(db).transcribed_at is None


CITED = (
    '<p>Intro.</p><p class="figure"><strong>Figure 3-1</strong></p>'
    '<p class="image"><img src="graphics/a.png"/></p>'
    "<p>In Figure 3-1 the thumb plays the zygomorphic root.</p>"
)


class RecordingEmbedder:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed_one(self, text: str) -> list[float]:
        self.texts.append(text)
        return [1.0, 0.0]


def test_saved_chunk_ends_with_context_and_rendered_does_not(
    tmp_path: Path, memory_vectors: MemoryVectors, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = build(tmp_path, CITED, {"graphics/a.png": png(200, 120)})
    fig = first_figure(lib)
    chunk_id = lib.chunks()[fig.sequences[0]].id
    memory_vectors.add([chunk_id], [[0.0, 1.0]], [{"book_id": lib.book.id}], ["old"])
    embedder = RecordingEmbedder()
    monkeypatch.setattr("mnemo.embeddings.Embedder", lambda: embedder)

    save_notes(lib, fig.id, embed=True)

    saved = first_figure(lib)
    context = "In Figure 3-1 the thumb plays the zygomorphic root."
    assert saved.rendered is not None and context not in saved.rendered
    chunk = lib.chunks()[fig.sequences[0]]
    assert chunk.content == f"{saved.rendered}\nIn the text: {context}"
    assert embedder.texts == [chunk.content]
    conn = lib.conn()
    try:
        hits = ChunkRepository(conn).search_fts("zygomorphic", book_id=lib.book.id)
    finally:
        conn.close()
    assert chunk.id in [r.id for r in hits]


GRIDS = {
    "grids": [
        {
            "name": "Bossa: 4",
            "style": "Bossa Nova",
            "time_signature": "4/4",
            "steps": 16,
            "rows": [{"instrument": "BD", "hits": [15, 1, 7, 9]}],
            "confidence": "high",
        },
        {
            "name": "Bossa: 5",
            "time_signature": "4/4",
            "steps": 16,
            "rows": [{"instrument": "RS", "hits": [1, 3, 7, 9]}],
            "confidence": "medium",
        },
    ]
}


def save_grids(lib: Lib, figure_id: str, **overrides: Any) -> str:
    args: dict[str, Any] = {"kind": "drum_grid", "description": "", "transcription": GRIDS}
    return save_notes(lib, figure_id, **(args | overrides))


def test_save_drum_grid(db: Lib) -> None:
    fig = first_figure(db)
    save_grids(db, fig.id)

    saved = first_figure(db)
    assert saved.kind == "drum_grid" and saved.confidence == "medium"
    assert saved.transcription is not None
    assert saved.transcription["grids"][0]["rows"][0]["hits"] == [1, 7, 9, 15]
    chunk = db.chunks()[fig.sequences[0]]
    assert chunk.content_type == ContentType.NOTATION
    assert chunk.content == f"{saved.rendered}\nIn the text: Prose after Figure 3-1."
    assert "  BD: 1 7 9 15" in chunk.content
    conn = db.conn()
    try:
        hits = ChunkRepository(conn).search_fts(
            "Bossa", book_id=db.book.id, content_type=ContentType.NOTATION
        )
    finally:
        conn.close()
    assert chunk.id in [r.id for r in hits]


def test_save_drum_grid_with_flams(db: Lib) -> None:
    rows = [
        {"instrument": "SD", "hits": [5, 9, 13], "flams": [13, 9]},
        {"instrument": "BD", "hits": [1, 9]},
    ]
    body = {"grids": [{"name": "Break: 1", "steps": 16, "rows": rows, "confidence": "high"}]}
    save_grids(db, first_figure(db).id, transcription=body)

    saved = first_figure(db)
    assert saved.transcription is not None and saved.rendered is not None
    assert saved.transcription["grids"][0]["rows"][0]["flams"] == [9, 13]
    assert saved.rendered.splitlines()[-2:] == ["  SD: 5 9 13 (flam: 9 13)", "  BD: 1 9"]
    conn = db.conn()
    try:
        found = ChunkRepository(conn).search_fts('"SD: 5 9 13"', book_id=db.book.id)
    finally:
        conn.close()
    assert db.chunks()[first_figure(db).sequences[0]].id in [r.id for r in found]


def test_save_drum_grid_requires_transcription(db: Lib) -> None:
    with pytest.raises(FigureError, match="drum_grid"):
        save_grids(db, first_figure(db).id, transcription=None)


def test_save_drum_grid_with_notation_body_rejected(db: Lib) -> None:
    with pytest.raises(FigureError, match="grids"):
        save_grids(db, first_figure(db).id, transcription=NOTES)
    assert first_figure(db).kind == "unknown"


def test_resave_drum_grid_as_diagram_resets_content_type(db: Lib) -> None:
    fig = first_figure(db)
    save_grids(db, fig.id)
    save_notes(
        db, fig.id, kind="diagram", transcription=None, description="A grid", confidence="high"
    )
    assert db.chunks()[fig.sequences[0]].content_type == ContentType.FIGURE
