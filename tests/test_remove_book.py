"""remove_book releases its database and vector handles when a delete fails."""

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mnemo import ingest
from mnemo.storage import get_connection


def test_closes_the_connection_when_the_delete_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[sqlite3.Connection] = []

    def connect(db_path: Path | None = None) -> sqlite3.Connection:
        opened.append(get_connection(db_path))
        return opened[-1]

    monkeypatch.setattr(ingest, "get_connection", connect)
    monkeypatch.setattr(
        ingest.SummaryRepository, "delete_book", MagicMock(side_effect=RuntimeError("boom"))
    )

    with pytest.raises(RuntimeError, match="boom"):
        ingest.remove_book("abc123", tmp_path / "m.db", tmp_path / "chroma")

    [conn] = opened
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        conn.execute("SELECT 1")


def test_closes_the_vector_store_when_the_delete_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MagicMock()
    store.delete_by_book.side_effect = RuntimeError("boom")
    monkeypatch.setattr("mnemo.vectors.backend.open_store", lambda config: store)

    with pytest.raises(RuntimeError, match="boom"):
        ingest.remove_book("abc123", tmp_path / "m.db", tmp_path / "chroma")

    store.close.assert_called_once_with()
