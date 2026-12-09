# EPUB Text Fidelity and Chunk Budget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix two EPUB extraction losses (squashed table-cell spacing, flattened super/subscripts) and keep `get_book_chunks` responses under client output limits. Then retire the book that surfaced these problems from the library.

**Architecture:** Table cells reuse the prose join rule (space-separated, whitespace-collapsed). A new `epub/_scripts.py` finds superscript and subscript markup (`<sup>`/`<sub>`, classes whose CSS sets `vertical-align: super|sub`, inline `style`) and rewrites it into `^x` / `_x` text glued to its neighbours, before block extraction runs. `get_book_chunks` stops adding chunks at a character budget and says where to continue.

**Tech Stack:** Python 3, BeautifulSoup/lxml, ebooklib, FastMCP, pytest, uv.

**Spec:** None written. The findings come from summarizing one library EPUB on 2026-12-09:
- Its EPUB has `<td><span>O(n) </span>time, <span>O(1) </span>space</td>`; mnemo stores `O(n)time,O(1)space`.
- It marks exponents with `<span class="class_s7C0-0">n</span>` where the CSS rule is `.class_s7C0-0 {…; vertical-align: super}`. mnemo stores `O(2n)` for O(2ⁿ) and `O(n2)` for O(n²).
- Three of six subagents got a 20-chunk `get_book_chunks` result too large to show inline. Measured as the JSON the client receives, the ranges that overflowed were 46–65 (58.0k chars), 78–97 (52.5k) and 136–155 (54.9k). The ranges that fit were 7–26 (33.2k), 27–45 (34.2k), 98–110 (33.5k) and 176–195 (57.6k). The client caps tokens, not characters, so how densely the content tokenizes matters. The budget has to sit well below 52.5k.
- That EPUB's `vertical-align: sub` classes range from 0.375em to 1.39em. `class_s7CU-1` (1.39em) wraps the `1` in `c₁` in a step-count table, so it is a real subscript and font size can't tell real scripts from styling. The signal is `vertical-align`.

## Global Constraints

- Branch `joel/epub-scripts-chunk-budget`. Commit and push as jtmcn. No co-author or "Generated with" lines in commits or the PR.
- Code comments: 1–2 lines, only the non-obvious why.
- Bump `pyproject.toml`, `plugin/.claude-plugin/plugin.json` and `CLAUDE.md`'s "Current version" from `5.3.0` to `5.4.0` together, and commit the `uv.lock` change it causes (the 5.3.0 bump did).
- Before the first commit: set repo-local `git config user.name "Joel McNierney"` and `user.email jtmcn.dev@gmail.com`. Run every `gh` command with `GH_TOKEN=$(gh auth token --user jtmcn)`.
- Before each commit: `ruff format --check src/ tests/`, `ruff check src/ tests/`, `mypy src/`, `pytest -m "not integration"`. Coverage stays ≥ 80%.
- No test skips, no `# type: ignore` / `noqa` additions.
- Never commit the real EPUB or any text from it. Tests use synthetic EPUBs from `tests/fixtures/epub_factory.py`.
- Heading text extraction (`get_text(strip=True)` for `h1`–`h6`) is out of scope. Changing it would rename `section_path`s and orphan saved summaries.

## Review Focus

1. A footnote reference `<sup><a href="#fn1">1</a></sup>` stays `1`, not `^1` (Task 2, `test_footnote_reference_untouched`).
2. Whitespace after a superscript in the source survives: `x<sup>2</sup> + y` gives `x^2 + y` (Task 2, `test_space_after_script_kept`).
3. A superscript that opens a paragraph never glues onto the previous paragraph's text (Task 2, `test_script_does_not_cross_blocks`).
4. `<sup>` inside `<pre>`/`<code>` leaves code content unchanged, with no `^` markers (Task 2, `test_code_block_untouched`). The same goes for headings, since heading text becomes `section_path` (Task 2, `test_heading_untouched`).
5. One chunk larger than the whole budget is still returned, with a continuation note if more remain (Task 3, `test_oversized_first_chunk_returned`).

