"""A library written by a newer mnemo is refused everywhere, and left untouched."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from fastmcp import Client
from typer.testing import CliRunner

from mnemo.cli import app
from mnemo.mcp import _deps
from mnemo.mcp.server import mcp
from mnemo.storage import SchemaTooNewError, get_connection, init_db
from mnemo.storage.migrations import LATEST_VERSION

NEWER = LATEST_VERSION + 1
SIDECARS = {
    "checkpointed": (),
    "wal": ("-wal",),
    "wal-and-shm": ("-wal", "-shm"),
}


def _snapshot(directory: Path) -> dict[str, bytes]:
    """Every file with content, except -shm, which readers write their place to."""
    return {
        str(p.relative_to(directory)): p.read_bytes()
        for p in directory.rglob("*")
        if p.is_file() and p.stat().st_size and not p.name.endswith("-shm")
    }


def _newer_library(path: Path, tmp_path: Path, sidecars: tuple[str, ...]) -> None:
    """Write a library at `path` stamped NEWER; with sidecars, only the WAL says so."""
    source = tmp_path / "source" / "mnemo.db"
    init_db(source)
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("UPDATE schema_version SET version = ?", (NEWER,))
        conn.commit()
        if not sidecars:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Copied while open: closing would fold the WAL into the main file.
        for suffix in ("", *sidecars):
            shutil.copyfile(f"{source}{suffix}", f"{path}{suffix}")


@pytest.fixture(params=SIDECARS.values(), ids=SIDECARS.keys())
def newer_db(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    db = tmp_path / "library" / "mnemo.db"
    _newer_library(db, tmp_path, request.param)
    return db


@pytest.fixture
def newer_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    _newer_library(home / ".mnemo" / "mnemo.db", tmp_path, ("-wal", "-shm"))
    return home


@pytest.mark.parametrize("opener", [init_db, get_connection])
def test_opening_a_newer_library_is_refused_and_changes_no_content(newer_db: Path, opener) -> None:
    before = _snapshot(newer_db.parent)

    with pytest.raises(SchemaTooNewError) as caught:
        opener(newer_db)

    assert str(NEWER) in str(caught.value)
    assert str(LATEST_VERSION) in str(caught.value)
    assert _snapshot(newer_db.parent) == before


def test_a_newer_library_in_rollback_mode_keeps_its_journal_mode(tmp_path: Path) -> None:
    db = tmp_path / "library" / "mnemo.db"
    _newer_library(db, tmp_path, ())
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode = DELETE").fetchone() == ("delete",)
    before = _snapshot(db.parent)

    with pytest.raises(SchemaTooNewError):
        init_db(db)

    assert _snapshot(db.parent) == before


def test_closing_a_supported_library_folds_in_its_wal(tmp_path: Path) -> None:
    db = tmp_path / "mnemo.db"
    init_db(db)
    with closing(get_connection(db)) as conn:
        conn.execute("CREATE TABLE extra (x)")
        conn.commit()
        assert Path(f"{db}-wal").exists()
    assert not Path(f"{db}-wal").exists()


def test_a_non_integer_schema_version_is_named(tmp_path: Path) -> None:
    db = tmp_path / "mnemo.db"
    init_db(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE schema_version SET version = 'twelve'")
        conn.commit()

    with pytest.raises(ValueError, match="'twelve', not a whole number"):
        init_db(db)


_OPEN_LOOP = """
import sys, time
from contextlib import closing
from pathlib import Path
from mnemo.storage.database import get_connection, init_db
db, end = Path(sys.argv[1]), time.monotonic() + float(sys.argv[2])
opens = 0
while time.monotonic() < end:
    init_db(db)
    with closing(get_connection(db)) as conn:
        conn.execute("UPDATE books SET title = title")
        conn.commit()
    opens += 2
print(opens)
"""


def test_processes_can_open_and_close_one_library_at_once(tmp_path: Path) -> None:
    db = tmp_path / "mnemo.db"
    init_db(db)
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _OPEN_LOOP, str(db), "1.5"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    for proc in procs:
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err
        assert int(out) > 0


@pytest.mark.parametrize(
    "args",
    [
        ["list", "--json"],
        ["search", "x", "--json"],
        ["remove", "abc123", "--json"],
        ["reindex", "--json"],
        ["backup", "out.tar.gz", "--json"],
        ["reading", "--json"],
        ["migrate-cosine", "--json"],
        ["add", "book.pdf", "--json"],
        ["list"],
        ["search", "x"],
        ["export", "paths.txt"],
        ["summary", "show", "abc123", "--kind", "fiction"],
    ],
    ids=" ".join,
)
def test_cli_reports_a_newer_library(
    newer_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("book.pdf").write_bytes(b"%PDF-")
    before = _snapshot(newer_home)

    result = CliRunner().invoke(app, args)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    if "--json" in args:
        message = json.loads(result.stdout)["error"]
    else:
        message = " ".join(result.output.split())
    assert f"version {NEWER}" in message
    assert f"version {LATEST_VERSION}" in message
    assert "Semantic search failed" not in message
    assert _snapshot(newer_home) == before


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("list_available_books", {}),
        ("search_books", {"query": "x"}),
        ("list_reading", {}),
        ("list_figures", {"book_id": "abc123"}),
        ("enrich_book", {"book_id": "abc123"}),
        ("remove_book", {"book_id": "abc123"}),
        ("reindex_all_books", {}),
        ("add_book", {"file_path": "book.pdf"}),
    ],
)
async def test_mcp_tools_report_a_newer_library(
    newer_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: dict[str, str],
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("book.pdf").write_bytes(b"%PDF-")
    before = _snapshot(newer_home)
    _deps.reset()
    try:
        async with Client(mcp) as client:
            result = await client.call_tool(tool, args, raise_on_error=False)
    finally:
        _deps.reset()

    text = result.content[0].text
    assert text.startswith("Error: ")
    assert f"version {NEWER}" in text
    assert f"version {LATEST_VERSION}" in text
    assert "Traceback" not in text
    assert _snapshot(newer_home) == before
