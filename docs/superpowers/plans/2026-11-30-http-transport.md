# MCP over HTTP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `mnemo serve --http` serves the existing MCP tools over streamable HTTP with mandatory bearer-token auth, for one host reached over Tailscale.

**Architecture:** A new `mnemo/mcp/http.py` resolves HTTP settings (flags over env), builds a constant-time bearer `TokenVerifier`, and produces the kwargs shared by `mcp.run(transport="http", ...)` and `mcp.http_app(...)`, so tests drive the same app the server runs. `server.run()` gains an HTTP branch; `cli.serve` gains flags. Stdio is untouched.

**Tech Stack:** Python 3.13, FastMCP 4.1 (`TokenVerifier`, `http_app`, host-origin protection), Typer, Starlette `TestClient`, uvicorn, pytest.

**Spec:** `docs/superpowers/specs/2026-11-30-http-transport-design.md`

## Global Constraints

- Plain `mnemo serve` stays stdio with unchanged behaviour.
- `MNEMO_AUTH_TOKEN` is required whenever `--http` is set, for every bind address including loopback.
- Default bind `127.0.0.1`, default port `8765`, endpoint path `/mcp`.
- Env vars: `MNEMO_AUTH_TOKEN`, `MNEMO_HTTP_HOST`, `MNEMO_HTTP_PORT`, `MNEMO_HTTP_ALLOWED_HOSTS` (comma-separated). Flags override env.
- Tool names and signatures don't change; the server name stays `mnemo v{__version__}`.
- The token never appears in logs or error messages.
- Gates before each commit: `ruff format --check src/ tests/`, `ruff check src/ tests/`, `mypy src/`, `pytest -m "not integration"`. No skips and no ignore comments. Coverage stays ≥ 80%.
- Comments terse: 1–2 lines, only the non-obvious why.
- Version goes 5.1.1 → 5.2.0 in `pyproject.toml`, `plugin/.claude-plugin/plugin.json` and CLAUDE.md's "Current version", then run `uv lock` (Task 5).

## Review Focus

1. **A token pasted with a trailing newline or spaces** (`MNEMO_AUTH_TOKEN=$(cat token)`, editor-saved env files). Expected: whitespace is stripped, and whitespace-only counts as missing. Test in Task 1.
2. **A request arriving via `tailscale serve` with `Host: box.tailnet.ts.net` against a loopback bind.** Expected: 200 when that host is in allowed hosts, 421 when it isn't. Test in Task 1.
3. **`--host`, `--port` or `--allowed-host` given without `--http`.** Expected: exit code 2 and a message, not silently serving stdio. Test in Task 2.
4. **`MNEMO_HTTP_PORT=abc` or out of range.** Expected: exit code 2 naming the variable, not a traceback. Test in Task 1/2.
5. **The token leaking into logs on a rejected or accepted request.** Expected: no log record contains it. Test in Task 1.

---

### Task 1: HTTP settings, bearer verifier, shared app kwargs

**Files:**
- Create: `src/mnemo/mcp/http.py`
- Test: `tests/test_mcp_http.py`

**Interfaces:**
- Produces:
  - `MCP_PATH = "/mcp"`, `DEFAULT_HTTP_HOST = "127.0.0.1"`, `DEFAULT_HTTP_PORT = 8765`
  - `class HttpConfigError(ValueError)`: its message is user-facing and never contains the token.
  - `@dataclass(frozen=True) class HttpSettings: host: str; port: int; token: str; allowed_hosts: tuple[str, ...]` with a `__repr__` that masks `token`.
  - `def load_http_settings(host: str | None = None, port: int | None = None, allowed_hosts: list[str] | None = None) -> HttpSettings`: flag, else env, else default. Raises `HttpConfigError` when the token is missing or blank (the message suggests `openssl rand -hex 32`), or when the port isn't an int in 1–65535 (the message names `MNEMO_HTTP_PORT` when the value came from env).
  - `class BearerTokenVerifier(TokenVerifier)`: `__init__(self, token: str)`, and `async verify_token(self, token: str) -> AccessToken | None` using `hmac.compare_digest`, returning `AccessToken(token=token, client_id="mnemo", scopes=[])` on a match. Not FastMCP's `StaticTokenVerifier`, whose docstring says not to use it in production and which compares with a dict lookup.
  - `def http_kwargs(settings: HttpSettings) -> dict[str, Any]`: `{"path": MCP_PATH, "allowed_hosts": list(settings.allowed_hosts) or None}`. Passed to both `mcp.http_app(**...)` and `mcp.run(transport="http", host=..., port=..., **...)`.
  - `def configure_auth(server: FastMCP, settings: HttpSettings) -> None`: sets `server.auth = BearerTokenVerifier(settings.token)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_mcp_http.py`. Use `monkeypatch` for env, plus an autouse fixture that clears all four `MNEMO_*` HTTP vars and restores `mcp.auth = None` after each test. App helper: `configure_auth(mcp, s); app = mcp.http_app(**http_kwargs(s))`, used inside `with TestClient(app, base_url="http://127.0.0.1:8765") as c:`. The MCP initialize request: `c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}, headers={"Accept": "application/json, text/event-stream", **auth})`.

