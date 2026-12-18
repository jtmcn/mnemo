# Notation Figures Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** EPUB figures become one chunk each. Agents list them, read them as enlarged rows, and save music transcriptions that become searchable and survive reindex.

**Architecture:**
- **Extraction.** The EPUB extractor emits a `FIGURE` block carrying the image bytes. The chunker keeps each one as its own chunk.
- **Storage.** `store_book` caches the image and writes a `figures` row linked to the chunk. On reindex it carries saved transcriptions over by image href.
- **Agent side.** A figure service backs three MCP tools: list, get (rows cropped and enlarged with Pillow), and save. Save rewrites the chunk in place and replaces its vector. A plugin skill drives the agent.

**Tech Stack:** Python 3.13, SQLite (FTS5), ChromaDB through the vector worker, FastMCP 4, Pillow, pydantic 2, pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-notation-figures-design.md`

## Global Constraints

- Run every gate before each commit:
  - `ruff format --check src/ tests/`
  - `ruff check src/ tests/`
  - `mypy src/`
  - `pytest -m "not integration"`
- No test skips and no `# noqa` / `# type: ignore` in new code. The `integrity` gate fails on them. Register the new MCP module with `importlib.import_module` (Task 9) so `server.py` gains no new noqa line.
- Never edit a shipped migration. Migration 012 is new, and a fresh schema must equal a migrated legacy one (`migrations` gate).
- Every EPUB gets figure extraction, with no per-book switch (spec, "Scope: every EPUB").
- Raster only: `image/jpeg`, `image/png`, `image/gif`. Skip the cover and any image under 64 px on either side.
- Rows: enlarge 3× (Lanczos), cap every served image at 1568 px on its long edge, draw no pitch labels.
- Note names match `^[A-G](#|##|b|bb)?-?\d$`; middle C is C4.
- Confidence values are `high`, `medium` and `low`. Kinds are `unknown`, `notation`, `diagram`, `photo` and `other`.
- The figure cache is `<db_path's directory>/figures/<book_id>/<sha256>.<ext>`, which is `~/.mnemo/figures/...` by default.
- Version 5.7.0, bumped in `pyproject.toml`, `plugin/.claude-plugin/plugin.json` and the CLAUDE.md "Current version" line. Then run `uv lock`. Under Saffron, leave the version to the operator.
- **One deviation from the spec:** the `figures` table stores `sequences` as a JSON array, not a single `sequence`. A repeated image owns every chunk that shows it, and a save must rewrite them all.
- Keep code comments to 1–2 lines.

## Review Focus

1. **Inline equation or icon images inside a sentence** (for example 300×28 px). They are under 64 px tall, so they stay out, and the sentence stays one TEXT block: no split paragraph, no figure. *(Task 2)*
2. **An `<img>` whose `src` has no manifest item, or is SVG.** It is skipped with a debug log; ingest doesn't fail. *(Task 2)*
3. **The same image shown twice in a book.** It gets one `figures` row with two sequences, and saving rewrites both chunks. *(Tasks 4 and 8)*
4. **A cached image file deleted by hand.** `get_figure` returns `Error: image for Figure 3-2 is missing from the cache; run mnemo reindex --book <id>`; it doesn't crash. *(Task 8)*
5. **Palette PNGs, CMYK JPEGs and tall full-page scans** (for example 1200×3000). `figure_rows` converts to greyscale and still returns images within the 1568 px cap. *(Task 5)*

---

### Task 1: Content types, the figure block, and one chunk per figure

**Files:**
- Modify: `src/mnemo/models.py` (`ContentType`)
- Modify: `src/mnemo/parsing/models.py` (`ContentBlock`)
- Modify: `src/mnemo/chunking/chunker.py` (`chunk`, `_drafts_for`, `_popped_lead`, `_should_merge`)
- Modify: `pyproject.toml` (dependency `"pillow>=13.0"`), `uv.lock`
- Test: `tests/test_chunker.py`

**Interfaces:**
- Produces:
  - `ContentType.FIGURE = "figure"` and `ContentType.NOTATION = "notation"`.
  - `FigureImage` in `parsing/models.py`, a frozen dataclass: `href: str`, `data: bytes`, `media_type: str`, `width: int`, `height: int`, `label: str`, `caption: str`.
  - `ContentBlock.figure: FigureImage | None = None`.
  - The chunker emits exactly one chunk, in block order, for every block whose type is `FIGURE` or `NOTATION`.

- [ ] **Step 1: Write the failing tests** in `tests/test_chunker.py`

