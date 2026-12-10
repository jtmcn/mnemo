# PDF Ligature Spaces Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** PDF text with typographic ligatures is indexed as plain words ("five", "flying", "efficient") instead of "ﬁ ve", "ﬂ ying", "efﬁ cient", so keyword search finds it.

**Architecture:** `PdfParser` takes text from pdfminer's `box.get_text()` (`src/mnemo/pdf/parser.py:256,274,314`). It gets two fixes: a `_box_text(box)` helper that rebuilds a box's text from its `LTChar`s and drops the stray space glyph a ligature leaves behind, and a shared `expand_ligatures` helper in `mnemo.parsing.text` that turns U+FB00–FB06 into their letters. A spurious space and a real word space look the same as text. Only their position tells them apart (see Findings).

**Tech Stack:** Python 3.11–3.13, pdfminer.six, pytest, hand-written raw PDF fixtures (`tests/fixtures/pdf_factory.py`).

**Spec:** the Findings section below; there is no separate spec.

## Findings

Measured 2026-12-09 against the live library (`~/.mnemo/mnemo.db`) and `Geometry.Music.pdf` (A Geometry of Music, `9a34cb`, the library's only PDF):

- 344 of its 383 chunks contain a ligature character, including 1,936 occurrences of `ﬁ`. 344 chunks have a ligature followed by a space and a lowercase letter; 1 chunk has a ligature with no space after it.
- The space is a real `LTChar(" ")`, 1.84–2.3pt wide, which the PDF draws overlapping the next glyph. Across pages 20–59, all 192 spaces after a ligature sat at most **0.28pt** between the ligature's `x1` and the next glyph's `x0`. A genuine word space leaves roughly one space width (~2.3pt at 10pt).
- No word-final ligature with a real space following it occurs in that sample. Words like "sci-fi", "lo-fi", "riff" and "off" still exist in general, so the fix must keep a space that has a real gap.
- `src/` has no ligature or NFKC normalization today. Section titles come from the PDF outline and are already clean, which is why "five features" matched only through section paths.
- `mnemo reindex` (`book_service.reindex`) re-parses every book from its source file and carries edited metadata over (`carry_over`), so it repairs stored books once the parser is fixed. `mnemo reindex --book 9a34cb` (PR #55) reindexes just this book.

Prototype, confirmed against the current parser: a Times-Roman font with `/Differences [1 /fi /fl /ffi]` and the content `[(the \001 ) 250 (ve features, ... sci-\001 film)] TJ` parses today as `the ﬁ ve features, ... sci-ﬁ film`. The `250` kern pulls the next glyph back over the space (Times' space is 250/1000 em).

## Global Constraints

- No new runtime dependencies. `mypy src/` stays clean.
- No new `# type: ignore`, `# noqa`, or test skips.
- Code comments: 1–2 lines, why-only.
- Do not use full `unicodedata.normalize("NFKC")`. It also rewrites superscripts, fractions (½) and full-width forms that music and math books rely on. Expand only U+FB00–FB06.
- Branch `joel/pdf-ligature-spaces`. Commits carry no co-author line.
- Gates before every commit: `ruff format --check src/ tests/`, `ruff check src/ tests/`, `mypy src/`, `uv run --extra dev pytest -m "not integration"`.

## Review Focus

1. **Word-final ligature before a real space** ("sci-ﬁ film"): the space stays. Pinned in Task 1 (`test_real_space_after_ligature_is_kept`).
2. **Ligature right before a line-end hyphen** ("deﬁ-\nnitions"): `_SOFT_HYPHEN_BREAK` needs `[a-z]` before the hyphen, so expansion must run before the hyphen rules. The `\n` comes from an `LTAnno` and must survive too. Pinned in Task 1 (`test_ligature_at_line_end_keeps_the_line_break`).
3. **Ligature inside a heading**: `_names` compares printed headings against clean outline titles, so `_entry_headings` must use the cleaned text, or "Deﬁ nitions" stops naming its entry and front matter goes unsectioned. An unlisted heading's printed text becomes its section name. Pinned in Task 1 (`test_ligature_chapter_headings_still_size_unlisted_front_matter`, `test_unlisted_ligature_heading_gets_a_clean_section_name`).
4. **Ligature with no space after it** (the 1 chunk): it is expanded and nothing else changes. Covered by `test_expand_ligatures` in Task 1.
5. **Code listings**: `_listing_text` uses `line.get_text()`. Monospace fonts rarely ligate, but pass its output through `expand_ligatures` for consistency. No geometry-based space dropping is needed there.

---

### Task 1: Clean ligatures out of PDF text

**Files:**
- Modify: `src/mnemo/parsing/text.py`: add `expand_ligatures`
- Modify: `src/mnemo/pdf/parser.py`: add `_box_text`, use it at lines 256, 274 and 314, and pass `_listing_text` output through `expand_ligatures`
- Modify: `tests/fixtures/pdf_factory.py`: add `create_ligature_pdf`
- Test: `tests/test_parsing_text.py`, `tests/test_pdf_parser.py`

**Interfaces:**
- Produces: `expand_ligatures(text: str) -> str` in `mnemo.parsing.text`.
- Produces: `LigatureLine(tj: bytes, heading: bool = False, bookmark: str | None = None)` and `create_ligature_pdf(output_path: Path, lines: list[LigatureLine]) -> Path` in `tests/fixtures/pdf_factory.py`.
  - **Layout:** one page; lines drawn top-down from y=740, 24pt apart.
  - **`tj`:** the operand array of one `TJ`, i.e. the bytes between `[` and `]`.
  - **Fonts:** body lines in Times-Roman 11pt; `heading=True` lines in Times-Bold 16pt.
  - **Encoding:** both fonts use `/Encoding << /BaseEncoding /WinAnsiEncoding /Differences [1 /fi /fl /ffi] >>`, so `\001`=ﬁ, `\002`=ﬂ, `\003`=ﬃ.
  - **Bookmarks:** a line with `bookmark` gets an outline entry of that title, `/Dest [3 0 R /XYZ 72 <y+16> null]`.
  - **How to build it:** with `_write_raw_pdf`/`_stream`, as `create_cyclic_outline_pdf` does.

- [ ] **Step 1: Write the failing tests**

In `tests/test_parsing_text.py`:

```python
@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("ﬁve", "five"),
        ("inﬂuential", "influential"),
        ("eﬃcient", "efficient"),
        ("ﬀ ﬄ ﬅ ﬆ", "ff ffl st st"),
        ("½ x² ﬁ", "½ x² fi"),  # only ligatures change
    ],
)
def test_expand_ligatures(raw: str, want: str) -> None:
    assert expand_ligatures(raw) == want
```

In `tests/test_pdf_parser.py`, a new `TestLigatures` class:

```python
def _parse(self, parser: PdfParser, tmp_path: Path, lines: list[LigatureLine]) -> list[ContentBlock]:
    _, blocks = parser.parse(create_ligature_pdf(tmp_path / "book.pdf", lines))
    return blocks

def test_space_drawn_over_the_next_glyph_is_dropped(
    self, parser: PdfParser, tmp_path: Path
) -> None:
    tj = b"(the \\001 ) 250 (ve features, a \\002 ) 250 (ute)"
    blocks = self._parse(parser, tmp_path, [LigatureLine(tj)])
    assert "the five features, a flute" in blocks[0].content

def test_real_space_after_ligature_is_kept(self, parser: PdfParser, tmp_path: Path) -> None:
    blocks = self._parse(parser, tmp_path, [LigatureLine(b"(a sci-\\001 film)")])
    assert "a sci-fi film" in blocks[0].content

def test_ligature_at_line_end_keeps_the_line_break(
    self, parser: PdfParser, tmp_path: Path
) -> None:
    lines = [LigatureLine(b"(the core de\\001-)"), LigatureLine(b"(nitions here)")]
    blocks = self._parse(parser, tmp_path, lines)
    assert "the core definitions here" in blocks[0].content
```

Two heading tests, one per call site. Each fails on today's code for a structural reason, not only because the text has a ligature in it:

```python
DEFS = b"(De\\001 ) 250 (nitions)"

def test_ligature_chapter_headings_still_size_unlisted_front_matter(
    self, parser: PdfParser, tmp_path: Path
) -> None:
    # Line 314: today _names fails on "Deﬁ nitions", chapter_size is 0, and Preface is missed.
    lines = [
        LigatureLine(b"(Preface)", heading=True),
        LigatureLine(b"(Preface body.)"),
        LigatureLine(DEFS, heading=True, bookmark="Definitions"),
        LigatureLine(b"(Chapter one body.)"),
        LigatureLine(b"(Re\\001 nements)", heading=True, bookmark="Refinements"),
        LigatureLine(b"(Chapter two body.)"),
    ]
    blocks = self._parse(parser, tmp_path, lines)
    assert _block_containing(blocks, "Preface body.").section_path == ["Preface"]

def test_unlisted_ligature_heading_gets_a_clean_section_name(
    self, parser: PdfParser, tmp_path: Path
) -> None:
    # Line 256: the section name comes from the printed heading, not the outline.
    lines = [
        LigatureLine(b"(Basics)", heading=True, bookmark="Basics"),
        LigatureLine(b"(Basics body.)"),
        LigatureLine(b"(Stores)", heading=True, bookmark="Stores"),
        LigatureLine(b"(Stores body.)"),
        LigatureLine(DEFS, heading=True),
        LigatureLine(b"(Glossary body.)"),
    ]
    blocks = self._parse(parser, tmp_path, lines)
    assert _block_containing(blocks, "Glossary body.").section_path == ["Definitions"]
```

Before Step 3, confirm that both heading tests fail on current `main` for the reason in their comments: a section path of `[]` and `["Deﬁ nitions"]` respectively. If either already passes, change the fixture until it fails for that reason. Otherwise that call site is unpinned.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --extra dev pytest tests/test_parsing_text.py tests/test_pdf_parser.py -k "ligature" -v`
Expected: `test_expand_ligatures` fails with an ImportError. The PDF tests fail on content such as `the ﬁ ve features`. `test_real_space_after_ligature_is_kept` fails on `sci-ﬁ`, which expansion alone will fix.

- [ ] **Step 3: Implement `expand_ligatures(text: str) -> str` in `src/mnemo/parsing/text.py`**

Use a module-level `str.maketrans` table covering U+FB00 ff, U+FB01 fi, U+FB02 fl, U+FB03 ffi, U+FB04 ffl, U+FB05 st, U+FB06 st.

- [ ] **Step 4: Implement `_box_text(box: LTTextBox) -> str` in `src/mnemo/pdf/parser.py`**

Concatenate each `LTTextLine`'s children in order, like `box.get_text()`. Skip a whitespace `LTChar` only when the previous child is an `LTChar` whose text is a ligature (U+FB00–FB06), the next child is a visible `LTChar`, and `next.x0 - ligature.x1 < _LIGATURE_SPACE_GAP * space.width`. Set `_LIGATURE_SPACE_GAP = 0.5`, with a one-line comment giving the measured ~0.15 for spurious spaces and ~1.0 for real ones. Keep `LTAnno` children, since they carry the `\n` the hyphen rules need. Return `expand_ligatures(...)` of the result.

Replace `box.get_text()` with `_box_text(box)` at the unlisted-heading path (line 256), the body text run (line 274) and `_entry_headings` (line 314). Leave the emptiness checks and `_furniture_key` as they are. In `_listing_text`, wrap the joined result in `expand_ligatures`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run --extra dev pytest tests/test_parsing_text.py tests/test_pdf_parser.py -v`
Expected: all pass, including the existing PDF tests.

- [ ] **Step 6: Run all gates and commit**

```bash
ruff format --check src/ tests/ && ruff check src/ tests/ && mypy src/ && uv run --extra dev pytest -m "not integration"
git add src/mnemo/parsing/text.py src/mnemo/pdf/parser.py tests/fixtures/pdf_factory.py tests/test_parsing_text.py tests/test_pdf_parser.py
git commit -m "fix: index PDF ligatures as plain letters without stray spaces"
```

### Task 2: Release and repair the library

**Files:**
- Modify: `pyproject.toml` (version 5.3.0 → 5.3.1), `plugin/.claude-plugin/plugin.json` (same), `CLAUDE.md` ("Current version: 5.3.1"), `uv.lock` (via `uv lock`)

- [ ] **Step 1: Bump the version and lock**

Edit the three version strings, then run `uv lock`. Expected: `uv.lock` updates only mnemo's own version.

- [ ] **Step 2: Run all gates and commit**

The version-match test in the suite must pass.

```bash
git add pyproject.toml plugin/.claude-plugin/plugin.json CLAUDE.md uv.lock
git commit -m "chore: release 5.3.1"
```

- [ ] **Step 3: Check against the real PDF before touching the library**

Expansion alone would pass a "no ligature characters" count. The space-dropping rule needs its own checks, especially since its threshold was measured on pages 20–59 only. Write a scratchpad script that runs `_box_text` logic over the whole book and prints three things:
- every whitespace `LTChar` *kept* after a ligature, with ±10 characters of context and its gap. Expected: only word-final cases ("off the", "sci-fi"), or none.
- the largest gap among spaces *dropped*. Expected: under 0.5 × the space width.
- `PdfParser().parse(...)` output checked for `fi ve`, `speci fi c`, `signi fi cant`, `in fl uen` and `e ffi cient`. Expected: 0 matches, and the text contains "the five features" and "flying by the seat".

Stop and report if a kept space sits mid-word or a dropped one sits between words.

- [ ] **Step 4: Ask Joel before reindexing**

`mnemo reindex --book 9a34cb` re-embeds the book against the embedding quota and deletes its old vectors before storing it. Run it only after Joel confirms. Afterwards:
`sqlite3 ~/.mnemo/mnemo.db "select count(*) from chunks where book_id='9a34cb' and content glob '*['||char(64256)||'-'||char(64262)||']*'"`
Expected: 0. Also `... and (content like '%fi ve%' or content like '%speci fi c%' or content like '%signi fi cant%')`. Expected: 0. A keyword `search_books("flying by the seat of their pants", book_id="9a34cb", mode="keyword")` should then rank seq 7 with a score well above the earlier 0.30.

## Out of scope

- "Introduction" and "About the Companion Website" nested under "Contents", and the scrambled index letter headings. These are separate structure bugs, found in the same audit.
- Ligature expansion for EPUB and DOCX. Their text rarely carries presentation-form ligatures. `expand_ligatures` is shared so they can adopt it later.
