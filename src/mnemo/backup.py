"""Backup and restore functionality for Mnemo libraries.

Archive format (.tar.gz) contains:
  - manifest.json  — metadata: versions, counts, creation timestamp
  - mnemo.db       — SQLite database (WAL-consolidated snapshot)
  - chroma_export.json — ChromaDB vectors, embeddings, and metadata

Usage:
    from mnemo.backup import create_backup, restore_backup

    # Create a backup
    manifest = create_backup(db_path, chroma_client, Path("backup.tar.gz"))

    # Restore from a backup
    restore_backup(Path("backup.tar.gz"), new_db_path, chroma_client)
"""

from __future__ import annotations

import contextlib
import gzip
import json
import sqlite3
import tarfile
import tempfile
import time
import zlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import chromadb
import numpy as np
from chromadb.api import ClientAPI

from mnemo.storage.database import get_connection, init_db, read_schema_version
from mnemo.storage.migrations import LATEST_VERSION

# How long a restore waits for another process to finish writing.
BUSY_SECONDS = 5.0


def _safe_extract(tar: tarfile.TarFile, dest: Path) -> None:
    """Extract all members of a tar archive, rejecting any that escape ``dest``.

    Args:
        tar: Open tarfile to extract from.
        dest: Destination directory (must exist).

    Raises:
        ValueError: If a member's path or link target lies outside ``dest``.
    """
    try:
        tar.extractall(dest, filter="data")
    except tarfile.FilterError as e:
        raise ValueError(
            f"Archive has an unsafe member: {e.tarinfo.name!r} ({type(e).__name__})"
        ) from e


def backup_sqlite(source_path: Path, dest_path: Path) -> None:
    """Create a WAL-consolidated copy of a SQLite database.

    Uses the sqlite3 online backup API to produce a consistent snapshot
    that can be read without the source WAL file.

    Args:
        source_path: Path to the source SQLite database.
        dest_path: Path to write the backup copy.
    """
    source = get_connection(source_path)
    dest = sqlite3.connect(dest_path)
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()


def export_chromadb(
    client: ClientAPI,
    dest_path: Path,
    collection_name: str = "mnemo",
    batch_size: int = 5000,
) -> int:
    """Export all vectors from a ChromaDB collection to a JSON file.

    Paginates through the collection in batches to handle large libraries.

    Args:
        client: ChromaDB client.
        dest_path: Path to write the JSON export file.
        collection_name: Name of the ChromaDB collection.
        batch_size: Number of vectors to fetch per page.

    Returns:
        Total number of vectors exported.
    """
    collection = client.get_collection(collection_name)

    all_ids: list[str] = []
    all_embeddings: list[list[float]] = []
    all_metadatas: list[dict[str, Any] | None] = []
    all_documents: list[str | None] = []

    offset = 0
    while True:
        batch = collection.get(
            include=["embeddings", "metadatas", "documents"],
            limit=batch_size,
            offset=offset,
        )
        batch_ids = batch.get("ids", [])
        if not batch_ids:
            break

        all_ids.extend(batch_ids)

        # Convert numpy arrays to plain Python lists
        raw_embeddings = batch.get("embeddings")
        if raw_embeddings is None:
            raw_embeddings = []
        for emb in raw_embeddings:
            tolist = getattr(emb, "tolist", None)
            all_embeddings.append(tolist() if tolist is not None else list(emb))

        raw_metadatas = batch.get("metadatas")
        if raw_metadatas is not None:
            all_metadatas.extend(dict(m) if m is not None else None for m in raw_metadatas)

        raw_docs = batch.get("documents")
        if raw_docs is not None:
            all_documents.extend(raw_docs)

        offset += len(batch_ids)
        if len(batch_ids) < batch_size:
            break

    data = {
        "ids": all_ids,
        "embeddings": all_embeddings,
        "metadatas": all_metadatas,
        "documents": all_documents,
    }
    dest_path.write_text(json.dumps(data), encoding="utf-8")
    return len(all_ids)