```python
def test_figure_block_is_its_own_chunk_even_when_tiny():
    blocks = [
        ContentBlock("Intro prose " * 5, section_path=["Ch 3"]),
        ContentBlock("Figure 3-2 [figure, not yet transcribed]", ContentType.FIGURE, ["Ch 3"]),
        ContentBlock("More prose " * 5, section_path=["Ch 3"]),
    ]
    chunks = Chunker().chunk("abc123", blocks)
    assert [c.content_type for c in chunks] == [ContentType.TEXT, ContentType.FIGURE, ContentType.TEXT]
    assert chunks[1].content == "Figure 3-2 [figure, not yet transcribed]"
    assert chunks[1].lead_in == 0

def test_short_prose_never_leads_into_a_notation_chunk():
    notation = "Figure 7-2 [notation]\n" + "D-7: F3 A3 C4 E4\n" * 30
    blocks = [ContentBlock("Look at figure 7-2.", section_path=["Ch 7"]),
              ContentBlock(notation, ContentType.NOTATION, ["Ch 7"])]
    chunks = Chunker().chunk("abc123", blocks)
    assert [c.content_type for c in chunks] == [ContentType.TEXT, ContentType.NOTATION]
    assert chunks[1].content == notation

def test_adjacent_figures_stay_separate():
    blocks = [ContentBlock(f"Figure 3-{i}", ContentType.FIGURE, ["Ch 3"]) for i in (1, 2)]
    assert len(Chunker().chunk("abc123", blocks)) == 2
```

- [ ] **Step 2: Run the tests and check that they fail**

Run `pytest tests/test_chunker.py -k "figure or notation" -v`. Expect FAIL: `AttributeError: FIGURE`.

- [ ] **Step 3: Implement**
  - Add the two enum values, `FigureImage`, and `ContentBlock.figure`.
  - In the chunker, add `_is_figure_type(ct) -> bool`. A figure draft is always `whole=True`. `_popped_lead` returns `None` for figure blocks. `_should_merge` returns `False` when either draft is a figure type.
  - Add Pillow to the dependencies, then run `uv lock`.

- [ ] **Step 4: Run the tests and check that they pass**

Run `pytest tests/test_chunker.py -v`. Expect all PASS, the existing tests included.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/models.py src/mnemo/parsing/models.py src/mnemo/chunking/chunker.py tests/test_chunker.py pyproject.toml uv.lock
git commit -m "feat: figure content types that always own one chunk"
```

### Task 2: Extract figures from EPUBs

**Files:**
- Modify: `src/mnemo/epub/_extract.py` (`_extract_blocks_from_element`, new helpers)
- Modify: `src/mnemo/epub/parser.py` (pass the book and its cover href into extraction)
- Modify: `tests/fixtures/epub_factory.py` (`create_test_epub(..., images: dict[str, bytes] | None = None, cover: bytes | None = None)`)
- Create: `tests/test_epub_figures.py`

**Interfaces:**
- Consumes: `FigureImage`, `ContentType.FIGURE` (Task 1).
- Produces:
  - FIGURE blocks with `content = placeholder_text(label, caption)`, `source_file` = the containing XHTML href, and `figure` set.
  - `placeholder_text(label: str, caption: str) -> str` in `src/mnemo/figures/text.py` (new package `mnemo.figures` with an empty `__init__.py`).
  - It returns `f"{label} [figure, not yet transcribed]"`, plus `f" {caption}"` when there is a caption.

- [ ] **Step 1: Extend the factory.** `images` maps a manifest path relative to the chapter files (e.g. `"graphics/a.png"`) to bytes, added as `EpubItem`s with the right media type. `cover`, when given, is set with `book.set_cover`. In tests, generate image bytes with Pillow (`Image.new("L", (w, h), 255)` saved as PNG).

- [ ] **Step 2: Write the failing tests** in `tests/test_epub_figures.py`. Each builds an EPUB with chapter HTML like the Jazz Piano Book's:

```python
def test_marker_paragraph_labels_the_figure_and_leaves_the_prose():
    # <p>Play it.</p><p class="figure"><strong>Figure 3-2</strong></p><p class="image"><img src="graphics/a.png"/></p><p>Now think.</p>
    blocks = blocks_of(epub)
    kinds = [(b.content_type, b.content) for b in blocks]
    assert (ContentType.FIGURE, "Figure 3-2 [figure, not yet transcribed]") in kinds
    assert not any("Figure 3-2" in b.content for b in blocks if b.content_type == ContentType.TEXT)
    fig = next(b for b in blocks if b.figure)
    assert fig.figure.href.endswith("graphics/a.png") and fig.figure.width == 200

def test_caption_after_image_labels_it():
    # <p class="image"><img src="graphics/p.png"/></p><p class="caption"><em>Bill Evans and Tony Bennett</em></p>
    assert fig.figure.label == "Bill Evans and Tony Bennett"

def test_unlabelled_images_are_numbered_within_the_section():
    assert [b.figure.label for b in figs] == ["Image 1", "Image 2"]

def test_text_marker_without_class_is_found():
    # <p>Figure 7-1</p><p><img .../></p>
    assert fig.figure.label == "Figure 7-1"

