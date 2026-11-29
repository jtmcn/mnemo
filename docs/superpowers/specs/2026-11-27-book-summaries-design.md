# Book Summaries — Design

**Status:** Approved 2026-11-27

## Intent

Joel uses mnemo through Claude to summarize books. So far that has been by hand:
a fiction book chapter by chapter, as a reminder before book club. He wants it
repeatable, for three kinds of book, and **kept** in mnemo so it builds up as he
reads:

- **Fiction** — a running record, chapter by chapter, for picking a book back
  up after a break, while juggling several books, or before book club.
- **Non-fiction** — an outline of the argument: each chapter's main point and
  how it builds on earlier ones (e.g. *Designing Data-Intensive Applications*).
- **Reference** — a map of what's where, for books you look things up in
  rather than read through (a spec, the ERCOT protocols).

He reads technical books chapter by chapter too, often with breaks, so all
three kinds build up the same way: summarize what you've read so far, add to it
later, ask for a recap any time.

## Goals

- Three skills, one per kind, that read a book's chunks through mnemo, write
  per-section summaries, and save them in mnemo.
- Incremental: a later run summarizes only sections not yet summarized.
- A recap built from saved summaries, without rereading the book.
- Mnemo remembers how far the reader has got in each book.
- Summaries survive reindexing, and are flagged when the text they covered changed.
- Summaries are in `mnemo backup` / `restore` (automatic: they live in `mnemo.db`).

## Non-goals

- Syncing a library between machines. That's a later feature. This design must
  not block it (see Constraints).
- Searching summary text through `search_books`. Maybe later.
- Mnemo calling a language model itself. Claude writes summaries in the session.
- Auto-detecting a book's kind. The user picks the skill. The skill may warn on
  a mismatch.

## Anti-goals

- **Spoilers.** Nothing past the point the reader names appears in any fiction
  summary, overview or recap. (Claude may glance at the chunk holding a chapter
  boundary to find it, but uses nothing after the break.)
- **Losing work.** A reindex, a forced re-add, or re-running a skill must never
  silently delete summaries.
- **Invented content.** Summaries, cast lists and discussion threads come only
  from the book's text, never from outside knowledge of the book.

## Constraints

- **Reindex deletes and reinserts the book row.** `store_book`
  (`src/mnemo/ingest.py`) calls `book_repo.delete(stale_id)` for each id in
  `replaces`, and `chunks` uses `ON DELETE CASCADE`. So summary tables **must not**
  use an FK with `ON DELETE CASCADE` to `books`. Instead:
  - `store_book` re-points summary and progress rows from each id in `replaces`
    to the new book's id, in the same transaction. Usually it's the same id;
    content-hash dedup can make it different.
  - `remove_book` explicitly deletes the book's summary and progress rows.
- **Chunk ids are regenerated on reindex.** Summaries point at `section_path` and
  chunk `sequence` ranges, never at chunk ids.
- **A twin merge on reindex** (`_reindex_plan` with `replaces = {book.id, twin.id}`)
  re-points both books' rows to the surviving id. Append-only rows mean nothing is
  deleted. On a key collision the newer row wins, and the older one stays as a
  version. No Reindex Report change. *(Builder-check call: two byte-identical
  files that both have summaries is rare enough to not need anything more.)*
- **Migrations:** migration 009 adds the three tables, migration 010 adds
  `book_overviews.through_fingerprint`, and migration 011 adds
  `reading_progress.through_fingerprint`. Don't edit shipped ones. The
  `migrations` gate requires a migrated legacy DB to match a fresh one, so
  `_SCHEMA_SQL` and migrations 009–011 must create identical tables.
- **Sync-friendly:** every row has a creation timestamp, rows are append-only
  (new versions, not overwrites), and keys use the book `id`. The id is a hash of
  file bytes, title and author, so it's the same on two machines for the same file.
- **Context budget:** `get_book_chunks` returns ≤20 chunks (~400–800 tokens each)
  per call. Skills must work section by section, not hold a whole book.
- Project gates: ruff format/check, mypy, pytest, ≥80% coverage.

## Approaches considered

