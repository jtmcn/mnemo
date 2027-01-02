# Domain language

Terms mnemo's code and conversations use. Add an entry when a name becomes
load-bearing — when getting it wrong would produce the wrong code — not for
every noun in the codebase.

## Book

One source file taken into the library, plus its metadata: title, authors,
ISBN, language, collection, and the absolute path it was read from. Identified
three ways, and the difference matters:

- **`id`** — a 6-character hex handle, what users and MCP tools pass around.
- **`file_hash`** — SHA-256 of the file bytes, what duplicate detection uses.
- **`content_hash`** — SHA-256 of the parsed content, which a metadata-only
  edit of the file (macOS Preview rewriting a PDF's title) does not change.
  Unset for a book with under 200 characters of text, such as a scan whose
  only text is a watermark.

Two files with identical bytes are the same Book; so, on `add`, are two with
identical parsed content. Reindex re-reads each Book in place and never folds
one into another by content. Re-adding or reindexing a Book keeps its `id` and
any metadata edited with `update_book_metadata`, unless `--force-metadata` is
passed. Two editions of the same work are different Books that a *similar
title* note may connect.

## Chunk

A passage of a Book sized for retrieval, carrying its `section_path` (the
heading hierarchy it sits under) and its `sequence` within the Book. Chunks
are what search returns and what gets embedded. Code, math and table blocks
are never split across Chunks, which is why a single Chunk can exceed the
embedding provider's per-input limit.
Small blocks are merged instead: a heading, a short paragraph or a one-line
code fragment joins its neighbour in the same section (or the first chunk of a
child section) up to `max_tokens`, so no Chunk is a bare heading. A small
lead before a paragraph that fits on its own joins it whole rather than
splitting it, so such a Chunk can pass `max_tokens` by up to `min_tokens`.

## Collection

A free-text label grouping related Books ("ERCOT Nodal Protocols"). Applied at
intake for fresh Books only; retagging an existing Book is
`update_book_metadata`. An empty string means no collection.

## Intake

Taking one book file into the library, and every decision that goes with it:
is the file readable, is it already indexed, does a similar title already
exist, is the ISBN plausible, and what to do with a Book that stored but did
not embed.

Intake is deliberately distinct from the **pipeline** (`store_book`) beneath
it. Intake hashes the file, parses it once, and decides what to store and which
Book it replaces; the pipeline chunks, stores and embeds exactly that, and
reports what happened to the embedding instead of raising. Intake decides; the
pipeline executes. Both front ends — `mnemo add` and `mnemo reindex`, and the
MCP `add_book` and `reindex_all_books` tools — go through intake and render
what it returns, so a rule lives in one place instead of being decided twice.

## Intake Outcome

What intake returns instead of raising. A status, and everything a front end
needs to render it:

- **`added`** / **`replaced`** — the Book is in the library.
- **`already_indexed`** — the file was left alone (`on_duplicate="skip"`).
- **`rejected`** — nothing changed; `reason` says why. `duplicate` is the same
  bytes, `duplicate_content` the same parsed content under other metadata.

**`embedded`** is separate from the status on purpose: a `replaced` Book can
still lose its vectors, which one tag cannot express.

## Reindex Report

What reindex returns: one row per library entry, each with a status and a
pre-composed `message`, plus the counts and headline wording front ends show.

- **`success`** — re-read and stored in place.
- **`partial`** — stored but not embedded (see *Partial success*). The first
  one stops the run, since storing deletes a Book's old vectors first.
- **`merged`** — its file is now byte-identical to another entry's, so it was
  folded into that one.
- **`skipped`** — left alone: a DOCX book (support ended in 6.0.0, so this is
  the reason given even when its file is missing too), no source file, or the
  run already stopped.
- **`failed`** — could not be re-read; the existing Book is untouched.

A run is *ok* unless a row is `partial` or `failed`.

## Empty Reason

Why a search found nothing, composed by search so every front end says it the
same way.

- **`empty_query`** — the query was blank.
- **`no_match`** — nothing matched.
- **`section_without_query_words`** — the section has chunks, but none contains
  a word of the query.
- **`section_filtered_out`** — the section exists, but the content type or
  Collection filter excludes all of it.
- **`section_not_found`** — no such section; similar section names the filters
  admit are suggested.

## Note

An advisory finding attached to an Intake Outcome that does not change what
happened — a similar title, a suspect ISBN, a title that looks like a file
name, embeddings that were skipped, a Book with nothing to embed. Each carries a `kind` for front ends to
switch on and a pre-composed `message`, so the CLI and MCP cannot word the
same finding differently.

## Partial success

A Book that stored and is keyword-searchable but has no vectors. Not a
failure: the Book is durable and usable, only semantic search is missing.
Reported as a `Note`, and as `embedded: false`.

## Summary

Claude's write-up of part of a Book, kept in mnemo so a recap needs no
re-reading. Written in the session by a skill, never by mnemo itself, and only
from the Book's text. Each has a `kind` — `fiction`, `nonfiction` or
`reference` — and the same Book can carry summaries of more than one kind.

- A **section summary** covers one Summary unit and stores a fingerprint of the
  Chunks it covered. If the text in that range changes on reindex, it shows as
  *possibly stale*: still shown, never deleted, and not counted as coverage.
- An **overview** is the Book-level layer (fiction: cast and story so far;
  non-fiction: what the book argues; reference: the map's front page). It
  records the `through_sequence` it reflects, so a recap that stops earlier
  never shows a later overview.

Rows are append-only: saving again adds a newer version and the latest wins.
They are keyed by Book `id` and sequence ranges, never Chunk ids, and survive
reindex because `store_book` re-points them instead of cascading a delete.

## Summary unit

A contiguous Chunk `sequence` range with a label: the thing one section summary
covers. Usually a heading at the depth the skill picks (the chapter level for
fiction and non-fiction, the top level for reference), but text without
headings forms `Untitled` units, and a skill may save synthetic ranges such as
"Part 3 (chunks 120–159)". Coverage is computed by sequence range, not by
`section_path`, so synthetic and heading units count the same.

## Reading position

How far the reader has got in a fiction or non-fiction Book, per `kind`. The
`section_path` is the truth and `through_sequence` a cache: if the path no
longer exists after a reindex, the position is *uncertain* and the user is
asked rather than guessing (a fiction recap then shows nothing). A Book without
headings stores an empty path; it and a repeated heading are trusted only while
the chunk at the stored sequence still matches its saved fingerprint. Skills
move it forward only; naming an earlier point is a recap-only re-read.
Reference Books have no reading position — their coverage is the set of
sections mapped.