def test_image_inside_a_paragraph_splits_text_around_it():
    # <p>Before <img src="graphics/big.png"/> after.</p>  (big = 200x150)
    assert [b.content_type for b in blocks] == [TEXT, FIGURE, TEXT]

def test_inline_equation_image_stays_out_and_sentence_stays_whole():  # Review Focus 1
    # <p>The value <img src="graphics/eq.png"/> is small.</p>  (eq = 300x28)
    assert [b.content_type for b in blocks] == [ContentType.TEXT]
    assert not any(b.figure for b in blocks)

def test_cover_and_tiny_ornaments_are_skipped():
    assert figs == []

def test_missing_manifest_item_and_svg_are_skipped():  # Review Focus 2
    assert figs == [] and parse succeeds
```

- [ ] **Step 3: Run the tests and check that they fail**

Run `pytest tests/test_epub_figures.py -v`. Expect FAIL: no FIGURE blocks.

- [ ] **Step 4: Implement**
  - **Find images.** In `_extract_blocks_from_element`, before the text fallback, an element that is an `<img>`, or contains one, flushes the text before it. Emit each qualifying image as a FIGURE block, then keep the text after it.
  - **Resolve `src`.** Use `posixpath.normpath(posixpath.join(posixpath.dirname(source_file), src))` and look it up with `epub_book.get_item_with_href`.
  - **Measure.** Read the size with `PIL.Image.open(BytesIO(data)).size`.
  - **Skip** missing items, non-raster types, the cover item, and anything under 64 px on either side. Log the reason at debug level.
  - **Label.** Search the previous two sibling elements for a marker (class `figure`, or the regex `^(Figure|Fig\.|Example|Plate)\s+[\w.-]+`), then the next sibling for a caption (class `caption` or `<figcaption>`). Otherwise use "Image N", counted per section path.
  - **Don't duplicate.** Remove a marker used as a label from `current_text_parts` if it's still buffered, or drop the TEXT block it was flushed into if that block holds nothing else. Skip a caption sibling when the walk reaches it.
  - Pass the `EpubBook` and the cover href down through `extract_content`'s existing signature.

- [ ] **Step 5: Run the tests and check that they pass**

Run `pytest tests/test_epub_figures.py tests/test_epub_parser.py -v`. Expect all PASS.

- [ ] **Step 6: Commit**

```bash
git add src/mnemo/epub src/mnemo/figures tests/fixtures/epub_factory.py tests/test_epub_figures.py
git commit -m "feat: extract EPUB images as labelled figure blocks"
```

### Task 3: The `figures` table and repository

**Files:**
- Modify: `src/mnemo/storage/database.py` (`_SCHEMA_SQL`)
- Modify: `src/mnemo/storage/migrations.py` (`_migration_012_add_figures`, `MIGRATIONS`)
- Create: `src/mnemo/storage/figures.py`
- Modify: `src/mnemo/storage/__init__.py` (export `Figure`, `FigureRepository`)
- Test: `tests/test_figures_storage.py`, `tests/test_migration.py`

**Interfaces:**
- Produces:
  - `Figure`, a pydantic model: `id: str`, `book_id: str`, `href: str`, `image_hash: str`, `width: int`, `height: int`, `media_type: str`, `label: str`, `section_path: list[str]`, `sequences: list[int]`, `kind: FigureKind = "unknown"`, `transcription: dict | None = None`, `rendered: str | None = None`, `confidence: Confidence | None = None`, `transcribed_by: str | None = None`, `prompt_version: str | None = None`, `transcribed_at: str | None = None`, `stale: bool = False`.
  - `FigureKind` and `Confidence` are Literals in `models.py`.
  - `FigureRepository(conn)` methods:
    - `add_many(figures: list[Figure], *, commit: bool = True) -> None`
    - `list_by_book(book_id: str) -> list[Figure]` (ordered by first sequence)
    - `get(figure_id: str) -> Figure | None`
    - `find_by_label(book_id: str, label: str) -> list[Figure]`
    - `save_transcription(figure_id: str, *, kind, transcription, rendered, confidence, transcribed_by, prompt_version, transcribed_at, commit: bool = True) -> None` (also clears `stale`)

- [ ] **Step 1: Write the failing tests**

```python
def test_figures_round_trip_and_cascade(conn):
    add_book(conn, "abc123")
    repo = FigureRepository(conn)
    repo.add_many([make_figure(book_id="abc123", href="g/a.png", sequences=[4, 9])])
    [f] = repo.list_by_book("abc123")
    assert f.sequences == [4, 9] and f.kind == "unknown" and not f.stale
    BookRepository(conn).delete("abc123")
    assert repo.list_by_book("abc123") == []

def test_href_is_unique_per_book(conn):
    with pytest.raises(sqlite3.IntegrityError):
        repo.add_many([make_figure(href="g/a.png"), make_figure(href="g/a.png")])

