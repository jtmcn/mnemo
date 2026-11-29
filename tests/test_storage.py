"""Tests for SQLite storage layer.

Tests cover:
- Database initialization
- Book CRUD operations
- Chunk bulk insert and retrieval
- Cascade delete behavior
- FTS5 full-text search
- Duplicate detection
"""

from __future__ import annotations

import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mnemo.models import Book, Chunk, ContentType
from mnemo.storage.database import get_connection, init_db
from mnemo.storage.migrations import (
    _migration_009_add_summaries,
    _migration_010_add_overview_fingerprint,
    _migration_011_add_position_fingerprint,
)
from mnemo.storage.repository import BookRepository, ChunkRepository


@pytest.fixture
def db_path() -> Path:
    """Create a temporary database path."""
    with tempfile.TemporaryDirectory() as td:
        yield Path(td) / "test.db"


@pytest.fixture
def conn(db_path: Path):
    """Create and initialize a test database connection."""
    init_db(db_path)
    connection = get_connection(db_path)
    yield connection
    connection.close()


@pytest.fixture
def book_repo(conn) -> BookRepository:
    """Create a BookRepository instance."""
    return BookRepository(conn)


@pytest.fixture
def chunk_repo(conn) -> ChunkRepository:
    """Create a ChunkRepository instance."""
    return ChunkRepository(conn)


@pytest.fixture
def sample_book() -> Book:
    """Create a sample book for testing."""
    return Book(
        id="abc123",
        title="Test Book",
        authors=["Author One", "Author Two"],
        isbn="978-1234567890",
        file_hash="a" * 64,
        default_language="python",
        structure_source="toc",
        added_at=datetime.now(UTC),
    )


@pytest.fixture
def sample_chunks(sample_book: Book) -> list[Chunk]:
    """Create sample chunks for testing."""
    chunks = []
    for i in range(5):
        chunk = Chunk(
            id=str(uuid.uuid4()),
            book_id=sample_book.id,
            content=f"This is test content for chunk {i}. Python async programming.",
            content_type=ContentType.TEXT if i % 2 == 0 else ContentType.CODE,
            token_count=10 + i,
            section_path=["Part 1", f"Chapter {i + 1}"],
            sections=[f"Chapter {i + 1}"],
            language="python" if i % 2 == 1 else None,
            sequence=i,
        )
        chunks.append(chunk)

    # Set prev/next links
    for i, chunk in enumerate(chunks):
        if i > 0:
            chunk.prev_chunk_id = chunks[i - 1].id
        if i < len(chunks) - 1:
            chunk.next_chunk_id = chunks[i + 1].id

    return chunks


class TestDatabaseInitialization:
    """Tests for database schema initialization."""

    def test_init_db_creates_tables(self, db_path: Path):
        """init_db should create all required tables."""
        init_db(db_path)
        conn = get_connection(db_path)

        tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        table_names = [t["name"] for t in tables]

        assert "books" in table_names
        assert "chunks" in table_names
        assert "chunks_fts" in table_names

        conn.close()

    def test_init_db_creates_triggers(self, db_path: Path):
        """init_db should create FTS sync triggers."""
        init_db(db_path)
        conn = get_connection(db_path)

        triggers = conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
        trigger_names = [t["name"] for t in triggers]

        assert "chunks_ai" in trigger_names
        assert "chunks_ad" in trigger_names
        assert "chunks_au" in trigger_names

        conn.close()

    def test_init_db_creates_indexes(self, db_path: Path):
        """init_db should create performance indexes."""
        init_db(db_path)
        conn = get_connection(db_path)

        indexes = conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        index_names = [i["name"] for i in indexes]

        assert "idx_chunks_book_id" in index_names
        assert "idx_chunks_content_type" in index_names
        assert "idx_chunks_sequence" in index_names

        conn.close()

    def test_init_db_idempotent(self, db_path: Path):
        """init_db should be safe to call multiple times."""
        init_db(db_path)
        init_db(db_path)  # Should not raise

        conn = get_connection(db_path)
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        assert len([t for t in tables if t["name"] == "books"]) == 1
        conn.close()