- **A. Purpose-built summary storage in mnemo; skills do the summarizing.**
  *Chosen.* New tables and MCP tools. Skills read chunks, Claude writes the
  summaries, and the skills save them. "Where was I?" and "what's left?" become
  plain queries, and this is the cleanest base for sync.
- **B. Generic per-book notes store; skills impose structure by convention.**
  A smaller mnemo change, but the structure lives only in prompts. A sloppy run
  corrupts it quietly, and progress queries mean parsing text.
- **C. Mnemo summarizes via its own LLM endpoint (`mnemo summarize`).** Works
  without Claude, but adds a second AI configuration and cost, and Python-side
  prompts, to duplicate what Claude does in the session.

Joel picked A.

## Design

### Sections: the unit of summary

A **summary unit** is a contiguous chunk range with a label. *(Builder-check
call.)*

- **Coverage is computed by sequence range, not by `section_path` match.** A
  unit counts as summarized if a non-stale summary covers its range. This lets
  synthetic ranges (thin outlines) work the same as real headings.
- **Depth is the skill's choice, per kind.**
  - **Fiction and non-fiction:** the chapter level. That's the shallowest level
    whose sections hold their own text, skipping wrapper levels like "Part II"
    that only contain chapters.
  - **Reference:** the top level by default. The user can ask to go deeper into
    a section.
- **`get_book_structure` gains per-section sequence ranges** (first and last
  chunk sequence, and chunk count). Today it prints names only, so a skill can't
  learn the ranges that `get_book_chunks` and `save_section_summary` need. This
  is an additive change to the outline output.

### Data model (migrations 009–011)

`section_summaries`, append-only, with the latest row per key winning:

| column | notes |
|---|---|
| `id` | UUID |
| `book_id` | TEXT, indexed. **No cascade FK** (see Constraints) |
| `kind` | `fiction` \| `nonfiction` \| `reference` |
| `section_path` | JSON array, same form as `chunks.section_path` |
| `start_sequence`, `end_sequence` | chunk range covered, inclusive |
| `content_fingerprint` | SHA-256 of the covered chunks' content, joined in order |
| `label` | display name: the heading, or e.g. `"Part 3 (chunks 120–159)"` |
| `content` | markdown summary |
| `created_at` | ISO timestamp |

The logical key is `(book_id, kind, start_sequence, end_sequence)`.

`book_overviews`, append-only, with the latest per `(book_id, kind)` winning.
Holds the book-level layer: for fiction, the cast list and story so far; for
non-fiction, "what this book argues"; for reference, the map's front page.

| column | notes |
|---|---|
| `id`, `book_id`, `kind`, `content`, `created_at` | as above |
| `through_sequence` | last chunk sequence the overview reflects |
| `through_fingerprint` | SHA-256 of chunk `through_sequence` when saved (migration 010); a mismatch marks the overview possibly stale |

`reading_progress`, append-only, with the latest per `(book_id, kind)` winning:
`id`, `book_id`, `kind`, `section_path`, `through_sequence`, `created_at`, and
`through_fingerprint` (SHA-256 of chunk `through_sequence` when saved; migration 011).

- **`section_path` is the truth; `through_sequence` is a cache.** On fetch, if
  `section_path` still exists, the position is its last chunk. If it doesn't
  exist (because the outline changed on reindex), show the position as
  "uncertain" and ask the user. Never fall back silently to the stored sequence,
  since sequences shift when the parser changes. *(Builder-check call.)* A book
  without headings (empty path), or a heading that repeats, has no unique section
  to follow: the position is trusted only where the chunk matches
  `through_fingerprint`, and is uncertain otherwise.
- **Reference books don't use `reading_progress`.** Their coverage is the set of
  saved section summaries. `list_reading` shows "N of M sections mapped" for
  them. *(Builder-check call.)*
- **The position moves only forward automatically.** If the user names an
  earlier point (re-reading), use it for that run's recap, and move the saved
  position back only if they say so.

Keeping every version is Joel's choice: never lose work, and it suits sync.
Tools delete old versions explicitly.

### Staleness

On fetch, recompute the fingerprint of the chunks currently in
`[start_sequence, end_sequence]`. If it differs, or the range no longer exists,
mark the summary **possibly stale** in the output. Never delete it automatically.
A stale summary doesn't count as coverage. An incremental run lists stale
sections separately and offers to redo them, rather than redoing them
automatically. *(Builder-check call.)*

