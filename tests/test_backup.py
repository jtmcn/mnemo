"""Tests for backup and restore functionality.

Covers DATA-01 (SQLite backup), DATA-02 (ChromaDB export),
DATA-03 (restore and round-trip), and safety checks.
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import subprocess
import sys
import tarfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import chromadb
import numpy as np
import pytest
from typer.testing import CliRunner

import mnemo.backup as backup_module
from mnemo.backup import VectorRestoreError, create_backup, restore_backup
from mnemo.cli import app
from mnemo.storage.database import SchemaTooNewError, init_db
from mnemo.storage.migrations import LATEST_VERSION

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def ephemeral_client():
    """Create a clean ephemeral ChromaDB client."""
    client = chromadb.EphemeralClient()
    client.clear_system_cache()
    for col in client.list_collections():
        client.delete_collection(col.name)
    return client


@pytest.fixture()
def populated_library(tmp_path):
    """Set up a test library with SQLite + ChromaDB data.

    Returns (db_path, chroma_client, collection) tuple.
    """
    db_path = tmp_path / "mnemo.db"
    init_db(db_path)

    # Insert a test book and a few chunks
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(
        "INSERT INTO books (id, title, authors, file_hash, structure_source, added_at) "
        "VALUES ('abc123', 'Test Book', '[\"Author A\"]', 'hash001', 'toc', '2026-01-01T00:00:00Z')"
    )
    for i in range(3):
        conn.execute(
            "INSERT INTO chunks (id, book_id, content, content_type, token_count, "
            "section_path, sections, sequence) "
            "VALUES (?, 'abc123', ?, 'text', 100, '[]', '[]', ?)",
            (f"chunk-{i}", f"Content {i}", i),
        )
    conn.commit()
    conn.close()

    # Create a ChromaDB collection with 5 test vectors
    chroma_client = chromadb.EphemeralClient()
    chroma_client.clear_system_cache()
    collection = chroma_client.create_collection(
        name="mnemo",
        metadata={"hnsw:space": "cosine"},
    )
    rng = np.random.default_rng(42)
    embeddings = rng.random((5, 1024)).tolist()
    collection.add(
        ids=[f"vec-{i}" for i in range(5)],
        embeddings=embeddings,
        metadatas=[{"book_id": "abc123", "content_type": "text"} for _ in range(5)],
        documents=[f"Doc {i}" for i in range(5)],
    )

    return db_path, chroma_client, collection


# ---------------------------------------------------------------------------
# DATA-01: SQLite backup
# ---------------------------------------------------------------------------


class TestBackup:
    """Tests for create_backup() covering DATA-01 and DATA-02."""

    def test_backup_creates_archive_with_sqlite(self, populated_library, tmp_path):
        """create_backup() produces a .tar.gz that contains mnemo.db."""
        db_path, chroma_client, _col = populated_library
        output = tmp_path / "backup.tar.gz"

        create_backup(db_path, chroma_client, output)

        assert output.exists()
        with tarfile.open(output, "r:gz") as tar:
            names = tar.getnames()
        assert "mnemo.db" in names

    def test_backup_sqlite_consolidates_wal(self, populated_library, tmp_path):
        """Backed-up SQLite DB is readable standalone (no WAL dependency)."""
        db_path, chroma_client, _col = populated_library
        output = tmp_path / "backup.tar.gz"

        create_backup(db_path, chroma_client, output)

        # Extract the db and verify it's readable
        extract_dir = tmp_path / "extracted"
        extract_dir.mkdir()
        with tarfile.open(output, "r:gz") as tar:
            tar.extract("mnemo.db", path=extract_dir, filter="data")

        restored_db = extract_dir / "mnemo.db"
        conn = sqlite3.connect(restored_db)
        rows = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        conn.close()
        assert rows == 1

    # -----------------------------------------------------------------------
    # DATA-02: ChromaDB export
    # -----------------------------------------------------------------------

    def test_backup_creates_archive_with_chroma(self, populated_library, tmp_path):
        """Archive contains chroma_export.json with ids, embeddings, metadatas."""
        db_path, chroma_client, _col = populated_library
        output = tmp_path / "backup.tar.gz"

        create_backup(db_path, chroma_client, output)

        with tarfile.open(output, "r:gz") as tar:
            names = tar.getnames()
            assert "chroma_export.json" in names
            f = tar.extractfile("chroma_export.json")
            data = json.loads(f.read())

        assert "ids" in data
        assert "embeddings" in data
        assert "metadatas" in data
        assert len(data["ids"]) == 5

    def test_backup_chroma_pagination(self, tmp_path):
        """export_chromadb works correctly with small batch_size (pagination)."""
        from mnemo.backup import export_chromadb

        db_path = tmp_path / "mnemo.db"
        init_db(db_path)

        chroma_client = chromadb.EphemeralClient()
        chroma_client.clear_system_cache()
        collection = chroma_client.create_collection(
            name="mnemo",
            metadata={"hnsw:space": "cosine"},
        )
        rng = np.random.default_rng(99)
        embeddings = rng.random((5, 1024)).tolist()
        collection.add(
            ids=[f"v-{i}" for i in range(5)],
            embeddings=embeddings,
            metadatas=[{"book_id": "x"} for _ in range(5)],
        )

        dest = tmp_path / "chroma_export.json"
        count = export_chromadb(chroma_client, dest, collection_name="mnemo", batch_size=2)

        assert count == 5
        data = json.loads(dest.read_text())
        assert len(data["ids"]) == 5

    def test_backup_manifest_contains_metadata(self, populated_library, tmp_path):
        """manifest.json has expected fields."""
        db_path, chroma_client, _col = populated_library
        output = tmp_path / "backup.tar.gz"

        manifest = create_backup(db_path, chroma_client, output)

        assert "mnemo_version" in manifest
        assert "schema_version" in manifest
        assert "chromadb_version" in manifest
        assert "created_at" in manifest
        assert manifest["book_count"] == 1
        assert manifest["chunk_count"] == 3
        assert manifest["vector_count"] == 5


# ---------------------------------------------------------------------------
# DATA-03: Restore
# ---------------------------------------------------------------------------


class TestRestore:
    """Tests for restore_backup() covering DATA-03."""

    def test_restore_recreates_sqlite(self, populated_library, tmp_path):
        """restore_backup() recreates SQLite DB from archive."""
        db_path, chroma_client, _col = populated_library
        archive = tmp_path / "backup.tar.gz"
        create_backup(db_path, chroma_client, archive)

        restore_client = chromadb.EphemeralClient()
        restore_client.clear_system_cache()
        new_db = tmp_path / "restored.db"

        restore_backup(archive, new_db, restore_client)

        assert new_db.exists()
        conn = sqlite3.connect(new_db)
        count = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        conn.close()
        assert count == 1

    def test_restore_recreates_chromadb(self, populated_library, tmp_path):
        """restore_backup() recreates ChromaDB collection with cosine metric."""
        db_path, chroma_client, _col = populated_library
        archive = tmp_path / "backup.tar.gz"
        create_backup(db_path, chroma_client, archive)

        restore_client = chromadb.EphemeralClient()
        restore_client.clear_system_cache()
        new_db = tmp_path / "restored.db"

        restore_backup(archive, new_db, restore_client)

        collection = restore_client.get_collection("mnemo")
        assert collection.count() == 5
        assert collection.metadata.get("hnsw:space") == "cosine"

    def test_restore_validates_manifest(self, tmp_path):
        """restore errors on archive missing manifest.json."""
        # Create a minimal tar.gz without manifest.json
        archive = tmp_path / "bad.tar.gz"
        dummy_db = tmp_path / "mnemo.db"
        dummy_db.write_bytes(b"dummy")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(dummy_db, arcname="mnemo.db")

        restore_client = chromadb.EphemeralClient()
        new_db = tmp_path / "restored.db"

        with pytest.raises(ValueError, match="manifest"):
            restore_backup(archive, new_db, restore_client)

    def test_restore_refuses_existing_data(self, populated_library, tmp_path):
        """restore errors if DB exists and force=False."""
        db_path, chroma_client, _col = populated_library
        archive = tmp_path / "backup.tar.gz"
        create_backup(db_path, chroma_client, archive)

        restore_client = chromadb.EphemeralClient()
        restore_client.clear_system_cache()

        # Create a pre-existing DB file at the target path
        existing_db = tmp_path / "existing.db"
        existing_db.write_bytes(b"existing data")

        with pytest.raises(FileExistsError):
            restore_backup(archive, existing_db, restore_client, force=False)

    def test_restore_force_overwrites(self, populated_library, tmp_path):
        """restore with force=True replaces existing data."""
        db_path, chroma_client, _col = populated_library
        archive = tmp_path / "backup.tar.gz"
        create_backup(db_path, chroma_client, archive)

        restore_client = chromadb.EphemeralClient()
        restore_client.clear_system_cache()

        existing_db = tmp_path / "existing.db"
        existing_db.write_bytes(b"existing data")

        # Should not raise
        restore_backup(archive, existing_db, restore_client, force=True)
        assert existing_db.exists()
        conn = sqlite3.connect(existing_db)
        count = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        conn.close()
        assert count == 1

    def test_restore_rejects_future_schema(self, populated_library, tmp_path):
        """restore errors when manifest schema_version > LATEST_VERSION."""
        db_path, chroma_client, _col = populated_library
        archive = tmp_path / "backup.tar.gz"
        create_backup(db_path, chroma_client, archive)

        # Tamper with the manifest to set a future schema version
        import tempfile

        with tempfile.TemporaryDirectory() as staging:
            staging_path = Path(staging)
            with tarfile.open(archive, "r:gz") as tar:
                tar.extractall(staging_path, filter="data")

            manifest_path = staging_path / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["schema_version"] = LATEST_VERSION + 999
            manifest_path.write_text(json.dumps(manifest))

            tampered = tmp_path / "tampered.tar.gz"
            with tarfile.open(tampered, "w:gz") as tar:
                for item in staging_path.iterdir():
                    tar.add(item, arcname=item.name)

        restore_client = chromadb.EphemeralClient()
        restore_client.clear_system_cache()
        new_db = tmp_path / "restored.db"

        with pytest.raises(ValueError, match="schema"):
            restore_backup(tampered, new_db, restore_client)


# ---------------------------------------------------------------------------
# Round-trip
# ---------------------------------------------------------------------------


class TestRoundTrip:
    """Round-trip backup then restore."""

    def test_backup_restore_roundtrip(self, populated_library, tmp_path):
        """Backup and restore produces identical vector count and cosine metric."""
        db_path, chroma_client, _col = populated_library
        archive = tmp_path / "roundtrip.tar.gz"
        create_backup(db_path, chroma_client, archive)

        restore_client = chromadb.EphemeralClient()
        restore_client.clear_system_cache()
        new_db = tmp_path / "restored.db"

        restore_backup(archive, new_db, restore_client)

        collection = restore_client.get_collection("mnemo")
        assert collection.count() == 5
        assert collection.metadata.get("hnsw:space") == "cosine"


# ---------------------------------------------------------------------------
# Safety
# ---------------------------------------------------------------------------


class TestSafety:
    """Security and safety tests."""

    @pytest.mark.parametrize(
        ("name", "linkname"),
        [
            ("../evil.txt", None),
            # Shares dest's name as a prefix, which a string comparison misses.
            ("../dest2/evil.txt", None),
            ("link", "../dest2"),
        ],
        ids=["parent", "sibling-prefix", "symlink"],
    )
    def test_safe_extract_rejects_members_escaping_dest(self, tmp_path, name, linkname):
        """_safe_extract raises ValueError and writes nothing outside dest."""
        from mnemo.backup import _safe_extract

        dest = tmp_path / "dest"
        dest.mkdir()
        sibling = tmp_path / "dest2"
        sibling.mkdir()

        archive = tmp_path / "evil.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo(name)
            if linkname is None:
                info.size = 4
                tar.addfile(info, io.BytesIO(b"evil"))
            else:
                info.type = tarfile.SYMTYPE
                info.linkname = linkname
                tar.addfile(info)

        with tarfile.open(archive, "r:gz") as tar, pytest.raises(ValueError, match="unsafe member"):
            _safe_extract(tar, dest)

        assert list(sibling.iterdir()) == []

    def test_safe_extract_contains_absolute_member_paths(self, tmp_path):
        """An absolute member path loses its leading slash and lands inside dest."""
        from mnemo.backup import _safe_extract

        dest = tmp_path / "dest"
        dest.mkdir()
        absolute = tmp_path / "outside" / "evil.txt"

        archive = tmp_path / "evil.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo(str(absolute))
            info.size = 4
            tar.addfile(info, io.BytesIO(b"evil"))

        with tarfile.open(archive, "r:gz") as tar:
            _safe_extract(tar, dest)

        assert not absolute.exists()
        assert (dest / str(absolute).lstrip("/")).read_bytes() == b"evil"


class TestNoneMetadataExport:
    """Chroma returns None for vectors stored without metadata.

    Verified against the installed chromadb: get(include=["metadatas"]) yields
    a None entry, so exporting must not call dict() on it unguarded — that
    would abort the whole backup over one such vector.
    """

    def test_export_survives_a_vector_without_metadata(self, tmp_path):
        import chromadb

        from mnemo.backup import export_chromadb

        client = chromadb.PersistentClient(path=str(tmp_path / "chroma"))
        col = client.get_or_create_collection("mnemo", metadata={"hnsw:space": "cosine"})
        col.add(ids=["a"], embeddings=[[0.1, 0.2]], metadatas=[{"book_id": "x"}])
        col.add(ids=["b"], embeddings=[[0.3, 0.4]])

        out = tmp_path / "export.json"
        count = export_chromadb(client, out, collection_name="mnemo")

        assert count == 2
        import json

        data = json.loads(out.read_text())
        assert len(data["metadatas"]) == 2
        assert {"book_id": "x"} in data["metadatas"]
        assert None in data["metadatas"]


# ---------------------------------------------------------------------------
# Restoring over a live library
# ---------------------------------------------------------------------------


def _files(directory: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()
    }


def _content(directory: Path) -> dict[str, bytes]:
    """_files without -shm, where readers note their place."""
    return {name: data for name, data in _files(directory).items() if not name.endswith("-shm")}


# Forked children are killed at points spread across one restore's duration.
_KILL_LOOP = """
import os, shutil, signal, sqlite3, sys, time
from contextlib import closing
from pathlib import Path
from mnemo.backup import _replace_library
from mnemo.storage.database import init_db