class TestSchemaVersion:
    """Tests for schema_version table and migration versioning."""

    def test_fresh_db_has_schema_version(self, db_path: Path):
        """Fresh database should have a schema_version table."""

        init_db(db_path)
        conn = get_connection(db_path)
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        table_names = [t["name"] for t in tables]
        assert "schema_version" in table_names
        conn.close()

    def test_fresh_db_at_latest_version(self, db_path: Path):
        """Fresh database should be stamped at version 11 after init_db."""
        import sqlite3

        init_db(db_path)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT version FROM schema_version").fetchone()
        assert row is not None
        assert row[0] == 11
        conn.close()

    def test_versioned_db_idempotent(self, db_path: Path):
        """Calling init_db twice should leave schema_version = 10 with exactly one row."""
        import sqlite3

        init_db(db_path)
        init_db(db_path)
        conn = sqlite3.connect(db_path)
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == 11
        count = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
        assert count == 1
        conn.close()

    def test_legacy_db_gets_stamped(self, db_path: Path):
        """Legacy DB with all columns but no schema_version should be stamped at 4."""
        import sqlite3

        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.execute("""
            CREATE TABLE books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                authors TEXT NOT NULL,
                isbn TEXT,
                file_hash TEXT UNIQUE NOT NULL,
                default_language TEXT,
                structure_source TEXT NOT NULL,
                added_at TEXT NOT NULL,
                file_path TEXT,
                publisher TEXT,
                year TEXT,
                description TEXT
            )
        """)
        conn.execute(
            "INSERT INTO books VALUES "
            "('abc123','Title','[\"Author\"]',NULL,"
            "'a'*64,'python','toc','2026-01-01','/p',NULL,NULL,NULL)"
        )
        conn.commit()
        conn.close()

        init_db(db_path)
        conn = sqlite3.connect(db_path)
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == 11
        conn.close()

    def test_partial_legacy_db_migrated(self, db_path: Path):
        """Legacy DB missing columns should get them applied and be stamped at 4."""
        import sqlite3

        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.execute("""
            CREATE TABLE books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                authors TEXT NOT NULL,
                isbn TEXT,
                file_hash TEXT UNIQUE NOT NULL,
                default_language TEXT,
                structure_source TEXT NOT NULL,
                added_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE chunks (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,
                content TEXT NOT NULL,
                content_type TEXT NOT NULL,
                token_count INTEGER NOT NULL,
                section_path TEXT NOT NULL,
                sections TEXT NOT NULL,
                language TEXT,
                sequence INTEGER NOT NULL,
                prev_chunk_id TEXT,
                next_chunk_id TEXT
            )
        """)
        conn.execute("""
            CREATE VIRTUAL TABLE chunks_fts USING fts5(
                content,
                content=chunks,
                content_rowid=rowid
            )
        """)
        conn.commit()
        conn.close()

        init_db(db_path)
        conn = sqlite3.connect(db_path)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(books)")}
        assert "file_path" in columns
        assert "publisher" in columns
        assert "year" in columns
        assert "description" in columns
        assert "collection" in columns
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == 11
        conn.close()

    def test_migration_005_copies_epub_path_to_file_path(self, db_path: Path):
        """Migration 005 should copy epub_path data to file_path column."""
        import sqlite3

        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        # Create a DB at version 4 (has epub_path, publisher, year, description, but no file_path)
        conn.execute("""
            CREATE TABLE books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                authors TEXT NOT NULL,
                isbn TEXT,
                file_hash TEXT UNIQUE NOT NULL,
                default_language TEXT,
                structure_source TEXT NOT NULL,
                added_at TEXT NOT NULL,
                epub_path TEXT,
                publisher TEXT,
                year TEXT,
                description TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE chunks (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL,
                content TEXT NOT NULL,
                content_type TEXT NOT NULL,
                token_count INTEGER NOT NULL,
                section_path TEXT NOT NULL,
                sections TEXT NOT NULL,
                language TEXT,
                sequence INTEGER NOT NULL,
                prev_chunk_id TEXT,
                next_chunk_id TEXT
            )
        """)
        conn.execute("""
            CREATE VIRTUAL TABLE chunks_fts USING fts5(
                content, content=chunks, content_rowid=rowid
            )
        """)
        conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        conn.execute("INSERT INTO schema_version (version) VALUES (4)")
        conn.execute(
            "INSERT INTO books"
            " (id, title, authors, file_hash, structure_source, added_at, epub_path)"
            " VALUES ('abc123', 'Test', '[\"Author\"]',"
            " 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',"
            " 'toc', '2026-01-01', '/path/to/book.epub')"
        )
        conn.commit()
        conn.close()

        # Run init_db which applies migration 005
        init_db(db_path)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT file_path FROM books WHERE id = 'abc123'").fetchone()
        assert row[0] == "/path/to/book.epub"
        version = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == 11
        conn.close()


class TestMigration006Collection:
    """Tests for migration 006: collection column."""

    def test_migration_006_adds_collection_column(self, db_path: Path):
        """migration 006 adds collection TEXT column to books."""
        init_db(db_path)
        conn = get_connection(db_path)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(books)")}
        assert "collection" in cols

        conn.close()

    def test_fresh_db_has_collection_column(self, db_path: Path):
        """Fresh database includes collection in CREATE TABLE."""
        init_db(db_path)
        conn = get_connection(db_path)

        cols = {row[1] for row in conn.execute("PRAGMA table_info(books)")}
        assert "collection" in cols

        conn.close()

    def test_collection_column_is_nullable(self, db_path: Path):
        """collection column allows NULL values."""
        init_db(db_path)
        conn = get_connection(db_path)

        # Insert a book without collection
        conn.execute(
            """INSERT INTO books (id, title, authors, isbn, file_hash,
               default_language, structure_source, added_at)
               VALUES ('aaa111', 'Test', '[]', NULL, ?, NULL, 'toc', '2024-01-01T00:00:00')""",
            ("a" * 64,),
        )
        conn.commit()

        row = conn.execute("SELECT collection FROM books WHERE id = 'aaa111'").fetchone()
        assert row[0] is None

        conn.close()


class TestMigration007ContentHash:
    """Tests for migration 007: content_hash column."""

    def test_fresh_db_has_content_hash_column(self, db_path: Path):
        init_db(db_path)
        conn = get_connection(db_path)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(books)")}
        conn.close()
        assert "content_hash" in cols

    def test_empty_unversioned_v6_db_gets_the_column(self, db_path: Path):
        """An empty pre-versioning library must not be mistaken for a fresh one."""
        import sqlite3

        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.execute(
            """CREATE TABLE books (id TEXT PRIMARY KEY, title TEXT NOT NULL,
               authors TEXT NOT NULL, isbn TEXT, file_hash TEXT UNIQUE NOT NULL,
               default_language TEXT, structure_source TEXT NOT NULL,
               added_at TEXT NOT NULL, epub_path TEXT, publisher TEXT, year TEXT,
               description TEXT, file_path TEXT, collection TEXT)"""
        )
        conn.commit()
        conn.close()

        init_db(db_path)

        conn = get_connection(db_path)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(books)")}
        conn.close()
        assert "content_hash" in cols