def create_backup(
    db_path: Path,
    chroma_client: ClientAPI,
    output_path: Path,
    collection_name: str = "mnemo",
) -> dict[str, Any]:
    """Create a full backup archive of a Mnemo library.

    The resulting .tar.gz archive contains manifest.json, mnemo.db,
    and chroma_export.json.

    Args:
        db_path: Path to the SQLite database file.
        chroma_client: Connected ChromaDB client.
        output_path: Destination path for the .tar.gz archive.
        collection_name: Name of the ChromaDB collection to export.

    Returns:
        Manifest dict with version info, counts, and creation timestamp.

    Raises:
        SchemaTooNewError: If a newer Mnemo wrote the database.
    """
    import mnemo

    with tempfile.TemporaryDirectory() as staging_dir:
        staging = Path(staging_dir)

        # 1. Backup SQLite (WAL-consolidated)
        staged_db = staging / "mnemo.db"
        backup_sqlite(db_path, staged_db)

        # 2. Export ChromaDB vectors
        staged_chroma = staging / "chroma_export.json"
        vector_count = export_chromadb(
            chroma_client, staged_chroma, collection_name=collection_name
        )

        # 3. Gather counts from the DB snapshot
        conn = sqlite3.connect(staged_db)
        try:
            schema_version = conn.execute("SELECT version FROM schema_version").fetchone()
            schema_ver = schema_version[0] if schema_version else 0
            book_count = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
            chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        finally:
            conn.close()

        # 4. Build manifest
        manifest = {
            "mnemo_version": mnemo.__version__,
            "schema_version": schema_ver,
            "chromadb_version": chromadb.__version__,
            "created_at": datetime.now(UTC).isoformat(),
            "book_count": book_count,
            "chunk_count": chunk_count,
            "vector_count": vector_count,
        }

        staged_manifest = staging / "manifest.json"
        staged_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        # 5. Pack archive (flat member names — no directory prefix)
        with tarfile.open(output_path, "w:gz") as tar:
            tar.add(staged_manifest, arcname="manifest.json")
            tar.add(staged_db, arcname="mnemo.db")
            tar.add(staged_chroma, arcname="chroma_export.json")

    return manifest


def _load_manifest(path: Path) -> dict[str, Any]:
    """Read an unpacked manifest.json, rejecting one this build can't restore."""
    if not path.is_file():
        raise ValueError("Archive is missing manifest.json — this may not be a valid Mnemo backup.")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"Archive has an unreadable manifest.json: {e}") from e
    if not isinstance(manifest, dict):
        raise ValueError("Archive has an invalid manifest.json.")
    for key in ("schema_version", "book_count", "chunk_count", "vector_count"):
        if key in manifest and type(manifest[key]) is not int:
            raise ValueError(f"manifest.json has {key} {manifest[key]!r}, not a whole number.")
    _reject_newer(manifest.get("schema_version", 0))
    return manifest


def _reject_newer(schema_version: int) -> None:
    if schema_version > LATEST_VERSION:
        raise ValueError(
            f"Archive schema_version {schema_version} is newer than this installation "
            f"supports (LATEST_VERSION={LATEST_VERSION}). "
            "Upgrade Mnemo before restoring."
        )


def _columns(path: Path) -> set[tuple[str, str]]:
    """Every (table, column) in a database, in lower case since SQLite ignores case."""
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return set(
            conn.execute(
                "SELECT lower(m.name), lower(c.name) "
                "FROM sqlite_master m, pragma_table_info(m.name) c WHERE m.type = 'table'"
            )
        )


def _prepare_database(path: Path, manifest: dict[str, Any]) -> None:
    """Check an unpacked database against its manifest and this build, and migrate it."""
    if not path.is_file() or path.is_symlink():
        raise ValueError("Archive is missing its database, mnemo.db.")
    try:
        with contextlib.closing(sqlite3.connect(path)) as conn:
            _reject_newer(read_schema_version(conn))
            problem = conn.execute("PRAGMA integrity_check(1)").fetchone()[0]
            if problem != "ok":
                raise ValueError(f"Archive has a damaged mnemo.db: {problem}")
            for table, key in (("books", "book_count"), ("chunks", "chunk_count")):
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if count != manifest.get(key, count):
                    raise ValueError(
                        f"Archive promises {manifest[key]} {table} but mnemo.db has {count}."
                    )
        # Migrating here means a backup that can't migrate never replaces anything.
        init_db(path)
        fresh = path.with_name("fresh.db")
        init_db(fresh)
        missing = sorted(_columns(fresh) - _columns(path))
    except sqlite3.Error as e:
        raise ValueError(f"Archive has an unusable mnemo.db: {e}") from e
    if missing:
        raise ValueError(f"Archive's mnemo.db lacks {', '.join('.'.join(m) for m in missing)}.")


