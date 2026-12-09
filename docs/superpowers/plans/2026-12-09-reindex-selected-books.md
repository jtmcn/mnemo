# Reindex Selected Books Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `mnemo reindex --book <id>` re-parses, re-chunks and re-embeds only the named books.

**Architecture:** An optional `book_ids` filter on the existing `reindex()` service validates ids before any network call. The CLI passes a repeatable `--book/-b` flag through and reuses its preflight-error path for unknown ids.

**Tech Stack:** Python 3, Typer, pytest, uv.

**Spec:** `docs/superpowers/specs/2026-12-09-reindex-selected-books-design.md`

## Global Constraints

- Branch `joel/reindex-selected-books`. Commit and push as jtmcn (repo-local git identity is already set). Run `gh` with `GH_TOKEN=$(gh auth token --user jtmcn)`. No co-author or "Generated with" lines.
- Bump `pyproject.toml`, `plugin/.claude-plugin/plugin.json` and `CLAUDE.md` ("Current version") to `5.5.0`, together with the resulting `uv.lock` change.
- Gates: `ruff format --check src/ tests/`, `ruff check src/ tests/`, `mypy src/`, `pytest -m "not integration"`, coverage ≥ 80%. No skips or ignore comments.
- Code comments: 1–2 lines, only the non-obvious why.

## Review Focus

1. An unknown id among valid ones: nothing is reindexed and no embedding preflight runs (Task 1, `test_reindex_unknown_id_touches_nothing`).
2. The same id given twice is reindexed once (Task 2, `test_reindex_book_flag_dedupes`).
3. `--book` on an empty library reports the unknown id and exits 1, not "No books to reindex" with exit 0 (Task 2, `test_reindex_book_on_empty_library_errors`).
4. Without `--book`, behaviour and output are unchanged; the existing CLI and integration reindex tests stay green.
5. `--json` with an unknown id prints `{"error": "Unknown book id(s): …"}` and exits 1 (Task 2, `test_reindex_unknown_book_json`).

---

### Task 1: `reindex()` accepts `book_ids`

**Files:**
- Modify: `src/mnemo/services/book_service.py:348` (`reindex`)
- Test: `tests/test_integration.py` (class `TestReindex`, around line 218)

**Interfaces:**
- Produces: `reindex(*, book_ids: Collection[str] | None = None, chunker_config=None, embed=True, db_path=None, chroma_path=None) -> ReindexReport`
  - With `book_ids`, only matching library entries are walked, in library order.
  - Unknown ids raise `ValueError(f"Unknown book id(s): {', '.join(sorted(missing))}")`. The check runs after `init_db`, before the `embed` preflight.

- [ ] **Step 1: Write the failing tests** in `TestReindex`

