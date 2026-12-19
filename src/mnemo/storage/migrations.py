"""Schema migration framework for Mnemo SQLite database.

Replaces the try/except ALTER TABLE pattern with versioned,
numbered migration functions tracked by a schema_version table.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

# --- Migration functions ---
# Each receives a connection and applies exactly one schema change.
# The version gate ensures they only run when needed.


def _migration_001_add_epub_path(conn: sqlite3.Connection) -> None:
    """Add epub_path column to books table."""
    conn.execute("ALTER TABLE books ADD COLUMN epub_path TEXT")


def _migration_002_add_publisher(conn: sqlite3.Connection) -> None:
    """Add publisher column to books table."""
    conn.execute("ALTER TABLE books ADD COLUMN publisher TEXT")


def _migration_003_add_year(conn: sqlite3.Connection) -> None:
    """Add year column to books table."""
    conn.execute("ALTER TABLE books ADD COLUMN year TEXT")


def _migration_004_add_description(conn: sqlite3.Connection) -> None:
    """Add description column to books table."""
    conn.execute("ALTER TABLE books ADD COLUMN description TEXT")


def _migration_005_add_file_path(conn: sqlite3.Connection) -> None:
    """Add file_path column and migrate data from epub_path.

    The old epub_path column is intentionally left in place — SQLite before
    3.35 doesn't support DROP COLUMN, and leaving it avoids a table rebuild.
    """
    conn.execute("ALTER TABLE books ADD COLUMN file_path TEXT")
    conn.execute("UPDATE books SET file_path = epub_path WHERE epub_path IS NOT NULL")


def _migration_006_add_collection(conn: sqlite3.Connection) -> None:
    """Add collection column to books table for grouping related documents."""
    conn.execute("ALTER TABLE books ADD COLUMN collection TEXT")


def _migration_007_add_content_hash(conn: sqlite3.Connection) -> None:
    """Add content_hash column; NULL until the book is reindexed."""
    conn.execute("ALTER TABLE books ADD COLUMN content_hash TEXT")


def _migration_008_add_chunk_lead_in(conn: sqlite3.Connection) -> None:
    """Add lead_in to chunks: the prose lead-in before a listing or table."""
    # No columns means no table yet; init_db's CREATE makes it with lead_in.
    cols = {row[1] for row in conn.execute("PRAGMA table_info(chunks)")}
    if cols and "lead_in" not in cols:
        conn.execute("ALTER TABLE chunks ADD COLUMN lead_in INTEGER NOT NULL DEFAULT 0")


def _migration_009_add_summaries(conn: sqlite3.Connection) -> None:
    """Add section_summaries, book_overviews and reading_progress tables."""
    conn.executescript(
        """
