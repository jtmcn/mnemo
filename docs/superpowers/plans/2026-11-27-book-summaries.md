# Book Summaries Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Store incremental, per-section book summaries and reading positions in mnemo, expose them through MCP tools and the CLI, and ship three Claude Code skills (fiction, non-fiction, reference) that write them.

**Architecture:** Migration 009 adds three append-only tables that have no FK to `books`. A `SummaryRepository` (storage) holds the SQL. A `summary_service` assembles the views: units, coverage, staleness, position resolution, and the recap markdown. Both a new `tools_summaries` MCP module and a `mnemo summary` CLI group render those views. `store_book` re-points summaries on replace, and `remove_book` deletes them. The skills live in an in-repo Claude Code plugin.

**Tech Stack:** Python 3.13+, SQLite (stdlib `sqlite3`), FastMCP, Typer + Rich, pytest. Claude Code plugin (`.claude-plugin/` manifests, `SKILL.md`).

**Spec:** `docs/superpowers/specs/2026-11-27-book-summaries-design.md`

## Global Constraints

- `kind` is exactly one of `"fiction"`, `"nonfiction"`, `"reference"` (`SummaryKind = Literal[...]` in `mnemo.models`).
- Summary tables have **no** `REFERENCES books` clause. Only `remove_book` deletes their rows.
- All three tables are append-only. Every row has a UUID `id` and an ISO-8601 UTC `created_at`. The latest per logical key wins.
- Summaries point at chunk `sequence` ranges and `section_path`, never at chunk ids.
- Add migration 009. Never edit migrations 001–008.
- MCP impls return `"Error: ..."` strings, validate `book_id` as 6 characters, and register with `run_in_thread=False`, following `tools_search.py`.
- Gates: `ruff format --check src/ tests/`, `ruff check src/ tests/`, `mypy src/`, `pytest -m "not integration"`, coverage ≥ 80%. No skips, no `# type: ignore` / `# noqa` beyond the existing registration-import pattern.
- Code comments are 1–2 lines, covering only the non-obvious why.
- Version: bump `pyproject.toml` to **5.1.0** in the last task, then run `uv lock`.

## Review Focus

1. **Reindex with changed chunking.** Summaries survive, are flagged stale where their text changed, and the position resolves by `section_path`, or shows as uncertain (Task 3 and Task 4 tests).
2. **Checkpoint before the latest overview.** `through_sequence` earlier than the newest overview returns the older qualifying overview, or none, and never a later one (Task 4 test).
3. **Remove, then re-add the same file.** It gets the same id, and no old summaries reappear (Task 3 test).
4. **Bad ranges and empty content.** A save past the book's last chunk, `end < start`, or blank `content` returns `Error:` and writes nothing (Task 6 test).
5. **Reference has no position.** `set_reading_position(..., "reference", ...)` errors, and `list_reading` shows "N of M sections mapped" (Task 4 and Task 6 tests).

---

### Task 1: Schema and migration 009

**Files:**
- Modify: `src/mnemo/storage/database.py` (append to `_SCHEMA_SQL`)
- Modify: `src/mnemo/storage/migrations.py` (add `_migration_009_add_summaries`, register `(9, ...)`)
- Modify: `src/mnemo/models.py` (add `SummaryKind`)
- Test: `tests/test_storage.py`

**Interfaces:**
- Produces: tables `section_summaries`, `book_overviews`, `reading_progress`; `LATEST_VERSION == 9`; `mnemo.models.SummaryKind = Literal["fiction", "nonfiction", "reference"]`.

DDL. The migration holds its own literal copy, and `_SCHEMA_SQL` holds another (history must not follow later edits):

```sql
CREATE TABLE IF NOT EXISTS section_summaries (
    id TEXT PRIMARY KEY, book_id TEXT NOT NULL, kind TEXT NOT NULL,
    section_path TEXT NOT NULL, label TEXT NOT NULL,
    start_sequence INTEGER NOT NULL, end_sequence INTEGER NOT NULL,
    content_fingerprint TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_section_summaries_book ON section_summaries(book_id, kind);
CREATE TABLE IF NOT EXISTS book_overviews (
    id TEXT PRIMARY KEY, book_id TEXT NOT NULL, kind TEXT NOT NULL,
    through_sequence INTEGER NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_book_overviews_book ON book_overviews(book_id, kind);
CREATE TABLE IF NOT EXISTS reading_progress (
    id TEXT PRIMARY KEY, book_id TEXT NOT NULL, kind TEXT NOT NULL,
    section_path TEXT NOT NULL, through_sequence INTEGER NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reading_progress_book ON reading_progress(book_id, kind);
```

