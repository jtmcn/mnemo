"""Figures stored at ingest, cached on disk, and kept through reindex."""

from __future__ import annotations

import shutil
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from mnemo import ingest as ingest_module
from mnemo.figures.cache import image_path
from mnemo.figures.text import placeholder_text
from mnemo.ingest import remove_book
from mnemo.models import Book, Chunk, ContentType
from mnemo.services.book_service import intake, reindex
from mnemo.services.summary_service import save_section_summary
from mnemo.storage import (
    ChunkRepository,
    Figure,
    FigureRepository,
    SummaryRepository,
    get_connection,
)
from tests.fixtures.epub_factory import create_test_epub

RENDERED = "Figure 3-1 [notation C4 E4 G4]"


def png(width: int, height: int, shade: int = 255) -> bytes:
    out = BytesIO()
    Image.new("L", (width, height), shade).save(out, format="PNG")
    return out.getvalue()


def figure_html(*items: tuple[str, str]) -> str:
    parts = ["<p>Intro prose before the figures.</p>"]
    for label, src in items:
        parts.append(f'<p class="figure"><strong>{label}</strong></p>')
        parts.append(f'<p class="image"><img src="{src}"/></p>')
        parts.append(f"<p>Prose after {label}.</p>")
    return "".join(parts)


def cited(text: str, label: str = "Figure 3-1") -> str:
    """text as a chunk of a figure_html figure, with the prose that cites it."""
    return f"{text}\nIn the text: Prose after {label}."


TWO_FIGURES = figure_html(("Figure 3-1", "graphics/a.png"), ("Figure 3-2", "graphics/b.png"))
TWO_IMAGES = {"graphics/a.png": png(200, 120), "graphics/b.png": png(300, 150)}


def write_epub(path: Path, content: str, images: dict[str, bytes], title: str = "Jazz") -> Path:
    return create_test_epub(
        title=title,
        chapters=[{"title": "Chapter 3", "content": content}],
        output_path=path,
        images=images,
    )


def ingest(path: Path, db: Path) -> Book:
    outcome = intake(path, embed=False, db_path=db, chroma_path=db.parent / "chroma")
    assert outcome.book is not None, outcome
    return outcome.book


def run_reindex(book_ids: list[str], db: Path):
    return reindex(book_ids=book_ids, embed=False, db_path=db, chroma_path=db.parent / "chroma")


def figures_of(book_id: str, db: Path) -> list[Figure]:
    conn = get_connection(db)
    try:
        return FigureRepository(conn).list_by_book(book_id)
    finally:
        conn.close()


def chunk_at(book_id: str, sequence: int, db: Path) -> Chunk:
    conn = get_connection(db)
    try:
        return ChunkRepository(conn).get_by_book(book_id)[sequence]
    finally:
        conn.close()


def transcribe(
    fig: Figure,
    db: Path,
    at: str = "2026-12-18T10:00:00Z",
    rendered: str = RENDERED,
    kind: str = "notation",
) -> None:
    conn = get_connection(db)
    try:
        FigureRepository(conn).save_transcription(
            fig.id,
            kind=kind,
            transcription={"events": []},
            rendered=rendered,
            confidence="high",
            transcribed_by="test",
            prompt_version="transcribe-figures/1",
            transcribed_at=at,
        )
        for seq in fig.sequences:
            conn.execute(
                "UPDATE chunks SET content = ?, content_type = ? "
                "WHERE book_id = ? AND sequence = ?",
                (rendered, ContentType.NOTATION.value, fig.book_id, seq),
            )
        conn.commit()
    finally:
        conn.close()


def test_ingest_stores_one_row_per_image_and_caches_it(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    book = ingest(write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES), db)

    figs = figures_of(book.id, db)
    assert [f.label for f in figs] == ["Figure 3-1", "Figure 3-2"]
    assert [f.href for f in figs] == ["graphics/a.png", "graphics/b.png"]
    assert (figs[0].width, figs[0].height) == (200, 120)
    assert figs[0].section_path == ["Chapter 3"]
    for f in figs:
        [seq] = f.sequences
        chunk = chunk_at(book.id, seq, db)
        assert chunk.content_type == ContentType.FIGURE
        assert chunk.content == cited(placeholder_text(f.label, ""), f.label)
    cached = image_path(book.id, figs[0].image_hash, "image/png", db)
    assert cached.exists()
    assert cached.read_bytes() == TWO_IMAGES["graphics/a.png"]
    assert cached.parent == tmp_path / "figures" / book.id


