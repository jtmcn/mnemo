# PDF Math Symbols, Equations and Inferred Sections Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** an equation-heavy PDF indexes with readable Unicode symbols, whole displayed equations, no typesetter slugs, and a readable chapter > section path.

**Architecture:** Four independent changes to the pdfminer pipeline in `src/mnemo/pdf/`, each in its own module wired into `PdfParser`:
- a glyph-name hook recovers Mathematical Pi symbols;
- the furniture rule learns monospace slugs;
- machine-made bookmarks take their printed chapter title, and childless chapters gain sections from numbered headings;
- runs of short math boxes are regrouped into one MATH block.

**Tech Stack:** Python 3.13, pdfminer.six (`PDFPageAggregator.handle_undefined_char`, `PDFResourceManager.get_font`), pytest, reportlab plus hand-written raw PDFs for fixtures.

**Spec:** `docs/superpowers/specs/2026-12-11-pdf-math-and-sections-design.md`. Read it before any task; its appendix is the glyph table.

## Global Constraints

- No new runtime dependency; fontTools is only for the throwaway table-building script, and is already done.
- No schema change and no migration.
- PDFs whose outline already has section bookmarks must parse exactly as today. Every existing `tests/test_pdf_parser.py` test stays green, unchanged.
- An unknown glyph in a Mathematical Pi font becomes `""`; in any other font it stays pdfminer's `(cid:N)`.
- Never name or credit any specific book in code, tests, comments or commit messages. Fixtures use invented names (`X123-Ch01`).
- Code comments: 1–2 lines, only the non-obvious why.
- Commit identity is the repo-local `jtmcn` one already configured. No co-author or "Generated with" trailers.
- Gates before every commit: `ruff format --check src/ tests/`, `ruff check src/ tests/`, `mypy src/`, `pytest -m "not integration"`.

## Review Focus

1. **A paragraph with an inline symbol** (`the density ρ of air …` across four full lines) must stay TEXT. Only short boxes form a display region. Test: Task 5, `test_inline_symbol_stays_in_its_sentence`.
2. **Two-column pages:** an equation in the left column sits beside right-column body text at the same height. Row clustering must not pull the right column into the MATH block. Test: Task 5, `test_body_text_beside_an_equation_stays_text`.
3. **A Pi font without `/Differences`** (built-in encoding, or a bare `/Encoding` name) must drop its glyphs, not crash. Test: Task 1, `test_pi_font_without_differences_drops_glyphs`.
4. **A cross-reference to another chapter set large**, such as `3.1 …` at heading size inside chapter 2, is not a section. Two-digit section numbers (`2.10`) are. Test: Task 4, `test_heading_numbered_for_another_chapter_is_not_a_section` and `test_two_digit_section_number_is_a_section`.
5. **A single machine-made bookmark** has no shared prefix to strip. It must not be emptied. Test: Task 3, `test_lone_machine_made_bookmark_keeps_its_name`.

---

## File Structure

- Create `src/mnemo/pdf/glyphs.py`: the Mathematical Pi table, `/Differences` parsing, a resource manager that records glyph names per font, and the aggregator whose `handle_undefined_char` uses them.
- Create `src/mnemo/pdf/headings.py`: machine-made bookmark detection and cleaning, chapter-number extraction, and numbered-heading matching. Pure functions on strings and sizes.
- Create `src/mnemo/pdf/equations.py`: math-glyph test, display-region detection, row clustering, fraction rendering. Works on `LTTextBox` lists.
- Modify `src/mnemo/pdf/parser.py`: use the new aggregator, the monospace furniture rule, outline renaming, and heading-split and equation-grouping in `_emit`.
- Modify `tests/fixtures/pdf_factory.py`: new fixture builders, listed per task.
- Modify `tests/test_pdf_parser.py`: new test classes per task.
- Modify `README.md`, `pyproject.toml`, `plugin/.claude-plugin/plugin.json` (Task 6).

---