def test_save_transcription_clears_stale(conn): ...
```

In `tests/test_migration.py`, add the figures table to whatever legacy-versus-fresh comparison the file already runs. The existing parametrisation may cover it automatically; check before adding a case.

- [ ] **Step 2: Run the tests and check that they fail**

Run `pytest tests/test_figures_storage.py tests/test_migration.py -v`. Expect FAIL: no such table.

- [ ] **Step 3: Implement**
  - The table matches the spec's column list, with `sequences TEXT NOT NULL` (JSON) and `stale INTEGER NOT NULL DEFAULT 0`.
  - `book_id` references `books(id)` with `ON DELETE CASCADE`.
  - Add `UNIQUE(book_id, href)` and an index on `book_id`.
  - Write the identical `CREATE TABLE IF NOT EXISTS` in `_SCHEMA_SQL` and in migration 012, which becomes `LATEST_VERSION` 12.

- [ ] **Step 4: Run the tests and check that they pass**

Run `pytest tests/test_figures_storage.py tests/test_migration.py -v`. Expect PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/storage src/mnemo/models.py tests/test_figures_storage.py tests/test_migration.py
git commit -m "feat: figures table (migration 012) and repository"
```

### Task 4: Store figures at ingest, keep them through reindex

**Files:**
- Create: `src/mnemo/figures/cache.py`
- Modify: `src/mnemo/ingest.py` (`store_book`, `remove_book`, `Stored`)
- Modify: `src/mnemo/services/book_service.py` (`ReindexRow`, reindex report rendering, CLI and JSON output)
- Modify: `src/mnemo/services/summary_service.py` (`stale_count(book_id: str, conn) -> int`, built on `_is_stale`)
- Test: `tests/test_figures_ingest.py`

**Interfaces:**
- Consumes:
  - `FigureImage`, the FIGURE blocks and `placeholder_text` (Tasks 1–2);
  - `Figure` and `FigureRepository` (Task 3);
  - `render_text` comes later (Task 6), and this task doesn't need it: carried-over text is the saved `rendered`.
- Produces:
  - `figures_dir(db_path: Path | None) -> Path`, `image_path(book_id: str, image_hash: str, media_type: str, db_path: Path | None) -> Path`, `write_image(book_id: str, data: bytes, media_type: str, db_path: Path | None) -> str` (returns the sha256), and `remove_images(book_id: str, keep: set[str] | None, db_path: Path | None) -> None`, all in `cache.py`.
  - `Stored.figures: int`.
  - `ReindexRow.figures: int = 0` and `ReindexRow.stale_summaries: int = 0`.

The order inside `store_book` changes to:

1. Open the database. Read `FigureRepository.list_by_book` for every id in `replaces`, and merge rows by href: keep the transcribed one, or the later `transcribed_at` if both are.
2. Replace each FIGURE block whose href has a kept row with the same `image_hash` and a non-null `rendered` by `replace(block, content=rendered, content_type=NOTATION if kind == "notation" else FIGURE)`.
3. Chunk. Pair the FIGURE and NOTATION blocks one-to-one with the chunks of those types, in order.
4. Build `Figure` rows:
   - Group by href. A repeated href gets all its sequences in one row.
   - Kept rows keep their `id` and transcription.
   - A hash mismatch sets `stale=True` and keeps the old transcription.
   - New hrefs get a fresh uuid.
5. Delete the replaced books and add the book (as today), then `add_many` the figure rows in the same transaction, and commit.
6. After the commit, write cache files for the new hashes. Then call `remove_images` for every replaced id other than `book.id`, and for `book.id` with `keep` = the current hashes.

- [ ] **Step 1: Write the failing tests** in `tests/test_figures_ingest.py`. They use `create_test_epub(images=...)`, the existing intake path with `embed=False`, and a `tmp_path` database:

```python
def test_ingest_stores_one_row_per_image_and_caches_it(tmp_path): ...
    assert [f.label for f in figs] == ["Figure 3-1", "Figure 3-2"]
    assert image_path(book.id, figs[0].image_hash, "image/png", db).exists()

def test_repeated_image_is_one_row_with_two_sequences(tmp_path):  # Review Focus 3
    assert len(figs) == 1 and len(figs[0].sequences) == 2

def test_reindex_keeps_transcription_and_figure_id(tmp_path):
    # save a transcription via FigureRepository.save_transcription + update that chunk's content
    reindex(book_ids=[book.id], embed=False, db_path=db, chroma_path=chroma)
    after = FigureRepository(conn).get(fig.id)
    assert after.rendered == "Figure 3-1 [notation ...]"
    chunk = chunk_at(after.sequences[0])
    assert chunk.content == after.rendered and chunk.content_type == ContentType.NOTATION

def test_reindex_with_changed_image_marks_stale_and_emits_placeholder(tmp_path): ...
def test_reindex_drops_rows_and_files_for_removed_images(tmp_path): ...
def test_byte_twins_merge_keeping_the_transcribed_row(tmp_path): ...
def test_remove_book_deletes_cache_dir(tmp_path): ...
def test_reindex_report_counts_figures_and_stale_summaries(tmp_path):
    # save a summary covering the whole book first; reindex after adding figures to the file
    assert row.figures == 2 and row.stale_summaries == 1
```