- [ ] **Step 1: Write failing tests** in `tests/test_storage.py`:
  - `test_fresh_db_has_summary_tables`: after `init_db(tmp)`, `sqlite_master` contains all three tables and three indexes, and `schema_version` is 9.
  - `test_v8_db_migrates_to_same_summary_schema`: build a fresh DB, delete the three tables, stamp `schema_version` = 8, call `init_db`, then assert that the normalized `sql` of each table and index in `sqlite_master` (whitespace collapsed) equals the fresh DB's.
  - `test_summary_tables_have_no_foreign_keys`: `PRAGMA foreign_key_list(<table>)` is empty for each of the three tables.
- [ ] **Step 2: Run** `pytest tests/test_storage.py -k summary -v`. Expected: FAIL (no such table).
- [ ] **Step 3: Implement** the DDL in both places, `_migration_009_add_summaries(conn)`, `(9, _migration_009_add_summaries)` in `MIGRATIONS`, and `SummaryKind`.
- [ ] **Step 4: Run** `pytest tests/test_storage.py tests/test_backup.py -v` and `python .saffron/gates/migrations`. Expected: all PASS. The gate prints `"status": "pass"`.
- [ ] **Step 5: Commit** `feat: add summary tables (migration 009)`.

---

### Task 2: Section ranges, fingerprints, and `SummaryRepository`

**Files:**
- Modify: `src/mnemo/storage/repository.py` (add `ChunkRepository.get_section_ranges`, `ChunkRepository.fingerprint_range`)
- Create: `src/mnemo/storage/summaries.py`
- Modify: `src/mnemo/storage/__init__.py` (export `SummaryRepository`, `SectionRange`)
- Test: `tests/test_summaries_storage.py`

**Interfaces:**
- Consumes: Task 1 tables, `SummaryKind`.
- Produces (in `mnemo.storage.summaries` unless noted):

```python
@dataclass(frozen=True)
class SectionRange:            # in repository.py; re-exported
    path: tuple[str, ...]; start: int; end: int; chunk_count: int

ChunkRepository.get_section_ranges(book_id: str) -> list[SectionRange]
    # one row per distinct section_path in reading order (leaf paths, as today)
ChunkRepository.fingerprint_range(book_id: str, start: int, end: int) -> str | None
    # sha256 hex of contents in sequence order joined by "\x00"; None if start or end chunk is missing

@dataclass(frozen=True)
class SectionSummary:
    id: str; book_id: str; kind: SummaryKind; section_path: tuple[str, ...]; label: str
    start_sequence: int; end_sequence: int; content_fingerprint: str; content: str; created_at: datetime
@dataclass(frozen=True)
class BookOverview:
    id: str; book_id: str; kind: SummaryKind; through_sequence: int; content: str; created_at: datetime
@dataclass(frozen=True)
class ReadingPosition:
    id: str; book_id: str; kind: SummaryKind; section_path: tuple[str, ...]; through_sequence: int; created_at: datetime

class SummaryRepository:
    def __init__(self, conn: sqlite3.Connection) -> None
    def add_section_summary(self, s: SectionSummary) -> None
    def latest_section_summaries(self, book_id: str, kind: SummaryKind) -> list[SectionSummary]
        # latest per (start_sequence, end_sequence), ordered by start_sequence
    def add_overview(self, o: BookOverview) -> None
    def latest_overview(self, book_id: str, kind: SummaryKind, through: int | None = None) -> BookOverview | None
        # newest by created_at with through_sequence <= through (any when through is None)
    def add_position(self, p: ReadingPosition) -> None
    def latest_position(self, book_id: str, kind: SummaryKind) -> ReadingPosition | None
    def latest_positions(self) -> list[ReadingPosition]          # latest per (book_id, kind)
    def kinds_with_summaries(self, book_id: str) -> list[SummaryKind]
    def delete(self, book_id: str, kind: SummaryKind | None, *, older_versions_only: bool, commit: bool = True) -> int
        # returns rows deleted across the three tables
    def repoint(self, old_id: str, new_id: str, *, commit: bool = True) -> None
    def delete_book(self, book_id: str, *, commit: bool = True) -> None
```

