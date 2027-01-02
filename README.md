# Mnemo

[![CI](https://github.com/jtmcn/mnemo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/jtmcn/mnemo/actions/workflows/ci.yml)
[![Python versions](https://img.shields.io/badge/python-3.13%20%7C%203.14-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/github/license/jtmcn/mnemo)](LICENSE)

Personal technical book library with semantic search via MCP.

Mnemo indexes EPUB and PDF books you already own — keeping code, math and
table blocks intact — and exposes them to Claude Code and Claude Desktop as MCP tools,
so an answer arrives with the book and section it came from. The same library is
searchable from the terminal with `mnemo search`.

## Demo

Real output, reproducible from this repo's test fixture with no embedding
endpoint configured (keyword-only mode):

```console
$ mnemo add tests/fixtures/sample.epub
Added: Python Testing Guide by Test Author (10b05d) - 5 chunks
Note: ISBN 9781234567890 may be invalid (bad checksum)
Embeddings skipped: MNEMO_EMBED_BASE_URL must be set to an OpenAI-compatible endpoint
(e.g. https://api.openai.com/v1), along with MNEMO_EMBED_API_KEY unless the provider
needs no auth.
Keyword search works now. Re-run `mnemo add --force tests/fixtures/sample.epub` to add
semantic search.

$ mnemo search test_addition -n 2
Python Testing Guide > Chapter 2: Code Examples
Here is a simple test function:

def test_addition():
    assert 1 + 1 == 2
    assert 2 + 2 == 4

def test_subtraction():
    assert 5 - 3 == 2
    assert 10 - 7 == 3
```

## Features

- **Structure-preserving parsing** — EPUB, with code, math and table
  blocks never split across chunks, so a listing arrives whole.
- **PDF** — born-digital PDFs, sectioned by their bookmark outline, with
  monospace blocks kept whole as code and running headers, footers and
  watermarks dropped. Symbols from Mathematical Pi and a few other symbol fonts
  are recovered, even where the PDF maps them to the wrong character; an
  unreadable glyph in any other font stays a `(cid:N)` placeholder. Displayed equations stay
  together as math blocks, with fractions and superscripts flattened to one
  line. No OCR: a scan without a text layer is rejected, and tables inside a
  PDF are indexed as plain text.
- **Hybrid retrieval** — SQLite FTS5 keyword search and ChromaDB vectors merged
  with reciprocal rank fusion; force one side with `mode="keyword"` or
  `mode="semantic"`.
- **Degrades honestly** — with no embedding endpoint configured, books still
  index and search falls back to keyword-only. A *configured* endpoint that
  fails raises instead of silently returning worse results.
- **19 MCP tools** — search, section outlines, contiguous chunk reads, add /
  remove / reindex, metadata edits, enrichment from Google Books and Open
  Library, stored book summaries with reading positions, and EPUB figures.
- **Book summaries** — a Claude Code plugin with skills for spoiler-safe fiction
  recaps, non-fiction outlines and reference maps, saved in mnemo as you read.
- **Collections** — group related books (`--collection "ERCOT Nodal Protocols"`)
  and scope searches to one group.
- **Intake checks** — duplicate detection by file hash, ISBN checksum
  validation, similar-title warnings before you index the same book twice.
- **Portable library** — `mnemo backup` writes one `.tar.gz` of database plus
  vectors; `mnemo restore` recreates it.

## Requirements

- **Python 3.13 or 3.14** — both are covered by CI. `pyproject.toml` requires
  ChromaDB 1.5.9+, since older releases can fail on 3.14 through Pydantic's v1 shim.
- **For semantic search (optional):** any OpenAI-compatible embeddings endpoint —
  anything serving `POST {base_url}/embeddings` (OpenAI, Voyage, Together, a
  local Ollama).

## Install

```sh
uv tool install git+https://github.com/jtmcn/mnemo
```

Or with pip:

```sh
pip install "git+https://github.com/jtmcn/mnemo"
```

> [!WARNING]
> Don't `pip install mnemo` — the PyPI name belongs to an unrelated project.
> This tool is installed from git.

From source, for development:

```sh
git clone git@github.com:jtmcn/mnemo.git
cd mnemo
uv sync --all-extras
uv run mnemo --help
```

## Configure embeddings

```sh
export MNEMO_EMBED_BASE_URL=https://api.openai.com/v1
export MNEMO_EMBED_API_KEY=sk-...
export MNEMO_EMBED_MODEL=text-embedding-3-small   # optional, this is the default
```

Mnemo does not read `.env` itself — use direnv, dotenv, or `source` it. See
[.env.example](.env.example) for every variable, including
`MNEMO_EMBED_MAX_TOKENS` (default 8192, the truncation ceiling per input),
`MNEMO_LOG_LEVEL` (MCP server only) and `MNEMO_VECTOR_IDLE_SECONDS` (MCP server
only, default 300: seconds of inactivity before the vector search process stops
and frees its memory; `0` keeps it in the server process and never unloads it;
the first search after an unload takes about 1 s longer). After `mnemo restore`
or `mnemo migrate-cosine`, restart `mnemo serve` so the server doesn't keep
serving the old vectors.

Switching embedding models changes the vector dimension, which ChromaDB locks on
first insert. Re-embed from scratch after a switch:

```sh
rm -rf ~/.mnemo/chroma && mnemo reindex
```

DOCX books added before 6.0.0 can't be re-embedded, so this leaves them with
keyword search only.

## Upgrading

Mnemo won't open a library that a newer version has upgraded. It names both
schema versions and changes nothing; upgrade mnemo to open it.

- **2.6.0** changes chunk boundaries: headings and tiny code fragments no
  longer stand alone. Run `mnemo reindex` to rebuild existing books.
- **2.7.0** recognises a book whose file metadata was edited (same content,
  new title/author) as the book already in the library when you `mnemo add`
  it, and keeps its ID and hand-edited metadata across `mnemo add --force`.
  `mnemo reindex` keeps every entry in place with the library's metadata; it
  does not merge entries that share content, so same-content duplicates
  already in the library stay until you remove one. `--force-metadata` is an
  `mnemo add` option that takes the file's values instead. Existing books get
  a content fingerprint on their next `mnemo reindex`. Reindex skips books
  whose source file is missing, so they keep their old chunks and get no
  fingerprint until re-added.
- **3.1.0** stops embedding List of Figures and List of Tables sections; run
  `mnemo reindex` to drop vectors already stored for them. Hybrid and semantic
  search now return nothing for off-topic queries, but only once
  `MNEMO_SEMANTIC_MIN_SCORE` suits your embedding model (see `.env.example`).
- **3.2.0** changes section paths and chunks: EPUB chapters now appear in
  their subsections' paths (so `section="8. Instance Matching"` matches), PDF
  lines join into paragraphs, and prose before a code listing stays `text`
  (a short lead-in that joins its listing renders above the code fence).
  EPUB section names now come from the table of contents where it has an
  entry, so a saved `section=` may need the TOC's spelling (`8.4. Two Step
  Pipeline`, not `8.4 Two-Step Pipeline`). PDF front and back matter the
  outline leaves out (a foreword, a glossary) gets its own section, and a
  top-level PDF bookmark printed as a section heading nests under the chapter
  heading before it. Run `mnemo reindex` to rebuild existing books. Results
  from several books no longer strictly alternate by book: another book's best
  match moves up only when it scores close to the result it passes.
- **5.6.0** changes PDF parsing: symbols from Mathematical Pi fonts are
  recovered, displayed equations become math blocks, machine-made bookmarks
  take the printed chapter title, and a book whose outline has no section
  bookmarks at all gains sections from numbered headings. Existing PDFs pick
  these up only after `mnemo reindex`.
- **5.7.0** extracts figures from every EPUB; see [Figures](#figures). Books
  gain figure chunks at their next `mnemo reindex`. On illustrated books saved
  outlines go stale, and so do reading positions whose last chunk changed.
- **5.9.1** fixes PDF symbols read as other characters (`5` for `=`, `!` for
  `κ`, `:` for `→`). PDFs already indexed need `mnemo reindex --book ID`.
- **6.0.0** ends DOCX support: `mnemo add` refuses `.docx` files, so convert them
  to EPUB first. DOCX books already in the library stay listed, searchable and
  readable with their summaries, and `mnemo reindex` skips them unchanged. To
  move one over, add the converted EPUB, check that `mnemo list` shows it as a
  second entry, then `mnemo remove` the old one. Removing it also deletes its summaries and
  reading positions, and they don't carry over to the new book; save a copy first
  with `mnemo summary export`. Keep a `mnemo backup` too: a DOCX book's text and
  vectors can't be rebuilt from its file any more. `mnemo export` leaves DOCX
  books out, and a `mnemo add` batch stops at a `.docx` file, even one already in
  the library with `--skip-existing`.

## CLI

```sh
mnemo add book.epub paper.pdf         # index one or more books
mnemo add *.epub --collection "SRE"   # tag a batch; --skip-existing for unattended runs
mnemo add --force --force-metadata book.pdf   # re-read title/author from the file
mnemo list --check-embeddings         # which books have vectors (none = keyword-only)
mnemo search "consistent hashing" -n 10 --book 10b05d
mnemo remove 10b05d
mnemo reindex                         # re-parse and re-embed everything
mnemo export book-paths.txt           # one source path per line, for re-import
mnemo backup ~/mnemo-backup.tar.gz
mnemo restore ~/mnemo-backup.tar.gz --force
mnemo summary show 10b05d --kind fiction   # stored recap; --through N stops earlier
mnemo summary export 10b05d --kind nonfiction -o ddia.md
mnemo summary export 10b05d --kind fiction -o dune.epub   # .epub writes an e-book
mnemo reading                         # reading positions and reference maps
mnemo serve                           # MCP server over STDIO (blocks)
```

Every command except `export`, `summary show`, `summary export` and `serve` takes
`--json`; `mnemo <command> --help` has the full flag list. `mnemo migrate-cosine` moves an older vector collection from
L2 to cosine distance without re-embedding, and is idempotent.

`mnemo restore` checks the whole archive before it replaces anything, so a
damaged backup, or one from a newer mnemo, leaves your library as it was. The
books are then replaced in one step, so an interrupted restore leaves all the old
ones or all the new ones. If the books are restored but their vectors are not, it
says so and exits 1; restore again, or run `mnemo reindex`. If the old library is
too damaged to open, its files are kept as `~/.mnemo/mnemo.db.damaged-*`.

## Use from Claude

Register the STDIO server with Claude Code:

```sh
claude mcp add mnemo \
  -e MNEMO_EMBED_BASE_URL=https://api.openai.com/v1 \
  -e MNEMO_EMBED_API_KEY=sk-... \
  -- mnemo serve
```

For Claude Desktop, add it to `claude_desktop_config.json` (on macOS,
`~/Library/Application Support/Claude/`). Use the absolute path from
`which mnemo` — Claude Desktop does not inherit your shell's `PATH`:

```json
{
  "mcpServers": {
    "mnemo": {
      "command": "/Users/you/.local/bin/mnemo",
      "args": ["serve"],
      "env": {
        "MNEMO_EMBED_BASE_URL": "https://api.openai.com/v1",
        "MNEMO_EMBED_API_KEY": "sk-..."
      }
    }
  }
}
```

The server exposes nineteen tools: `search_books`, `get_book_structure`,
`get_book_chunks`, `list_available_books`, `get_book_info`, `add_book`,
`remove_book`, `reindex_all_books`, `update_book_metadata`, `enrich_book`, the
figure tools `list_figures`, `get_figure`, `save_figure_transcription`, and the
summary tools `save_section_summary`, `save_book_overview`, `get_summaries`,
`set_reading_position`, `list_reading`, `delete_summaries`.

### One host for every device

Run mnemo on one always-on machine and reach it from your others over HTTP,
so the library, summaries and reading positions live in one copy. The
endpoint has no public address: put it on a private network such as
[Tailscale](https://tailscale.com).

On the host, make a token and start the server:

```sh
export MNEMO_AUTH_TOKEN=$(openssl rand -hex 32)   # keep it; clients need it
mnemo serve --http                  # http://127.0.0.1:8765/mcp
tailscale serve --bg 8765           # https://<host>.<tailnet>.ts.net/mcp
```

`--http` refuses to start without `MNEMO_AUTH_TOKEN`, even on localhost, since
`tailscale serve` hands every device on the tailnet to that port. `--host` and
`--port` (or `MNEMO_HTTP_HOST`, `MNEMO_HTTP_PORT`) change the bind address.

To keep it running across reboots on macOS, save this as
`~/Library/LaunchAgents/com.mnemo.serve.plist` and run
`launchctl load ~/Library/LaunchAgents/com.mnemo.serve.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.mnemo.serve</string>
  <key>ProgramArguments</key>
  <array><string>/Users/you/.local/bin/mnemo</string><string>serve</string><string>--http</string></array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>MNEMO_AUTH_TOKEN</key><string>your-token</string>
    <key>MNEMO_EMBED_BASE_URL</key><string>https://api.openai.com/v1</string>
    <key>MNEMO_EMBED_API_KEY</key><string>sk-...</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>/Users/you/.mnemo/serve.log</string>
</dict>
</plist>
```

On Linux, a systemd user unit at `~/.config/systemd/user/mnemo.service`,
enabled with `systemctl --user enable --now mnemo` (and
`loginctl enable-linger $USER` so it runs while logged out):

```ini
[Unit]
Description=mnemo MCP server

[Service]
ExecStart=%h/.local/bin/mnemo serve --http
EnvironmentFile=%h/.config/mnemo.env
Restart=on-failure

[Install]
WantedBy=default.target
```

On each client, register the remote server under the name `mnemo`, which the
book-summary skills expect:

```sh
claude mcp add --transport http mnemo https://<host>.<tailnet>.ts.net/mcp \
  --header "Authorization: Bearer $MNEMO_AUTH_TOKEN"
```

Claude Desktop only launches local STDIO servers, so it reaches the host
through the [`mcp-remote`](https://www.npmjs.com/package/mcp-remote) bridge
(needs Node; not yet verified end to end, so check it on your machine):

```json
{
  "mcpServers": {
    "mnemo": {
      "command": "npx",
      "args": ["mcp-remote", "https://<host>.<tailnet>.ts.net/mcp",
               "--header", "Authorization: Bearer ${MNEMO_AUTH_TOKEN}"],
      "env": { "MNEMO_AUTH_TOKEN": "your-token" }
    }
  }
}
```

Books are still added on the host, with `mnemo add` or the `add_book` tool,
whose paths are on the host's disk. The vector store takes one writer at a
time, so don't run a host `mnemo add` while a client's `add_book` or
`reindex_all_books` is running: a book can drop out of semantic search. Kept
apart like that, a running server picks up books added from the host CLI
without a restart, unless `MNEMO_VECTOR_IDLE_SECONDS=0`, which keeps the
vector index in the server and needs a restart to see them. Restart after
`mnemo restore` either way.

## Book summaries

This repo is also a Claude Code plugin marketplace. With the mnemo MCP server
registered, install the plugin in Claude Code:

```text
/plugin marketplace add jtmcn/mnemo
/plugin install mnemo@mnemo
```

It adds three skills, one per kind of book, and a fourth for figures:

- **`summarize-fiction`** — chapter-by-chapter summaries, a cast list and a
  recap, never past the point you say you've reached.
- **`outline-nonfiction`** — each chapter's main point and how it builds on
  the earlier ones.
- **`map-reference`** — a skimmed map of what's where in a spec or manual,
  extended as you visit sections.
- **`transcribe-figures`** — reads the images in an EPUB (music examples,
  diagrams, photos) and saves what they show; see [Figures](#figures).

For example, tell Claude "I just finished chapter 9 of *The Left Hand of
Darkness*, catch me up before book club". The skill summarizes chapters 1–9
that aren't saved yet, one at a time, and saves each to mnemo. It updates the
overview and your reading position, then gives you the story so far, the cast,
and the last two chapters in full. Next time it only adds the new chapters.
Summaries live in `mnemo.db`, so they survive reindexing (a summary whose text
changed is flagged as possibly stale, not deleted) and are included in
`mnemo backup`. Read them without Claude with `mnemo summary show` and
`mnemo reading`.

## Figures

EPUB images are figures. Each gets its own chunk in reading order, shown as
`Figure 7-2 [figure, not yet transcribed]` until it is read. Its chunk also ends
with the book's sentences that cite it and the sentence that follows it
(`In the text: ...`), so search finds it by what the prose says about it. Three
MCP tools work with them:

- `list_figures` lists a book's figures by kind and status (`untranscribed`,
  `transcribed`, `stale`).
- `get_figure` shows one figure: the image, then each row of music enlarged
  (none for a figure without staves).
- `save_figure_transcription` saves what was read: notes and chords for music
  notation, a description for a diagram or photo. Search finds the saved text
  (a note name, a chord symbol), and it keeps across `mnemo reindex`.

Drum-machine pages save as `drum_grid`: one grid per pattern, each instrument
with the steps it hits, and which of those are flams. They are searchable as
notation (`BD: 1 7 9 15`), and `get_figure` returns their saved JSON, so a
program can load the patterns. Rows saved before 5.9.0 have no `flams` key,
which means none were recorded, not that the page has none.
Restart open MCP servers after upgrading to 5.9.0: a server still on 5.8.0
rejects any grid that has a `flams` key, even an empty one.
Don't go back to 5.7.x after saving one: 5.7.x doesn't know the kind, so that
book's figures stop loading until you upgrade again.

The `transcribe-figures` skill drives them, for example "transcribe the figures
in chapter 7 of *The Jazz Piano Book*". It asks for the scope first, then saves
each figure as it goes.

Every EPUB gains figure chunks at its next ingest or `mnemo reindex`; nothing
runs at upgrade. On an illustrated book the figure markers leave the prose
chunks, so chunk boundaries and sequence numbers shift from the first figure on.
Saved outlines and overviews on such books go stale, as do reading positions
whose last chunk changed. The reindex report lists the stale summaries, and with
`--verbose` or `--json` each book's figure count. Reindex a book with a saved
outline only when you want its figures.

Images are cached at `~/.mnemo/figures/<book_id>/` (next to the database), about
the size of the book's images. `mnemo backup` leaves the cache out; after a
restore, `mnemo reindex --book <id>` rebuilds it. Transcriptions live in the
database, so they are backed up.

## Data

Created when first needed, not currently configurable:

| Path | Contents |
| --- | --- |
| `~/.mnemo/mnemo.db` | SQLite: books, chunks, FTS5 index, summaries, reading positions |
| `~/.mnemo/chroma` | ChromaDB vectors |
| `~/.mnemo/figures` | Cached EPUB images, one folder per book |

Source book files are read in place and never copied or modified; `mnemo remove`
leaves them alone. Because the library stores absolute paths, `mnemo reindex`
skips books whose files have moved. It also skips DOCX books added before 6.0.0.

## Development

```sh
make ci         # exactly what CI gates on: lint, format check, mypy, tests with 80% coverage floor
make all        # the fuller local run (adds integration tests)
make format     # ruff fix + format
```

Every target runs `uv sync --locked --all-extras --dev` first, so a fresh clone
needs no setup step. `.python-version` pins local work to 3.13.

Integration tests need embedding credentials; deselect them with
`pytest -m 'not integration'`.

## Contributing

Issues and pull requests: <https://github.com/jtmcn/mnemo/issues>. Run `make ci`
before pushing.

## License

[MIT](LICENSE) © 2026 Joel McNierney

---

Working on mnemo with an agent? [CLAUDE.md](CLAUDE.md) holds the project
instructions and [CONTEXT.md](CONTEXT.md) defines the domain vocabulary
(Book, Chunk, Intake, Intake Outcome).