### Task 1: Recover Mathematical Pi glyphs

**Files:**
- Create: `src/mnemo/pdf/glyphs.py`
- Modify: `src/mnemo/pdf/parser.py` (`_extract_content` and `_entry_headings` build the device)
- Modify: `tests/fixtures/pdf_factory.py`
- Test: `tests/test_pdf_parser.py` (new `class TestPdfMathGlyphs`)

**Interfaces:**
- Produces:
  - `MATH_PI_GLYPHS: dict[str, str]`: the spec appendix, every row, keyed by glyph name.
  - `glyph_names(spec: Mapping[str, Any]) -> dict[int, str]`: code → name from a font dict's `/Encoding /Differences`; `{}` when absent.
  - `class GlyphNameResourceManager(PDFResourceManager)`: overrides `get_font(objid, spec)` to record `glyph_names(spec)` and the `/BaseFont` against the returned font object; `names_for(font) -> tuple[str, dict[int, str]]` gives (base font name, names).
  - `class GlyphAwareAggregator(PDFPageAggregator)`: `__init__(rsrcmgr: GlyphNameResourceManager, laparams: LAParams)`; overrides `handle_undefined_char(font, cid) -> str`.
  - `is_math_pi(base_font: str) -> bool`: true when `"MathematicalPi"` is in the name.
- Fixture produces: `Run(x: float, y: float, text: str, font: str = "F1", size: float = 10)` and `create_runs_pdf(output_path: Path, pages: list[list[Run]], outline: list[tuple[str, int, float]] = []) -> Path`, written with `_write_raw_pdf`. Each outline tuple is (title, page index, top y). Fonts:
  - `F1`: Times-Roman.
  - `F2`: `/BaseFont /ABCDEF+MathematicalPi-One`, Type1, `/FirstChar 1 /LastChar 7 /Widths [600 …]`, `/Encoding << /Differences [1 /H11005 /H11001 /H9258 /H11128 /H99999 /H11002 /H9271] >>`. No FontFile, no ToUnicode.
  - `F3`: `/BaseFont /GHIJKL+OtherPi`, the same shape, `/Differences [1 /Q123]`.
  - `F4`: `/BaseFont /MNOPQR+MathematicalPi-Three`, with no `/Encoding`.
  - `F5`: Symbol.

  `Run.text` is written as a hex string of its latin-1 bytes, so `"\x01"` is code 1.

- [ ] **Step 1: Write the failing tests**

```python
class TestPdfMathGlyphs:
    def test_pi_glyphs_become_unicode(self, parser, tmp_path):
        runs = [Run(72, 700, "x "), Run(84, 700, "\x01\x03\x04\x02\x06\x07", font="F2")]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))
        assert "=θ∂+−υ" in "".join(b.content for b in blocks).replace(" ", "")

    def test_unknown_pi_glyph_is_dropped(self, parser, tmp_path):
        runs = [Run(72, 700, "a"), Run(80, 700, "\x05", font="F2"), Run(88, 700, "b")]
        text = _all_text(parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))[1])
        assert "(cid:" not in text

    def test_other_font_keeps_cid_placeholder(self, parser, tmp_path):
        runs = [Run(72, 700, "\x01", font="F3")]
        text = _all_text(parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))[1])
        assert "(cid:1)" in text

    def test_pi_font_without_differences_drops_glyphs(self, parser, tmp_path):
        runs = [Run(72, 700, "\x01\x02", font="F4")]
        text = _all_text(parser.parse(create_runs_pdf(tmp_path / "m.pdf", [runs + _BODY]))[1])
        assert "(cid:" not in text

    def test_table_covers_the_spec_appendix(self):
        assert len(MATH_PI_GLYPHS) == 86
        assert MATH_PI_GLYPHS["H11005"] == "="
        assert MATH_PI_GLYPHS["H9271"] == "υ"
        assert MATH_PI_GLYPHS["H11088"] == "⩽"
```