root = Path(sys.argv[1])
staged, old, live = root / "staged.db", root / "old.db", root / "live.db"

def fill(conn, name, count):
    conn.executemany(
        "INSERT INTO books (id, title, authors, file_hash, structure_source, added_at) "
        "VALUES (?, ?, '[]', ?, 'toc', 'now')",
        [(f"{name}{i}", name * 300, f"{name}{i}") for i in range(count)],
    )
    conn.commit()

for db in (staged, old):
    init_db(db)
with closing(sqlite3.connect(staged)) as conn:
    fill(conn, "new", 9000)
writer = sqlite3.connect(old)
writer.execute("PRAGMA wal_autocheckpoint = 0")
fill(writer, "old", 2000)  # held open, so these stay in the WAL

def attempt(delay):
    for suffix in ("-wal", "-shm", ""):
        Path(f"{live}{suffix}").unlink(missing_ok=True)
    for suffix in ("", "-wal"):
        shutil.copyfile(f"{old}{suffix}", f"{live}{suffix}")
    start = time.monotonic()
    pid = os.fork()
    if pid == 0:
        try:
            _replace_library(staged, live)
        finally:
            os._exit(0)
    if delay is not None:
        time.sleep(delay)
        os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    took = time.monotonic() - start
    with closing(sqlite3.connect(live)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        rows = conn.execute("SELECT title, COUNT(*) FROM books GROUP BY title").fetchall()
    assert rows in ([("old" * 300, 2000)], [("new" * 300, 9000)]), [r[1] for r in rows]
    print(rows[0][0][:3])
    return took

took = attempt(None)
for step in range(12):
    attempt(took * step / 10)
"""


def _add_book(conn: sqlite3.Connection, book_id: str) -> None:
    conn.execute(
        "INSERT INTO books (id, title, authors, file_hash, structure_source, added_at) "
        "VALUES (?, ?, '[]', ?, 'toc', '2026-01-01T00:00:00Z')",
        (book_id, f"Title {book_id}", f"hash-{book_id}"),
    )


def _book_ids(db: Path) -> list[str]:
    with closing(sqlite3.connect(db)) as conn:
        return [row[0] for row in conn.execute("SELECT id FROM books ORDER BY id")]


def _repack(archive: Path, work: Path, edit: Callable[[Path], None]) -> Path:
    """Copy `archive` with `edit` applied to its unpacked directory."""
    work.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(work, filter="data")
    edit(work)
    out = archive.with_name("edited.tar.gz")
    with tarfile.open(out, "w:gz") as tar:
        for item in work.iterdir():
            tar.add(item, arcname=item.name)
    return out


def _edit_json(name: str, **changes: object) -> Callable[[Path], None]:
    def edit(work: Path) -> None:
        data = json.loads((work / name).read_text())
        (work / name).write_text(json.dumps({**data, **changes}))

    return edit


def _edit_db(sql: str) -> Callable[[Path], None]:
    def edit(work: Path) -> None:
        with closing(sqlite3.connect(work / "mnemo.db")) as conn:
            conn.executescript(sql)

    return edit


def _scribble_db(work: Path) -> None:
    """Overwrite every page but the first, so the file opens but is damaged."""
    db = work / "mnemo.db"
    data = db.read_bytes()
    db.write_bytes(data[:4096] + b"\xa5" * (len(data) - 4096))


BAD_ARCHIVES: dict[str, tuple[Callable[[Path], None], str]] = {
    "no-manifest": (lambda w: (w / "manifest.json").unlink(), "manifest"),
    "manifest-not-json": (lambda w: (w / "manifest.json").write_text("{"), "manifest"),
    "manifest-newer": (_edit_json("manifest.json", schema_version=LATEST_VERSION + 1), "newer"),
    "no-database": (lambda w: (w / "mnemo.db").unlink(), "mnemo.db"),
    "empty-database": (lambda w: (w / "mnemo.db").write_bytes(b""), "mnemo.db"),
    "not-a-database": (lambda w: (w / "mnemo.db").write_bytes(b"junk" * 999), "mnemo.db"),
    "damaged-database": (_scribble_db, "mnemo.db"),
    # The manifest still claims a supported version.
    "database-newer": (
        _edit_db(f"UPDATE schema_version SET version = {LATEST_VERSION + 1}"),
        "newer",
    ),
    "manifest-not-a-number": (_edit_json("manifest.json", book_count="1"), "book_count"),
    "version-not-a-number": (
        _edit_db("UPDATE schema_version SET version = 'x'"),
        "not a whole number",
    ),
    "fewer-books-than-promised": (_edit_db("DELETE FROM books"), "promises 1 books"),
    "fewer-chunks-than-promised": (
        _edit_db("DELETE FROM chunks WHERE id = 'chunk-1'"),
        "promises 3 chunks",
    ),
    "no-chunks-table": (_edit_db("DROP TABLE chunks"), "mnemo.db"),
    "missing-column": (
        _edit_db("ALTER TABLE books DROP COLUMN publisher"),
        "lacks books.publisher",
    ),
    "no-vectors": (lambda w: (w / "chroma_export.json").unlink(), "chroma_export"),
    "vectors-not-json": (lambda w: (w / "chroma_export.json").write_text("{"), "chroma_export"),
    "vectors-fewer-than-ids": (
        _edit_json("chroma_export.json", embeddings=[[0.1, 0.2]]),
        "chroma_export",
    ),
    "vectors-uneven": (
        _edit_json("chroma_export.json", embeddings=[[0.1]] * 4 + [[0.1, 0.2]]),
        "chroma_export",
    ),
    "vectors-not-numbers": (
        _edit_json("chroma_export.json", embeddings=[["a"]] * 5),
        "chroma_export",
    ),
    "vectors-repeat-an-id": (_edit_json("chroma_export.json", ids=["v"] * 5), "chroma_export"),
    "vectors-miscounted": (_edit_json("manifest.json", vector_count=6), "chroma_export"),
}


@pytest.fixture()
def archive(populated_library, tmp_path):
    """A good backup holding the one book abc123."""
    db_path, chroma_client, _col = populated_library
    out = tmp_path / "good.tar.gz"
    create_backup(db_path, chroma_client, out)
    return out


@pytest.fixture()
def live(tmp_path):
    """A live library whose book `inwal1` is committed only in the WAL.

    The writer stays open, as a running server's connection would.
    """
    db = tmp_path / "live" / "mnemo.db"
    init_db(db)
    with closing(sqlite3.connect(db)) as conn:
        _add_book(conn, "inmain")
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        _add_book(conn, "inwal1")
        conn.commit()
        assert b"inwal1" not in db.read_bytes()
        yield db


@pytest.fixture()
def no_chroma():
    """A client factory for restores that must fail before touching vectors."""

    def factory():
        raise AssertionError("vectors were touched")

    return factory


class TestRestoreOverLiveLibrary:
    @pytest.mark.parametrize(("edit", "match"), BAD_ARCHIVES.values(), ids=BAD_ARCHIVES.keys())
    def test_bad_archive_leaves_the_library_as_it_was(
        self, archive, live, no_chroma, tmp_path, edit, match
    ):
        bad = _repack(archive, tmp_path / "work", edit)
        before = _files(live.parent)

        with pytest.raises(ValueError, match=match):
            restore_backup(bad, live, no_chroma, force=True)

        assert _files(live.parent) == before
        assert _book_ids(live) == ["inmain", "inwal1"]

    @pytest.mark.parametrize("damage", ["truncated", "not-an-archive"])
    def test_corrupt_archive_leaves_the_library_as_it_was(self, archive, live, no_chroma, damage):
        data = archive.read_bytes()
        archive.write_bytes(data[: len(data) // 2] if damage == "truncated" else b"junk" * 99)
        before = _files(live.parent)

        with pytest.raises(ValueError, match="not a readable backup"):
            restore_backup(archive, live, no_chroma, force=True)

        assert _files(live.parent) == before

    def test_missing_archive_leaves_the_library_as_it_was(self, live, no_chroma, tmp_path):
        before = _files(live.parent)
        with pytest.raises(FileNotFoundError):
            restore_backup(tmp_path / "absent.tar.gz", live, no_chroma, force=True)
        assert _files(live.parent) == before

    def test_failed_restore_to_a_new_path_creates_nothing(self, archive, no_chroma, tmp_path):
        bad = _repack(archive, tmp_path / "work", _scribble_db)
        target = tmp_path / "new" / "mnemo.db"
        target.parent.mkdir()

        with pytest.raises(ValueError):
            restore_backup(bad, target, no_chroma)

        assert list(target.parent.iterdir()) == []

    def test_an_open_connection_sees_the_restored_books(self, archive, live, ephemeral_client):
        """A running server keeps working: it reads the new rows and its writes last."""
        with closing(sqlite3.connect(live)) as server:
            assert server.execute("SELECT COUNT(*) FROM books").fetchall() == [(2,)]

            restore_backup(archive, live, ephemeral_client, force=True)

            assert server.execute("SELECT id FROM books").fetchall() == [("abc123",)]
            _add_book(server, "later1")
            server.commit()
        assert _book_ids(live) == ["abc123", "later1"]
        with closing(sqlite3.connect(live)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert ephemeral_client.get_collection("mnemo").count() == 5

    def test_a_locked_library_is_reported_busy_and_kept(
        self, archive, live, no_chroma, monkeypatch
    ):
        monkeypatch.setattr("mnemo.backup.BUSY_SECONDS", 0.1)
        before = _content(live.parent)
        with closing(sqlite3.connect(live, isolation_level=None)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with pytest.raises(RuntimeError, match="library is busy"):
                restore_backup(archive, live, no_chroma, force=True)
            writer.execute("ROLLBACK")

        assert _content(live.parent) == before
        assert _book_ids(live) == ["inmain", "inwal1"]

    def test_a_library_with_another_page_size_is_replaced(
        self, populated_library, ephemeral_client, tmp_path
    ):
        db_path, chroma_client, _col = populated_library
        with closing(sqlite3.connect(db_path)) as conn:
            # Leaves a gap in the rowids that the search index refers to.
            conn.execute("DELETE FROM chunks WHERE id = 'chunk-0'")
            conn.execute("UPDATE chunks SET content = 'zebra' WHERE id = 'chunk-2'")
            conn.commit()
        archive = tmp_path / "gap.tar.gz"
        create_backup(db_path, chroma_client, archive)
        live = tmp_path / "live" / "mnemo.db"
        live.parent.mkdir()
        with closing(sqlite3.connect(live)) as conn:
            conn.execute("PRAGMA page_size = 8192")
            conn.execute("VACUUM")
        init_db(live)

        restore_backup(archive, live, ephemeral_client, force=True)

        with closing(sqlite3.connect(live)) as conn:
            assert conn.execute("PRAGMA page_size").fetchone() == (8192,)
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            found = conn.execute(
                "SELECT c.id FROM chunks_fts f JOIN chunks c ON c.rowid = f.rowid "
                "WHERE chunks_fts MATCH 'zebra'"
            ).fetchall()
        assert found == [("chunk-2",)]

    @pytest.mark.parametrize("damage", ["not-a-database", "truncated", "found-while-copying"])
    def test_a_library_too_damaged_to_open_is_kept_aside(
        self, archive, live, ephemeral_client, tmp_path, monkeypatch, damage
    ):
        hurt = tmp_path / "hurt" / "mnemo.db"
        hurt.parent.mkdir()
        data = b"junk" * 2000 if damage == "not-a-database" else live.read_bytes()[:5000]
        hurt.write_bytes(data)
        Path(f"{hurt}-wal").write_bytes(b"old wal")
        if damage == "found-while-copying":
            # Skips the first read of the live file, so the copy itself meets the damage.
            real = backup_module.read_schema_version
            monkeypatch.setattr(
                backup_module,
                "read_schema_version",
                lambda conn: (
                    0
                    if str(hurt) in str(conn.execute("PRAGMA database_list").fetchall())
                    else real(conn)
                ),
            )

        result = restore_backup(archive, hurt, ephemeral_client, force=True)

        assert _book_ids(hurt) == ["abc123"]
        [kept] = [p for p in hurt.parent.iterdir() if re.search(r"\.damaged-[-\d]+$", p.name)]
        assert Path(f"{kept}-wal").read_bytes() == b"old wal"
        assert kept.read_bytes() == data
        assert str(kept) in result["notes"][0]

    def test_a_damaged_library_that_cannot_be_moved_says_so(
        self, archive, no_chroma, tmp_path, monkeypatch
    ):
        hurt = tmp_path / "hurt.db"
        hurt.write_bytes(b"junk" * 2000)

        def refuse(_self, _target):
            raise PermissionError("no")

        monkeypatch.setattr(Path, "rename", refuse)
        with pytest.raises(RuntimeError, match="could not be moved aside"):
            restore_backup(archive, hurt, no_chroma, force=True)
        assert hurt.read_bytes() == b"junk" * 2000

    def test_column_names_in_another_case_are_accepted(
        self, archive, live, ephemeral_client, tmp_path
    ):
        edit = _edit_db("ALTER TABLE books RENAME COLUMN publisher TO Publisher")
        restore_backup(
            _repack(archive, tmp_path / "work", edit), live, ephemeral_client, force=True
        )
        assert _book_ids(live) == ["abc123"]

    def test_an_unreadable_library_is_not_mistaken_for_a_damaged_one(
        self, archive, live, no_chroma
    ):
        before = _content(live.parent)
        live.chmod(0o000)
        try:
            with pytest.raises(sqlite3.OperationalError, match="unable to open"):
                restore_backup(archive, live, no_chroma, force=True)
        finally:
            live.chmod(0o644)
        assert _content(live.parent) == before

    def test_replacing_a_newer_library_says_so(self, archive, live, ephemeral_client):
        with closing(sqlite3.connect(live)) as conn:
            conn.execute("UPDATE schema_version SET version = ?", (LATEST_VERSION + 1,))
            conn.commit()

        result = restore_backup(archive, live, ephemeral_client, force=True)

        assert f"schema v{LATEST_VERSION + 1}" in result["notes"][0]
        assert _book_ids(live) == ["abc123"]

    def test_a_killed_restore_leaves_all_old_or_all_new_books(self, tmp_path):
        result = subprocess.run(
            [sys.executable, "-c", _KILL_LOOP, str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        outcomes = result.stdout.split()
        assert set(outcomes) == {"old", "new"}, outcomes

    def test_restore_follows_a_symlinked_library(self, archive, live, ephemeral_client, tmp_path):
        link = tmp_path / "home" / "mnemo.db"
        link.parent.mkdir()
        link.symlink_to(live)

        restore_backup(archive, link, ephemeral_client, force=True)

        assert link.is_symlink()
        assert _book_ids(live) == ["abc123"]

    def test_older_backup_restores_and_migrates(self, archive, live, ephemeral_client, tmp_path):
        def age(work: Path) -> None:
            _edit_db("DROP TABLE figures; UPDATE schema_version SET version = 11")(work)
            _edit_json("manifest.json", schema_version=11)(work)

        old = _repack(archive, tmp_path / "work", age)

        manifest = restore_backup(old, live, ephemeral_client, force=True)

        assert manifest["schema_version"] == 11
        assert _book_ids(live) == ["abc123"]
        with closing(sqlite3.connect(live)) as conn:
            assert conn.execute("SELECT version FROM schema_version").fetchall() == [
                (LATEST_VERSION,)
            ]
            assert conn.execute("SELECT COUNT(*) FROM figures").fetchone() == (0,)

    def test_failed_migration_leaves_the_library_as_it_was(
        self, archive, live, no_chroma, tmp_path
    ):
        # Stamped 6, but already has the column migration 7 adds.
        old = _repack(archive, tmp_path / "work", _edit_db("UPDATE schema_version SET version = 6"))
        before = _files(live.parent)

        with pytest.raises(ValueError, match="mnemo.db"):
            restore_backup(old, live, no_chroma, force=True)

        assert _files(live.parent) == before

    def test_vector_failure_says_the_books_were_restored(self, archive, live):
        def broken():
            raise OSError("chroma is down")

        with pytest.raises(VectorRestoreError, match="chroma is down") as caught:
            restore_backup(archive, live, broken, force=True)

        assert "Books were restored" in str(caught.value)
        assert "vectors were not" in str(caught.value)
        assert _book_ids(live) == ["abc123"]

    def test_backup_of_a_newer_library_is_refused(self, live, no_chroma, tmp_path):
        with closing(sqlite3.connect(live)) as conn:
            conn.execute("UPDATE schema_version SET version = ?", (LATEST_VERSION + 1,))
            conn.commit()
        before = _content(live.parent)

        with pytest.raises(SchemaTooNewError):
            create_backup(live, no_chroma, tmp_path / "out.tar.gz")

        assert _content(live.parent) == before


class TestRestoreCommand:
    @pytest.fixture()
    def home(self, tmp_path, monkeypatch):
        """A temporary HOME holding a small library and its vectors."""
        home = tmp_path / "home"
        monkeypatch.setenv("HOME", str(home))
        init_db(home / ".mnemo" / "mnemo.db")
        chroma = home / ".mnemo" / "chroma"
        chroma.mkdir()
        (chroma / "marker").write_bytes(b"old vectors")
        return home

    def test_bad_archive_leaves_books_and_vectors_as_they_were(self, home, archive, tmp_path):
        bad = _repack(archive, tmp_path / "work", _scribble_db)
        before = _files(home)

        result = CliRunner().invoke(app, ["restore", str(bad), "--force"])

        assert result.exit_code == 1
        assert "Restore failed" in result.output
        assert _files(home) == before

    def test_restores_books_and_vectors(self, home, archive):
        result = CliRunner().invoke(app, ["restore", str(archive), "--force", "--json"])

        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["vector_count"] == 5
        assert _book_ids(home / ".mnemo" / "mnemo.db") == ["abc123"]

    @pytest.mark.parametrize("as_json", [False, True])
    def test_vector_failure_exits_non_zero(self, home, archive, monkeypatch, as_json):
        def broken(*args, **kwargs):
            raise RuntimeError("chroma is down")

        monkeypatch.setattr("chromadb.PersistentClient", broken)
        args = ["restore", str(archive), "--force"] + (["--json"] if as_json else [])

        result = CliRunner().invoke(app, args)

        assert result.exit_code == 1
        if as_json:
            payload = json.loads(result.stdout)
            assert payload["books_restored"] is True
            assert payload["vectors_restored"] is False
            message = payload["error"]
        else:
            message = " ".join(result.output.split())
        assert "Books were restored" in message
        assert "vectors were not" in message
        assert _book_ids(home / ".mnemo" / "mnemo.db") == ["abc123"]
