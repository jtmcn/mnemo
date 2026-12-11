# PDF math symbols, equations and inferred sections

**Why:** mnemo's PDF support was built and tested on technical books with a good bookmark outline and little math. A 2006 Elsevier-typeset science textbook shows four gaps that make an equation-heavy PDF hard to search:

- 551 of its 660 chunks contain `(cid:N)` placeholders, about 10,500 in all. Its math fonts, Adobe Mathematical Pi, carry no usable ToUnicode map, so pdfminer can't name `=`, `+`, `−`, `∂`, Greek letters or brackets.
- A displayed equation comes out as a dozen scattered fragments (`d | dt (cid:4) (cid:9) | (cid:9)t …`), each its own text box.
- Every page keeps the typesetter's slug, `P732951-Ch06.qxd  9/12/05  7:43 PM  Page 210`: 478 of them.
- Its bookmarks are the typesetter's file names (`P732951-Ch01` … `P732951-Index`) and stop at the chapter. Results carry no readable chapter name and no section.

The user wants better PDF and math support in general, not a fix for one book.

**Goal:** for a passage that holds math, a search should find it and the result should read sensibly. Symbols should come out as Unicode, a displayed equation should be one readable math block, and the result should show a readable chapter > section path.

**Non-goals:**
- Equation structure. Fractions, superscripts and subscripts stay flattened (`m−2`, not `m⁻²`), apart from the stacked-fraction rule below. The user chose "finding the passage is enough".
- OCR, LaTeX output, or any new runtime dependency.
- Book title and author from page text. The Info dict is often empty, as it is here, but `update_book_metadata` fixes that in one call.
- Other text artifacts, such as `human- produced` hyphenation or sidebars spliced into body text in two-column books.
- Glyph fonts other than Mathematical Pi. The lookup is built so that tables for other fonts (MathTime, Universal Greek) can be added later.

**Anti-goals:**
- Losing real content to the new furniture rule: a code line or table row at a page edge.
- Inventing sections in a well-bookmarked book. A PDF whose outline already has sections must parse exactly as it does today.
- Guessing a symbol. A glyph the table doesn't know is dropped, never mapped to a likely-looking character.

## Approaches

**Symbols**
- **Glyph-name table (picked).** pdfminer calls `handle_undefined_char(font, cid)` for a code it can't map. mnemo looks up the code's glyph name in the font's `/Encoding /Differences` and maps it through a checked-in Mathematical Pi table. The names (`H11005` is `=`) are stable across the font family: `H9258` is θ in both Pi-One and Pi-Four.
- **Shape matching.** Render each unknown glyph and match it against a reference font. This would work for any font, but it needs page rendering and much more code.
- **OCR / image-to-LaTeX.** Ruled out by the user's choice.

**Displayed equations**
- **Group into one MATH block (picked).** The chunker already keeps MATH atomic, and search filters on `content_type="math"`.
- **Leave the fragments as text once their symbols are recovered.** Cheaper, but the result still reads as `d | dt = ∂ | ∂t`.

**Sections:** the user picked chapter titles from the page plus sections inferred from numbered headings (option B), over chapter titles alone (A).

## Design

All changes are in `src/mnemo/pdf/` plus tests. There is no schema change and no migration.

### 1. Glyph-name recovery

- Subclass `PDFPageAggregator` and override `handle_undefined_char(font, cid)`.
  - Resolve the code to a glyph name from the font's `/Differences`. pdfminer's `PDFSimpleFont` doesn't keep the names, so they must be captured when the font is created. Hooking `PDFResourceManager.get_font` is one way; the mechanism is the builder's call.
  - In a font whose base name contains `MathematicalPi`: return the table's character, or `""` for a name the table lacks.
  - In any other font: return pdfminer's default `(cid:N)`, so PDFs outside this work's scope parse exactly as before. *(Builder-check call.)*
- The table lives in `src/mnemo/pdf/glyphs.py` as a plain dict keyed by glyph name alone, not by font. The full table is in the appendix.
- **How the table was built:** each glyph was rendered from the fonts embedded in the motivating PDF (FontFile3/CFF, through fontTools in a throwaway script, not a runtime dependency) and identified by eye. Only glyphs that were actually seen are listed: no ranges are filled in by alphabetical order. A glyph in a future book that isn't listed is dropped until someone adds it the same way.
- **Measure:** `(cid:` occurrences across the parsed book, before and after. On the motivating PDF, after must be 0. Also log the count of dropped glyphs at debug level, by name, so a table gap shows when someone looks for it.

### 2. Display-equation grouping

