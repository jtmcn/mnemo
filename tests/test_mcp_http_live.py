"""One live HTTP server shared by several concurrent MCP clients."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sqlite3
import threading
import time

import pytest
import uvicorn
from fastmcp import Client

from mnemo.mcp import _deps
from mnemo.mcp.http import HttpSettings, configure_auth, http_kwargs
from mnemo.mcp.server import mcp
from mnemo.models import Book, Chunk
from mnemo.storage import BookRepository, ChunkRepository, get_connection, init_db
from mnemo.storage.database import get_db_path
from mnemo.vectors import backend

BOOK = "abc123"
TOKEN = "abc"
CLIENTS = 5


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def seeded_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    db = get_db_path()
    init_db(db)
    conn = get_connection(db)
    BookRepository(conn).add(Book(id=BOOK, title="Dune", file_hash="a" * 64))
    ChunkRepository(conn).add_many(
        [
            Chunk(
                book_id=BOOK, content=f"c{i}", token_count=5, section_path=[f"Part {i}"], sequence=i
            )
            for i in range(CLIENTS)
        ]
    )
    conn.close()
    _deps.reset()
    backend.configure("shared")
    yield
    # The connection belongs to the server thread; reset() clears it before close() raises.
    with contextlib.suppress(sqlite3.ProgrammingError):
        _deps.reset()
    backend.configure("per_call")
    mcp.auth = None


@pytest.fixture
def live_server(seeded_home):
    port = _free_port()
    configure_auth(mcp, HttpSettings("127.0.0.1", port, TOKEN))
    app = mcp.http_app(**http_kwargs())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp", thread
    server.should_exit = True
    thread.join(10)


async def _client_session(url: str, i: int) -> None:
    async with Client(url, auth=TOKEN) as client:
        await client.call_tool(
            "save_section_summary",
            {
                "book_id": BOOK,
                "kind": "nonfiction",
                "section_path": [f"Part {i}"],
                "label": f"Part {i}",
                "start_sequence": i,
                "end_sequence": i,
                "content": f"summary {i}",
            },
        )
        await client.call_tool(
            "get_book_chunks", {"book_id": BOOK, "start_sequence": 0, "end_sequence": CLIENTS - 1}
        )
        await client.call_tool("list_available_books", {})


async def test_concurrent_clients_share_one_server(live_server):
    url, thread = live_server
    await asyncio.wait_for(asyncio.gather(*(_client_session(url, i) for i in range(CLIENTS))), 30)

    async with Client(url, auth=TOKEN) as client:
        result = await client.call_tool("get_summaries", {"book_id": BOOK, "kind": "nonfiction"})
    text = str(result.content[0].text)
    for i in range(CLIENTS):
        assert f"summary {i}" in text
    assert thread.is_alive()