Ties on `created_at` break by insertion order (`rowid`). Rows use `uuid4().hex` and `datetime.now(UTC)`. Callers build the dataclasses through a `new_*` helper per type, which fills `id` and `created_at`.

- [ ] **Step 1: Write failing tests** in `tests/test_summaries_storage.py`. Use a fresh `init_db(tmp_path / "m.db")` with one book and chunks seeded via `BookRepository`/`ChunkRepository`:
  - `test_section_ranges_in_reading_order`: chunks at paths `["Ch 1"]` seq 0–2 and `["Ch 2"]` seq 3–4 give `[SectionRange(("Ch 1",),0,2,3), SectionRange(("Ch 2",),3,4,2)]`.
  - `test_fingerprint_changes_with_content_and_none_when_missing`: same contents give an equal hash. Edited content gives a different hash. `fingerprint_range(id, 0, 99)` is `None`.
  - `test_latest_section_summary_wins_per_range`: two saves for (0,2) and one for (3,4) give two results, with the second (0,2) save's content.
  - `test_latest_overview_respects_through`: overviews at through 4, then 9. `through=None` gives 9, `through=6` gives 4, `through=3` gives `None`.
  - `test_latest_positions_one_per_book_and_kind`.
  - `test_delete_older_versions_keeps_latest` and `test_delete_all_for_kind`. The return counts match.
  - `test_repoint_moves_all_three_tables` and `test_delete_book_clears_all_three_tables`.
- [ ] **Step 2: Run** `pytest tests/test_summaries_storage.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement** the interfaces above. `latest_*` queries use `ROW_NUMBER() OVER (PARTITION BY ... ORDER BY created_at DESC, rowid DESC)`.
- [ ] **Step 4: Run** `pytest tests/test_summaries_storage.py -v && mypy src/`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: add SummaryRepository and section ranges`.

---

### Task 3: Summaries survive reindex; removal deletes them

**Files:**
- Modify: `src/mnemo/ingest.py` (`store_book`, `remove_book`)
- Test: `tests/test_pipeline.py`

**Interfaces:**
- Consumes: `SummaryRepository.repoint`, `SummaryRepository.delete_book`.
- Produces: in `store_book`, for each `stale_id` in `replaces`, `repoint(stale_id, book.id, commit=False)` runs in the same transaction, before `conn.commit()`. `remove_book` calls `delete_book(book_id)` alongside `book_repo.delete`.

- [ ] **Step 1: Write failing tests** in `tests/test_pipeline.py`:
  - `test_store_book_replacing_same_id_keeps_summaries`: store book X, add a section summary and position for X, then store X again with `replaces={X.id}`. The summary and position are still returned for X.
  - `test_store_book_replacing_other_id_repoints_summaries`: summaries under id A, store book B with `replaces={A}`. They're now under B, and none are under A.
  - `test_twin_merge_keeps_both_versions`: summaries for the same range under A and B, store B with `replaces={A, B}`. Raw row count is 2, and the latest (newest `created_at`) wins.
  - `test_remove_book_deletes_summaries_and_readd_is_clean`: add a summary, `remove_book`, store the same book again (same id). `latest_section_summaries` is `[]` and `latest_position` is `None`.
- [ ] **Step 2: Run** `pytest tests/test_pipeline.py -k summar -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the two changes.
- [ ] **Step 4: Run** `pytest tests/test_pipeline.py tests/test_intake.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: keep summaries across reindex, drop them on remove`.

---

### Task 4: `summary_service` — units, coverage, staleness, position, recap

**Files:**
- Create: `src/mnemo/services/summary_service.py`
- Test: `tests/test_summary_service.py`

**Interfaces:**
- Consumes: Task 2 types and repositories.
- Produces:

```python
@dataclass(frozen=True)
class Unit:
    path: tuple[str, ...]; label: str; start: int; end: int