def _load_vectors(path: Path, expected: int | None) -> dict[str, list[Any]]:
    """Read and check an unpacked chroma_export.json.

    Args:
        path: The unpacked export.
        expected: Number of vectors the manifest promises, if it says.
    """
    name = "chroma_export.json"
    if not path.is_file():
        raise ValueError(f"Archive is missing its vectors, {name}.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"Archive has an unreadable {name}: {e}") from e

    keys = ("ids", "embeddings", "metadatas", "documents")
    if not isinstance(data, dict) or not all(isinstance(data.get(k, []), list) for k in keys):
        raise ValueError(f"Archive has an invalid {name}.")
    vectors: dict[str, list[Any]] = {k: data.get(k, []) for k in keys}

    ids, embeddings = vectors["ids"], vectors["embeddings"]
    if not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
        raise ValueError(f"Archive has invalid or repeated ids in {name}.")
    if expected is not None and expected != len(ids):
        raise ValueError(f"Archive promises {expected} vectors but {name} has {len(ids)}.")
    if (
        len(embeddings) != len(ids)
        or len(vectors["metadatas"]) != len(ids)
        or len(vectors["documents"]) not in (0, len(ids))
    ):
        raise ValueError(f"Archive has mismatched list lengths in {name}.")
    if not all(m is None or isinstance(m, dict) for m in vectors["metadatas"]):
        raise ValueError(f"Archive has invalid metadata in {name}.")

    width: int | None = None
    for start in range(0, len(embeddings), 1000):
        try:
            block = np.asarray(embeddings[start : start + 1000])
        except ValueError as e:
            raise ValueError(f"Archive has vectors of different lengths in {name}.") from e
        if block.ndim != 2 or block.dtype.kind not in "fi" or not np.isfinite(block).all():
            raise ValueError(f"Archive has invalid vectors in {name}.")
        width = width or block.shape[1]
        if block.shape[1] == 0 or block.shape[1] != width:
            raise ValueError(f"Archive has vectors of different lengths in {name}.")
    return vectors


def _overwrite(staged: Path, live_path: Path) -> int:
    """Copy `staged` over the live database in one transaction.

    Returns the schema version the live database had, or 0 if it had none.
    """
    with (
        contextlib.closing(sqlite3.connect(staged)) as source,
        contextlib.closing(sqlite3.connect(live_path, timeout=BUSY_SECONDS)) as live,
    ):
        live.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        replaced = 0
        with contextlib.suppress(ValueError):
            replaced = read_schema_version(live)

        # SQLite can't change the page size of a WAL database by copying over it.
        page_size = live.execute("PRAGMA page_size").fetchone()[0]
        if source.execute("PRAGMA page_size").fetchone()[0] != page_size:
            source.execute("PRAGMA journal_mode = DELETE")
            source.execute(f"PRAGMA page_size = {page_size}")
            source.execute("VACUUM")
            # VACUUM may renumber the rowids that the index points at.
            source.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
            source.commit()

        deadline = time.monotonic() + BUSY_SECONDS

        def give_up(status: int, _remaining: int, _total: int) -> None:
            # backup() itself retries a locked target forever.
            if (
                status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                and time.monotonic() > deadline
            ):
                raise TimeoutError

        source.backup(live, progress=give_up)
        live.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, False)
    return replaced


def _replace_library(staged: Path, live_path: Path) -> list[str]:
    """Put `staged` in place of the live library; returns what the user should know."""
    try:
        replaced = _overwrite(staged, live_path)
    except (TimeoutError, sqlite3.DatabaseError) as e:
        code = getattr(e, "sqlite_errorcode", 0) & 0xFF
        if isinstance(e, TimeoutError) or code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise RuntimeError(
                "The library is busy: another mnemo process is using it. "
                "Nothing was changed. Try again when it has finished."
            ) from e
        if code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            raise
    else:
        if replaced > LATEST_VERSION:
            return [f"The library this replaced was from a newer mnemo (schema v{replaced})."]
        return []

    # Too damaged to write into, so keep it under another name and start a new file.
    kept = live_path.with_name(f"{live_path.name}.damaged-{datetime.now():%Y%m%d-%H%M%S-%f}")
    note = f"The old library was damaged. Its files were moved to {kept}*."
    try:
        for suffix in ("-wal", "-shm", "-journal", ""):
            old = Path(f"{live_path}{suffix}")
            if old.exists():
                old.rename(f"{kept}{suffix}")
    except OSError as e:
        raise RuntimeError(
            f"The old library is damaged and could not be moved aside: {e}. "
            f"Any files already moved are at {kept}*."
        ) from e
    try:
        _overwrite(staged, live_path)
    except Exception as e:
        raise RuntimeError(f"{note} Restoring into a new file then failed: {e}") from e
    return [note]