```python
def test_missing_token_raises(): with pytest.raises(HttpConfigError, match="MNEMO_AUTH_TOKEN"): load_http_settings()
def test_blank_token_counts_as_missing(monkeypatch): setenv("MNEMO_AUTH_TOKEN", "  \n"); raises HttpConfigError
def test_token_whitespace_is_stripped(monkeypatch): setenv("MNEMO_AUTH_TOKEN", " abc\n"); assert load_http_settings().token == "abc"
def test_defaults(monkeypatch): token set; s == HttpSettings("127.0.0.1", 8765, "abc", ())
def test_flags_override_env(monkeypatch): env host/port/allowed set; flags win
def test_allowed_hosts_env_is_comma_split(monkeypatch): "a.ts.net, b.ts.net" -> ("a.ts.net", "b.ts.net")
def test_bad_port_env_names_variable(monkeypatch): MNEMO_HTTP_PORT="abc" -> HttpConfigError match "MNEMO_HTTP_PORT"; "70000" likewise
def test_repr_masks_token(): "abc" not in repr(HttpSettings(..., token="abc", ...))
def test_request_without_token_is_401(): status == 401
def test_request_with_wrong_token_is_401(): Authorization "Bearer nope" -> 401
def test_request_with_token_initializes(): "Bearer abc" -> 200
def test_tailnet_host_allowed_when_listed(): allowed_hosts=("box.tailnet.ts.net",), headers Host=box.tailnet.ts.net -> 200
def test_tailnet_host_rejected_when_not_listed(): same Host, no allowed hosts -> 421
def test_token_never_logged(caplog): caplog.set_level(DEBUG); send a wrong and a right request; token not in caplog.text
```

- [ ] **Step 2: Run them to see them fail.**
Run: `pytest tests/test_mcp_http.py -v`
Expected: collection error, `ModuleNotFoundError: mnemo.mcp.http`.

- [ ] **Step 3: Implement `src/mnemo/mcp/http.py`** with the interfaces above. Read env inside `load_http_settings`, not at import.

- [ ] **Step 4: Run them to see them pass,** then run the four gates.
Run: `pytest tests/test_mcp_http.py -v`
Expected: all PASS. If the 421 or 200 host tests fail, check what `allowed_hosts` FastMCP's "auto" host-origin protection expects (`fastmcp/server/http.py`, `_resolve_allowed_hosts_for_run`) and adjust `http_kwargs`, not the tests.

- [ ] **Step 5: Commit**
```bash
git add src/mnemo/mcp/http.py tests/test_mcp_http.py
git commit -m "feat: HTTP settings and bearer-token auth for the MCP server"
```

### Task 2: `mnemo serve --http`

**Files:**
- Modify: `src/mnemo/mcp/server.py` (`run`, lines 59–70)
- Modify: `src/mnemo/cli.py` (`serve`, lines 888–895)
- Test: `tests/test_cli.py`, `tests/test_mcp_http.py`

**Interfaces:**
- Consumes: `load_http_settings`, `configure_auth`, `http_kwargs`, `HttpSettings`, `HttpConfigError` from Task 1.
- Produces: `def run(http: HttpSettings | None = None) -> None` in `server.py`. With `None` it serves stdio exactly as today. Otherwise it applies the same vector-backend setup and atexit, then `configure_auth(mcp, http)` and `mcp.run(transport="http", host=http.host, port=http.port, show_banner=False, **http_kwargs(http))`, logging `host:port/mcp` and never the token.
- CLI: `mnemo serve [--http] [--host TEXT] [--port INT] [--allowed-host TEXT]...` (`--allowed-host` is repeatable).