- [ ] **Step 2: Run the tests and check that they fail**

Run `pytest tests/test_figures_ingest.py -v`. Expect FAIL.

- [ ] **Step 3: Implement** the order above, in `store_book`, and `remove_book` → `remove_images(book_id, None, db_path)`.
  - Reindex fills `figures` and `stale_summaries` on its rows.
  - The CLI reindex table gains a "Figures" column and a stale-summary note per row. `--json` includes both fields.

- [ ] **Step 4: Run the tests and check that they pass**

Run `pytest tests/test_figures_ingest.py tests/test_intake.py tests/test_cli.py -v`. Expect PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/figures/cache.py src/mnemo/ingest.py src/mnemo/services tests/test_figures_ingest.py
git commit -m "feat: store and cache figures; keep transcriptions through reindex"
```

### Task 5: Rows, cropped and enlarged

**Files:**
- Create: `src/mnemo/figures/rows.py`
- Test: `tests/test_figure_rows.py`

**Interfaces:**
- Produces:
  - `figure_rows(data: bytes) -> list[bytes]`: PNG bytes, one per system, or one per staff when grouping is unsure, or the whole image when no staff is found.
  - `fit(data: bytes) -> bytes`: the original image as PNG, scaled down to the 1568 px cap if larger.
  - Constants `SCALE = 3`, `MAX_EDGE = 1568`, `LINE_RUN = 0.45`, `LINE_RUN_RETRY = 0.20`, `DARK = 140`.

The algorithm is spec section "Rows", steps 1–6. Detect staves as in the test's tool:

```python
# rows whose longest dark run > LINE_RUN * width, merged within 3 px -> line centres ys
i = 0
while i + 4 < len(ys):
    g = ys[i:i + 5]; d = [b - a for a, b in zip(g, g[1:])]; m = sum(d) / 4
    if m > 8 and all(abs(x - m) <= 0.15 * m + 1 for x in d):
        staves.append(g); i += 5
    else:
        i += 1
```

- [ ] **Step 1: Write the failing tests.** Draw synthetic notation with `PIL.ImageDraw`: five 1 px lines 10 px apart per staff, a 1 px barline column where a system is joined, and filled ellipses for noteheads.

```python
def test_single_staff_gives_one_row(): assert len(figure_rows(png(staves=[[40]]))) == 1
def test_grand_staff_joined_by_barline_is_one_row(): ...
def test_two_systems_give_two_rows(): ...
def test_unjoined_staves_are_cropped_one_staff_each(): ...
def test_short_final_row_found_on_retry(): ...   # last staff spans 30% of width
def test_no_staff_returns_whole_image_within_cap(): ...
def test_rows_are_enlarged_but_capped():
    for r in figure_rows(png(width=700, staves=[[40]])):
        w, h = Image.open(BytesIO(r)).size
        assert max(w, h) <= 1568 and w >= 1400
def test_palette_cmyk_and_tall_scans_are_handled():  # Review Focus 5
    for data in (palette_png(), cmyk_jpeg(), png(width=1200, height=3000, staves=[[100], [900], [1700]])):
        rows = figure_rows(data)
        assert rows and all(max(Image.open(BytesIO(r)).size) <= 1568 for r in rows)
```

- [ ] **Step 2: Run the tests and check that they fail**

Run `pytest tests/test_figure_rows.py -v`. Expect FAIL: module missing.

- [ ] **Step 3: Implement** `figure_rows` and `fit` in `rows.py`.
  - Convert the image to `"L"` first.
  - Join systems when the column between two staves is dark across at least 90% of the gap.
  - Crop each system from `top - 12 × half-space` to `bottom + 9 × half-space`, clamped to the image.

- [ ] **Step 4: Run the tests and check that they pass**

Run `pytest tests/test_figure_rows.py -v`. Expect PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/figures/rows.py tests/test_figure_rows.py
git commit -m "feat: crop figures into enlarged rows of music"
```

### Task 6: Transcription schema and rendered text

**Files:**
- Create: `src/mnemo/figures/transcription.py`
- Modify: `src/mnemo/figures/text.py` (add `render_text`)
- Test: `tests/test_figure_transcription.py`