class TestMigration008ChunkLeadIn:
    """Tests for migration 008: chunks.lead_in column."""

    def test_v7_library_gets_the_column_with_existing_chunks_at_zero(self, db_path: Path):
        import sqlite3

        init_db(db_path)
        conn = sqlite3.connect(db_path)
        conn.execute("DROP TABLE chunks")
        conn.execute(
            """CREATE TABLE chunks (id TEXT PRIMARY KEY, book_id TEXT NOT NULL,
               content TEXT NOT NULL, content_type TEXT NOT NULL,
               token_count INTEGER NOT NULL, section_path TEXT NOT NULL,
               sections TEXT NOT NULL, language TEXT, sequence INTEGER NOT NULL,
               prev_chunk_id TEXT, next_chunk_id TEXT)"""
        )
        conn.execute(
            "INSERT INTO chunks VALUES ('c1','abc123','x','code',1,'[]','[]',NULL,0,NULL,NULL)"
        )
        conn.execute("UPDATE schema_version SET version = 7")
        conn.commit()
        conn.close()

        init_db(db_path)

        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT lead_in FROM chunks").fetchall() == [(0,)]
        assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == 11
        conn.close()

    def test_lead_in_round_trips(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
        sample_chunks: list[Chunk],
    ):
        book_repo.add(sample_book)
        chunk = sample_chunks[0].model_copy(update={"lead_in": 12})
        chunk_repo.add_many([chunk])

        retrieved = chunk_repo.get(chunk.id)

        assert retrieved is not None
        assert retrieved.lead_in == 12


class TestGetByContentHash:
    def test_round_trip(self, book_repo: BookRepository, sample_book: Book):
        book = sample_book.model_copy(update={"content_hash": "c" * 64})
        book_repo.add(book)

        found = book_repo.get_by_content_hash("c" * 64)

        assert found is not None
        assert found.id == book.id
        assert found.content_hash == "c" * 64

    def test_get_by_content_hash_ignores_null(self, book_repo: BookRepository, sample_book: Book):
        book_repo.add(sample_book)  # content_hash is None

        assert book_repo.get_by_content_hash("") is None
        assert book_repo.get_by_content_hash("c" * 64) is None

    def test_oldest_entry_wins(self, book_repo: BookRepository, sample_book: Book):
        old = sample_book.model_copy(
            update={
                "id": "bbbbbb",
                "content_hash": "c" * 64,
                "added_at": datetime(2020, 1, 1, tzinfo=UTC),
            }
        )
        new = sample_book.model_copy(
            update={
                "id": "aaaaaa",
                "file_hash": "b" * 64,
                "content_hash": "c" * 64,
                "added_at": datetime(2024, 1, 1, tzinfo=UTC),
            }
        )
        book_repo.add(new)
        book_repo.add(old)

        found = book_repo.get_by_content_hash("c" * 64)

        assert found is not None and found.id == "bbbbbb"


class TestBookRepository:
    """Tests for BookRepository CRUD operations."""

    def test_add_book(self, book_repo: BookRepository, sample_book: Book):
        """add() should insert book into database."""
        result = book_repo.add(sample_book)

        assert result.id == sample_book.id
        assert book_repo.get(sample_book.id) is not None

    def test_get_book(self, book_repo: BookRepository, sample_book: Book):
        """get() should retrieve book by ID."""
        book_repo.add(sample_book)

        retrieved = book_repo.get(sample_book.id)

        assert retrieved is not None
        assert retrieved.id == sample_book.id
        assert retrieved.title == sample_book.title
        assert retrieved.authors == sample_book.authors
        assert retrieved.isbn == sample_book.isbn

    def test_get_nonexistent_book(self, book_repo: BookRepository):
        """get() should return None for nonexistent book."""
        assert book_repo.get("notfnd") is None

    def test_get_by_hash(self, book_repo: BookRepository, sample_book: Book):
        """get_by_hash() should find book by file_hash."""
        book_repo.add(sample_book)

        duplicate = book_repo.get_by_hash(sample_book.file_hash)

        assert duplicate is not None
        assert duplicate.id == sample_book.id

    def test_get_by_hash_not_found(self, book_repo: BookRepository):
        """get_by_hash() should return None when hash not found."""
        assert book_repo.get_by_hash("b" * 64) is None

    def test_list_all(self, book_repo: BookRepository, sample_book: Book):
        """list_all() should return all books."""
        book_repo.add(sample_book)

        # Add another book
        book2 = Book(
            id="def456",
            title="Second Book",
            authors=["Another Author"],
            file_hash="b" * 64,
            structure_source="inferred",
            added_at=datetime.now(UTC),
        )
        book_repo.add(book2)

        books = book_repo.list_all()

        assert len(books) == 2
        book_ids = [b.id for b in books]
        assert sample_book.id in book_ids
        assert book2.id in book_ids

    def test_delete_book(self, book_repo: BookRepository, sample_book: Book):
        """delete() should remove book from database."""
        book_repo.add(sample_book)
        assert book_repo.get(sample_book.id) is not None

        result = book_repo.delete(sample_book.id)

        assert result is True
        assert book_repo.get(sample_book.id) is None

    def test_delete_nonexistent_book(self, book_repo: BookRepository):
        """delete() should return False for nonexistent book."""
        result = book_repo.delete("notfnd")
        assert result is False

    def test_find_similar_title(self, book_repo: BookRepository):
        """find_similar_title() should find books with similar titles."""
        book1 = Book(
            id="abc123",
            title="Python Programming Guide",
            authors=["Author"],
            file_hash="a" * 64,
            structure_source="toc",
        )
        book2 = Book(
            id="def456",
            title="Python Programming Handbook",
            authors=["Author"],
            file_hash="b" * 64,
            structure_source="toc",
        )
        book3 = Book(
            id="cde789",
            title="JavaScript Basics",
            authors=["Author"],
            file_hash="c" * 64,
            structure_source="toc",
        )
        book_repo.add(book1)
        book_repo.add(book2)
        book_repo.add(book3)

        similar = book_repo.find_similar_title("Python Programming", threshold=0.6)

        assert len(similar) >= 2
        similar_ids = [b.id for b in similar]
        assert book1.id in similar_ids
        assert book2.id in similar_ids

    def test_duplicate_file_hash_rejected(self, book_repo: BookRepository, sample_book: Book):
        """Adding book with duplicate file_hash should raise IntegrityError."""
        import sqlite3

        book_repo.add(sample_book)

        duplicate = Book(
            id="ddd123",
            title="Duplicate Book",
            authors=["Author"],
            file_hash=sample_book.file_hash,  # Same hash
            structure_source="toc",
        )

        with pytest.raises(sqlite3.IntegrityError):
            book_repo.add(duplicate)