def units_at_depth(ranges: list[SectionRange], depth: int) -> list[Unit]
    # group consecutive ranges by path[:depth]; label = path[depth-1] (or last element if shorter)

@dataclass(frozen=True)
class SummaryEntry:
    summary: SectionSummary; stale: bool

@dataclass(frozen=True)
class ResolvedPosition:
    section_path: tuple[str, ...]; through_sequence: int | None; uncertain: bool

@dataclass(frozen=True)
class SummaryView:
    book: Book; kind: SummaryKind; through: int | None
    overview: BookOverview | None
    entries: list[SummaryEntry]          # reading order, start <= through when through is set
    position: ResolvedPosition | None    # always None for reference
    uncovered: list[Unit]                # at `depth`, up to target, truncated to end at target
    stale: list[Unit]                    # units whose only coverage is stale summaries
    total_units: int

def build_view(book_id: str, kind: SummaryKind, *, depth: int = 1, through: int | None = None,
               book_repo: BookRepository, chunk_repo: ChunkRepository,
               summary_repo: SummaryRepository) -> SummaryView   # raises LookupError if book missing
def resolve_position(p: ReadingPosition, ranges: list[SectionRange]) -> ResolvedPosition
def render_recap(view: SummaryView) -> str
def save_section_summary(book_id: str, kind: SummaryKind, section_path: list[str], label: str,
                         start: int, end: int, content: str, *, chunk_repo: ChunkRepository,
                         summary_repo: SummaryRepository) -> SectionSummary   # ValueError on bad input
def set_position(book_id: str, kind: SummaryKind, section_path: list[str], *,
                 chunk_repo: ChunkRepository, summary_repo: SummaryRepository) -> ReadingPosition
def reading_list(*, book_repo: BookRepository, chunk_repo: ChunkRepository,
                 summary_repo: SummaryRepository) -> list[ReadingRow]
```

Rules, from the spec:

- **Target.** The target is `through` if given. Otherwise the resolved position's `through_sequence`. For reference, or when there's no position, it's the book's last sequence.
- **Stale.** A summary is stale when `fingerprint_range` differs from `content_fingerprint`, or returns `None`.
- **Covered.** A sequence is covered if any non-stale entry spans it. A unit is uncovered if any sequence in `[unit.start, min(unit.end, target)]` is not covered. A unit is in `stale` instead when every one of its sequences is spanned by some entry but some sequence only by stale ones.
- **Position.** The position resolves to the last chunk of the ranges whose `path` starts with the stored `section_path`. If no such range exists, the result is `uncertain=True` with `through_sequence=None`, and the target falls back to the last sequence. The recap then says the position is uncertain.
- **Overview.** `overview = latest_overview(book_id, kind, through=target)`.
- **Saving.**
  - `save_section_summary` raises `ValueError` when: content is blank, `end < start`, the fingerprint is `None` (range not in book), or the kind is unknown.
  - `set_position` raises `ValueError` for `kind == "reference"`, or when `section_path` matches no range. It stores `through_sequence` as that path's last chunk.
- **Reading list.** `ReadingRow` holds `book_id, title, kind, label, percent, mapped, total, last_activity`. Fiction and non-fiction rows come from the latest positions, and `percent = (through+1)/chunk_count`. Reference rows come from books with reference summaries, with `mapped` = covered depth-1 units and `total` = depth-1 unit count.
- **`render_recap` output,** in this order:
  - `## {title} — {kind} recap`
  - an `Overview` section, if present
  - one `### {label} (seq a–b)` section per entry, with ` — possibly stale` appended when stale
  - a `Not yet summarized` list of uncovered labels with ranges
  - a `Stale` list
  - the position line, for example `Position: Chapter 9`, or `Position uncertain (outline changed): Chapter 9`

