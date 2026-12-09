---
name: outline-nonfiction
description: Use when the user wants to outline, summarize or recap a technical or non-fiction book chapter by chapter (e.g. Designing Data-Intensive Applications), pick one back up after a break, or see how its argument builds, for a book in their mnemo library.
---

# Outline Non-fiction

## Overview

Builds an outline of a non-fiction book's argument in mnemo, chapter by chapter,
up to the point the reader has reached: each chapter's main point and how it
builds on earlier ones. Summaries are saved as you go, so later runs only add the
new chapters.

Use only the book's text. Never add what you know about the book or its subject
from elsewhere; if the text doesn't say it, it isn't in the outline.

All tool calls use `kind` = `"nonfiction"`.

## Steps

### 1. Resolve the book

Find the `book_id` with `list_reading` (books in progress), `list_available_books`,
or `search_books`. Then call `get_book_structure(book_id)`. Each line reads
`- Heading (seq a–b, n chunks)`; indentation is depth (no indent = depth 1). A
heading can appear on more than one line if it repeats; each line is its own range.

**Pick the chapter depth.** Start at depth 1. If a node's children together hold
all of its chunks (their chunk counts add up to its own), it is a wrapper
("Part I. Foundations"): go one level deeper. The chapter depth is the shallowest
level whose nodes hold their own text. Let the heading names break ties: a level
named like chapters ("Chapter 3", "3. Title") is the chapter level even when a
Part above it has a short intro, or its own text all sits in sub-sections. If the
outline is thin, see
[Books without usable chapters](#books-without-usable-chapters).

**Check the kind.** Read the first chunk: `get_book_chunks(book_id, 0, 0)`. If it
clearly isn't a read-through non-fiction book (a novel, or a reference you look
things up in, like a spec or API manual), say so and ask before going on.

### 2. Fix the target point

The target is the last chunk sequence the reader has finished.

1. Call `get_summaries(book_id, "nonfiction", depth)` and read the last line:
   - `Position: Part I > Chapter 3 (through seq 41)` — the saved position is seq
     **41**. Take the number from that line; never look the chapter name up in
     the outline, since names often repeat across Parts.
   - `Position uncertain …` — the outline changed since it was saved. Ask the
     user where they are, and treat it as nothing saved.
   - No position line — nothing saved yet.