**Interfaces:**
- Produces:
  - Pydantic models `Staff` (`clef: Literal["treble", "bass", "alto", "tenor", "percussion"]`, `key_signature: str`, `time_signature: str | None = None`), `FigureEvent` (`bar: int`, `ending: int | None = None`, `symbol: str | None = None`, `melody: list[str] = []`, `chord_notes: list[str] = []`, `degrees: list[str] | None = None`, `degrees_source: Literal["printed", "derived"] | None = None`, `labels: list[str] = []`, `confidence: Confidence`, `unreadable: str | None = None`) and `Transcription` (`staves: list[Staff]`, `events: list[FigureEvent]`, at least one).
  - Every note field is validated against the note regex in Global Constraints. `degrees_source` is required when `degrees` is set.
  - `lowest_confidence(t: Transcription) -> Confidence`.
  - `render_text(label: str, kind: FigureKind, description: str, transcription: Transcription | None, confidence: Confidence) -> str`.

- [ ] **Step 1: Write the failing tests.** They pin the spec's rendering exactly:

```python
def test_render_notation_matches_spec_example():
    t = Transcription(staves=[Staff(clef="bass", key_signature="none")], events=[
        FigureEvent(bar=1, symbol="D-7", chord_notes=["F3","A3","C4","E4"], degrees=["3","5","7","9"], degrees_source="printed", confidence="high"),
        FigureEvent(bar=1, symbol="G7", chord_notes=["F3","A3","B3","E4"], degrees=["7","9","3","13"], degrees_source="printed", confidence="high"),
        FigureEvent(bar=2, symbol="CΔ", chord_notes=["E3","G3","A3","D4"], degrees=["3","5","6","9"], degrees_source="printed", confidence="high",
                    labels=["little finger: 3rd"])])
    text = render_text("Figure 7-2", "notation", "C major", t, lowest_confidence(t))
    assert text.splitlines()[0] == "Figure 7-2 [notation: bass clef, C major; confidence high]"
    assert "D-7: F3 A3 C4 E4 (3 5 7 9, printed)" in text
    assert text.splitlines()[-1] == "Labels: little finger: 3rd"

def test_low_event_says_uncertain():
    assert line.endswith("(uncertain: second chord stack unclear)")
def test_melody_follows_chord(): assert "G7: F4 B4 melody B4" in text
def test_diagram_and_photo_render_one_line():
    assert render_text("Figure 3-3", "diagram", "Cycle of fifths: C F Bb", None, "high") == "Figure 3-3 [diagram] Cycle of fifths: C F Bb"
@pytest.mark.parametrize("bad", ["H4", "C", "Cb#4", "c4", "C44"])
def test_bad_note_rejected(bad): with pytest.raises(ValidationError): FigureEvent(bar=1, chord_notes=[bad], confidence="high")
def test_lowest_confidence(): ...
```

The header's key text comes from the `description` argument, so the caller passes the key name: the skill writes "C major".

- [ ] **Step 2: Run the tests and check that they fail**

Run `pytest tests/test_figure_transcription.py -v`. Expect FAIL.

- [ ] **Step 3: Implement** the models and `render_text`.

- [ ] **Step 4: Run the tests and check that they pass**

