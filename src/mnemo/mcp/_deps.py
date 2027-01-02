"""Shared lazily-initialized dependencies for the MCP tool modules.

One process, one SQLite connection, one SearchService. The domain tool
modules (tools_search, tools_books, tools_metadata) all pull from here.
The connection is bound to the event-loop thread, so sync tools that use it
register with run_in_thread=False; threaded work opens its own connection.
"""

from __future__ import annotations

import sqlite3

from fastmcp.exceptions import ToolError

from mnemo.search import SearchService
from mnemo.storage import (
    BookRepository,
    ChunkRepository,
    SchemaTooNewError,
    SummaryRepository,
    get_connection,
    init_db,
)
from mnemo.storage.database import get_db_path

_search_service: SearchService | None = None
_db_connection: sqlite3.Connection | None = None


def _connection() -> sqlite3.Connection:
    """Get or open the process-wide SQLite connection (lazy init)."""
    global _db_connection
    if _db_connection is None:
        db_path = get_db_path()
        try:
            init_db(db_path)
            _db_connection = get_connection(db_path)
        except SchemaTooNewError as e:
            # A ToolError reaches the client as written, without a logged traceback.
            raise ToolError(f"Error: {e}") from e
    return _db_connection


def make_connection() -> sqlite3.Connection:
    """Get the shared SQLite connection."""
    return _connection()


def make_search_service() -> SearchService:
    """Get or create the process-wide SearchService (lazy init)."""
    global _search_service
    if _search_service is None:
        _search_service = SearchService()
    return _search_service


def make_book_repo() -> BookRepository:
    """Get a BookRepository over the shared connection."""
    return BookRepository(_connection())


def make_chunk_repo() -> ChunkRepository:
    """Get a ChunkRepository over the shared connection."""
    return ChunkRepository(_connection())


def make_summary_repo() -> SummaryRepository:
    """Get a SummaryRepository over the shared connection."""
    return SummaryRepository(_connection())


def reset() -> None:
    """Drop cached state. For tests only."""
    global _search_service, _db_connection
    # Clear the globals before closing: a close() that raises must not leave
    # _db_connection pointing at a dead connection, which would wedge reset()
    # permanently and keep handing the broken handle to make_*_repo().
    conn, _db_connection, _search_service = _db_connection, None, None
    if conn is not None:
        conn.close()