A **display region** is a run of consecutive text boxes, in pdfminer's reading order, where every box:
- is short: at most 3 lines and no line over about 40 characters;
- contains a math glyph, or is a stacked fraction or an equation number `(n.n)` next to such boxes. A math glyph is either:
  - a glyph recovered through the table, or
  - any character in Unicode category `Sm` outside ASCII (`∂ ∑ ∫ ≤ ± × −`, and so on), or a Greek letter, in a non-monospace font.

  This makes grouping work for LaTeX-made PDFs whose math already decodes, not only for Mathematical Pi books. *(Builder-check call: the user wants math support in general.)* ASCII `= + < >` alone don't qualify, because table cells and prose use them;
- sits between ordinary paragraphs. Body text of 4 or more full lines ends the region.

Inside a region:
- Cluster boxes into rows by vertical overlap and order each row by x.
- A box of exactly two short lines stacked on one x-range is a fraction. Emit it as `num/den`, so `d | dt` becomes `d/dt`.
- Join with single spaces. Rows join with a newline.

Emit the region as `ContentBlock(content_type=ContentType.MATH)` in the current section. The equation on page 5 of the motivating PDF must come out as:

```
d/dt = ∂/∂t + u ∂/∂x + υ ∂/∂y + w ∂/∂z (1.3)
```

Inline math in a sentence (`density ρ`, `m−2`) stays in the text with its symbols recovered.

### 3. Monospace page furniture

`_furniture_key` today returns `None` for any monospace box, so a monospace slug is never compared. The new rule:

- A monospace box in the margin band becomes a furniture candidate when it is a single line and contains a digit run that changes between pages.
- It is dropped by the existing rule: its key, with page-number tokens removed, recurs on a nearby page.
- Page-number tokens must also cover the slug's `Page 210` form. Its date and time recur within a chapter, so they need no special case.

Multi-line monospace boxes, and single lines with no number, are never furniture. The anti-goal test is a one-line `}` at the foot of consecutive pages, which must survive.

### 4. Chapter titles and inferred sections

**Chapter titles from the page.** A top-level outline entry takes its title from the heading printed under it when both hold:
- `_names(heading, bookmark)` is false.
- The bookmark looks machine-made: no space, and it matches `[\w.-]+` with a digit or an underscore.

The heading is the largest-type text among the entry's first boxes, which `_entry_headings` already finds. If a large bare number sits beside it (`2` in 48pt), the title becomes `2. The Earth System`.

Machine-made bookmarks with no usable heading are cleaned instead:
- Drop a shared prefix such as `P732951-`, and its extension.
- Expand `Ch01` to `Chapter 1` only when no heading was found.
- Leave anything else as cleaned, for example `Prelims`, `Index` or `Abbrevations`. Never use a front-matter title-page heading (`Atmospheric Science`) as a chapter name: a heading only replaces the bookmark when the cleaned bookmark is a chapter (`Ch\d+`).

The rest of the naming is the builder's call, guided by these examples.

**Sections from numbered headings.** This applies only inside a top-level entry that meets all of these:
- it has no child bookmarks;
- it is chapter-styled: `_section_styled` is false for it, so the flat-outline path that nests section-sized bookmarks under an unlisted chapter is untouched;
- its chapter number is known, from the page heading's number or a `ChNN` bookmark.

The bookmark itself doesn't have to be machine-made: a well-named `Chapter 3: Storage` with printed `3.1 …` headings gets sections too. *(Builder-check call.)* The library regression check below catches any book this changes.

A whole text line becomes a section heading when:
- it is outside the margin band, so running heads such as `1.2 Some Definitions … 5` don't count;
- its type is larger than the book's body size, which is the most common character size, by at least about 15%;
- it starts with `<chapter number>.<n>` and continues with a capitalised word;
- for level 3, it starts with `<n>.<n>.<n>`, nested under the current level-2 section.

Detection is per line, because a heading often shares a box with the paragraph after it. A heading that wraps onto a second line at the same size, such as `2.1 Components of the Earth` / `System`, joins into one title. The heading line leaves the paragraph and starts the new section path, `[chapter, "2.1 Components of the Earth System"]`.

A chapter whose number isn't known (no heading number, no `ChNN` bookmark) gets no inferred sections.

**Unchanged:** outline-less PDFs stay unsectioned. Inference only fills in under an outline's chapters. PDFs with section bookmarks take none of this path: the existing tests pin them, and the anti-goal requires it.

## Testing