class TestBookRepositoryUpdate:
    """Tests for BookRepository.update() method."""

    def test_update_title(self, book_repo: BookRepository, sample_book: Book):
        """update() with title should change title and leave authors unchanged."""
        book_repo.add(sample_book)

        updated = book_repo.update(sample_book.id, title="New Title")

        assert updated is not None
        assert updated.title == "New Title"
        assert updated.authors == sample_book.authors

    def test_update_authors(self, book_repo: BookRepository, sample_book: Book):
        """update() with authors should change authors and leave title unchanged."""
        book_repo.add(sample_book)

        updated = book_repo.update(sample_book.id, authors=["New Author"])

        assert updated is not None
        assert updated.authors == ["New Author"]
        assert updated.title == sample_book.title

    def test_update_isbn(self, book_repo: BookRepository, sample_book: Book):
        """update() with isbn should change isbn."""
        book_repo.add(sample_book)

        updated = book_repo.update(sample_book.id, isbn="978-0000000000")

        assert updated is not None
        assert updated.isbn == "978-0000000000"

    def test_update_multiple_fields(self, book_repo: BookRepository, sample_book: Book):
        """update() with title + authors should change both."""
        book_repo.add(sample_book)

        updated = book_repo.update(sample_book.id, title="Updated Title", authors=["Alice", "Bob"])

        assert updated is not None
        assert updated.title == "Updated Title"
        assert updated.authors == ["Alice", "Bob"]

    def test_update_no_fields_raises(self, book_repo: BookRepository, sample_book: Book):
        """update() with no fields should raise ValueError."""
        book_repo.add(sample_book)

        with pytest.raises(ValueError, match="At least one field"):
            book_repo.update(sample_book.id)

    def test_update_nonexistent_returns_none(self, book_repo: BookRepository):
        """update() for nonexistent book_id should return None."""
        result = book_repo.update("notfnd", title="New Title")
        assert result is None

    def test_update_persists(self, book_repo: BookRepository, sample_book: Book):
        """update() changes should persist (verified by separate get)."""
        book_repo.add(sample_book)

        book_repo.update(sample_book.id, title="Persisted Title")

        refetched = book_repo.get(sample_book.id)
        assert refetched is not None
        assert refetched.title == "Persisted Title"


class TestChunkRepository:
    """Tests for ChunkRepository operations."""

    def test_add_many_chunks(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
        sample_chunks: list[Chunk],
    ):
        """add_many() should bulk insert chunks."""
        book_repo.add(sample_book)

        result = chunk_repo.add_many(sample_chunks)

        assert len(result) == len(sample_chunks)
        assert chunk_repo.count_by_book(sample_book.id) == len(sample_chunks)

    def test_add_many_empty_list(self, chunk_repo: ChunkRepository):
        """add_many() should handle empty list."""
        result = chunk_repo.add_many([])
        assert result == []

    def test_get_chunk(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
        sample_chunks: list[Chunk],
    ):
        """get() should retrieve chunk by ID."""
        book_repo.add(sample_book)
        chunk_repo.add_many(sample_chunks)

        retrieved = chunk_repo.get(sample_chunks[0].id)

        assert retrieved is not None
        assert retrieved.id == sample_chunks[0].id
        assert retrieved.content == sample_chunks[0].content
        assert retrieved.content_type == sample_chunks[0].content_type

    def test_get_nonexistent_chunk(self, chunk_repo: ChunkRepository):
        """get() should return None for nonexistent chunk."""
        assert chunk_repo.get(str(uuid.uuid4())) is None

    def test_get_by_book(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
        sample_chunks: list[Chunk],
    ):
        """get_by_book() should return chunks ordered by sequence."""
        book_repo.add(sample_book)
        chunk_repo.add_many(sample_chunks)

        chunks = chunk_repo.get_by_book(sample_book.id)

        assert len(chunks) == len(sample_chunks)
        # Verify ordering
        for i, chunk in enumerate(chunks):
            assert chunk.sequence == i

    def test_count_by_book(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
        sample_chunks: list[Chunk],
    ):
        """count_by_book() should return correct count."""
        book_repo.add(sample_book)
        chunk_repo.add_many(sample_chunks)

        count = chunk_repo.count_by_book(sample_book.id)

        assert count == len(sample_chunks)

    def test_count_nonexistent_book(self, chunk_repo: ChunkRepository):
        """count_by_book() should return 0 for nonexistent book."""
        assert chunk_repo.count_by_book("notfnd") == 0