- [ ] **Step 1: Write failing tests** in `tests/test_summary_service.py`. Use real SQLite as in Task 2.
  - `test_units_at_depth_groups_parts_and_chapters`: ranges `("Part I","Ch 1")0–3, ("Part I","Ch 2")4–6, ("Part II","Ch 3")7–9`. Depth 1 gives 2 units (0–6, 7–9). Depth 2 gives 3 units labelled Ch 1–3.
  - `test_uncovered_stops_at_target_and_truncates`: 3 chapters, chapter 1 summarized, `through=5` (mid chapter 2). `uncovered == [Unit(..., "Ch 2", 4, 5)]`, and chapter 3 is absent.
  - `test_stale_summary_listed_not_covered`: summarize Ch 1, then rewrite one of its chunks' content via SQL. The entry has `stale=True`, Ch 1 is in `view.stale`, and it's not in `uncovered`.
  - `test_checkpoint_uses_older_overview` (Review Focus 2): overviews at through 6 and 9, `through=7` gives the 6 one, `through=3` gives `None`, and the entries exclude summaries starting after 3.
  - `test_position_uncertain_when_path_gone` (Review Focus 1): set a position on `("Ch 2",)`, rewrite the chunks so no path starts with Ch 2. `position.uncertain` is True, and `render_recap` contains `Position uncertain`.
  - `test_set_position_rejects_reference` (Review Focus 5) and `test_reading_list_reports_mapped_for_reference`: 3 top-level sections, 1 summarized, gives `mapped == 1, total == 3`.
  - `test_save_rejects_blank_and_out_of_range` (Review Focus 4): blank content, `end < start`, and `end` past the last chunk each raise `ValueError`, and the row count stays 0.
  - `test_render_recap_order`: the overview, then entries in reading order, then the uncovered list.
- [ ] **Step 2: Run** `pytest tests/test_summary_service.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/test_summary_service.py -v && mypy src/`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: summary service with coverage, staleness and recap`.

---

### Task 5: `get_book_structure` shows sequence ranges

**Files:**
- Modify: `src/mnemo/mcp/tools_search.py` (`_get_book_structure_impl`, `get_book_structure` docstring)
- Test: `tests/test_mcp.py` (`TestGetBookStructure` class around line 1942)

**Interfaces:**
- Consumes: `ChunkRepository.get_section_ranges`.
- Produces: each outline line becomes `- {heading} (seq {a}–{b}, {n} chunks)`, where the range covers every chunk under that node, including descendants. The indentation and the ancestor-printing behavior stay the same.

- [ ] **Step 1: Update the tests.** Mocks now set `get_section_ranges.return_value` (a `SectionRange` list) instead of `get_section_structure`. Add `test_structure_lines_carry_node_ranges`: ranges `("Part I","Ch 1")0–3, ("Part I","Ch 2")4–6` give `"- Part I (seq 0–6, 7 chunks)"`, `"  - Ch 1 (seq 0–3, 4 chunks)"` and `"  - Ch 2 (seq 4–6, 3 chunks)"`. Keep the existing hierarchy assertions, rewritten as `startswith` checks that ignore the suffix.
- [ ] **Step 2: Run** `pytest tests/test_mcp.py -k Structure -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Compute node ranges by folding each leaf range into every prefix of its path. Add one docstring line: "Use the seq ranges with get_book_chunks and the summary tools."
- [ ] **Step 4: Run** `pytest tests/test_mcp.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: show sequence ranges in get_book_structure`.

---

### Task 6: MCP summary tools

**Files:**
- Create: `src/mnemo/mcp/tools_summaries.py`
- Modify: `src/mnemo/mcp/_deps.py` (add `make_summary_repo() -> SummaryRepository`)
- Modify: `src/mnemo/mcp/server.py` (import `mnemo.mcp.tools_summaries`, same `noqa` pattern)
- Test: `tests/test_mcp_summaries.py`

**Interfaces:**
- Consumes: the Task 4 service functions.
- Produces these tools, each with a `_<name>_impl(..., *, book_repo=None, chunk_repo=None, summary_repo=None)` twin:

| tool | params | annotations |
|---|---|---|
| `save_section_summary` | `book_id, kind, section_path: list[str], label, start_sequence, end_sequence, content` | idempotent=False |
| `save_book_overview` | `book_id, kind, through_sequence, content` | idempotent=False |
| `get_summaries` | `book_id, kind, depth: int = 1, through_sequence: int \| None = None` | read_only |
| `set_reading_position` | `book_id, kind, section_path: list[str]` | idempotent=True |
| `list_reading` | — | read_only |
| `delete_summaries` | `book_id, kind: SummaryKind \| None = None, older_versions_only: bool = True` | destructive |

