"""Tests for the figures table, its migration and FigureRepository."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from mnemo.models import Book
from mnemo.storage import Figure, FigureRepository
from mnemo.storage.database import get_connection, init_db
from mnemo.storage.migrations import _migration_012_add_figures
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


def test_migration_012_matches_fresh_schema(tmp_path: Path):
    init_db(tmp_path / "fresh.db")
    legacy = sqlite3.connect(tmp_path / "legacy.db")
    legacy.execute("CREATE TABLE books (id TEXT PRIMARY KEY)")
    _migration_012_add_figures(legacy)

    def shape(c: sqlite3.Connection):
        return (
            c.execute("PRAGMA table_info(figures)").fetchall(),
            c.execute("PRAGMA foreign_key_list(figures)").fetchall(),
            sorted(r[1] for r in c.execute("PRAGMA index_list(figures)")),
        )

    with sqlite3.connect(tmp_path / "fresh.db") as fresh:
        assert shape(legacy) == shape(fresh)
    legacy.close()
