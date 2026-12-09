---
name: map-reference
description: Use when the user wants a map of a reference book, spec, standard, protocol or manual in their mnemo library (e.g. the ERCOT protocols, an RFC, an API manual) — what's where, which section covers a topic — or wants an existing map extended or taken deeper into a section.
---

# Map Reference

## Overview

Builds a map of a reference book in mnemo: for each section, a one-line scope and
the topics, tables and definitions found there. Reference books are looked things
up in, not read through, so you skim each section rather than reading it all. The
map grows as the user visits sections or asks for more.

There is no reading position for reference books: coverage is simply the set of
sections mapped so far.

Use only the book's text. Never add what you know about the standard or manual
from elsewhere.

All tool calls use `kind` = `"reference"`.

## Steps

### 1. Resolve the book

Find the `book_id` with `list_reading` (shows maps in progress as "N of M
sections mapped"), `list_available_books`, or `search_books`. Then call
`get_book_structure(book_id)`. Each line reads `- Heading (seq a–b, n chunks)`;
indentation is depth (no indent = depth 1).

**Depth** is 1 (top-level sections) unless the user asks to go deeper into a
section (see step 3). If the outline is thin, see
[Books without usable sections](#books-without-usable-sections).

**Check the kind.** Read the first chunk: `get_book_chunks(book_id, 0, 0)`. If it
clearly isn't reference material (a novel, a narrative book meant to be read
through), say so and ask before going on.

### 2. See what's mapped

Call `get_summaries(book_id, "reference", 1)`.

- **`### Not yet summarized`** lists unmapped top-level sections with seq ranges.
- **`### Stale`** lists sections whose text changed since they were mapped. Tell
  the user and offer to redo them. Don't redo them unless they say yes.
- `Untitled (seq a–b)` units are text with no heading (front matter, a
  preamble). Map them with `section_path` `[]` and a label that says what they
  are.
- **Front matter** (title page, copyright, dedication, contents, author bio,
  publisher's notes) isn't worth a summary. Mark a run of it skipped in one call:
  `save_section_summary(book_id, "reference", [], "Front matter", start, end,
  skipped=True)`, where `start`–`end` spans those units. It then stops showing
  under Not yet summarized. Say what you skipped. Treat an introduction or
  foreword by someone other than the author the same way only if the user agrees,
  or if it's plainly an essay about the book rather than part of it.

Decide what to map this run: the sections the user is asking about, or, for a
first run or "map the rest", the unmapped sections in order. If there are more
than about 15, map the first 15 and ask before continuing.

### 3. Map each section

For each section, one at a time:

1. Skim it: `get_book_chunks(book_id, start, min(start + 2, end))` — the first
   3 chunks at most.
2. Write the entry (format below). Say it was skimmed.
3. Save it with `save_section_summary(book_id, "reference", section_path, label,
   start_sequence, end_sequence, content)` **before skimming the next**. The
   range is the whole section from the outline, not just the chunks skimmed.

**Going deeper.** When the user asks for more on a section, map its
sub-sections. Take their paths and seq ranges from the indented lines under it
in `get_book_structure` (a mapped parent hides its children from `get_summaries`'
"Not yet summarized" list). Skim and save each sub-section the same way, with its
own path and range; skip any already shown in `get_summaries(book_id,
"reference", depth)` for that depth. If the user wants a section read in full
rather than skimmed, read all of it in calls of at most 20 chunks, and say "read
in full" instead of "skimmed".
If a result starts with `[Partial: …]`, it stopped early to stay under the output
limit: read on from the sequence it names before moving to the next range.

### 4. Update the front page

Rewrite the overview from the old overview plus the saved section entries, then
`save_book_overview(book_id, "reference", through_sequence, content)` with
`through_sequence` = the last seq of the furthest section mapped so far.

### 5. Present the map

Call `get_summaries(book_id, "reference", depth)` and present the front page,
then the section entries as nested bullets following the book's headings, then
how many sections remain unmapped.

## What to write

**Section entry** (one per section):

```markdown
Skimmed: first 3 of 87 chunks.
Scope: one line on what this section governs or covers.
Topics: bullets of specific topics found in the text.
Tables: names or captions of tables seen.
Definitions: terms defined here.
```

Leave out a line when the skimmed text has nothing for it. Don't guess what the
unread chunks contain.

**Overview (front page):** the major areas of the book in a few lines each,
pointing to the sections that cover them.

mnemo heads each entry with its label and seq range, so the user can jump in
with `get_book_chunks` or `search_books`. Don't repeat the section title in the
content.

## Books without usable sections

If `get_book_structure` returns "No sections found.", a single section, or no
useful top level:

1. Look for section markers ("Section 4", "4.2.1", "Article III") in the first
   60 chunks (three 20-chunk calls, plus any a `[Partial: …]` result names), or in a contents list if the book has one.
   Don't read the whole book to find them. If you find them, use those as units with
   `section_path` `[]` (or the nearest real heading path) and labels like
   "Section 4 (chunks 60–81)".
2. If that fails, split the text into even ranges of about 20 chunks, labelled
   `"Part k (chunks a–b)"`, saved with the nearest real `section_path`, or `[]`.
   Tell the user you did this.
3. `get_summaries` keeps listing the whole span as one unit (`Untitled (seq a–b)`,
   or the single heading) until it is fully covered, so resume from the end of
   the last saved range plus one, not from the start of the listed unit.

## Common mistakes

| Mistake | Instead |
|---|---|
| Reading every chunk of every section | Skim the first 3 and say so |
| Saving only the skimmed range | Save the whole section's range |
| Describing what the section probably says | Only what the skimmed text shows |
| Mapping 60 sections in one go | Map about 15, then ask |
| Redoing stale sections automatically | Offer, and wait for a yes |