Library-wide false positives aren't pinned by unit tests: unlinked footnote numbers, `1<sup>st</sup>`, `<sup>™</sup>`, and cells that gain `( ` or ` )` from Task 1's separator. Task 4 Step 1 inventories them on real books before anything merges.

---

### Task 1: Table cells keep their spacing

**Files:**
- Modify: `src/mnemo/epub/_extract.py:508` (`_table_to_text`)
- Test: `tests/test_epub_parser.py` (new class `TestTableCellSpacing`)

**Interfaces:**
- Produces: `_table_to_text(table: Tag) -> str`, unchanged signature. Cell text is now `_normalize_text(td.get_text(separator=" ", strip=True))`.

- [ ] **Step 1: Write the failing tests**

```python
class TestTableCellSpacing:
    def _table(self, tmp_path: Path, cell: str) -> str:
        body = f"<table><tr><th>Cost</th></tr><tr><td>{cell}</td></tr></table>"
        blocks = EPUBParser().parse(
            create_epub_from_toc(tmp_path / "t.epub", {"ch1.xhtml": body}, [("Ch 1", "ch1.xhtml", [])])
        )[1]
        return next(b.content for b in blocks if b.content_type == ContentType.TABLE)

    def test_spaces_between_spans_kept(self, tmp_path: Path) -> None:
        cell = '<span>O(n) </span>time, <span>O(1) </span>space'
        assert "| O(n) time, O(1) space |" in self._table(tmp_path, cell)

    def test_adjacent_spans_not_joined(self, tmp_path: Path) -> None:
        assert "| a strategy |" in self._table(tmp_path, "<span>a</span><span>strategy</span>")
```

- [ ] **Step 2: Run and confirm both fail**

Run: `uv run pytest tests/test_epub_parser.py::TestTableCellSpacing -v`
Expected: FAIL, cells render as `O(n)time,O(1)space` and `astrategy`.

- [ ] **Step 3: Change the cell join in `_table_to_text`** to the prose rule above, then escape pipes as before.

- [ ] **Step 4: Run the class and the whole parser suite**

Run: `uv run pytest tests/test_epub_parser.py -v`
Expected: all PASS, including existing table tests.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/epub/_extract.py tests/test_epub_parser.py
git commit -m "fix: keep spaces between inline elements in EPUB table cells"
```

---

### Task 2: Superscripts and subscripts survive extraction

**Files:**
- Create: `src/mnemo/epub/_scripts.py`
- Modify: `src/mnemo/epub/_extract.py` (`extract_content`: collect classes once, rewrite each body before `_extract_blocks_from_element`)
- Modify: `tests/fixtures/epub_factory.py` (`create_epub_from_toc` gains `stylesheet: str | None = None`)
- Test: `tests/test_epub_scripts.py` (new)

**Interfaces:**
- Produces:
  - `script_classes(css_texts: Iterable[str]) -> dict[str, str]`: maps class name to `"^"` or `"_"`. It counts only simple single-class selectors (`.name`, including each member of a `,` list) whose declarations contain `vertical-align: super` or `sub`, case-insensitive. It ignores pseudo-classes (`.x:link`) and compound or descendant selectors.
  - `inline_scripts(body: Tag, classes: dict[str, str]) -> None`: mutates `body` in place.
  - `create_epub_from_toc(output_path, files, toc, stylesheet=None)`: when given, adds `style.css` (`text/css`) and links it from every file's `<head>`.
- Consumes: `extract_content` reads CSS from `epub_book.get_items_of_type(ebooklib.ITEM_STYLE)`.

**`inline_scripts` rules** (the algorithm the tests don't fully pin):
- A script element is `<sup>`/`<sub>`, or any tag whose `class` includes a key of `classes`, or whose `style` sets `vertical-align: super|sub`.
- Process innermost first (reverse document order).
- Skip an element that is an `<a>`, contains an `<a>`, has empty text, or has a `pre`/`code`/`math`/`h1`–`h6` ancestor. Headings are skipped because heading text becomes `section_path`, and changing it orphans saved summaries.
- The marker is `^t` / `_t` when `t` (stripped text) is all letters and digits, otherwise `^(t)` / `_(t)`.
- Gluing: the block is the nearest ancestor that is not an inline tag (`span`, `em`, `strong`, `b`, `i`, `u`, `s`, `small`, `font`, `abbr`, `cite`, `var`, `a`, `sup`, `sub`).
  - If the last string before the element in the same block doesn't end in whitespace, append the marker to that string.
  - Otherwise replace the element with the marker string.
  - Then, if the next string in the same block doesn't start with whitespace, move its text onto the marker's string and empty it.
  - This is needed because prose and cells join strings with `" "`.

- [ ] **Step 1: Add the `stylesheet` parameter to the fixture builder** and write the failing tests

```python
CSS = ".up {vertical-align: super} .dn {Vertical-Align:Sub} .lnk:link {vertical-align: super}"