### MCP tools (new, in a `tools_summaries.py` module)

- `save_section_summary(book_id, kind, section_path, start_sequence, end_sequence, content)`
  — computes the fingerprint server-side.
- `save_book_overview(book_id, kind, through_sequence, content)`
- `get_summaries(book_id, kind, through_sequence=None)` — returns:
  - the overview
  - the latest section summaries in reading order (optionally only up to a point)
  - staleness flags
  - the saved reading position
  - the units at the skill's chosen depth that aren't covered yet up to that
    position (the caller passes the depth, or the tool returns uncovered ranges)

  Both a recap and an incremental run start from this. **With
  `through_sequence=N`, the overview returned is the latest one whose
  `through_sequence ≤ N`.** If there isn't one, no overview is returned, and the
  recap comes from section summaries only. That way a re-read or a book-club
  checkpoint never shows a later overview. *(Builder-check call.)*
- `set_reading_position(book_id, kind, section_path)`
- `list_reading()` — books with a saved position: title, how far along, last
  activity, which kinds have summaries.
- `delete_summaries(book_id, kind=None, older_versions_only=True)` —
  `older_versions_only=False` deletes everything for that book and kind.

Errors follow the existing `"Error: ..."` string convention.

### CLI

- `mnemo summary show <book_id> --kind K [--through N]` — prints the recap.
- `mnemo summary export <book_id> --kind K [-o file.md]` — writes a markdown copy.
- `mnemo reading` — same as `list_reading`.

### Skills (Claude Code plugin in this repo)

Three skills: `summarize-fiction`, `outline-nonfiction`, `map-reference`. They
ship in this repo as a Claude Code plugin installable from the git repo. They
depend on the mnemo MCP server.

The common flow:

1. Resolve the book (`list_available_books` / `search_books`), call
   `get_book_structure`, and call `get_summaries`.
2. Work out the target point: what the user said ("I just finished chapter
   9"), else the saved position, else ask.
3. For each unsummarized section up to the target, read its chunks with
   `get_book_chunks` (in ≤20-chunk calls), write the summary, and save it. One
   section at a time, so context stays bounded.
4. Rewrite the book overview from the saved section summaries plus the old
   overview, and save it. Update the reading position.
5. Present the recap.

What each kind writes:

- **Fiction.** Per chapter: what happens, who appears, key moments. Plain, with
  no hints about later chapters. Overview: cast list (who, how they're
  connected) and story so far. Recap: story so far, cast, then the last one or
  two chapters in full. On request, a few discussion threads drawn only from the
  text (book club). **Never read past the target point.**
- **Non-fiction.** Per chapter: the main point in 1–2 sentences, key ideas and
  terms introduced, and how it builds on earlier chapters. Code and math get
  named, not reproduced. Overview: "what this book argues". Recap: overview plus
  nested-bullet outline following the book's headings.
- **Reference.** Per section: a one-line scope plus the specific topics,
  tables and definitions found there. It skims each section's first chunks
  rather than reading every chunk, and says so in the summary. Overview: a
  front page of the major areas. It builds up as the user visits sections or
  asks for more. "Reading position" means sections mapped so far.

Every summary entry names its section, so the user can jump in with
`get_book_chunks`.

**Sections without usable headings.** If the outline is too thin to find
chapters (`structure_source = 'inferred'`, a single section, or a PDF with no
bookmarks), the skill looks for chapter breaks in the text. If that fails, it
summarizes in even-sized chunk ranges and says so. Synthetic units store the
nearest real `section_path` and a label like `"Part 3 (chunks 120–159)"`. For
fiction, the last range ends exactly at the reader's point.

**Kind mismatch.** If the opening chunks clearly don't fit the chosen skill
(a "reference" book that reads like a novel), say so and ask before going on.

## Left to the builder

- Exact SQL, indexes, repository/service layering. Follow the existing
  `BookRepository` / `ChunkRepository` and `*_impl` patterns.
- Plugin layout and manifest details, and how install is documented in the README.
- The output formatting of tools and CLI, consistent with `mcp/formatters.py`.
- Wording of the skill playbooks, within the behavior above.
- Adding Summary / Reading position entries to `CONTEXT.md`.