def test_repeated_image_is_one_row_with_two_sequences(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    html = figure_html(("Figure 3-1", "graphics/a.png"), ("Figure 3-9", "graphics/a.png"))
    book = ingest(write_epub(tmp_path / "b.epub", html, {"graphics/a.png": png(200, 120)}), db)

    figs = figures_of(book.id, db)
    assert len(figs) == 1 and len(figs[0].sequences) == 2
    for seq in figs[0].sequences:
        assert chunk_at(book.id, seq, db).content_type == ContentType.FIGURE


def test_reindex_keeps_transcription_and_figure_id(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    book = ingest(write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES), db)
    fig = figures_of(book.id, db)[0]
    transcribe(fig, db)

    [row] = run_reindex([book.id], db).rows
    assert row.status == "success"

    conn = get_connection(db)
    after = FigureRepository(conn).get(fig.id)
    conn.close()
    assert after is not None
    assert after.rendered == RENDERED and after.kind == "notation" and not after.stale
    assert after.transcription == {"events": []}
    chunk = chunk_at(book.id, after.sequences[0], db)
    assert chunk.content == cited(RENDERED) and chunk.content_type == ContentType.NOTATION
    other = figures_of(book.id, db)[1]
    assert chunk_at(book.id, other.sequences[0], db).content_type == ContentType.FIGURE


def test_reindex_with_changed_image_marks_stale_and_emits_placeholder(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    path = write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES)
    book = ingest(path, db)
    fig = figures_of(book.id, db)[0]
    transcribe(fig, db)
    write_epub(path, TWO_FIGURES, {**TWO_IMAGES, "graphics/a.png": png(200, 120, shade=0)})

    # Twice: a stale row must not hand its old text back once its hash is current.
    for _ in range(2):
        run_reindex([book.id], db)
        conn = get_connection(db)
        after = FigureRepository(conn).get(fig.id)
        conn.close()
        assert after is not None and after.stale
        assert after.rendered == RENDERED and after.transcription == {"events": []}
        assert after.image_hash != fig.image_hash
        chunk = chunk_at(book.id, after.sequences[0], db)
        assert chunk.content == cited(placeholder_text("Figure 3-1", ""))
        assert chunk.content_type == ContentType.FIGURE
        assert image_path(book.id, after.image_hash, "image/png", db).exists()
        assert not image_path(book.id, fig.image_hash, "image/png", db).exists()


def test_reindex_drops_rows_and_files_for_removed_images(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    path = write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES)
    book = ingest(path, db)
    gone = figures_of(book.id, db)[1]
    write_epub(path, figure_html(("Figure 3-1", "graphics/a.png")), TWO_IMAGES)

    [row] = run_reindex([book.id], db).rows

    assert row.figures == 1
    assert [f.href for f in figures_of(book.id, db)] == ["graphics/a.png"]
    assert not image_path(book.id, gone.image_hash, "image/png", db).exists()


def test_reindex_restores_a_cache_file_deleted_by_hand(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    book = ingest(write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES), db)
    cached = image_path(book.id, figures_of(book.id, db)[0].image_hash, "image/png", db)
    cached.unlink()

    run_reindex([book.id], db)

    assert cached.exists()


def test_byte_twins_merge_keeping_the_transcribed_row(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    older_file = write_epub(tmp_path / "older.epub", TWO_FIGURES, TWO_IMAGES, title="Older")
    newer_file = write_epub(
        tmp_path / "newer.epub", TWO_FIGURES + "<p>Second edition.</p>", TWO_IMAGES, title="Newer"
    )
    older = ingest(older_file, db)
    newer = ingest(newer_file, db)
    twin_fig = figures_of(newer.id, db)[0]
    transcribe(twin_fig, db)
    shutil.copy(newer_file, older_file)

    rows = {r.book_id: r for r in run_reindex([older.id], db).rows}

    assert rows[older.id].status == "success" and rows[newer.id].status == "merged"
    figs = figures_of(older.id, db)
    assert [f.href for f in figs] == ["graphics/a.png", "graphics/b.png"]
    assert figs[0].id == twin_fig.id and figs[0].rendered == RENDERED
    assert chunk_at(older.id, figs[0].sequences[0], db).content == cited(RENDERED)
    assert not (tmp_path / "figures" / newer.id).exists()
    assert image_path(older.id, figs[0].image_hash, "image/png", db).exists()


def test_byte_twins_both_transcribed_keep_the_newer(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    older_file = write_epub(tmp_path / "older.epub", TWO_FIGURES, TWO_IMAGES, title="Older")
    newer_file = write_epub(
        tmp_path / "newer.epub", TWO_FIGURES + "<p>Second edition.</p>", TWO_IMAGES, title="Newer"
    )
    older = ingest(older_file, db)
    newer = ingest(newer_file, db)
    transcribe(figures_of(older.id, db)[0], db, at="2026-12-01T00:00:00Z", rendered="old take")
    twin_fig = figures_of(newer.id, db)[0]
    transcribe(twin_fig, db, at="2026-12-18T00:00:00Z", rendered="new take")
    shutil.copy(newer_file, older_file)

    run_reindex([older.id], db)

    fig = figures_of(older.id, db)[0]
    assert fig.id == twin_fig.id and fig.rendered == "new take"
    assert chunk_at(older.id, fig.sequences[0], db).content == cited("new take")


def test_repeated_image_keeps_its_transcription_in_both_chunks(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    html = figure_html(("Figure 3-1", "graphics/a.png"), ("Figure 3-9", "graphics/a.png"))
    book = ingest(write_epub(tmp_path / "b.epub", html, {"graphics/a.png": png(200, 120)}), db)
    transcribe(figures_of(book.id, db)[0], db)

    run_reindex([book.id], db)

    [fig] = figures_of(book.id, db)
    assert len(fig.sequences) == 2
    for seq in fig.sequences:
        chunk = chunk_at(book.id, seq, db)
        assert chunk.content == cited(RENDERED) and chunk.content_type == ContentType.NOTATION


def test_cache_write_failure_does_not_undo_the_ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(ingest_module, "write_image", fail)
    db = tmp_path / "m.db"
    path = write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES)

    outcome = intake(path, embed=False, db_path=db, chroma_path=tmp_path / "chroma")

    assert outcome.status == "added" and outcome.book is not None
    assert len(figures_of(outcome.book.id, db)) == 2


def test_remove_book_deletes_cache_dir(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    book = ingest(write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES), db)
    assert (tmp_path / "figures" / book.id).is_dir()

    assert remove_book(book.id, db_path=db, chroma_path=tmp_path / "chroma")

    assert not (tmp_path / "figures" / book.id).exists()


def test_reindex_report_counts_figures_and_stale_summaries(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    path = write_epub(tmp_path / "b.epub", "<p>Plain prose, no figures yet.</p>", {})
    book = ingest(path, db)
    conn = get_connection(db)
    chunk_repo = ChunkRepository(conn)
    last = len(chunk_repo.get_by_book(book.id)) - 1
    save_section_summary(
        book.id,
        "nonfiction",
        [],
        "Whole book",
        0,
        last,
        "A summary.",
        chunk_repo=chunk_repo,
        summary_repo=SummaryRepository(conn),
    )
    conn.close()
    write_epub(path, TWO_FIGURES, TWO_IMAGES)

    [row] = run_reindex([book.id], db).rows

    assert row.figures == 2 and row.stale_summaries == 1


def test_reindex_report_counts_only_newly_stale_summaries(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    path = write_epub(tmp_path / "b.epub", "<p>Plain prose, no figures yet.</p>", {})
    book = ingest(path, db)
    conn = get_connection(db)
    chunk_repo = ChunkRepository(conn)
    last = len(chunk_repo.get_by_book(book.id)) - 1
    for kind in ("fiction", "nonfiction"):
        save_section_summary(
            book.id,
            kind,
            [],
            "Whole book",
            0,
            last,
            "A summary.",
            chunk_repo=chunk_repo,
            summary_repo=SummaryRepository(conn),
        )
    conn.execute("UPDATE section_summaries SET content_fingerprint = 'old' WHERE kind = 'fiction'")
    conn.commit()
    conn.close()
    write_epub(path, TWO_FIGURES, TWO_IMAGES)

    [row] = run_reindex([book.id], db).rows

    assert row.stale_summaries == 1


def test_caption_survives_save_and_reindex(tmp_path: Path) -> None:
    from mnemo.services.figure_service import save_transcription

    html = (
        '<p>Intro.</p><p class="figure"><strong>Figure 3-1</strong></p>'
        '<p class="image"><img src="graphics/a.png"/></p>'
        '<p class="caption">Shell voicings in C</p><p>After.</p>'
    )
    db = tmp_path / "m.db"
    book = ingest(write_epub(tmp_path / "b.epub", html, {"graphics/a.png": png(200, 120)}), db)
    [fig] = figures_of(book.id, db)
    conn = get_connection(db)
    try:
        save_transcription(
            conn,
            book.id,
            fig.id,
            kind="photo",
            description="A piano.",
            transcription=None,
            confidence="high",
            transcribed_by="t",
            prompt_version="p",
            embed=False,
            chroma_path=None,
        )
    finally:
        conn.close()
    run_reindex([book.id], db)
    [after] = figures_of(book.id, db)
    assert after.caption == "Shell voicings in C"
    chunk = chunk_at(book.id, after.sequences[0], db)
    assert chunk.content == "Figure 3-1 [photo] A piano. Shell voicings in C\nIn the text: After."


def test_save_during_reindex_is_not_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mnemo.chunking import Chunker
    from mnemo.services.figure_service import save_transcription

    db = tmp_path / "m.db"
    book = ingest(write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES), db)
    target = figures_of(book.id, db)[0]
    chunk = Chunker.chunk
    pending = [True]

    def racing(self, book_id, blocks):
        # A save on another connection lands between the reindex's read and its write.
        if pending:
            pending.clear()
            conn = get_connection(db)
            try:
                save_transcription(
                    conn,
                    book.id,
                    target.id,
                    kind="diagram",
                    description="Saved mid-reindex.",
                    transcription=None,
                    confidence="high",
                    transcribed_by="t",
                    prompt_version="p",
                    embed=False,
                    chroma_path=None,
                )
            finally:
                conn.close()
        return chunk(self, book_id, blocks)

    monkeypatch.setattr(Chunker, "chunk", racing)
    [row] = run_reindex([book.id], db).rows
    assert row.status == "success"
    after = figures_of(book.id, db)[0]
    assert after.id == target.id and after.transcribed_at is not None
    assert after.rendered == "Figure 3-1 [diagram] Saved mid-reindex."
    assert chunk_at(book.id, after.sequences[0], db).content == cited(after.rendered)


def test_merge_prefers_a_current_reading_over_a_newer_stale_one() -> None:
    from mnemo.figures.carry import merge_previous

    def row(book_id: str, at: str, stale: bool) -> Figure:
        return Figure(
            id=f"{book_id}-fig",
            book_id=book_id,
            href="graphics/a.png",
            image_hash="h",
            width=1,
            height=1,
            media_type="image/png",
            label="Figure 1",
            section_path=[],
            sequences=[0],
            rendered="text",
            transcribed_at=at,
            stale=stale,
        )

    current = row("aaaaaa", "2026-12-01T00:00:00Z", stale=False)
    newer_stale = row("bbbbbb", "2026-12-18T00:00:00Z", stale=True)
    assert merge_previous([newer_stale, current], "bbbbbb")["graphics/a.png"] is current


def test_reindex_repairs_a_corrupt_cached_image(tmp_path: Path) -> None:
    from mnemo.services.figure_service import figure_images

    db = tmp_path / "m.db"
    book = ingest(write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES), db)
    fig = figures_of(book.id, db)[0]
    path = image_path(book.id, fig.image_hash, fig.media_type, db)
    path.write_bytes(b"garbage")

    run_reindex([book.id], db)

    assert path.read_bytes() == TWO_IMAGES["graphics/a.png"]
    assert figure_images(figures_of(book.id, db)[0], db)


CITED = (
    '<p>Intro.</p><p class="figure"><strong>Figure 3-1</strong></p>'
    '<p class="image"><img src="graphics/a.png"/></p>'
    "<p>Figure 3-1 shows a {word} voicing. Unrelated prose.</p>"
)


def test_placeholder_chunk_ends_with_the_citing_sentences(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    html = CITED.format(word="shell")
    book = ingest(write_epub(tmp_path / "b.epub", html, {"graphics/a.png": png(200, 120)}), db)
    [fig] = figures_of(book.id, db)
    assert fig.context == "Figure 3-1 shows a shell voicing."
    chunk = chunk_at(book.id, fig.sequences[0], db)
    assert chunk.content == (
        placeholder_text("Figure 3-1", "") + "\nIn the text: Figure 3-1 shows a shell voicing."
    )


def test_reindex_refreshes_context_and_recomposes_a_carried_transcription(
    tmp_path: Path,
) -> None:
    db = tmp_path / "m.db"
    path = tmp_path / "b.epub"
    images = {"graphics/a.png": png(200, 120)}
    book = ingest(write_epub(path, CITED.format(word="shell"), images), db)
    [fig] = figures_of(book.id, db)
    transcribe(fig, db)
    write_epub(path, CITED.format(word="rootless"), images)

    run_reindex([book.id], db)

    [after] = figures_of(book.id, db)
    assert after.rendered == RENDERED
    assert after.context == "Figure 3-1 shows a rootless voicing."
    chunk = chunk_at(book.id, after.sequences[0], db)
    assert chunk.content == f"{RENDERED}\nIn the text: Figure 3-1 shows a rootless voicing."
    assert chunk.content.count("In the text:") == 1


def test_reindex_keeps_drum_grid_notation(tmp_path: Path) -> None:
    db = tmp_path / "m.db"
    book = ingest(write_epub(tmp_path / "b.epub", TWO_FIGURES, TWO_IMAGES), db)
    fig = figures_of(book.id, db)[0]
    grid = "Image 1 [drum grid; confidence high]\nBossa: 4 (4/4, 16 steps)\n  BD: 1 7 9 15"
    transcribe(fig, db, rendered=grid, kind="drum_grid")

    run_reindex([book.id], db)

    chunk = chunk_at(book.id, fig.sequences[0], db)
    assert chunk.content_type == ContentType.NOTATION
    assert chunk.content == cited(grid)
