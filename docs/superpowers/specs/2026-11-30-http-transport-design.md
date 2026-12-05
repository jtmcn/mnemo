# MCP over HTTP — Design

**Status:** Approved 2026-11-30

## Intent

Run mnemo on one always-on host and reach it from every other device, so the
library, summaries and reading positions live in one copy and nothing syncs.
This step makes the existing MCP server reachable over HTTP on a private
network (Tailscale). Later steps build on it: a web UI (the CLI isn't usable
remotely), then OAuth and a public address for the Claude phone app.

## Goals

- `mnemo serve --http` serves the same 16 tools over FastMCP's streamable HTTP
  transport. Plain `mnemo serve` stays stdio, unchanged.
- Bearer-token auth that is never off in HTTP mode.
- One long-lived process serves several clients at once, safely.
- Documented host setup: running it as a service, plus `tailscale serve` for
  HTTPS on the tailnet.
- Documented client setup, so tools still appear as `mcp__mnemo__*` and the
  plugin's summary skills work unchanged.

## Non-goals

- OAuth, a public address, or the phone app and claude.ai (a later step; this
  design must not block it).
- Uploading books from a client device (the web UI step).
- The web UI itself.
- Syncing or replicating the library.

## Anti-goals

- An HTTP endpoint anyone on the network can call without a token.
- Changing tool names, signatures or behaviour for stdio users.

## Approaches

- **A. Native HTTP mode in `mnemo serve` (chosen).** One process, shared vector
  worker, and the same endpoint the phone-app step extends with OAuth.
- **B. Stdio over SSH** (`command: ssh host mnemo serve`). Works today with no
  code, but starts a server per session and can't serve the phone app. It's
  still a fine stopgap until A ships.
- **C. A generic stdio-to-HTTP proxy** (mcp-proxy, supergateway). Adds a
  dependency outside the project, has B's downsides, and puts future auth
  outside mnemo. Dropped.

## Design

**CLI.** `mnemo serve --http [--host 127.0.0.1] [--port 8765]`. The bind host
defaults to loopback, and `MNEMO_HTTP_HOST` / `MNEMO_HTTP_PORT` mirror the
flags.

**Auth.** `MNEMO_AUTH_TOKEN` is required whenever `--http` is set, whatever
the bind address. If it's missing, mnemo exits with a message saying how to
make one (`openssl rand -hex 32`). A loopback bind is not exempt, because
`tailscale serve` proxies the whole tailnet to `127.0.0.1`. Clients send
`Authorization: Bearer <token>`. Auth attaches to the already-built `mcp`
object at `run()` time, through FastMCP's token-verifier interface (a static
verifier or a small custom one with a constant-time compare: builder's call).
That interface is the seam the later OAuth step swaps.

**Tools that take paths.** `add_book` and `reindex_all_books` stay exposed.
Their paths are on the host's disk, and their docstrings say so, so a remote
client doesn't pass a path from its own machine.

**Concurrency.** The server already serializes its pieces. The shared SQLite
connection lives on the event-loop thread, threaded work opens its own
connection, and `VectorWorker.call` holds a lock. HTTP is the first time
several clients hit these at once, so a test drives concurrent search, save
and read calls against a single server.

**Writes from the host CLI while the server runs.** Until the web UI exists,
books get added with `mnemo add` on the host. Chroma doesn't support two
processes writing at once, and the README already says to restart `serve`
after `restore`. The default idle unload (300 s) usually means the server's
worker isn't running, but this has to be checked. The builder verifies whether
a server sees vectors that a host `mnemo add` wrote while its worker was
loaded. If it doesn't, the fix is cheap: stop the worker when a write
finishes, or document the restart. Either way, the README states the rule.

**Running it on the host.** README sections with a sample launchd plist
(macOS) and systemd unit (Linux), and a `tailscale serve` one-liner for HTTPS
on the tailnet. Logging stays on stderr.

**Clients.**
- Claude Code: `claude mcp add --transport http mnemo https://<host>.<tailnet>.ts.net/mcp --header "Authorization: Bearer $MNEMO_AUTH_TOKEN"`.
  Keeping the server name `mnemo` keeps the tool names the skills expect.
- Claude Desktop: its local config only launches stdio servers, and its
  custom connectors connect from Anthropic's cloud, which can't reach a
  tailnet. It needs a local stdio bridge such as `mcp-remote` (to verify; see
  below).
- The plugin ships no MCP server config, so a client device doesn't start a
  local server next to the remote one.

## Left to the builder

- Verify the Claude Desktop path (`mcp-remote` or equivalent) and document it.
- Verify FastMCP accepts the tailnet hostname when `tailscale serve` proxies
  to a loopback bind (Host-header or DNS-rebinding checks).
- The default port, the endpoint path, and which token-verifier class to use.
- The cross-process vector staleness check described above, and its fix.
- Version bump: MINOR (new feature), per CLAUDE.md, done with the
  implementation, not this doc.
