"""Storage layer for Mnemo.

Provides SQLite persistence with FTS5 full-text search for books and chunks.

Main exports:
- init_db: Initialize database schema
- get_connection: Get a database connection
- get_db_path: Get default database path
- BookRepository: CRUD operations for books
- ChunkRepository: CRUD and search operations for chunks
- SummaryRepository: stored section summaries, overviews and reading progress
- FigureRepository: EPUB figures and their saved transcriptions
"""

from mnemo.storage.database import SchemaTooNewError, get_connection, get_db_path, init_db
from mnemo.storage.figures import Figure, FigureRepository
from mnemo.storage.repository import BookRepository, ChunkRepository, SectionRange
from mnemo.storage.summaries import SummaryRepository

__all__ = [
    "SchemaTooNewError",
    "init_db",
    "get_connection",
    "get_db_path",
    "BookRepository",
    "ChunkRepository",
    "SectionRange",
    "SummaryRepository",
    "Figure",
    "FigureRepository",
]
