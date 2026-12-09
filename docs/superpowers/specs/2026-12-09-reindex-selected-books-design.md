# Reindex selected books

**Why:** Changes to extraction (5.4.0's table and superscript fixes, for one) change the text of only some books. `mnemo reindex` re-embeds the whole library through the paid embedding API every time, so refreshing the few books that changed costs as much as refreshing all of them.

**Goal:** `mnemo reindex --book <id>` (repeatable, short `-b`) re-parses, re-chunks and re-embeds only the named books.

**Non-goals:** selecting by title or collection; changing the MCP `reindex_all_books` tool, whose name promises the whole library.

**Anti-goal:** a typo that half-runs. If any id is not in the library, nothing is touched, and no embedding preflight call is made either.

## Approaches

- **Filter inside the `reindex()` service (picked).** An optional `book_ids` narrows the list the existing loop walks. Byte-twin folding, the stop-on-first-embedding-failure rule and the report all stay as they are.
- **Loop in the CLI, calling a per-book service function.** This would duplicate the twin-folding and failure-stop bookkeeping that `reindex()` owns.
- **New `reindex-book` command.** A second command for the same job; a flag on the existing one is easier to find.

## Design

- `reindex(*, book_ids: Collection[str] | None = None, ...)` in `services/book_service.py`.
  - `None` keeps today's behaviour.
  - Otherwise it reindexes the library entries whose id is in `book_ids`, in library order.
  - Unknown ids raise `ValueError("Unknown book id(s): …")`, listed in sorted order. This happens after `init_db` and before the embedding preflight.
- The CLI's `reindex` gets `--book/-b` as `list[str] | None`, deduplicated.
  - With ids, the header reads "Reindexing N book(s)..." for the selection.
  - An unknown id goes through the existing preflight-error path: `Error: …` plus "No books were changed.", exit 1. In `--json`, that is `{"error": …}`.
  - With ids, an empty library also reaches the service, so a typo reports the unknown id instead of "No books to reindex".
- Version 5.5.0: a new backward-compatible feature, per CLAUDE.md.

## Left to the builder

The spinner wording, and the help text for the flag.