def _text(tmp_path: Path, body: str, css: str | None = CSS) -> str:
    epub = create_epub_from_toc(
        tmp_path / "s.epub", {"ch1.xhtml": body}, [("Ch 1", "ch1.xhtml", [])], stylesheet=css
    )
    return "\n".join(b.content for b in EPUBParser().parse(epub)[1])

def test_script_classes_simple_selectors_only() -> None:
    css = ".a, .b {vertical-align: super} .c .d {vertical-align: super} .e:link {vertical-align: super} .f {vertical-align:sub}"
    assert script_classes([css]) == {"a": "^", "b": "^", "f": "_"}

def test_sup_tag(tmp_path): assert "O(2^n) time." in _text(tmp_path, "<p>Fibonacci is O(2<sup>n</sup>) time.</p>")
def test_css_class_superscript(tmp_path):
    body = '<p><span>O(2</span><span class="up">n</span><span>) </span>time</p>'
    assert "O(2^n) time" in _text(tmp_path, body)
def test_css_class_in_table_cell(tmp_path):
    body = '<table><tr><th>F</th></tr><tr><td><span>O(2</span><span class="up">n</span><span>) </span>time</td></tr></table>'
    assert "| O(2^n) time |" in _text(tmp_path, body)
def test_subscript(tmp_path): assert "log_2 n" in _text(tmp_path, '<p>log<span class="dn">2</span> n</p>')
def test_multi_char_wrapped(tmp_path): assert "n^(i+1)" in _text(tmp_path, "<p>n<sup>i+1</sup></p>")
def test_inline_style(tmp_path): assert "x^2" in _text(tmp_path, '<p>x<span style="vertical-align: super">2</span></p>', css=None)
def test_pseudo_class_ignored(tmp_path): assert "^" not in _text(tmp_path, '<p>see <span class="lnk">here</span></p>')
# Review Focus
def test_footnote_reference_untouched(tmp_path):
    out = _text(tmp_path, '<p>Claim<sup><a href="#fn1">1</a></sup>.</p>')
    assert "^" not in out and "1" in out
def test_space_after_script_kept(tmp_path): assert "x^2 + y" in _text(tmp_path, "<p>x<sup>2</sup> + y</p>")
def test_script_does_not_cross_blocks(tmp_path):
    out = _text(tmp_path, "<p>End</p><p><sup>2</sup>Start</p>")
    assert "End^" not in out and "^2Start" in out
def test_code_block_untouched(tmp_path):
    out = _text(tmp_path, "<pre><code>let a = b<sup>2</sup>;</code></pre>")
    assert "^" not in out
def test_heading_untouched(tmp_path):
    epub = create_epub_from_toc(
        tmp_path / "h.epub", {"ch1.xhtml": "<h1>Ch 1</h1><h2>O(n<sup>2</sup>) sorts</h2><p>x</p>"},
        [("Ch 1", "ch1.xhtml", [])], stylesheet=CSS,
    )
    paths = {tuple(b.section_path) for b in EPUBParser().parse(epub)[1]}
    assert not any("^" in part for path in paths for part in path)