```python
def test_reindex_selected_books_only(self, tmp_path: Path, temp_db: Path):
    a, _ = add(self._epub(tmp_path, "a", "Alpha", "Alpha body text. " * 6), temp_db)
    b, _ = add(self._epub(tmp_path, "b", "Beta", "Beta body text. " * 6), temp_db)
    rows = reindex(db_path=temp_db, embed=False, book_ids=[b.id]).rows
    assert [(r.book_id, r.status) for r in rows] == [(b.id, "success")]

def test_reindex_unknown_id_touches_nothing(self, sample_epub: Path, temp_db: Path, monkeypatch):
    book, _ = add(sample_epub, temp_db)
    monkeypatch.setattr("mnemo.embeddings.Embedder.embed_one", lambda *_: pytest.fail("preflight ran"))
    with pytest.raises(ValueError, match="Unknown book id\\(s\\): zzz999"):
        reindex(db_path=temp_db, embed=True, book_ids=[book.id, "zzz999"])
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `uv run pytest tests/test_integration.py -k "selected_books_only or unknown_id" -q`
Expected: FAIL with `TypeError: reindex() got an unexpected keyword argument 'book_ids'`.

- [ ] **Step 3: Implement the filter in `reindex`.** Move `init_db` and the `list_all` read ahead of the preflight, then filter and validate. Update the docstring's first line to "Re-read every Book (or the given ids) from its source file…".

- [ ] **Step 4: Run all reindex tests**

Run: `uv run pytest tests/test_integration.py -k reindex -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/services/book_service.py tests/test_integration.py
git commit -m "feat: let reindex take a set of book ids"
```

---

### Task 2: `mnemo reindex --book`, then release

**Files:**
- Modify: `src/mnemo/cli.py:465` (`reindex` command)
- Modify: `pyproject.toml`, `plugin/.claude-plugin/plugin.json`, `CLAUDE.md`, `uv.lock`
- Test: `tests/test_cli.py` (the reindex test class around line 379, reusing its `@patch` stack)

**Interfaces:**
- Consumes: `reindex(book_ids=…)` from Task 1.
- Produces: the option `book: Annotated[list[str] | None, typer.Option("--book", "-b", help="Reindex only this book id (repeatable)")] = None`.
  - The CLI calls `reindex_library(embed=True, book_ids=…)`, passing `None` when the flag is absent and a deduplicated list otherwise.
  - The early "No books to reindex" return applies only without `--book`.
  - The header counts the selection: `Reindexing {n} book(s)...`.

- [ ] **Step 1: Write the failing tests** (same patch decorators as `test_reindex_success`)

```python
def test_reindex_book_flag_passes_ids(...):  # list_all -> [book]; reindex -> one success row
    result = runner.invoke(app, ["reindex", "--book", "abc123", "-b", "def456"])
    assert mock_reindex.call_args.kwargs["book_ids"] == ["abc123", "def456"]
    assert "Reindexing 2 book(s)" in _plain(result.stdout)

def test_reindex_book_flag_dedupes(...):
    runner.invoke(app, ["reindex", "-b", "abc123", "-b", "abc123"])
    assert mock_reindex.call_args.kwargs["book_ids"] == ["abc123"]

def test_reindex_without_book_passes_none(...):
    runner.invoke(app, ["reindex"])
    assert mock_reindex.call_args.kwargs["book_ids"] is None

def test_reindex_book_on_empty_library_errors(...):  # list_all -> []; reindex raises ValueError("Unknown book id(s): zzz999")
    result = runner.invoke(app, ["reindex", "-b", "zzz999"])
    assert result.exit_code == 1
    assert "Unknown book id(s): zzz999" in _plain(result.stdout)
    assert "No books were changed" in _plain(result.stdout)

def test_reindex_unknown_book_json(...):  # reindex raises ValueError("Unknown book id(s): zzz999")
    result = runner.invoke(app, ["reindex", "-b", "zzz999", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {"error": "Unknown book id(s): zzz999"}
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `uv run pytest tests/test_cli.py -k "book_flag or without_book or book_on_empty or unknown_book" -q`
Expected: FAIL (no such option, or `book_ids` missing from the call).

- [ ] **Step 3: Add the option and wire it through.** Update the command docstring: "Re-index all books in the library, or only those named with --book."

- [ ] **Step 4: Run the CLI suite**

Run: `uv run pytest tests/test_cli.py -q`
Expected: all PASS.

- [ ] **Step 5: Bump to 5.5.0, run every gate, commit, push, and open a PR**

```bash
git add src/mnemo/cli.py tests/test_cli.py && git commit -m "feat: mnemo reindex --book to reindex selected books"
git add pyproject.toml plugin/.claude-plugin/plugin.json CLAUDE.md uv.lock && git commit -m "chore: bump version to 5.5.0"
git push -u origin joel/reindex-selected-books
GH_TOKEN=$(gh auth token --user jtmcn) gh pr create --title "mnemo reindex --book: reindex selected books" --body-file <body>
```

Expected: gates pass; the PR URL is printed.
