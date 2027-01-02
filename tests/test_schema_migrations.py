"""Every legacy books table, once migrated by init_db, matches a fresh one."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mnemo.storage.database import init_db
from mnemo.storage.migrations import LATEST_VERSION, MIGRATIONS

# Shipped history, copied so that editing an old migration fails here. Never change it.
V0_BOOKS = """CREATE TABLE books (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, authors TEXT NOT NULL, isbn TEXT,
    file_hash TEXT UNIQUE NOT NULL, default_language TEXT,
    structure_source TEXT NOT NULL, added_at TEXT NOT NULL)"""
SHIPPED = [
    ["ALTER TABLE books ADD COLUMN epub_path TEXT"],
    ["ALTER TABLE books ADD COLUMN publisher TEXT"],
    ["ALTER TABLE books ADD COLUMN year TEXT"],
    ["ALTER TABLE books ADD COLUMN description TEXT"],
    [
        "ALTER TABLE books ADD COLUMN file_path TEXT",
        "UPDATE books SET file_path = epub_path WHERE epub_path IS NOT NULL",
    ],
    ["ALTER TABLE books ADD COLUMN collection TEXT"],
]
# The last level before schema_version existed.
PRE_VERSIONING = 6
BOOK = {
    "id": "abc123",
    "title": "T",
    "authors": "[]",
    "file_hash": "h",
    "structure_source": "toc",
    "added_at": "2026-01-01T00:00:00",
}
BOOK_PATH = "/library/t.epub"

CASES = [pytest.param(v, True, id=f"stamped-v{v}") for v in range(LATEST_VERSION + 1)] + [
    pytest.param(v, False, id=f"unversioned-v{v}") for v in range(PRE_VERSIONING + 1)
]


def _book_columns(path: Path) -> dict[str, tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute("PRAGMA table_info(books)").fetchall()
    # Migration 5 leaves epub_path in place by design.
    return {row[1]: tuple(row[2:]) for row in rows if row[1] != "epub_path"}


def _build_legacy_db(path: Path, level: int, stamped: bool) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(V0_BOOKS)
        for version in range(1, level + 1):
            if version <= len(SHIPPED):
                for sql in SHIPPED[version - 1]:
                    conn.execute(sql)
            else:
                dict(MIGRATIONS)[version](conn)
        book = dict(BOOK)
        if level:
            book["file_path" if level >= 5 else "epub_path"] = BOOK_PATH
        if stamped:
            conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (level,))
        conn.execute(
            f"INSERT INTO books ({', '.join(book)}) VALUES ({', '.join('?' * len(book))})",
            tuple(book.values()),
        )
        conn.commit()


@pytest.mark.parametrize(("level", "stamped"), CASES)
def test_legacy_library_migrates_to_the_fresh_schema(
    tmp_path: Path, level: int, stamped: bool
) -> None:
    fresh, legacy = tmp_path / "fresh.db", tmp_path / "legacy.db"
    init_db(fresh)
    _build_legacy_db(legacy, level, stamped)

    init_db(legacy)

    assert _book_columns(legacy) == _book_columns(fresh)
    want = {**BOOK, "file_path": BOOK_PATH if level else None}
    with closing(sqlite3.connect(legacy)) as conn:
        assert conn.execute("SELECT version FROM schema_version").fetchall() == [(LATEST_VERSION,)]
        rows = conn.execute(f"SELECT {', '.join(want)} FROM books").fetchall()
    assert rows == [tuple(want.values())]