- **Returns.** `get_summaries` returns `render_recap(view)`. The save tools return one confirmation line naming the id and range, e.g. `Saved fiction summary for Ch 3 (seq 40–61) in abc123`. `list_reading` returns a markdown table, or `No books in progress.`
- **Errors.** A `ValueError` or `LookupError` becomes `Error: {message}`, and a bad id becomes `Error: book_id must be a 6-character identifier`.
- **Docstrings** tell Claude when to use each tool, following the `search_books` style. `get_summaries` says to call it first, both for a recap and before summarizing new sections.

- [ ] **Step 1: Write failing tests** in `tests/test_mcp_summaries.py`. Use real SQLite repos passed to the impls, plus one registration test.
  - `test_tools_registered_with_annotations`: follow the async pattern at `tests/test_mcp.py:103`. All six tools are listed. `get_summaries` and `list_reading` are read-only, and `delete_summaries` is destructive.
  - `test_save_then_get_round_trip`: save Ch 1, then `get_summaries` contains the Ch 1 heading and its content.
  - `test_save_errors_write_nothing` (Review Focus 4): an end past the book, blank content, and an unknown book each return `Error:`. The repo has 0 rows.
  - `test_set_position_reference_errors` (Review Focus 5).
  - `test_delete_summaries_older_only_reports_count`.
  - `test_list_reading_empty_and_populated`.