`_BODY` is a module-level list of `Run`s: five lines of 200+ characters of plain prose (`F1`), so `parse_book` content checks pass. `_all_text(blocks)` joins `b.content`.

- [ ] **Step 2: Run them to verify they fail**

Run: `pytest tests/test_pdf_parser.py::TestPdfMathGlyphs -v`
Expected: FAIL. First an ImportError for `create_runs_pdf` and `MATH_PI_GLYPHS`; once those exist, assertion failures showing `(cid:1)`.

- [ ] **Step 3: Add the fixture builder `Run` / `create_runs_pdf` in `tests/fixtures/pdf_factory.py`**

- [ ] **Step 4: Implement `src/mnemo/pdf/glyphs.py` and use `GlyphAwareAggregator` / `GlyphNameResourceManager` wherever `parser.py` builds `PDFResourceManager` / `PDFPageAggregator`**

`handle_undefined_char` works in three steps:
- look up the base font and names for `font`;
- if the base font is not Mathematical Pi, return `super().handle_undefined_char(font, cid)`;
- otherwise return `MATH_PI_GLYPHS.get(name, "")`. When it returns `""`, log the name at debug level.

The appendix's two "bold" entries map to the same character as their light twins: `H11546` → `−`, `H11554` → `⋅`, `H33360` → `≈`, `H5133` → `ℓ`. The count of 86 is the number of unique names in the spec appendix. The 88 rendered glyphs include `H9004` and `H9258` twice, once from Pi-One and once from Pi-Four. If your count differs, recount the appendix rather than editing the test.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `pytest tests/test_pdf_parser.py -v`
Expected: all PASS, including every pre-existing test.

- [ ] **Step 6: Commit**

```bash
git add src/mnemo/pdf/glyphs.py src/mnemo/pdf/parser.py tests/fixtures/pdf_factory.py tests/test_pdf_parser.py
git commit -m "feat: recover Mathematical Pi symbols in PDFs from their glyph names"
```

---

### Task 2: Drop monospace page slugs

**Files:**
- Modify: `src/mnemo/pdf/parser.py` (`_furniture_key`, `_margin_keys`, the furniture check in `_emit`)
- Modify: `tests/fixtures/pdf_factory.py` (`create_test_pdf` gains `header_font: str = "Times-Roman"`; `Footnote` keeps its `font`)
- Test: `tests/test_pdf_parser.py` (`class TestPdfPageFurniture`)

**Interfaces:**
- Produces: `_margin_keys(layout) -> dict[str, str]`, mapping key → raw text. The furniture test becomes "key in a nearby page's keys, and, for a monospace box, that page's raw text differs from this one's".

- [ ] **Step 1: Write the failing tests**

```python
    def test_monospace_slug_with_changing_page_number_is_dropped(self, parser, tmp_path):
        items = [Para(["Body one."]), PageBreak(), Para(["Body two."]), PageBreak(), Para(["Body three."])]
        path = create_test_pdf(
            tmp_path / "book.pdf", items=items,
            header="X123-Ch01.qxd  3/14/07  2:15 PM  Page {page}", header_font="Courier",
        )
        _, blocks = parser.parse(path)
        assert ".qxd" not in "\n".join(b.content for b in blocks)

    def test_repeated_monospace_line_with_unchanging_number_is_kept(self, parser, tmp_path):
        items: list[Item] = [Para(["Body one."]), Footnote("return 0;", font="Courier")]
        items += [PageBreak(), Para(["Body two."]), Footnote("return 0;", font="Courier")]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "book.pdf", items=items))
        assert sum(b.content == "return 0;" for b in blocks if b.content_type == ContentType.CODE) == 2
```

The existing `test_repeated_code_in_margin_is_kept` (`}`) is the other half of the anti-goal and must stay green.

- [ ] **Step 2: Run them to verify the slug test fails**

