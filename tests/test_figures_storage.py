"""Tests for the figures table, its migration and FigureRepository."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mnemo.models import Book
from mnemo.storage import Figure, FigureRepository
from mnemo.storage.database import get_connection, init_db
from mnemo.storage.migrations import (
    _migration_012_add_figures,
    _migration_013_add_figure_caption,
)
from mnemo.storage.repository import BookRepository


@pytest.fixture
def conn(tmp_path: Path):
    init_db(tmp_path / "m.db")
    connection = get_connection(tmp_path / "m.db")
    BookRepository(connection).add(Book(id="abc123", title="T", file_hash="a" * 64))
    yield connection
    connection.close()


_n = 0


def make_figure(**kw) -> Figure:
    global _n
    _n += 1
    base = {
        "id": f"fig{_n}",
        "book_id": "abc123",
        "href": f"g/{_n}.png",
        "image_hash": "h" * 64,
        "width": 100,
        "height": 80,
        "media_type": "image/png",
        "label": "Figure 1-1",
        "section_path": ["Ch 1"],
        "sequences": [1],
    }
    return Figure(**{**base, **kw})


def test_figures_round_trip_and_cascade(conn):
    repo = FigureRepository(conn)
    repo.add_many([make_figure(href="g/a.png", sequences=[4, 9])])
    [f] = repo.list_by_book("abc123")
    assert f.sequences == [4, 9] and f.kind == "unknown" and not f.stale
    assert f.section_path == ["Ch 1"] and f.transcription is None
    assert f.context == ""
    BookRepository(conn).delete("abc123")
    assert repo.list_by_book("abc123") == []


def test_href_is_unique_per_book(conn):
    repo = FigureRepository(conn)
    with pytest.raises(sqlite3.IntegrityError):
        repo.add_many([make_figure(href="g/a.png"), make_figure(href="g/a.png")])


def test_list_orders_by_first_sequence_and_get_and_find(conn):
    repo = FigureRepository(conn)
    late = make_figure(sequences=[20], label="Figure 2")
    early = make_figure(sequences=[3, 30], label="Figure 1")
    repo.add_many([late, early])
    assert [f.id for f in repo.list_by_book("abc123")] == [early.id, late.id]
    assert repo.get(early.id) == early
    assert repo.get("nope") is None
    assert [f.id for f in repo.find_by_label("abc123", "Figure 2")] == [late.id]
    assert repo.find_by_label("abc123", "Figure 9") == []


def test_save_transcription_clears_stale(conn):
    repo = FigureRepository(conn)
    fig = make_figure(stale=True)
    repo.add_many([fig])
    repo.save_transcription(
        fig.id,
        kind="notation",
        transcription={"staves": [["C4"]]},
        rendered="C4",
        confidence="high",
        transcribed_by="agent",
        prompt_version="transcribe-figures/1",
        transcribed_at="2026-12-18T00:00:00Z",
    )
    got = repo.get(fig.id)
    assert got is not None
    assert not got.stale and got.kind == "notation"
    assert got.transcription == {"staves": [["C4"]]}
    assert got.rendered == "C4" and got.confidence == "high"
    assert got.prompt_version == "transcribe-figures/1"


def test_migrations_012_and_013_match_fresh_schema(tmp_path: Path):
    init_db(tmp_path / "fresh.db")
    legacy = sqlite3.connect(tmp_path / "legacy.db")
    legacy.execute("CREATE TABLE books (id TEXT PRIMARY KEY)")
    _migration_012_add_figures(legacy)
    _migration_013_add_figure_caption(legacy)

    def shape(c: sqlite3.Connection):
        return (
            c.execute("PRAGMA table_info(figures)").fetchall(),
            c.execute("PRAGMA foreign_key_list(figures)").fetchall(),
            sorted(r[1] for r in c.execute("PRAGMA index_list(figures)")),
        )

    with sqlite3.connect(tmp_path / "fresh.db") as fresh:
        assert shape(legacy) == shape(fresh)
    legacy.close()


def test_caption_round_trips(conn):
    repo = FigureRepository(conn)
    fig = make_figure(caption="Shell voicings")
    repo.add_many([fig])
    got = repo.get(fig.id)
    assert got is not None and got.caption == "Shell voicings"


def test_init_db_adds_caption_to_a_v12_library(tmp_path: Path):
    db = tmp_path / "m.db"
    init_db(db)
    with sqlite3.connect(db) as c:
        c.execute("ALTER TABLE figures DROP COLUMN caption")
        c.execute("ALTER TABLE figures DROP COLUMN context")
        c.execute("UPDATE schema_version SET version = 12")
        c.execute(
            "INSERT INTO books (id, title, authors, file_hash, structure_source, added_at) "
            "VALUES ('abc123', 'T', '[]', 'h', 'toc', '2026-01-01')"
        )
        c.execute(
            "INSERT INTO figures (id, book_id, href, image_hash, width, height, media_type, "
            "label, section_path, sequences) VALUES "
            "('f1', 'abc123', 'a.png', 'h', 1, 1, 'image/png', 'Figure 1', '[]', '[0]')"
        )
    init_db(db)
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT caption, context FROM figures").fetchall() == [("", "")]
        assert c.execute("SELECT version FROM schema_version").fetchone() == (14,)


def test_context_round_trips(conn):
    repo = FigureRepository(conn)
    repo.add_many([make_figure(href="g/c.png", context="Figure 1-1 shows it.")])
    [f] = repo.list_by_book("abc123")
    assert f.context == "Figure 1-1 shows it."


def test_init_db_adds_context_to_a_v13_library_without_it(tmp_path: Path):
    # Early 5.7.0 development builds stamped 13 before migration 013 added context.
    db = tmp_path / "m.db"
    init_db(db)
    with sqlite3.connect(db) as c:
        c.execute("ALTER TABLE figures DROP COLUMN context")
        c.execute("UPDATE schema_version SET version = 13")
    init_db(db)
    with sqlite3.connect(db) as c:
        cols = {row[1] for row in c.execute("PRAGMA table_info(figures)")}
        assert "context" in cols
        assert c.execute("SELECT version FROM schema_version").fetchone() == (14,)
