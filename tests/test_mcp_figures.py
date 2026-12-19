"""Tests for the figure MCP tools."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastmcp.utilities.types import Image

from mnemo.figures.cache import image_path
from mnemo.mcp.server import mcp
from mnemo.mcp.tools_figures import (
    _get_figure_impl,
    _list_figures_impl,
    _save_figure_transcription_impl,
)
from tests.test_figure_service import GRIDS, NOTES, Lib, build, first_figure
from tests.test_figures_ingest import TWO_FIGURES, TWO_IMAGES, png


@pytest.fixture
def db(tmp_path: Path) -> Lib:
    return build(tmp_path, TWO_FIGURES, TWO_IMAGES)


async def test_figure_tools_are_registered() -> None:
    names = {t.name for t in await mcp.list_tools()}
    assert {"list_figures", "get_figure", "save_figure_transcription"} <= names


async def test_save_tool_offers_only_savable_kinds() -> None:
    tool = next(t for t in await mcp.list_tools() if t.name == "save_figure_transcription")
    assert tool.parameters["properties"]["kind"]["enum"] == [
        "notation",
        "drum_grid",
        "diagram",
        "photo",
        "other",
    ]


def _save(lib: Lib, figure_id: str, **overrides):
    args = {"kind": "notation", "description": "voicings", "transcription": NOTES}
    args.update(overrides)
    conn = lib.conn()
    try:
        return _save_figure_transcription_impl(lib.book.id, figure_id, conn=conn, **args)
    finally:
        conn.close()


def test_list_figures_table_and_summary(db: Lib) -> None:
    fig = first_figure(db)
    conn = db.conn()
    try:
        out = _list_figures_impl(db.book.id, conn=conn)
        only = _list_figures_impl(db.book.id, status="transcribed", conn=conn)
    finally:
        conn.close()
    assert "| ID | Label | Seq | Section | Kind | Status | Confidence |" in out
    assert fig.id in out and "Figure 3-1" in out
    assert "2 figures: 2 unknown; 0 transcribed, 2 untranscribed, 0 stale" in out
    assert only == "No figures found."


def test_list_figures_rejects_bad_book_id(db: Lib) -> None:
    conn = db.conn()
    try:
        assert _list_figures_impl("abc", conn=conn).startswith("Error:")
    finally:
        conn.close()


def test_get_figure_returns_header_then_images(db: Lib) -> None:
    fig = first_figure(db)
    conn = db.conn()
    try:
        parts = _get_figure_impl(db.book.id, fig.id, conn=conn, db_path=db.path)
    finally:
        conn.close()
    assert isinstance(parts[0], str) and len(parts) >= 2
    assert all(isinstance(p, Image) for p in parts[1:])


def test_get_figure_header_has_id_and_no_prose(db: Lib) -> None:
    fig = first_figure(db)
    _save(db, fig.id, transcription=NOTES)
    conn = db.conn()
    try:
        parts = _get_figure_impl(db.book.id, "Figure 3-1", conn=conn, db_path=db.path)
    finally:
        conn.close()
    header = parts[0]
    assert isinstance(header, str)
    assert fig.id in header and "Figure 3-1" in header and "D-7: F3 A3 C4 E4" in header
    assert "Play it." not in header


def test_get_figure_missing_cache_file_is_one_error_string(db: Lib) -> None:
    fig = first_figure(db)
    image_path(fig.book_id, fig.image_hash, fig.media_type, db.path).unlink()
    conn = db.conn()
    try:
        parts = _get_figure_impl(db.book.id, fig.id, conn=conn, db_path=db.path)
    finally:
        conn.close()
    [msg] = parts
    assert isinstance(msg, str) and msg.startswith("Error:") and "reindex" in msg


def test_get_figure_unknown_ref(db: Lib) -> None:
    conn = db.conn()
    try:
        parts = _get_figure_impl(db.book.id, "Figure 9-9", conn=conn, db_path=db.path)
    finally:
        conn.close()
    assert parts == [f"Error: No figure Figure 9-9 in book {db.book.id}"]


def test_save_tool_saves_and_reports(db: Lib) -> None:
    fig = first_figure(db)
    out = _save(db, fig.id)
    assert out.startswith("Saved Figure 3-1 as notation")
    assert "\n" not in out


def test_save_tool_reports_validation_error(db: Lib) -> None:
    out = _save(db, first_figure(db).id, transcription={"staves": [], "events": []})
    assert out.startswith("Error:")


def test_save_tool_validation_error_is_one_line(db: Lib) -> None:
    bad = {
        "staves": [{"clef": "treble", "key_signature": "C"}],
        "events": [
            {"bar": 1, "symbol": "x", "chord_notes": ["H4"], "confidence": "high"},
            {"bar": 0},
        ],
    }
    out = _save(db, first_figure(db).id, transcription=bad)
    assert out.startswith("Error: invalid transcription: ")
    assert "\n" not in out and "H4" in out and "[type=" not in out
    assert out == (
        "Error: invalid transcription: events.0: not a note name: 'H4'; "
        "events.1.confidence: Field required"
    )


def test_save_tool_unknown_figure(db: Lib) -> None:
    assert _save(db, "nope").startswith("Error: Figure nope not found")


@pytest.mark.parametrize("book_id", ["", "abc"])
def test_save_tool_rejects_bad_book_id(db: Lib, book_id: str) -> None:
    conn = db.conn()
    try:
        out = _save_figure_transcription_impl(book_id, "x", "other", "d", "high", conn=conn)
    finally:
        conn.close()
    assert out.startswith("Error: book_id")


def test_get_figure_header_shows_caption(tmp_path: Path) -> None:
    from tests.test_figure_service import CAPTIONED
    from tests.test_figures_ingest import png

    lib = build(tmp_path, CAPTIONED, {"graphics/a.png": png(200, 120)})
    conn = lib.conn()
    try:
        parts = _get_figure_impl(lib.book.id, "Figure 3-1", conn=conn, db_path=lib.path)
    finally:
        conn.close()
    assert isinstance(parts[0], str) and "Caption: Shell voicings in C" in parts[0]


def test_save_tool_reports_a_locked_database(db: Lib) -> None:
    fig = first_figure(db)
    holder = db.conn()
    holder.execute("BEGIN IMMEDIATE")
    conn = db.conn()
    conn.execute("PRAGMA busy_timeout = 10")
    try:
        msg = _save_figure_transcription_impl(
            db.book.id, fig.id, kind="notation", description="x", transcription=NOTES, conn=conn
        )
    finally:
        conn.close()
        holder.rollback()
        holder.close()
    assert msg.startswith("Error:") and "try again" in msg and "\n" not in msg


def test_get_figure_without_staves_says_no_rows(db: Lib) -> None:
    fig = first_figure(db)
    conn = db.conn()
    try:
        parts = _get_figure_impl(db.book.id, fig.id, conn=conn, db_path=db.path)
    finally:
        conn.close()
    assert len(parts) == 2 and isinstance(parts[0], str)
    assert parts[0].endswith("Images follow: the whole figure; no music rows found.")


def test_get_figure_header_leaves_out_the_citing_sentences(tmp_path: Path) -> None:
    html = (
        '<p class="figure"><strong>Figure 3-1</strong></p>'
        '<p class="image"><img src="graphics/a.png"/></p>'
        "<p>Figure 3-1 holds a quartal voicing.</p>"
    )
    lib = build(tmp_path, html, {"graphics/a.png": png(200, 120)})
    fig = first_figure(lib)
    _save(lib, fig.id, transcription=NOTES)
    conn = lib.conn()
    try:
        parts = _get_figure_impl(lib.book.id, fig.id, conn=conn, db_path=lib.path)
    finally:
        conn.close()
    assert isinstance(parts[0], str) and "D-7: F3 A3 C4 E4" in parts[0]
    assert "quartal" not in parts[0]
    assert (
        "In the text: Figure 3-1 holds a quartal voicing." in lib.chunks()[fig.sequences[0]].content
    )


def _header(lib: Lib, figure_id: str) -> str:
    conn = lib.conn()
    try:
        parts = _get_figure_impl(lib.book.id, figure_id, conn=conn, db_path=lib.path)
    finally:
        conn.close()
    assert isinstance(parts[0], str)
    return parts[0]


def _saved_json(header: str) -> object:
    lines = header.splitlines()
    return json.loads(lines[lines.index("Saved data (JSON):") + 1])


def test_get_figure_header_has_json_for_drum_grid(db: Lib) -> None:
    fig = first_figure(db)
    _save(db, fig.id, kind="drum_grid", description="", transcription=GRIDS)
    saved = first_figure(db)
    assert _saved_json(_header(db, fig.id)) == saved.transcription


def test_get_figure_header_has_json_for_notation(db: Lib) -> None:
    fig = first_figure(db)
    _save(db, fig.id)
    assert _saved_json(_header(db, fig.id)) == first_figure(db).transcription


def test_get_figure_header_no_json_for_diagram(db: Lib) -> None:
    fig = first_figure(db)
    _save(db, fig.id, kind="diagram", transcription=None, confidence="high")
    header = _header(db, fig.id)
    assert "Saved transcription:" in header and "Saved data (JSON):" not in header


def test_list_figures_filters_drum_grid(db: Lib) -> None:
    fig = first_figure(db)
    _save(db, fig.id, kind="drum_grid", description="", transcription=GRIDS)
    conn = db.conn()
    try:
        out = _list_figures_impl(db.book.id, kind="drum_grid", conn=conn)
        everything = _list_figures_impl(db.book.id, conn=conn)
    finally:
        conn.close()
    assert fig.id in out and "Figure 3-2" not in out
    assert "1 drum_grid" in everything