Run: `pytest tests/test_pdf_parser.py::TestPdfPageFurniture -v`
Expected: `test_monospace_slug_with_changing_page_number_is_dropped` FAILS (`.qxd` present). The others pass.

- [ ] **Step 3: Implement the rule**

`_furniture_key` keys a monospace box only when it is a single `LTTextLine` containing a digit. Otherwise it returns `None`, as today. Non-monospace keys are unchanged.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_pdf_parser.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git commit -am "fix: drop monospace page slugs whose page number changes"
```

---

### Task 3: Chapter titles for machine-made bookmarks

**Files:**
- Create: `src/mnemo/pdf/headings.py`
- Modify: `src/mnemo/pdf/parser.py`: rename top-level outline titles after `_resolve_outline`, before `_entry_headings` runs.
- Modify: `tests/fixtures/pdf_factory.py`: new item `ChapterOpening(number: str | None, title: str, bookmark: str, title_size: float = 32, number_size: float = 48)`. It draws the title at x=72 and the number at x=500 on the same band, and bookmarks the page with `bookmark` as the outline text.
- Test: `tests/test_pdf_parser.py` (new `class TestPdfMachineMadeBookmarks`)

**Interfaces:**
- Produces, in `headings.py`:
  - `is_machine_made(title: str) -> bool`: no whitespace, fullmatches `[\w.-]+`, and contains a digit or `_`.
  - `shared_prefix(titles: list[str]) -> str`: the longest common prefix ending in `-` or `_`, computed only over two or more machine-made titles; `""` otherwise.
  - `bookmark_chapter(title: str) -> str | None`: the number from a trailing `(?:^|[-_])Ch(?:apter)?0*(\d+)` (case-insensitive, after dropping any extension). It works with or without a shared prefix, so a lone `X123-Ch02` is still chapter 2.
  - `clean_bookmark(title: str, prefix: str) -> str`: if `bookmark_chapter` finds a number, returns `f"Chapter {n}"`. Otherwise it strips the prefix and any extension (`Prelims`, `Index`), leaving the title as it is when `prefix` is `""`.
  - `display_title(bookmark: str, prefix: str, printed_number: str | None, printed_title: str | None) -> str`: when `bookmark_chapter` finds a number and a title was printed, returns `f"{n}. {printed_title}"`, where `n` is `printed_number` or the bookmark's number. Otherwise it returns `clean_bookmark(...)`.
  - `chapter_number(title: str, printed_number: str | None) -> str | None`: the printed bare number; else a leading `(?:chapter\s+)?(\d+)\b` in the title; else `None`.
- Produces, in `parser.py`: `_printed_titles(interpreter, device, pages, outline, entries: set[int]) -> dict[int, tuple[str | None, str | None]]` gives (number, title) for each listed top-level entry. It reads the first `_HEADING_BOXES` non-margin boxes: the title is the largest-size box whose text is not a bare integer, and the number is a box that is a bare integer. Task 4 consumes the numbers.

- [ ] **Step 1: Write the failing tests**

```python
class TestPdfMachineMadeBookmarks:
    def test_machine_made_bookmark_takes_the_printed_chapter_title(self, parser, tmp_path):
        items = [ChapterOpening("1", "Clouds and Rain", "X123-Ch01"), Para(["Body one."]), PageBreak(),
                 ChapterOpening("2", "Snow and Ice", "X123-Ch02"), Para(["Body two."])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Body one").section_path == ["1. Clouds and Rain"]
        assert _block_containing(blocks, "Body two").section_path == ["2. Snow and Ice"]

    def test_front_matter_bookmark_is_cleaned_not_renamed(self, parser, tmp_path):
        items = [ChapterOpening(None, "Big Book Title", "X123-Prelims", title_size=42),
                 Para(["Front text."]), PageBreak(),
                 ChapterOpening("1", "Basics", "X123-Ch01"), Para(["Body one."])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Front text").section_path == ["Prelims"]

    def test_chapter_bookmark_without_a_heading_becomes_chapter_n(self, parser, tmp_path):
        # Two bookmarks so a shared prefix exists; the second page has body text only.
        ...  # X123-Ch01 with an opening, then a bare bookmark X123-Ch03 over Para(["Body three."])
        assert _block_containing(blocks, "Body three").section_path == ["Chapter 3"]

    def test_lone_machine_made_bookmark_keeps_its_name(self, parser, tmp_path):
        items = [ChapterOpening(None, "Whatever", "X123-Index"), Para(["Index text."])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Index text").section_path == ["X123-Index"]
```

The bare bookmark in the third test needs a way to bookmark without drawing a heading: either `ChapterOpening(None, "", "X123-Ch03")` drawing nothing, or a `Heading` with empty text. Pick one and use it.

Also add unit tests for the pure functions in `headings.py`:
- `is_machine_made("X123-Ch01")` is True; `is_machine_made("Chapter 1: Basics")` is False.
- `clean_bookmark("X123-Ch06.qxd", "X123-")` is `"Chapter 6"`; `clean_bookmark("X123-Prelims", "X123-")` is `"Prelims"`.
- `bookmark_chapter("X123-Ch02")` is `"2"`; `bookmark_chapter("X123-Index")` is `None`.
- `chapter_number("Chapter 3: Storage", None)` is `"3"`; `chapter_number("Basics", None)` is `None`.

- [ ] **Step 2: Run them to verify they fail**

Run: `pytest tests/test_pdf_parser.py::TestPdfMachineMadeBookmarks -v`
Expected: FAIL. The ImportError for `ChapterOpening` comes first; after that, paths read `['X123-Ch01']`.

- [ ] **Step 3: Add `ChapterOpening` to the fixture and implement `headings.py` plus the renaming pass**

Rename only top-level entries that are machine-made. Keep each entry's position, and rewrite path element 0 for its descendants too. Existing outlines contain no machine-made titles, so they skip the pass entirely.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_pdf_parser.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git commit -am "feat: name machine-made PDF bookmarks from the printed chapter heading"
```

---

### Task 4: Sections from numbered headings

**Files:**
- Modify: `src/mnemo/pdf/headings.py`, `src/mnemo/pdf/parser.py` (`_emit`)
- Modify: `tests/fixtures/pdf_factory.py`. New item `Lines(lines: list[tuple[str, float]], leading: float = 14)`: one line per tuple of (text, size), drawn at x=72 with fixed leading so pdfminer keeps them in one box. `Footnote` gains `size: float = 8`.
- Test: `tests/test_pdf_parser.py` (new `class TestPdfInferredSections`)

**Interfaces:**
- Consumes: Task 3's `chapter_number`, `bookmark_chapter` and `_printed_titles`. Call `_printed_titles` with every childless top-level entry, not only machine-made ones, so a well-named chapter's printed number counts too. An entry's number is `chapter_number(title, printed_number)`, falling back to `bookmark_chapter(original bookmark)`.
- Produces, in `headings.py`: `numbered_heading(text: str, chapter: str) -> int | None`. It returns the level (2 for `c.n`, 3 for `c.n.n`) when the text starts with that chapter's number followed by a capitalised word. `2.10` counts as one number.
- Produces, in `parser.py`:
  - `_body_size(layout: LTPage) -> float`: the modal character size on the page, rounded to 0.5pt.
  - `_heading_segments(box, chapter, body_size) -> list[tuple[list[str] | None, str]]`: splits a box's lines into (heading titles or `None`, text) runs. A heading line is set at least `1.15 × body_size`, and `numbered_heading` matches it. A following line at the same size (±0.5) that doesn't itself match joins the title, with a space.
- An entry is eligible when it is top-level, has no child entries, and has `styled[i]` False, and `chapter_number` is not `None`. Margin-band boxes are never split.
- State: the inferred `[level2, level3]` resets on entering a new outline entry. The path is `[chapter] + inferred`.

- [ ] **Step 1: Write the failing tests**

```python
class TestPdfInferredSections:
    def _chapter(self, *body: Item) -> list[Item]:
        return [ChapterOpening("2", "Clouds and Rain", "X123-Ch02"), *body]

    def test_numbered_heading_sharing_a_box_starts_a_section(self, parser, tmp_path):
        items = self._chapter(Para(["Chapter intro text."]),
            Lines([("2.1 Counting Raindrops on a Window", 16), ("Pane", 16),
                   ("This part explains how the tally is kept.", 11)]))
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Chapter intro").section_path == ["2. Clouds and Rain"]
        assert _block_containing(blocks, "tally is kept").section_path == [
            "2. Clouds and Rain", "2.1 Counting Raindrops on a Window Pane"]

    def test_level_three_heading_nests_under_level_two(self, parser, tmp_path):
        ...  # 2.1 Alpha (16pt) + body, then 2.1.1 Beta (13pt) + body
        assert _block_containing(blocks, "beta body").section_path == [
            "2. Clouds and Rain", "2.1 Alpha", "2.1.1 Beta"]

    def test_two_digit_section_number_is_a_section(self, parser, tmp_path):
        ...  # Lines([("2.10 Summary", 16), ("Summary body.", 11)])
        assert _block_containing(blocks, "Summary body").section_path[-1] == "2.10 Summary"

    def test_body_size_numbered_line_is_not_a_section(self, parser, tmp_path):
        ...  # Para(["2.2 Items in a list stay text."]) at 11pt
        assert _block_containing(blocks, "Items in a list").section_path == ["2. Clouds and Rain"]

    def test_heading_numbered_for_another_chapter_is_not_a_section(self, parser, tmp_path):
        ...  # Lines([("3.1 Elsewhere Entirely", 16), ("Cross body.", 11)]) inside chapter 2
        assert _block_containing(blocks, "Cross body").section_path == ["2. Clouds and Rain"]

    def test_large_numbered_text_in_the_margin_is_not_a_section(self, parser, tmp_path):
        ...  # Footnote("2.3 Margin Words 7", size=16) on one page
        assert all(len(b.section_path) == 1 for b in blocks)

    def test_outline_with_section_bookmarks_takes_no_inferred_sections(self, parser, tmp_path):
        items = [Heading("Chapter 2: Storage"), Para(["Intro."]), Heading("2.1 Logs", level=2),
                 Para(["Log body."]), Heading("2.2 Extra", size=16, bookmark=False), Para(["Extra body."])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Extra body").section_path == ["Chapter 2: Storage", "2.1 Logs"]

    def test_chapter_without_known_number_gets_no_inferred_sections(self, parser, tmp_path):
        items = [Heading("Basics", size=24), Para(["Intro."]),
                 Lines([("1.1 Foo Bar", 16), ("Foo body.", 11)])]
        _, blocks = parser.parse(create_test_pdf(tmp_path / "b.pdf", items=items))
        assert _block_containing(blocks, "Foo body").section_path == ["Basics"]
```

Bodies marked `...` follow the first test's shape. Their assertion lines are the ones given.

- [ ] **Step 2: Run them to verify they fail**

Run: `pytest tests/test_pdf_parser.py::TestPdfInferredSections -v`
Expected: the first four positive tests FAIL (paths stop at the chapter). The negative tests may already pass.

- [ ] **Step 3: Implement `numbered_heading`, `_body_size` and `_heading_segments`, and wire them into `_emit`**

In `_emit`, for an eligible entry, a non-margin, non-monospace box goes through `_heading_segments`:
- each segment's text is appended to `text_run` under the path current at that point;
- a heading segment flushes the run, then updates the inferred state.

Leave the rest of `_emit` alone.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_pdf_parser.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git commit -am "feat: infer PDF sections from numbered headings under childless chapters"
```

---

### Task 5: Group displayed equations into MATH blocks

**Files:**
- Create: `src/mnemo/pdf/equations.py`
- Modify: `src/mnemo/pdf/parser.py` (`_emit`)
- Test: `tests/test_pdf_parser.py` (new `class TestPdfEquations`), using Task 1's `create_runs_pdf`

**Interfaces:**
- Consumes: Task 1's `is_math_pi`. Recovered characters arrive as ordinary `LTChar`s whose `fontname` contains `MathematicalPi`.
- Produces, in `equations.py`:
  - `is_math_char(char: LTChar) -> bool`: false for monospace fonts. Otherwise true when the font is Mathematical Pi and the text is non-empty, or when the character is in Unicode category `Sm` and outside ASCII, or when it is in the Greek blocks `U+0370`–`U+03FF`.
  - `is_display_box(box: LTTextBox) -> bool`: at most 3 lines, no line over 40 characters, and either at least one math char, a stacked fraction, or an equation number `\(\d+(\.\d+)*\)`.
  - `is_fraction(box: LTTextBox) -> bool`: exactly two lines, each 6 characters or fewer, with overlapping x-ranges.
  - `render_region(boxes: list[LTTextBox]) -> str`: clusters boxes into rows by vertical overlap, orders each row by `x0`, and renders fractions as `num/den`. Pieces join with a space and rows with `\n`.
- Region rule in `_emit`:
  - A run of consecutive display boxes in the same section is buffered.
  - The run ends at the first box that is not a display box.
  - A run containing at least one math char or fraction is flushed as one `ContentBlock(content_type=ContentType.MATH)`.
  - A run without one (lone equation numbers, short labels) is emitted as text, as today.
  - Only boxes whose x-range overlaps the run's x-span by at least half join the run, so a body column beside it stays out (Review Focus 2).

- [ ] **Step 1: Write the failing tests**

```python
class TestPdfEquations:
    def test_display_equation_becomes_one_math_block(self, parser, tmp_path):
        eq = [Run(160, 690, "d"), Run(160, 676, "dt"), Run(175, 683, "\x01", font="F2"),
              Run(190, 690, "\x04", font="F2"),
              Run(190, 676, "\x04", font="F2"), Run(196, 676, "t"),
              Run(205, 683, "\x02", font="F2"), Run(218, 683, "u"),
              Run(320, 683, "(1.3)")]
        _, blocks = parser.parse(create_runs_pdf(tmp_path / "e.pdf", [_PARA_ABOVE + eq + _PARA_BELOW]))
        math = [b for b in blocks if b.content_type == ContentType.MATH]
        assert [b.content for b in math] == ["d/dt = ∂/∂t + u (1.3)"]

    def test_equation_in_symbol_font_groups_without_the_pi_table(self, parser, tmp_path):
        ...  # same shape using F5 Symbol code 0xB6 (∂) and plain "=" in F1
        assert any(b.content_type == ContentType.MATH and "∂" in b.content for b in blocks)

    def test_inline_symbol_stays_in_its_sentence(self, parser, tmp_path):
        ...  # four full-width F1 lines, one containing a F2 "\x03" (θ) mid-sentence
        assert not any(b.content_type == ContentType.MATH for b in blocks)

    def test_short_rows_with_ascii_equals_are_not_math(self, parser, tmp_path):
        ...  # three short F1 rows: "a = 1", "b = 2", "c = 3"
        assert not any(b.content_type == ContentType.MATH for b in blocks)

    def test_body_text_beside_an_equation_stays_text(self, parser, tmp_path):
        ...  # the first test's eq at x 160–330, plus a right-column F1 paragraph at x 357+, y 640–720
        assert "right column" in _block_containing(blocks, "right column").content
        assert _block_containing(blocks, "right column").content_type == ContentType.TEXT
```

`_PARA_ABOVE` and `_PARA_BELOW` are four full-width `F1` lines each, above y=710 and below y=660. Latin letters always go in `F1` runs: `F2` has only codes 1–7, so a letter set in it would be dropped as an unknown Pi glyph.

If pdfminer merges the fixture fragments differently from the real book (where each fragment was its own box), adjust the run positions, not the expected string.

- [ ] **Step 2: Run them to verify they fail**

Run: `pytest tests/test_pdf_parser.py::TestPdfEquations -v`
Expected: the first two FAIL (no MATH blocks). The negative tests pass.

- [ ] **Step 3: Implement `equations.py` and the region buffering in `_emit`**

A math run flushes any pending `text_run` first, like `code_run` does today. Equation grouping runs before heading segmentation (Task 4): a display box is never a heading.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/test_pdf_parser.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git commit -am "feat: keep displayed PDF equations whole as math blocks"
```

---

### Task 6: Acceptance, library regression and release

**Files:**
- Modify: `README.md` (PDF bullet at lines 46–49; the PDF sections notes near lines 145–152)
- Modify: `pyproject.toml`, `plugin/.claude-plugin/plugin.json` (5.5.0 → 5.6.0)
- Modify: `CLAUDE.md` ("Current version: 5.6.0")

**Interfaces:**
- Consumes: everything above.
- The operator supplies `ACCEPT_PDF`, the motivating PDF's path. Never write that path or the book's name into the repo or a commit.

- [ ] **Step 1: Baseline the library PDFs on `main`**

```bash
git worktree add /private/tmp/mnemo-main main
sqlite3 ~/.mnemo/mnemo.db "select file_path from books where file_path like '%.pdf'" > $SCRATCH/library-pdfs.txt
```

Write `$SCRATCH/dump.py`, outside the repo. For each path given, it calls `parse_book` and `Chunker(None).chunk`, then writes JSON with the ordered unique section paths, each chunk's `(section_path, content_type, content)`, and counts of `(cid:`, `.qxd` and MATH blocks. Run it with `uv run --project /private/tmp/mnemo-main python $SCRATCH/dump.py …` for the baseline, and with plain `uv run python $SCRATCH/dump.py …` from the branch checkout for after. Don't use `python -I`: it ignores `PYTHONPATH`, so a `PYTHONPATH` baseline silently imports the branch's code.
Expected: three JSON files per side.

- [ ] **Step 2: Compare**

Section lists must be identical for all three library PDFs. List every chunk whose text differs, and every MATH block, and read them by hand. A table or code fragment turned into math is a bug: fix it in Task 5's rule with a new failing test first.

- [ ] **Step 3: Acceptance on `ACCEPT_PDF`**

Run the dump on `ACCEPT_PDF`.
Expected:
- `(cid:` = 0 and `.qxd` = 0;
- 60 or more sections, up from 15, with chapter names like `2. Clouds and Rain`;
- the MATH block count reported;
- the page-5 equation present as `d/dt = ∂/∂t + u ∂/∂x + υ ∂/∂y + w ∂/∂z (1.3)`, or with differences explained.

Report the numbers to the operator.

- [ ] **Step 4: Update the README, version and CLAUDE.md**

The README's PDF bullet becomes: Mathematical Pi symbols are recovered, displayed equations are kept whole as math, and tables inside a PDF are indexed as plain text. Add a sentence to the PDF section notes: machine-made bookmarks take the printed chapter title, and chapters without section bookmarks gain sections from numbered headings.

- [ ] **Step 5: Run all gates**

Run: `ruff format --check src/ tests/ && ruff check src/ tests/ && mypy src/ && pytest -m "not integration"`
Expected: all clean, all pass, including `test_plugin_version_matches_pyproject`.

- [ ] **Step 6: Commit and clean up**

```bash
git commit -am "chore: bump version to 5.6.0 and document PDF math and inferred sections"
git worktree remove /private/tmp/mnemo-main
```

After merge (operator): `mnemo reindex --book <id>` for each library PDF, then `mnemo add` for `ACCEPT_PDF` and set its title and authors with `update_book_metadata`.