```

- [ ] **Step 2: Run and confirm failures**

Run: `uv run pytest tests/test_epub_scripts.py -v`
Expected: FAIL on import of `mnemo.epub._scripts`.

- [ ] **Step 3: Implement `_scripts.py`** with the two functions above, and wire them into `extract_content`. Classes are computed once per book; `inline_scripts(body, classes)` runs right after `soup.find("body")`.

- [ ] **Step 4: Run the new tests and the full fast suite**

Run: `uv run pytest tests/test_epub_scripts.py tests/test_epub_parser.py -v && uv run pytest -m "not integration" -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/epub/_scripts.py src/mnemo/epub/_extract.py tests/fixtures/epub_factory.py tests/test_epub_scripts.py
git commit -m "fix: keep EPUB superscripts and subscripts as ^x and _x"
```

---

### Task 3: `get_book_chunks` stays under a character budget

**Files:**
- Modify: `src/mnemo/mcp/tools_search.py:155-197` (`_get_book_chunks_impl`) and the `get_book_chunks` docstring (around line 307)
- Modify: `plugin/skills/outline-nonfiction/SKILL.md` (lines ~88, 154, 160) and `plugin/skills/map-reference/SKILL.md` (lines ~79, 122). Keep "at most 20 chunks per call", and add: if a result starts with `[Partial: …]`, read on from the sequence it names before moving to the next range.
- Test: `tests/test_mcp.py` (class around line 1625, reusing its `temp_db` fixture)

**Interfaces:**
- Produces:
  - `CHUNK_RANGE_BUDGET = 40_000` in `tools_search.py`. Comment: the client caps tokens, so dense text overflowed at 52.5k chars. Keep a margin below that.
  - `_get_book_chunks_impl(book_id, start_sequence, end_sequence, chunk_repo=None, max_chars: int = CHUNK_RANGE_BUDGET) -> str`
  - The tool's public signature is unchanged. The 20-chunk cap stays.
- Behavior:
  - Chunks are added in order while the running output length stays ≤ `max_chars`. The first chunk is always included.
  - If any chunk was left out, the output opens and ends with a note, so a reader that pre-planned its ranges can't miss it. `{last}` is the last returned sequence and `{next}` the first omitted one.
    - First line: `[Partial: seq {start_sequence}–{last} of {start_sequence}–{end_sequence}. Continue from seq {next}.]`
    - Last line: `[Stopped before seq {next} to stay under ~{max_chars} chars. Continue with get_book_chunks(book_id="{book_id}", start_sequence={next}, end_sequence={end_sequence}).]`

- [ ] **Step 1: Write the failing tests**

```python
def test_stops_at_budget_with_continuation(self, temp_db):
    from mnemo.mcp.tools_search import _get_book_chunks_impl
    from mnemo.storage import ChunkRepository
    repo = ChunkRepository(temp_db["conn"])
    full = _get_book_chunks_impl("abc123", 0, 4, repo)
    budget = full.index("**[Seq 2]")  # room for seq 0-1 only (notes excluded from the budget)
    result = _get_book_chunks_impl("abc123", 0, 4, repo, max_chars=budget)
    assert "[Seq 1]" in result and "[Seq 2]" not in result
    assert result.startswith("[Partial: seq 0–1 of 0–4. Continue from seq 2.]")
    assert 'get_book_chunks(book_id="abc123", start_sequence=2, end_sequence=4)' in result

def test_no_note_when_everything_fits(self, temp_db):
    from mnemo.mcp.tools_search import _get_book_chunks_impl
    from mnemo.storage import ChunkRepository
    result = _get_book_chunks_impl("abc123", 0, 4, ChunkRepository(temp_db["conn"]))
    assert "Stopped before" not in result

def test_oversized_first_chunk_returned(self, temp_db):
    from mnemo.mcp.tools_search import _get_book_chunks_impl
    from mnemo.storage import ChunkRepository
    result = _get_book_chunks_impl("abc123", 0, 4, ChunkRepository(temp_db["conn"]), max_chars=10)
    assert "[Seq 0]" in result and "[Seq 1]" not in result
    assert "start_sequence=1, end_sequence=4" in result