- [ ] **Step 2: Run** `pytest tests/test_mcp_summaries.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/test_mcp.py tests/test_mcp_summaries.py -v && mypy src/`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: MCP tools for book summaries and reading position`.

---

### Task 7: CLI `mnemo summary show|export` and `mnemo reading`

**Files:**
- Modify: `src/mnemo/cli.py` (add `summary_app = typer.Typer(...)` with `app.add_typer(summary_app, name="summary")`, plus a `reading` command)
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `build_view`, `render_recap`, `reading_list`. The DB comes from `get_db_path()` with `init_db`, as other commands do.
- Produces:
  - `mnemo summary show BOOK_ID --kind K [--through N] [--depth D]` prints `render_recap` as plain text. An unknown book exits 1 with the message.
  - `mnemo summary export BOOK_ID --kind K [-o PATH]` writes the same markdown to PATH, or to stdout if PATH is omitted.
  - `mnemo reading [--json]` prints a Rich table: book, kind, at (label or "N of M mapped"), percent, last activity.

- [ ] **Step 1: Write failing tests** with `CliRunner`, monkeypatching `HOME` (or the existing `get_db_path` patch pattern in `tests/test_cli.py`):
  - `test_summary_show_prints_recap`
  - `test_summary_export_writes_file`
  - `test_summary_show_unknown_book_exits_1`
  - `test_reading_json_lists_positions`
- [ ] **Step 2: Run** `pytest tests/test_cli.py -k "summary or reading" -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/test_cli.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: summary and reading CLI commands`.

---

### Task 8: Plugin with three skills, docs, version

**Files:**
- Create: `.claude-plugin/marketplace.json` (a marketplace named `mnemo`, listing plugin `mnemo` with `"source": "./plugin"`)
- Create: `plugin/.claude-plugin/plugin.json` (`name: "mnemo"`, `version` matching pyproject, description)
- Create: `plugin/skills/summarize-fiction/SKILL.md`, `plugin/skills/outline-nonfiction/SKILL.md`, `plugin/skills/map-reference/SKILL.md`
- Create: `tests/test_plugin_skills.py`
- Modify: `README.md` (a "Book summaries" section: install via `/plugin marketplace add jtmcn/mnemo` then `/plugin install mnemo@mnemo`, plus a one-paragraph usage example), `CONTEXT.md` (entries for **Summary**, **Summary unit**, **Reading position**), `pyproject.toml` (version 5.1.0), `uv.lock`, `CLAUDE.md` ("Current version: 5.1.0")

**Interfaces:**
- Consumes: the tool names from Task 5 and Task 6. Mnemo MCP tool names as Claude sees them are `mcp__mnemo__<tool>`. The skills refer to tools by bare name, e.g. "`get_summaries`".

**Skill content.** Load `superpowers:writing-skills` before writing these.

- **Frontmatter.** Each skill has `name` and a `description` that starts "Use when…". Each names its trigger: "summarize/recap a novel or story chapter by chapter, catch up before book club", "outline a technical or non-fiction book", "map a reference book, spec or manual".
- **Common flow.** Each body carries the spec's steps 1–5 (spec § Skills). Specifically:
  - Call `get_book_structure` and pick the depth: the chapter level, skipping wrappers whose node has children covering all its chunks. Reference uses depth 1.
  - Call `get_summaries(book_id, kind, depth, through_sequence)`.
  - Summarize each `Not yet summarized` unit, reading it with `get_book_chunks` in calls of ≤20 chunks. Save each with `save_section_summary` before starting the next.
  - Rewrite the overview with `save_book_overview` at `through_sequence` = target.
  - For fiction and non-fiction, call `set_reading_position`, moving forward only. A user-named earlier point is recap-only unless they say to move back.
  - Show the result with `get_summaries`.
  - If units are listed as stale, offer to redo them, and don't redo them automatically.
- **Thin outline.**
  - If `get_book_structure` returns one section, "No sections found.", or no chapter level, scan the text for chapter markers.
  - If that fails, use even ranges of about 20 chunks labelled `"Part k (chunks a–b)"`, saving the nearest real `section_path` (or `[]`).
  - For fiction, the last range ends exactly at the reader's point.
- **Kind mismatch.** Read the first chunk. If it clearly doesn't fit the kind, say so and ask before going on.
- **Fiction specifics.**
  - Per chapter: what happens, who appears, key moments, with no foreshadowing.
  - Overview: a cast list, then the story so far.
  - The recap leads with the story so far, then the cast, then the last 1–2 chapters in full.
  - Discussion threads on request, drawn only from the text.
  - Nothing past the target appears in any output. Claude may look at the chunk holding a boundary to find the break.
- **Non-fiction specifics.**
  - Per chapter: the main point (1–2 sentences), key ideas and terms, and how it builds on earlier chapters.
  - Code and math are named, not reproduced.
  - Overview: "what this book argues".
- **Reference specifics.**
  - Per section: a one-line scope, plus the topics, tables and definitions found there.
  - Read only the first ≤3 chunks of each section, and say "skimmed" in the summary.
  - Overview: a front page of the major areas.
  - No reading position. Build up the map as the user visits sections or asks for more, going deeper on request via the `depth` parameter.
- **All kinds.** Use only the book's text, never outside knowledge of the book. Every entry names its section and seq range.

Steps:

- [ ] **Step 1: Write failing tests** in `tests/test_plugin_skills.py`:
  - `test_each_skill_has_frontmatter`: each of the three `SKILL.md` files parses YAML frontmatter with `name` equal to its directory and a `description` starting `"Use when"`.
  - `test_skills_reference_only_real_tools`: every backticked token in a skill matching `^(get|save|set|list|delete|search)_[a-z_]+$` is the name of a tool in `await mcp.list_tools()`. Each skill mentions `get_summaries`, `save_section_summary`, `save_book_overview` and `get_book_chunks`. Fiction and non-fiction also mention `set_reading_position`, and reference doesn't.
  - `test_plugin_version_matches_pyproject`: `plugin/.claude-plugin/plugin.json` `version` equals `pyproject.toml`'s.
- [ ] **Step 2: Run** `pytest tests/test_plugin_skills.py -v`. Expected: FAIL (missing files).
- [ ] **Step 3: Write** the manifests, the three skills, and the README/CONTEXT entries. Bump the version to 5.1.0 in `pyproject.toml` and `CLAUDE.md`, then run `uv lock`.
- [ ] **Step 4: Check the plugin layout** against the current Claude Code plugin docs (ask the `claude-code-guide` agent), and adjust the manifest field names if they differ. Then run `claude plugin validate .` if it's available. Expected: no errors. A live skill run against a real book is the user's acceptance check after merge, and the handoff notes it.
- [ ] **Step 5: Run all gates:** `ruff format --check src/ tests/ && ruff check src/ tests/ && mypy src/ && pytest -m "not integration" --cov=mnemo` and `python .saffron/gates/migrations`. Expected: all pass, coverage ≥ 80%.
- [ ] **Step 6: Commit** `feat: book summary skills plugin (v5.1.0)`.