Run the same command. Expect PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/figures tests/test_figure_transcription.py
git commit -m "feat: transcription schema and searchable figure text"
```

### Task 7: Delete vectors by id

**Files:**
- Modify: `src/mnemo/vectors/backend.py` (`VectorBackend`, `_SharedHandle`)
- Modify: `src/mnemo/vectors/store.py` (`VectorStore.delete_ids`)
- Modify: `src/mnemo/vectors/worker.py` (the proxy method and the `VectorMethod` literal or dispatch)
- Modify: `tests/fixtures/library.py` (`MemoryVectors.delete_ids`)
- Test: `tests/test_vectors.py`, `tests/test_vector_worker.py`

**Interfaces:**
- Produces: `delete_ids(self, ids: list[str]) -> None` on every backend. Ids that don't exist are ignored.

- [ ] **Step 1: Write the failing tests:** `test_delete_ids_removes_only_those` for the store, and the same through the worker proxy, following the existing worker tests' setup.
- [ ] **Step 2:** Run `pytest tests/test_vectors.py tests/test_vector_worker.py -k delete_ids -v`. Expect FAIL.
- [ ] **Step 3: Implement** with Chroma's `collection.delete(ids=ids)`, routed through the worker like `delete_by_book`.
- [ ] **Step 4:** Run the same tests and `pytest tests/test_vector_backend.py`. Expect PASS.
- [ ] **Step 5: Commit**

```bash
git add src/mnemo/vectors tests/fixtures/library.py tests/test_vectors.py tests/test_vector_worker.py
git commit -m "feat: delete vectors by chunk id"
```

### Task 8: The figure service: list, get, save

**Files:**
- Create: `src/mnemo/services/figure_service.py`
- Modify: `src/mnemo/ingest.py` (extract `vector_metadata(chunk: Chunk, book: Book) -> dict[str, Any]` from `embed_book`, used by both)
- Test: `tests/test_figure_service.py`

**Interfaces:**
- Consumes:
  - `FigureRepository` (Task 3);
  - `image_path` (Task 4);
  - `figure_rows` and `fit` (Task 5);
  - `Transcription`, `render_text` and `lowest_confidence` (Task 6);
  - `delete_ids` (Task 7);
  - `Embedder`, `vector_metadata`.
- Produces:
  - `FigureStatus = Literal["untranscribed", "transcribed", "stale"]` and `status_of(f: Figure) -> FigureStatus`.
  - `list_figures(conn, book_id: str, kind: FigureKind | None = None, status: FigureStatus | None = None, section: str | None = None) -> list[Figure]`. Matching on `section` is a case-insensitive substring of any path element.
  - `resolve(conn, book_id: str, ref: str) -> Figure`: `ref` is a figure id or a label. It raises `FigureError` with the matching ids when a label is ambiguous, and when nothing matches.
  - `figure_images(f: Figure, db_path: Path | None) -> list[bytes]`: `[fit(original), *figure_rows(original)]`. It raises `FigureError("image for <label> is missing from the cache; run mnemo reindex --book <id>")` when the cached file is gone.
  - `save_transcription(conn, book_id: str, figure_id: str, *, kind: FigureKind, description: str, transcription: dict | None, confidence: Confidence | None, transcribed_by: str, prompt_version: str, embed: bool, chroma_path: Path | None) -> str`. It returns a confirmation line and raises `FigureError` on invalid input.

`save_transcription` rules:
- `kind == "notation"` requires `transcription`. Validate it with `Transcription.model_validate`, and use `lowest_confidence` when `confidence` is None. Other kinds require `description` and `confidence`.
- Render the text, then `FigureRepository.save_transcription`.
- `UPDATE chunks SET content=?, content_type=?, token_count=?` for every sequence of the figure. The FTS trigger follows. Sequences stay unchanged.
- When `embed` is true and an endpoint is configured, call `delete_ids` on those chunk ids, embed the new text, and `add` it with `vector_metadata`. Otherwise skip, and say so in the returned line.

- [ ] **Step 1: Write the failing tests**

```python
def test_save_rewrites_chunk_in_place_and_keeps_sequences(db): ...
    assert [c.sequence for c in chunks_after] == [c.sequence for c in chunks_before]
    assert chunk.content_type == ContentType.NOTATION and "D-7: F3 A3 C4 E4" in chunk.content
def test_saved_notes_are_found_by_keyword_search(db):
    assert any(r.chunk_id == fig_chunk.id for r in ChunkRepository(conn).search_fts("F3 A3 C4 E4", ...))
def test_save_replaces_vector(db, memory_vectors, fixed_embedder): ...
def test_save_makes_covering_summary_stale(db): ...
def test_repeated_image_save_updates_both_chunks(db): ...      # Review Focus 3
def test_invalid_note_is_rejected_and_nothing_changes(db): ...
def test_notation_without_transcription_is_rejected(db): ...
def test_ambiguous_label_lists_matching_ids(db): ...
def test_missing_cache_file_gives_reindex_hint(db): ...          # Review Focus 4
def test_list_filters_by_status_and_section(db): ...
def test_figure_images_first_is_original_then_rows(db): ...
```

- [ ] **Step 2: Run the tests and check that they fail**

Run `pytest tests/test_figure_service.py -v`. Expect FAIL.

- [ ] **Step 3: Implement** `figure_service.py` and the `vector_metadata` extraction.

- [ ] **Step 4: Run the tests and check that they pass**

Run `pytest tests/test_figure_service.py tests/test_embedding_integration.py -v`. Expect PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemo/services/figure_service.py src/mnemo/ingest.py tests/test_figure_service.py
git commit -m "feat: figure service to list, fetch and save transcriptions"
```

### Task 9: MCP tools and search filters

**Files:**
- Create: `src/mnemo/mcp/tools_figures.py`
- Modify: `src/mnemo/mcp/server.py` (add `importlib.import_module("mnemo.mcp.tools_figures")` after the existing tool imports)
- Modify: `src/mnemo/mcp/tools_search.py` (add `"figure"` and `"notation"` to both `content_type` Literals and the docstrings)
- Test: `tests/test_mcp_figures.py`, `tests/test_mcp.py`

**Interfaces:**
- Consumes: `figure_service` (Task 8).
- Produces three MCP tools, using the `_impl` plus decorated-wrapper pattern of `tools_summaries.py`:
  - **`list_figures(book_id: str, kind: FigureKind | None = None, status: FigureStatus | None = None, section: str | None = None) -> str`.** A markdown table with the columns `ID | Label | Seq | Section | Kind | Status | Confidence`, then a summary line such as `"41 figures: 38 notation, 2 diagram, 1 photo; 12 transcribed, 29 untranscribed, 0 stale"`.
  - **`get_figure(book_id: str, figure: str) -> list[str | Image]`.**
    - The first element is a markdown header: ID, label, section, sequences, kind, status, and the saved `rendered` text when there is one. It also says how many row images follow.
    - Then the original image, then one `Image(data=..., format="png")` per row.
    - The header never includes surrounding prose.
    - Errors return the single string `Error: ...`.
  - **`save_figure_transcription(book_id: str, figure_id: str, kind: FigureKind, description: str, confidence: Confidence | None = None, transcription: dict | None = None, transcribed_by: str = "", prompt_version: str = "") -> str`.** It returns one line, or `Error: ...`.