```

- [ ] **Step 2: Run and confirm failures**

Run: `uv run pytest tests/test_mcp.py -k "budget or fits or oversized" -v`
Expected: FAIL with `TypeError: unexpected keyword argument 'max_chars'`.

- [ ] **Step 3: Implement the budget** in `_get_book_chunks_impl`. Update the tool docstring's first paragraph to: "Returns up to 20 consecutive chunks … A long range may stop early; its first and last lines then say so and name the call that continues it."

- [ ] **Step 4: Run the MCP tests**

Run: `uv run pytest tests/test_mcp.py tests/test_plugin_skills.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/mcp/tools_search.py tests/test_mcp.py plugin/skills/outline-nonfiction/SKILL.md plugin/skills/map-reference/SKILL.md
git commit -m "feat: cap get_book_chunks output and say where to continue"
```

---

### Task 4: Verify on the real book, bump the version, open the PR

**Files:**
- Modify: `pyproject.toml` (`version = "5.4.0"`), `plugin/.claude-plugin/plugin.json` (`"version": "5.4.0"`), `CLAUDE.md` ("Current version: 5.4.0")

- [ ] **Step 1: Inventory extraction changes on real books (main vs. branch).** Write a scratch script, kept outside the repo, that parses a set of EPUBs with `EPUBParser` and dumps, per book:
  - every `^…`/`_…` marker inserted, with counts;
  - every TABLE block's text.

  Run it with `git stash`/`git worktree` on `main` and on the branch, then diff. Use the EPUB that surfaced these problems plus at least five other EPUBs from the library (paths from the `file_path` column in `~/.mnemo`'s books table), including one O'Reilly and one Manning title.

  Expected:
  - That book's cells read `O(2^n) time, O(n) space` and `O(n) time, O(1) space`, and its text contains `O(n^2)`.
  - No new `( ` or ` )` inside cells.
  - Every marker in the other books is a real exponent or subscript.

  Show Joel the marker inventory. If false positives appear (`1^st`, `^(™)`, footnote numbers), add a skip rule and a test to Task 2 before going on.

- [ ] **Step 2: Check the chunk budget against the real overflow.** On the stored book, `_get_book_chunks_impl(<book_id>, 78, 97, repo)` returns at most 40k chars plus the two notes, and names the next sequence. Also run `46, 65` and `136, 155`. Do this before Task 5, which deletes the book.

- [ ] **Step 3: Bump the version in all three files.** Then run all gates from Global Constraints.

Expected: format, lint, types and tests pass; coverage ≥ 80%.

- [ ] **Step 4: Commit, push, and open the PR** (as jtmcn, no attribution lines).

```bash
git add pyproject.toml plugin/.claude-plugin/plugin.json CLAUDE.md uv.lock
git commit -m "chore: bump version to 5.4.0"
git push -u origin joel/epub-scripts-chunk-budget
GH_TOKEN=$(gh auth token --user jtmcn) gh pr create --title "EPUB table spacing, super/subscripts, and get_book_chunks budget" --body "<what changed and why; note that existing books need \`mnemo reindex\` to pick up the extraction fixes>"
```

---

### Task 5: Remove the book from mnemo

- [ ] **Step 1: Confirm with Joel before deleting.** Removing the book also deletes the 8 summaries and the overview saved on 2026-12-09. The source EPUB in iCloud is not touched, and mnemo does not auto-ingest that folder, so the book will not come back by itself.
- [ ] **Step 2: Remove it** with the `remove_book` MCP tool or `uv run mnemo remove <book_id>`.
- [ ] **Step 3: Verify.** `list_available_books` no longer lists the book.
- [ ] **Step 4 (optional, ask first): Reindex the rest of the library** with `uv run mnemo reindex` after the PR merges. Then restart the HTTP server in its Rex pane so the other books get the table and superscript fixes. This re-embeds every book through OpenRouter, so it costs money and time. Summaries of books whose chunk text changed will show as "possibly stale".