- Synthetic fixtures only; the motivating book is not committed. Extend `tests/fixtures/pdf_factory.py` (`_write_raw_pdf`) to emit:
  - a Type1 font with `/Differences` naming `H11005`, `H11001`, `H9258`, `H11128` and an unknown `H99999`, with no ToUnicode and no font program;
  - a two-line stacked fraction box and an equation-number box;
  - Courier slugs, with a changing page number, on several pages;
  - a one-line Courier `}` at the foot of consecutive pages, for the anti-goal;
  - bookmarks named `X123-Ch01` and `X123-Ch02`, a 32pt chapter heading, and 16pt `1.1 …` / `1.1.1 …` headings sharing a box with body text;
  - a 12pt running head `1.2 Something 5` in the margin, which must not become a section.
- Every existing `tests/test_pdf_parser.py` case stays green unchanged.
- **Acceptance on the real book** (local, not in CI; the plan gives its path):
  - Write a throwaway script, kept outside the repo, that calls `parse_book` and `Chunker`.
  - Report the `(cid:` count (must be 0), the slug count (must be 0), the section count (expect around 60 or more, up from 15) and the MATH block count.
  - Spot-check the page-5 equation.
  - Then `mnemo add` it.
- **Regression on the library's PDFs:** there are three, and all already have section bookmarks. Parse each before and after the change.
  - The section lists must be identical.
  - Chunk text may differ only where slugs were dropped or displayed equations were regrouped into MATH blocks.
  - Read the diff by hand, and list every MATH block the new grouping produced in those books. A table or a code fragment turned into math is a bug to fix, not to accept.

## Release

- Version 5.6.0 (MINOR, new backward-compatible behaviour), in `pyproject.toml` and `plugin/.claude-plugin/plugin.json`. This is a normal branch, not a Saffron task, so the build makes the bump.
- The README's PDF bullet gains "Mathematical Pi symbols recovered; displayed equations kept whole as math". It already says "tables and math inside a PDF are indexed as plain text"; reword that.
- After merge: `mnemo reindex --book` the existing PDFs, then add the new book.

## Left to the builder

- How to capture `/Differences` names: a resource-manager hook, a font subclass, or re-reading the font dict.
- Exact thresholds for display regions and heading size, tuned against the fixtures and the real book within the rules above.
- Where in `_extract_content` grouping and heading inference run, and whether either moves into its own module. `parser.py` is 455 lines.
- Debug logging wording.

## Appendix: Mathematical Pi glyph table

Every glyph below was rendered from the motivating PDF's embedded fonts and identified by eye. Names are shared across the family: `H9004` and `H9258` appear in both Pi-One and Pi-Four, with the same glyph (bold in Pi-Four).

**Operators and relations**

| Name | Char | Name | Char | Name | Char |
|---|---|---|---|---|---|
| H11001 | + | H11021 | < | H11351 | ≲ |
| H11002 | − (U+2212) | H11022 | > | H11407 | ≳ |
| H11003 | × | H11032 | ′ (U+2032) | H11543 | ° |
| H11005 | = | H11034 | ° | H11546 | − (bold) |
| H11006 | ± | H11080 | ⋅ (U+22C5) | H11554 | ⋅ (bold) |
| H11008 | ∝ | H11088 | ⩽ (U+2A7D) | H11612 | ∇ |
| H11009 | ∞ | H11128 | ∂ | H11011 | ∼ (U+223C) |
| H11012 | ≏ (U+224F) | H11349 | ≤ | H11013 | ≡ |
| H11015 | ≈ | H11350 | ≥ | H11229 | ≃ |
| H33360 | ≈ (bold) | H17006 | ▽ (U+25BD) | H17018 | ⊙ |
| H17053 | ⊕ | H5129 | ℓ | H5133 | ℓ (bold) |

**Greek capitals:** H9001 Α, H9003 Γ, H9004 Δ, H9005 Ε, H9007 Η, H9009 Ι, H9011 Λ, H9012 Μ, H9013 Ν, H9015 Ο, H9018 Σ, H9019 Τ, H9021 Φ, H9023 Ψ, H9024 Ω.

**Greek lowercase:** H9251 α, H9252 β, H9253 γ, H9254 δ, H9255 ε, H9256 ζ, H9257 η, H9258 θ, H9260 κ, H9261 λ, H9262 μ, H9263 ν, H9266 π, H9267 ρ, H9268 σ, H9270 τ, H9271 υ, H9273 χ, H9274 ψ, H9275 ω, H9278 ϕ (U+03D5), H9280 ϵ (U+03F5).

`H9271` is the glyph the book uses for velocity *v*; it maps to `υ`, the character it draws.

**Large operators and delimiters:** H20841 |, H20855 ⟨, H20856 ⟩, H20858 ∑, H20862 /, H20885 ∫, H20886 ∮, H20898 (, H20899 ), H20900 [, H20901 ], H20902 {, H20903 }, H20907 /, H20908 ⟨, H20909 ⟩.