- [ ] **Step 1: Write the failing tests.** In `tests/test_cli.py`, patch `mnemo.mcp.server.run` and invoke the CLI with `runner`:

```python
def test_serve_defaults_to_stdio(): invoke ["serve"]; run called once with http=None (or no args)
def test_serve_http_passes_settings(monkeypatch): token env; ["serve","--http","--port","9000","--allowed-host","box.ts.net"]; run's http == HttpSettings("127.0.0.1", 9000, "abc", ("box.ts.net",))
def test_serve_http_without_token_exits_2(): exit_code == 2; "MNEMO_AUTH_TOKEN" in output; run not called
def test_serve_http_bad_port_env_exits_2(monkeypatch): MNEMO_HTTP_PORT="abc" -> exit 2, "MNEMO_HTTP_PORT" in output
def test_http_flags_without_http_exit_2(): ["serve","--port","9000"] -> exit 2; run not called
def test_serve_help_lists_http(): "--http" in ["serve","--help"] output
```

In `tests/test_mcp_http.py`, patch `mnemo.mcp.server.mcp.run` and `mnemo.vectors.backend.configure`:

```python
def test_run_http_configures_auth_and_transport(): run(HttpSettings(...)); mcp.run called with transport="http", host, port, path="/mcp", show_banner=False; isinstance(mcp.auth, BearerTokenVerifier)
def test_run_without_settings_stays_stdio(): run(); mcp.run called with no transport arg; mcp.auth is None
```

- [ ] **Step 2: Run them to see them fail.**
Run: `pytest tests/test_cli.py tests/test_mcp_http.py -v -k "serve or run_"`
Expected: FAIL on unknown option `--http` or an unexpected argument to `run`.

- [ ] **Step 3: Implement.** In `cli.serve`, call `load_http_settings` only when `--http` is set, and turn `HttpConfigError` into a red console message plus `typer.Exit(2)`. Update the `serve` docstring to mention both transports.

- [ ] **Step 4: Run them to see them pass,** then run the four gates.
Expected: all PASS, and the existing `test_serve_help` still passes.

- [ ] **Step 5: Commit**
```bash
git add src/mnemo/mcp/server.py src/mnemo/cli.py tests/test_cli.py tests/test_mcp_http.py
git commit -m "feat: mnemo serve --http"
```

### Task 3: Concurrent clients against one live server

**Files:**
- Test: `tests/test_mcp_http_live.py`

**Interfaces:**
- Consumes: `load_http_settings`, `configure_auth`, `http_kwargs` (Task 1).