class VectorRestoreError(RuntimeError):
    """The books were restored but their vectors were not."""


def _restore_chromadb(
    client: ClientAPI,
    vectors: dict[str, list[Any]],
    collection_name: str = "mnemo",
    batch_size: int = 5000,
) -> int:
    """Restore ChromaDB vectors from a checked export.

    Deletes any existing collection and recreates it with cosine distance
    before restoring vectors in batches.

    Args:
        client: ChromaDB client to restore into.
        vectors: Checked contents of chroma_export.json.
        collection_name: Name of the collection to create.
        batch_size: Number of vectors to insert per batch.

    Returns:
        Total number of vectors restored.
    """
    ids, embeddings = vectors["ids"], vectors["embeddings"]
    metadatas, documents = vectors["metadatas"], vectors["documents"]

    # Remove existing collection if present, then recreate with cosine metric
    with contextlib.suppress(Exception):
        client.delete_collection(collection_name)

    collection = client.create_collection(
        name=collection_name,
        metadata={"hnsw:space": "cosine"},
    )

    # Insert in batches
    total = len(ids)
    for start in range(0, total, batch_size):
        end = start + batch_size
        batch_ids = ids[start:end]
        batch_embs = embeddings[start:end]
        batch_metas = metadatas[start:end]
        batch_docs = documents[start:end] if documents else None

        kwargs: dict[str, Any] = {
            "ids": batch_ids,
            "embeddings": batch_embs,
            "metadatas": batch_metas,
        }
        if batch_docs:
            kwargs["documents"] = batch_docs

        collection.add(**kwargs)

    return total


def restore_backup(
    archive_path: Path,
    db_path: Path,
    chroma_client: ClientAPI | Callable[[], ClientAPI],
    force: bool = False,
    collection_name: str = "mnemo",
) -> dict[str, Any]:
    """Restore a Mnemo library from a backup archive.

    The archive is unpacked, checked and migrated before anything is replaced,
    so a bad one leaves the library untouched.

    Args:
        archive_path: Path to the .tar.gz backup archive.
        db_path: Destination path for the restored SQLite database.
        chroma_client: ChromaDB client to restore vectors into, or a function
            that opens one. The function is called only after the database is
            replaced, since opening ChromaDB can write.
        force: If True, overwrite existing database. Defaults to False.
        collection_name: Name of the ChromaDB collection to restore.

    Returns:
        Manifest dict from the archive. A "notes" list is added when the
        library replaced was damaged or from a newer Mnemo.

    Raises:
        FileExistsError: If ``db_path`` exists and ``force`` is False.
        ValueError: If the archive is damaged, incomplete, or from a newer Mnemo.
        RuntimeError: If another process kept the library locked.
        VectorRestoreError: If the books were restored but the vectors were not.
    """
    if db_path.exists() and not force:
        raise FileExistsError(f"Database already exists at {db_path}. Use force=True to overwrite.")

    with tempfile.TemporaryDirectory() as staging_dir:
        staging = Path(staging_dir)
        try:
            with tarfile.open(archive_path, "r:gz") as tar:
                _safe_extract(tar, staging)
        except (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile) as e:
            raise ValueError(f"{archive_path} is not a readable backup archive: {e}") from e

        manifest = _load_manifest(staging / "manifest.json")
        vectors = _load_vectors(staging / "chroma_export.json", manifest.get("vector_count"))
        staged_db = staging / "mnemo.db"
        _prepare_database(staged_db, manifest)

        # Resolved so a damaged library behind a symlink is moved where it really lives.
        live_path = db_path.resolve()
        live_path.parent.mkdir(parents=True, exist_ok=True)
        notes = _replace_library(staged_db, live_path)

    try:
        client = chroma_client() if callable(chroma_client) else chroma_client
        _restore_chromadb(client, vectors, collection_name=collection_name)
    except Exception as e:
        raise VectorRestoreError(
            " ".join(
                [
                    f"Books were restored to {db_path}, but their vectors were not: {e}. "
                    "Semantic search won't work until you restore again with --force or run "
                    "`mnemo reindex`; keyword search works now.",
                    *notes,
                ]
            )
        ) from e

    return {**manifest, "notes": notes} if notes else manifest