- Tool docstrings follow the existing tools' voice and say when to call each tool.

- [ ] **Step 1: Write the failing tests:**

```python
async def test_figure_tools_are_registered():
    names = {t.name for t in await mcp.list_tools()}
    assert {"list_figures", "get_figure", "save_figure_transcription"} <= names
def test_get_figure_returns_header_then_images(db): parts = _get_figure_impl(...); assert isinstance(parts[0], str) and all(isinstance(p, Image) for p in parts[1:])
def test_get_figure_header_has_id_and_no_prose(db): assert fig.id in parts[0] and "Play it." not in parts[0]
def test_save_tool_reports_validation_error(db): assert _save_impl(..., transcription={"staves": [], "events": []}).startswith("Error:")
def test_search_accepts_notation_filter(library): ...
```

- [ ] **Step 2:** Run `pytest tests/test_mcp_figures.py tests/test_mcp.py -v`. Expect FAIL.
- [ ] **Step 3: Implement** the tools, the search Literals and the registration.
- [ ] **Step 4:** Run the same tests and `pytest tests/test_search.py`. Expect PASS.
- [ ] **Step 5: Commit**

```bash
git add src/mnemo/mcp tests/test_mcp_figures.py tests/test_mcp.py
git commit -m "feat: MCP tools for listing, viewing and saving figures"
```

### Task 10: The skill, docs and version

**Files:**
- Create: `plugin/skills/transcribe-figures/SKILL.md`
- Modify: `tests/test_plugin_skills.py` (add `"transcribe-figures"` to `SKILLS`)
- Modify: `README.md` (a Figures section; the every-EPUB note from the spec's Scope section)
- Modify: `pyproject.toml`, `plugin/.claude-plugin/plugin.json` and `CLAUDE.md` ("Current version: 5.7.0"); run `uv lock`

**Interfaces:**
- Consumes the three tool names from Task 9. `test_skills_reference_only_real_tools` checks that they exist.

- [ ] **Step 1:** Add the skill to `SKILLS`. Run `pytest tests/test_plugin_skills.py -v`. Expect FAIL: file missing.
- [ ] **Step 2: Write the SKILL.md.** Use the frontmatter `name` and a `description` with the spec's triggers.
  - The workflow is the spec's four steps, with the scope confirmed before starting.
  - The reading rules, verbatim from the spec:
    - Report what is printed, never what the symbol suggests.
    - Two noteheads side by side are a second.
    - An accidental lasts to the end of the bar.
    - Apply the key signature.
    - Read each note against the staff it belongs to.
    - Mark what can't be placed as unreadable, and grade confidence honestly.
  - The schema, with one example.
  - "Pass `prompt_version: transcribe-figures/1`, and `transcribed_by`: your model name."
  - Save after every figure. For dense figures, read the rows, not the original.
- [ ] **Step 3: Write the README section.**
  - What figures are, and the three tools and the skill.
  - Every EPUB gains figure chunks at its next ingest or reindex, and saved outlines on illustrated books go stale and are listed in the reindex report.
  - The image cache location and size.
- [ ] **Step 4: Bump to 5.7.0** in the three files, then run `uv lock`.
- [ ] **Step 5:** Run all the gates. Expect clean, with `tests/test_plugin_skills.py` passing, the version check included.
- [ ] **Step 6: Commit**

```bash
git add plugin README.md pyproject.toml uv.lock CLAUDE.md tests/test_plugin_skills.py
git commit -m "feat: transcribe-figures skill, docs, and 5.7.0"
```

### Task 11: Acceptance run (manual, before merge)

Not code, and not in CI. The operator runs it with the real book. The answer key and scoring script stay outside the repo (spec, Testing).

- [ ] **Step 1:** `mnemo reindex --book 97139d`. The report shows about 564 figures for the book and no stale summaries, because the book has none.
- [ ] **Step 2:** In a Claude Code session with the plugin, ask it to "transcribe the figures in chapters 3 and 7 of The Jazz Piano Book". Confirm that the skill asks about scope and saves 26 notation figures, plus the photo as `photo`.
- [ ] **Step 3:** Port the test's scoring script to the transcription schema, as the spec requires, and score against the answer key.
  - The bar: every simple figure correct, and at least 23 of the 24 dense-figure checks.
  - A misgrouped figure (from `figure_rows`) counts as a miss.
- [ ] **Step 4:** `search_books` with `content_type="notation"` for "rootless minor 9 voicing" returns Figure 7-2 or 7-3 in the top 5.
- [ ] **Step 5:** Put the scores in the PR description.