- [ ] **Step 1: Write the test** `test_concurrent_clients_share_one_server`:
  - Set `HOME` to `tmp_path` with monkeypatch. Seed one book with 5 chunks through `BookRepository` / `ChunkRepository` on `get_db_path()`.
  - Call `_deps.reset()` before and after, and `backend.configure("shared")`.
  - Build the app as in Task 1. Run it with `uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=<free port>, log_level="warning"))` in a daemon thread, and wait until `server.started`.
  - Use 5 `fastmcp.Client(f"http://127.0.0.1:{port}/mcp", auth="abc")` instances in `asyncio.gather`. Each saves a distinct `save_section_summary` (kind `nonfiction`, section `[f"Part {i}"]`, label `f"Part {i}"`, sequences i..i) and calls `get_book_chunks` and `list_available_books`.
  - Assert: no call raised, all 5 summaries come back from one final `get_summaries`, and the server thread is still alive. Then set `server.should_exit = True` and join.
  - Bound the gather with `asyncio.wait_for(..., 30)` (pytest-timeout isn't a dependency).

- [ ] **Step 2: Run it.**
Run: `pytest tests/test_mcp_http_live.py -v`
Expected: PASS. If it fails on thread affinity (SQLite objects created in a thread can only be used in that same thread), the fix belongs in `_deps`: one connection per event-loop thread, keyed by `threading.get_ident()`. Don't weaken the test.

- [ ] **Step 3: Commit**
```bash
git add tests/test_mcp_http_live.py
git commit -m "test: concurrent HTTP clients against one mnemo server"
```

### Task 4: Server sees vectors written by a host-side `mnemo add`

**Files:**
- Test: `tests/test_vector_worker.py`
- Modify (only if the test fails): `src/mnemo/vectors/worker.py` (`VectorWorker`)

**Interfaces:**
- Consumes: `VectorWorker`, `RemoteVectorStore`, `VectorConfig(persist_path=...)`.

- [ ] **Step 1: Write the test** `test_worker_sees_vectors_added_by_another_process`:
  - Use a real Chroma at `tmp_path / "chroma"`. Create a `VectorWorker(idle_seconds=300)` and a `RemoteVectorStore`, add 1 vector for book `a`, and assert `count() == 1`, which leaves the worker loaded.
  - Then run a `subprocess` (`sys.executable -I -c ...`) that opens `mnemo.vectors.store.VectorStore(VectorConfig(persist_path=...))`, adds 1 vector for book `b`, and closes it.
  - Assert the worker's `count() == 2` and `count("b") == 1`.

- [ ] **Step 2: Run it.**
Run: `pytest tests/test_vector_worker.py -v -k another_process`
- PASS: keep it as a regression test, and Task 5's README says no restart is needed after a host `mnemo add`.
- FAIL: go to Step 3.

- [ ] **Step 3 (only on FAIL): Reload the worker when another process wrote.** In `VectorWorker`, record the `st_mtime_ns` of `<persist_path>/chroma.sqlite3` after starting the child and after each call this worker makes. Before each call, if the file's current mtime differs from the recorded one, stop the child so `_ensure_running_locked` starts a fresh one. The child reads its own writes, so only foreign writes trigger a restart. Rerun Step 2 and expect PASS. Add `test_worker_does_not_restart_after_its_own_writes`, asserting `worker.pid` is unchanged across two `add` calls.

- [ ] **Step 4: Run the four gates, then commit.**
```bash
git add tests/test_vector_worker.py src/mnemo/vectors/worker.py
git commit -m "fix: server sees vectors added by another process"   # or "test: ..." if Step 3 was skipped
```

### Task 5: Docs, tool docstrings, version

**Files:**
- Modify: `README.md` (new "Run on one host over HTTP" section after "Configure embeddings")
- Modify: `.env.example` (new "HTTP server" block)
- Modify: `src/mnemo/mcp/tools_books.py` (`add_book` and `reindex_all_books` docstrings)
- Modify: `pyproject.toml`, `plugin/.claude-plugin/plugin.json`, `CLAUDE.md` (version 5.2.0), `uv.lock`

- [ ] **Step 1: Tool docstrings.** `add_book` `file_path`: "Absolute path on the machine running the mnemo server (not the client's machine)". `reindex_all_books`: one sentence saying it reads source files from the server's disk. Run `pytest tests/test_mcp.py` and expect PASS (some tests may pin docstring text; update them to match).

- [ ] **Step 2: README section** covering:
  - make a token (`openssl rand -hex 32`);
  - `MNEMO_AUTH_TOKEN=... mnemo serve --http`;
  - `tailscale serve --bg 8765`, plus `--allowed-host <host>.<tailnet>.ts.net`;
  - a launchd plist (`~/Library/LaunchAgents/com.mnemo.serve.plist`, `KeepAlive`, env vars, stderr log path) and a systemd user unit;
  - Claude Code: `claude mcp add --transport http mnemo https://<host>.<tailnet>.ts.net/mcp --header "Authorization: Bearer $MNEMO_AUTH_TOKEN"`. Name the server `mnemo` so the plugin skills find their tools;
  - Claude Desktop through `npx mcp-remote <url> --header "Authorization: Bearer ${MNEMO_AUTH_TOKEN}"`, with the env var in the server's `env` block, marked "verify on your machine";
  - books are added on the host (`mnemo add`), and the result of Task 4 (no restart needed, or a restart is needed);
  - restart after `restore`, as today.

- [ ] **Step 3: `.env.example`.** Add the four variables with one-line comments, in the file's existing style.

- [ ] **Step 4: Version.** Set 5.2.0 in `pyproject.toml`, `plugin.json` and CLAUDE.md, then run `uv lock`.
Run: `pytest -m "not integration"`. Expected: PASS, including the plugin-version test.

- [ ] **Step 5: Run the four gates, then commit.**
```bash
git add README.md .env.example src/mnemo/mcp/tools_books.py tests/ pyproject.toml plugin/.claude-plugin/plugin.json CLAUDE.md uv.lock
git commit -m "docs: run mnemo on one host over HTTP; bump to 5.2.0"
```

### Manual check (operator, after merge)

On the host: `mnemo serve --http` behind `tailscale serve`. From a second device, add it to Claude Code, then run `list_available_books` and one `save_section_summary`. Try Claude Desktop through `mcp-remote` and fix the README if the incantation differs.