CREATE TABLE IF NOT EXISTS section_summaries (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    section_path TEXT NOT NULL,
    label TEXT NOT NULL,
    start_sequence INTEGER NOT NULL,
    end_sequence INTEGER NOT NULL,
    content_fingerprint TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_section_summaries_book ON section_summaries(book_id, kind);
CREATE TABLE IF NOT EXISTS book_overviews (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    through_sequence INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_book_overviews_book ON book_overviews(book_id, kind);
CREATE TABLE IF NOT EXISTS reading_progress (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    section_path TEXT NOT NULL,
    through_sequence INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reading_progress_book ON reading_progress(book_id, kind);
"""
    )


def _migration_010_add_overview_fingerprint(conn: sqlite3.Connection) -> None:
    """Add through_fingerprint to book_overviews; '' means unverifiable (possibly stale)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(book_overviews)")}
    if cols and "through_fingerprint" not in cols:
        conn.execute(
            "ALTER TABLE book_overviews ADD COLUMN through_fingerprint TEXT NOT NULL DEFAULT ''"
        )


def _migration_011_add_position_fingerprint(conn: sqlite3.Connection) -> None:
    """Add through_fingerprint to reading_progress; '' means unverifiable."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(reading_progress)")}
    if cols and "through_fingerprint" not in cols:
        conn.execute(
            "ALTER TABLE reading_progress ADD COLUMN through_fingerprint TEXT NOT NULL DEFAULT ''"
        )


def _migration_012_add_figures(conn: sqlite3.Connection) -> None:
    """Add the figures table: one row per distinct image in a book."""
    conn.executescript(
        """
CREATE TABLE IF NOT EXISTS figures (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    href TEXT NOT NULL,
    image_hash TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    label TEXT NOT NULL,
    section_path TEXT NOT NULL,
    sequences TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'unknown',
    transcription TEXT,
    rendered TEXT,
    confidence TEXT,
    transcribed_by TEXT,
    prompt_version TEXT,
    transcribed_at TEXT,
    stale INTEGER NOT NULL DEFAULT 0,
    UNIQUE(book_id, href)
);
CREATE INDEX IF NOT EXISTS idx_figures_book ON figures(book_id);
"""
    )


def _migration_013_add_figure_caption(conn: sqlite3.Connection) -> None:
    """Add caption and context to figures; a fresh schema already has them."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(figures)")}
    if cols and "caption" not in cols:
        conn.execute("ALTER TABLE figures ADD COLUMN caption TEXT NOT NULL DEFAULT ''")
    if cols and "context" not in cols:
        conn.execute("ALTER TABLE figures ADD COLUMN context TEXT NOT NULL DEFAULT ''")


def _migration_014_add_figure_context(conn: sqlite3.Connection) -> None:
    """Add context to a library stamped 13 by a build whose 013 lacked it."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(figures)")}
    if cols and "context" not in cols:
        conn.execute("ALTER TABLE figures ADD COLUMN context TEXT NOT NULL DEFAULT ''")


# Ordered list of (version_number, migration_function)
MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _migration_001_add_epub_path),
    (2, _migration_002_add_publisher),
    (3, _migration_003_add_year),
    (4, _migration_004_add_description),
    (5, _migration_005_add_file_path),
    (6, _migration_006_add_collection),
    (7, _migration_007_add_content_hash),
    (8, _migration_008_add_chunk_lead_in),
    (9, _migration_009_add_summaries),
    (10, _migration_010_add_overview_fingerprint),
    (11, _migration_011_add_position_fingerprint),
    (12, _migration_012_add_figures),
    (13, _migration_013_add_figure_caption),
    (14, _migration_014_add_figure_context),
]

LATEST_VERSION: int = MIGRATIONS[-1][0]  # 14

# --- Version helpers ---


def _get_schema_version(conn: sqlite3.Connection) -> int:
    """Read current schema version. Returns 0 if no row exists."""
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    return row[0] if row else 0


def _set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    """Insert or update the schema version row."""
    existing = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
    if existing:
        conn.execute("UPDATE schema_version SET version = ?", (version,))
    else:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))


def _is_fresh_database(conn: sqlite3.Connection) -> bool:
    """Return True if database was just created (no book rows, all columns present)."""
    count = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    cols = {row[1] for row in conn.execute("PRAGMA table_info(books)")}
    return count == 0 and "content_hash" in cols


def _infer_legacy_version(conn: sqlite3.Connection) -> int:
    """Infer migration level of a legacy (pre-versioning) database by checking columns."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(books)")}
    if "collection" in cols:
        return 6
    if "file_path" in cols:
        return 5
    if "description" in cols:
        return 4
    if "year" in cols:
        return 3
    if "publisher" in cols:
        return 2
    if "epub_path" in cols:
        return 1
    return 0


# --- Public API ---


def ensure_schema_version(conn: sqlite3.Connection) -> None:
    """Create the schema_version table if it doesn't exist."""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    conn.commit()


def apply_pending_migrations(conn: sqlite3.Connection) -> None:
    """Apply all pending migrations in version order.

    For fresh databases: stamps at LATEST_VERSION without running migrations.
    For legacy databases: infers current version, applies pending, stamps.
    For versioned databases: skips already-applied migrations.
    """
    current = _get_schema_version(conn)

    if current == 0:
        # No version row — either fresh or legacy
        if _is_fresh_database(conn):
            _set_schema_version(conn, LATEST_VERSION)
            conn.commit()
            return
        else:
            # Legacy DB: infer version from column presence
            inferred = _infer_legacy_version(conn)
            _set_schema_version(conn, inferred)
            conn.commit()
            current = inferred

    # Apply any pending migrations
    for version, migration_fn in MIGRATIONS:
        if version > current:
            migration_fn(conn)
            _set_schema_version(conn, version)
            conn.commit()