class TestCascadeDelete:
    """Tests for cascade delete behavior."""

    def test_delete_book_cascades_to_chunks(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
        sample_chunks: list[Chunk],
    ):
        """Deleting a book should automatically delete all its chunks."""
        book_repo.add(sample_book)
        chunk_repo.add_many(sample_chunks)

        # Verify chunks exist
        assert chunk_repo.count_by_book(sample_book.id) == len(sample_chunks)

        # Delete book
        book_repo.delete(sample_book.id)

        # Verify chunks are gone
        assert chunk_repo.count_by_book(sample_book.id) == 0

        # Verify individual chunks are gone
        for chunk in sample_chunks:
            assert chunk_repo.get(chunk.id) is None


class TestFTSSearch:
    """Tests for FTS5 full-text search."""

    def test_search_fts_basic(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """search_fts() should find chunks matching query."""
        book_repo.add(sample_book)
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content="Python is a great programming language for beginners.",
                content_type=ContentType.TEXT,
                token_count=10,
                section_path=["Ch1"],
                sections=["Ch1"],
                sequence=0,
            ),
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content="JavaScript is used for web development.",
                content_type=ContentType.TEXT,
                token_count=8,
                section_path=["Ch2"],
                sections=["Ch2"],
                sequence=1,
            ),
        ]
        chunk_repo.add_many(chunks)

        results = chunk_repo.search_fts("Python")

        assert len(results) == 1
        assert "Python" in results[0].content

    def test_search_fts_multiple_results(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """search_fts() should return multiple matching chunks."""
        book_repo.add(sample_book)
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content="Programming is fun. I love programming.",
                content_type=ContentType.TEXT,
                token_count=8,
                section_path=["Ch1"],
                sections=["Ch1"],
                sequence=0,
            ),
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content="Programming languages are tools for developers.",
                content_type=ContentType.TEXT,
                token_count=7,
                section_path=["Ch2"],
                sections=["Ch2"],
                sequence=1,
            ),
        ]
        chunk_repo.add_many(chunks)

        results = chunk_repo.search_fts("programming")

        assert len(results) == 2

    def test_search_fts_filter_by_book(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
    ):
        """search_fts() should filter by book_id."""
        book1 = Book(
            id="abc123",
            title="Book 1",
            authors=["Author"],
            file_hash="a" * 64,
            structure_source="toc",
        )
        book2 = Book(
            id="def456",
            title="Book 2",
            authors=["Author"],
            file_hash="b" * 64,
            structure_source="toc",
        )
        book_repo.add(book1)
        book_repo.add(book2)

        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=book1.id,
                content="Python programming tutorial.",
                content_type=ContentType.TEXT,
                token_count=3,
                section_path=[],
                sections=[],
                sequence=0,
            ),
            Chunk(
                id=str(uuid.uuid4()),
                book_id=book2.id,
                content="Python data analysis guide.",
                content_type=ContentType.TEXT,
                token_count=4,
                section_path=[],
                sections=[],
                sequence=0,
            ),
        ]
        chunk_repo.add_many(chunks)

        # Search all
        all_results = chunk_repo.search_fts("Python")
        assert len(all_results) == 2

        # Search filtered
        book1_results = chunk_repo.search_fts("Python", book_id=book1.id)
        assert len(book1_results) == 1
        assert book1_results[0].book_id == book1.id

    def test_search_fts_filter_by_content_type(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """search_fts() should filter by content_type."""
        book_repo.add(sample_book)
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content="def hello_world(): print('Hello')",
                content_type=ContentType.CODE,
                token_count=5,
                section_path=[],
                sections=[],
                sequence=0,
            ),
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content="The hello_world function prints a greeting.",
                content_type=ContentType.TEXT,
                token_count=7,
                section_path=[],
                sections=[],
                sequence=1,
            ),
        ]
        chunk_repo.add_many(chunks)

        # Search only CODE
        code_results = chunk_repo.search_fts("hello", content_type=ContentType.CODE)
        assert len(code_results) == 1
        assert code_results[0].content_type == ContentType.CODE

        # Search only TEXT
        text_results = chunk_repo.search_fts("hello", content_type=ContentType.TEXT)
        assert len(text_results) == 1
        assert text_results[0].content_type == ContentType.TEXT

    def test_search_fts_match_all_requires_every_term(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """match_all=True only returns chunks containing every query term."""
        book_repo.add(sample_book)
        chunk_repo.add_many(
            [
                Chunk(
                    id=str(uuid.uuid4()),
                    book_id=sample_book.id,
                    content=text,
                    content_type=ContentType.TEXT,
                    token_count=5,
                    section_path=[],
                    sections=[],
                    sequence=i,
                )
                for i, text in enumerate(
                    ["Bake bread at home.", "Sourdough starters need care.", "Graphs of entities."]
                )
            ]
        )

        assert len(chunk_repo.search_fts("bake sourdough bread")) == 2
        assert chunk_repo.search_fts("bake sourdough bread", match_all=True) == []
        matched = chunk_repo.search_fts("bake bread", match_all=True)
        assert [c.content for c in matched] == ["Bake bread at home."]
        # A punctuation-only word has no FTS tokens; under AND it would match nothing.
        matched = chunk_repo.search_fts("bake & bread", match_all=True)
        assert [c.content for c in matched] == ["Bake bread at home."]

    def test_search_fts_limit(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """search_fts() should respect limit parameter."""
        book_repo.add(sample_book)
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content=f"Python chapter {i}",
                content_type=ContentType.TEXT,
                token_count=3,
                section_path=[],
                sections=[],
                sequence=i,
            )
            for i in range(10)
        ]
        chunk_repo.add_many(chunks)

        results = chunk_repo.search_fts("Python", limit=5)

        assert len(results) == 5

    def test_search_fts_empty_query(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """search_fts() should return empty for empty query."""
        book_repo.add(sample_book)
        chunk_repo.add_many(
            [
                Chunk(
                    id=str(uuid.uuid4()),
                    book_id=sample_book.id,
                    content="Some content",
                    content_type=ContentType.TEXT,
                    token_count=2,
                    section_path=[],
                    sections=[],
                    sequence=0,
                )
            ]
        )

        results = chunk_repo.search_fts("")
        assert results == []

        results = chunk_repo.search_fts("   ")
        assert results == []

    def test_search_fts_special_characters(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """search_fts() should handle special characters safely."""
        book_repo.add(sample_book)
        chunk_repo.add_many(
            [
                Chunk(
                    id=str(uuid.uuid4()),
                    book_id=sample_book.id,
                    content="C++ is a powerful language",
                    content_type=ContentType.TEXT,
                    token_count=5,
                    section_path=[],
                    sections=[],
                    sequence=0,
                )
            ]
        )

        # These should not raise errors
        chunk_repo.search_fts("C++")
        chunk_repo.search_fts("test@example.com")
        chunk_repo.search_fts("foo(bar)")


class TestFilePath:
    """Tests for file_path storage and retrieval."""

    def test_book_model_accepts_file_path(self):
        """Book model should accept optional file_path field."""
        book = Book(
            id="abc123",
            title="Test Book",
            authors=["Author"],
            file_hash="a" * 64,
            structure_source="toc",
            file_path="/path/to/book.epub",
        )
        assert book.file_path == "/path/to/book.epub"

    def test_book_model_file_path_defaults_none(self):
        """Book model file_path should default to None."""
        book = Book(
            id="abc123",
            title="Test Book",
            authors=["Author"],
            file_hash="a" * 64,
            structure_source="toc",
        )
        assert book.file_path is None

    def test_init_db_creates_file_path_column(self, db_path: Path):
        """init_db should create books table with file_path column."""
        init_db(db_path)
        conn = get_connection(db_path)
        # Check column exists
        columns = conn.execute("PRAGMA table_info(books)").fetchall()
        column_names = [c["name"] for c in columns]
        assert "file_path" in column_names
        conn.close()

    def test_existing_db_without_file_path_gets_migrated(self, db_path: Path):
        """Existing database without file_path column should get it after init_db."""
        # Create old-style DB without file_path
        import sqlite3

        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.execute("""
            CREATE TABLE books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                authors TEXT NOT NULL,
                isbn TEXT,
                file_hash TEXT UNIQUE NOT NULL,
                default_language TEXT,
                structure_source TEXT NOT NULL,
                added_at TEXT NOT NULL
            )
        """)
        conn.commit()
        conn.close()

        # Now run init_db -- should add file_path via migration
        init_db(db_path)
        conn = get_connection(db_path)
        columns = conn.execute("PRAGMA table_info(books)").fetchall()
        column_names = [c["name"] for c in columns]
        assert "file_path" in column_names
        conn.close()

    def test_book_repo_stores_file_path(self, book_repo: BookRepository):
        """BookRepository.add should store file_path when provided."""
        book = Book(
            id="abc123",
            title="Test Book",
            authors=["Author"],
            file_hash="a" * 64,
            structure_source="toc",
            file_path="/absolute/path/to/book.epub",
        )
        book_repo.add(book)
        retrieved = book_repo.get("abc123")
        assert retrieved is not None
        assert retrieved.file_path == "/absolute/path/to/book.epub"

    def test_book_repo_stores_none_file_path(self, book_repo: BookRepository):
        """BookRepository.add should store None file_path."""
        book = Book(
            id="abc123",
            title="Test Book",
            authors=["Author"],
            file_hash="a" * 64,
            structure_source="toc",
        )
        book_repo.add(book)
        retrieved = book_repo.get("abc123")
        assert retrieved is not None
        assert retrieved.file_path is None

    def test_get_book_info_shows_file_path(self):
        """get_book_info should show file_path when present."""
        from mnemo.mcp.tools_metadata import _get_book_info_impl

        book = Book(
            id="abc123",
            title="Test Book",
            authors=["Author"],
            file_hash="a" * 64,
            structure_source="toc",
            file_path="/path/to/test.epub",
        )

        mock_book_repo = MagicMock()
        mock_book_repo.get.return_value = book
        mock_chunk_repo = MagicMock()
        mock_chunk_repo.count_by_book.return_value = 10

        result = _get_book_info_impl("abc123", mock_book_repo, mock_chunk_repo)

        assert "File Path" in result
        assert "/path/to/test.epub" in result


class TestGetChunkRange:
    """Tests for ChunkRepository.get_chunk_range method."""

    def test_get_chunk_range_returns_ordered_chunks(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """get_chunk_range should return chunks in sequence order within range."""
        book_repo.add(sample_book)
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content=f"Chunk content {i}",
                content_type=ContentType.TEXT,
                token_count=10,
                section_path=["Part 1", f"Chapter {i + 1}"],
                sections=[f"Chapter {i + 1}"],
                sequence=i,
            )
            for i in range(5)
        ]
        chunk_repo.add_many(chunks)

        result = chunk_repo.get_chunk_range(sample_book.id, 1, 3)

        assert len(result) == 3
        assert result[0].sequence == 1
        assert result[1].sequence == 2
        assert result[2].sequence == 3

    def test_get_chunk_range_clamps_negative_start(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """get_chunk_range should clamp negative start_seq to 0."""
        book_repo.add(sample_book)
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content=f"Chunk content {i}",
                content_type=ContentType.TEXT,
                token_count=10,
                section_path=["Part 1"],
                sections=["Part 1"],
                sequence=i,
            )
            for i in range(3)
        ]
        chunk_repo.add_many(chunks)

        result = chunk_repo.get_chunk_range(sample_book.id, -2, 1)

        assert len(result) == 2
        assert result[0].sequence == 0
        assert result[1].sequence == 1

    def test_get_chunk_range_empty_for_unknown_book(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """get_chunk_range should return empty list for nonexistent book_id."""
        book_repo.add(sample_book)
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content="Some content",
                content_type=ContentType.TEXT,
                token_count=10,
                section_path=[],
                sections=[],
                sequence=0,
            )
        ]
        chunk_repo.add_many(chunks)

        result = chunk_repo.get_chunk_range("notfnd", 0, 5)

        assert result == []

    def test_get_chunk_range_respects_limit(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """get_chunk_range should respect default limit of 20."""
        book_repo.add(sample_book)
        chunks = [
            Chunk(
                id=str(uuid.uuid4()),
                book_id=sample_book.id,
                content=f"Chunk {i}",
                content_type=ContentType.TEXT,
                token_count=5,
                section_path=[],
                sections=[],
                sequence=i,
            )
            for i in range(25)
        ]
        chunk_repo.add_many(chunks)

        result = chunk_repo.get_chunk_range(sample_book.id, 0, 24)

        assert len(result) == 20


class TestFTSSyncTriggers:
    """Tests that FTS triggers keep index in sync."""

    def test_fts_sync_on_insert(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """FTS index should be updated when chunks are inserted."""
        book_repo.add(sample_book)
        chunk = Chunk(
            id=str(uuid.uuid4()),
            book_id=sample_book.id,
            content="Unique searchable content here",
            content_type=ContentType.TEXT,
            token_count=4,
            section_path=[],
            sections=[],
            sequence=0,
        )
        chunk_repo.add_many([chunk])

        # Should find via FTS
        results = chunk_repo.search_fts("searchable")
        assert len(results) == 1

    def test_fts_sync_on_delete(
        self,
        book_repo: BookRepository,
        chunk_repo: ChunkRepository,
        sample_book: Book,
    ):
        """FTS index should be updated when book (and chunks) are deleted."""
        book_repo.add(sample_book)
        chunk = Chunk(
            id=str(uuid.uuid4()),
            book_id=sample_book.id,
            content="Deletable searchable content",
            content_type=ContentType.TEXT,
            token_count=3,
            section_path=[],
            sections=[],
            sequence=0,
        )
        chunk_repo.add_many([chunk])

        # Verify searchable
        assert len(chunk_repo.search_fts("Deletable")) == 1

        # Delete book (cascades to chunks)
        book_repo.delete(sample_book.id)

        # Should no longer be in FTS
        results = chunk_repo.search_fts("Deletable")
        assert len(results) == 0


class TestBookRepositoryCollection:
    """Tests for BookRepository collection field support."""

    def test_add_book_with_collection(self, book_repo, conn):
        """add() persists collection field."""
        book = Book(
            id="c01123",
            title="Protocol Section 1",
            authors=["ERCOT"],
            file_hash="b" * 64,
            structure_source="toc",
            collection="ERCOT Nodal Protocols",
        )
        book_repo.add(book)

        row = conn.execute("SELECT collection FROM books WHERE id = 'c01123'").fetchone()
        assert row["collection"] == "ERCOT Nodal Protocols"

    def test_add_book_without_collection(self, book_repo, conn):
        """add() stores NULL when collection not provided."""
        book = Book(
            id="bbc123",
            title="Standalone Book",
            authors=[],
            file_hash="c" * 64,
            structure_source="toc",
        )
        book_repo.add(book)

        row = conn.execute("SELECT collection FROM books WHERE id = 'bbc123'").fetchone()
        assert row["collection"] is None

    def test_get_returns_collection(self, book_repo):
        """get() returns Book with collection field populated."""
        book = Book(
            id="c01456",
            title="Protocol Section 2",
            authors=["ERCOT"],
            file_hash="d" * 64,
            structure_source="toc",
            collection="ERCOT Nodal Protocols",
        )
        book_repo.add(book)

        retrieved = book_repo.get("c01456")
        assert retrieved.collection == "ERCOT Nodal Protocols"

    def test_update_collection(self, book_repo, sample_book):
        """update() can set collection on an existing book."""
        book_repo.add(sample_book)

        updated = book_repo.update(sample_book.id, collection="My Collection")
        assert updated.collection == "My Collection"

    def test_update_collection_to_none(self, book_repo):
        """update() can clear collection by setting empty string."""
        book = Book(
            id="c1e123",
            title="Clearable",
            authors=[],
            file_hash="e" * 64,
            structure_source="toc",
            collection="Old Collection",
        )
        book_repo.add(book)

        updated = book_repo.update("c1e123", collection="")
        assert updated.collection is None

    def test_list_by_collection(self, book_repo):
        """list_by_collection returns only books in the specified collection."""
        book_a = Book(
            id="1bc111",
            title="A",
            authors=[],
            file_hash="f" * 64,
            structure_source="toc",
            collection="Group A",
        )
        book_b = Book(
            id="1bc222",
            title="B",
            authors=[],
            file_hash="0" * 64,
            structure_source="toc",
            collection="Group A",
        )
        book_c = Book(
            id="1bc333",
            title="C",
            authors=[],
            file_hash="1" * 64,
            structure_source="toc",
            collection="Group B",
        )
        book_repo.add(book_a)
        book_repo.add(book_b)
        book_repo.add(book_c)

        result = book_repo.list_by_collection("Group A")
        ids = [b.id for b in result]
        assert set(ids) == {"1bc111", "1bc222"}

    def test_list_by_collection_empty(self, book_repo):
        """list_by_collection returns empty list for unknown collection."""
        result = book_repo.list_by_collection("Nonexistent")
        assert result == []


SUMMARY_TABLES = ("section_summaries", "book_overviews", "reading_progress")
SUMMARY_INDEXES = (
    "idx_section_summaries_book",
    "idx_book_overviews_book",
    "idx_reading_progress_book",
)


def _summary_schema(db: Path) -> dict[str, object]:
    """Columns per table (ALTER rewrites CREATE text) and index SQL."""
    conn = get_connection(db)
    try:
        names = SUMMARY_TABLES + SUMMARY_INDEXES
        rows = conn.execute(
            f"SELECT name, type, sql FROM sqlite_master "
            f"WHERE name IN ({','.join('?' * len(names))})",
            names,
        ).fetchall()
        schema: dict[str, object] = {}
        for r in rows:
            if r["type"] == "table":
                info = conn.execute(f"PRAGMA table_info({r['name']})").fetchall()
                schema[r["name"]] = [tuple(c) for c in info]
            else:
                schema[r["name"]] = " ".join(r["sql"].split())
        return schema
    finally:
        conn.close()


class TestSummarySchema:
    def test_fresh_db_has_summary_tables(self, tmp_path: Path) -> None:
        """A fresh DB has the summary tables and indexes at schema version 11."""
        db = tmp_path / "fresh.db"
        init_db(db)
        assert set(_summary_schema(db)) == set(SUMMARY_TABLES + SUMMARY_INDEXES)
        conn = get_connection(db)
        try:
            assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == 11
        finally:
            conn.close()

    def test_v8_db_migrates_to_same_summary_schema(self, tmp_path: Path) -> None:
        """Migrations 009-011 must produce the same schema as a fresh DB."""
        fresh = tmp_path / "fresh.db"
        init_db(fresh)
        old = tmp_path / "old.db"
        init_db(old)
        conn = get_connection(old)
        try:
            for table in SUMMARY_TABLES:
                conn.execute(f"DROP TABLE {table}")
            conn.commit()
            assert _summary_schema(old) == {}
            # Direct call: init_db would recreate the tables from _SCHEMA_SQL first.
            _migration_009_add_summaries(conn)
            _migration_010_add_overview_fingerprint(conn)
            _migration_011_add_position_fingerprint(conn)
            conn.commit()
        finally:
            conn.close()
        assert _summary_schema(old) == _summary_schema(fresh)

    def test_v9_db_gains_overview_fingerprint(self, tmp_path: Path) -> None:
        """A library stamped 9 by the original 009 migrates to latest and saves overviews."""
        from mnemo.services.summary_service import build_view, save_overview
        from mnemo.storage import SummaryRepository

        db = tmp_path / "v9.db"
        init_db(db)
        conn = get_connection(db)
        try:
            for table in SUMMARY_TABLES:
                conn.execute(f"DROP TABLE {table}")
            _migration_009_add_summaries(conn)
            conn.execute("UPDATE schema_version SET version = 9")
            conn.commit()
            cols = {r[1] for r in conn.execute("PRAGMA table_info(book_overviews)")}
            assert "through_fingerprint" not in cols
        finally:
            conn.close()

        init_db(db)
        fresh = tmp_path / "fresh.db"
        init_db(fresh)
        assert _summary_schema(db) == _summary_schema(fresh)

        conn = get_connection(db)
        try:
            assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == 11
            books, chunks = BookRepository(conn), ChunkRepository(conn)
            books.add(Book(id="abc123", title="T", file_hash="f" * 64))
            chunks.add_many(
                [
                    Chunk(
                        book_id="abc123",
                        content=f"c{i}",
                        token_count=5,
                        section_path=["Ch 1"],
                        sequence=i,
                    )
                    for i in range(3)
                ]
            )
            summaries = SummaryRepository(conn)
            save_overview("abc123", "fiction", 2, "cast", chunk_repo=chunks, summary_repo=summaries)
            view = build_view(
                "abc123",
                "fiction",
                through=2,
                book_repo=books,
                chunk_repo=chunks,
                summary_repo=summaries,
            )
            assert view.overview is not None and view.overview.content == "cast"
            assert not view.overview_stale
        finally:
            conn.close()

    def test_v10_db_gains_position_fingerprint(self, tmp_path: Path) -> None:
        """A library at 10 gains reading_progress.through_fingerprint; old rows read ''."""
        from mnemo.storage import SummaryRepository

        db = tmp_path / "v10.db"
        init_db(db)
        conn = get_connection(db)
        try:
            conn.execute("DROP TABLE reading_progress")
            _migration_009_add_summaries(conn)
            conn.execute(
                "INSERT INTO reading_progress VALUES ('p', 'abc123', 'fiction', '[]', 4, ?)",
                ("2026-11-01T00:00:00+00:00",),
            )
            conn.execute("UPDATE schema_version SET version = 10")
            conn.commit()
        finally:
            conn.close()

        init_db(db)
        fresh = tmp_path / "fresh.db"
        init_db(fresh)
        assert _summary_schema(db) == _summary_schema(fresh)
        conn = get_connection(db)
        try:
            assert conn.execute("SELECT version FROM schema_version").fetchone()[0] == 11
            p = SummaryRepository(conn).latest_position("abc123", "fiction")
            assert p is not None and p.through_fingerprint == ""
        finally:
            conn.close()

    def test_summary_tables_have_no_foreign_keys(self, tmp_path: Path) -> None:
        """Summary tables carry no REFERENCES clause."""
        db = tmp_path / "fresh.db"
        init_db(db)
        conn = get_connection(db)
        try:
            for table in SUMMARY_TABLES:
                assert conn.execute(f"PRAGMA foreign_key_list({table})").fetchall() == []
        finally:
            conn.close()