2. **Target**, in order:
   - What the user says now ("I finished chapter 5"): that chapter's last seq
     from the outline. If the name matches more than one outline line, ask which
     one. "The whole book" means the last seq.
   - Else the saved position's seq.
   - Else **ask**.

   In a book without usable chapters, see
   [Books without usable chapters](#books-without-usable-chapters).
3. If the target is *earlier* than the saved position, this run is
   **recap-only**: keep the saved position unless they say to move it back.

From here on, every `get_summaries` call passes `through_sequence` = target.

### 3. Summarize what's missing

Call `get_summaries(book_id, "nonfiction", depth, through_sequence=target)`.

- **`### Not yet summarized`** lists the units to write, in reading order, with
  their seq ranges, already cut off at the target.
- **`### Stale`** lists units whose text changed since they were summarized.
  Tell the user and offer to redo them. Don't redo them unless they say yes.
- `Untitled (seq a–b)` units are text with no heading (front matter, a preface).
  Summarize them with `section_path` `[]` and a label that says what they are
  (e.g. "Preface (seq 0–4)").
- **Front matter** (title page, copyright, dedication, contents, author bio,
  publisher's notes) isn't worth a summary. Mark a run of it skipped in one call:
  `save_section_summary(book_id, "nonfiction", [], "Front matter", start, end,
  skipped=True)`, where `start`–`end` spans those units. It then stops showing
  under Not yet summarized. Say what you skipped. Treat an introduction or
  foreword by someone other than the author the same way only if the user agrees,
  or if it's plainly an essay about the book rather than part of it.

For each missing unit, one at a time:

1. Read it with `get_book_chunks(book_id, start, end)`, at most 20 chunks per
   call (e.g. 40–59, then 60–71).
   If a result starts with `[Partial: …]`, it stopped early to stay under the
   output limit: read on from the sequence it names before moving to the next range.
2. Write the summary (format below).
3. Save it with `save_section_summary(book_id, "nonfiction", section_path, label,
   start_sequence, end_sequence, content)` **before reading the next unit**.
   `section_path` is the heading path from the outline (e.g. `["Part I",
   "Chapter 3. Storage and Retrieval"]`); the label is the heading.

### 4. Update the overview and position

Run this step when the target is at or past the saved position, when nothing
was saved (an uncertain position counts as nothing saved), or when the user
asked to move the position back. Skip it on a recap-only re-read: its overview
would hide the newer one in later recaps.

1. Rewrite the overview from the old overview plus the saved chapter summaries,
   then `save_book_overview(book_id, "nonfiction", through_sequence=target,
   content)`.
2. `set_reading_position(book_id, "nonfiction", section_path)` with the path of
   the last chapter finished. If that heading appears on more than one outline
   line, also pass `through_sequence=target` to pick the right one. Check the
   reply's `through seq N` equals the target; if not (a thin outline), call it
   again with `section_path` `[]` and `through_sequence=target`. Move the position forward only, unless the
   user asked to move it back.

### 5. Present the recap

Call `get_summaries(book_id, "nonfiction", depth, through_sequence=target)` and
present:

1. **What this book argues.**
2. **Outline:** nested bullets following the book's headings, one entry per
   chapter with its main point, section and seq range.

The heading `### Overview (through seq N)` says how far the overview reaches. Use
it as is only when N equals the target. If N is less than the target, or there is
no overview (a re-read), compose "what this book argues" from the old overview
plus the section summaries shown, in chat only, and don't present the old
overview as current.

## What to write

**Chapter summary** (one per unit):

```markdown
Main point: 1–2 sentences.
Key ideas and terms: bullets, each term with a short definition in the book's words.
Builds on: which earlier chapters' ideas it uses or extends, and how.
```

Name code and math; don't reproduce them ("a Python example of a log-structured
hash index", "the formula for write amplification").

**Overview:** "What this book argues": the thesis as far as the reader has got,
then how the parts so far build toward it, in a few paragraphs.

mnemo heads each entry with its label and seq range, so the user can jump in
with `get_book_chunks`. Don't repeat the chapter title in the content.

## Books without usable chapters

If `get_book_structure` returns "No sections found.", a single section, or no
level that looks like chapters:

1. Scan the text for chapter markers ("Chapter 4", "4.", "Part Two") by reading
   forward from the end of the last saved range plus one (or the start), in
   calls of at most 20 chunks. Use them as units with `section_path` `[]` (or the
   nearest real heading path) and labels like "Chapter 4 (chunks 60–81)". Each
   time a chapter's start and end markers have both appeared, summarize and save
   it before reading on. A chunk holding a break counts toward the chapter that
   ends in it. If the user named a chapter, the target is the chunk holding the
   break at its end.
2. If that fails, split the text into even ranges of about 20 chunks, labelled
   `"Part k (chunks a–b)"`. Save each with the nearest real `section_path`, or
   `[]`. The last range ends at the target (ask the user where they are if you
   can't tell). Tell the user you did this.
3. `get_summaries` keeps listing the whole span as one unit (`Untitled (seq a–b)`,
   or the single heading) until it is fully covered, so resume from the end of
   the last saved range plus one, not from the start of the listed unit.
4. For the position, always call `set_reading_position(book_id, "nonfiction", [],
   through_sequence=target)`.

## Common mistakes

| Mistake | Instead |
|---|---|
| Pasting code listings or equations into a summary | Name them |
| Explaining a concept from outside knowledge | Use only what the text says |
| Reading several chapters, then saving | Save each before reading the next |
| Finding the saved position by its chapter name in the outline | Use the seq in the `Position:` line |
| Summarizing the whole book when the user is mid-way | Stop at the target |
| Moving the position back for a re-read | Keep it unless the user says so |
| Redoing stale units automatically | Offer, and wait for a yes |
