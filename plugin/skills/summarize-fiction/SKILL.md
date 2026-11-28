---
name: summarize-fiction
description: Use when the user wants to summarize or recap a novel or story chapter by chapter, catch up before book club, pick a book back up after a break ("where was I?", "remind me what happened"), or get discussion questions for a book in their mnemo library.
---

# Summarize Fiction

## Overview

Builds a spoiler-safe, chapter-by-chapter record of a novel in mnemo, up to the
point the reader has reached, and recaps from it. Summaries are saved as you go,
so later runs only add the new chapters.

**Core rule: nothing past the reader's point appears in anything you write or
show.** Not in a chapter summary, the overview, the cast list, the recap,
discussion threads, or your own chat. `get_book_structure` and `get_summaries`
can show you later chapter titles; never repeat them.

Use only the book's text. Never add what you know about the book from elsewhere
(plot, characters, reputation, endings), even if you recognise it.

All tool calls use `kind` = `"fiction"`.

## Steps

### 1. Resolve the book

Find the `book_id` with `list_reading` (books in progress), `list_available_books`,
or `search_books`. Then call `get_book_structure(book_id)`. Each line reads
`- Heading (seq a–b, n chunks)`; indentation is depth (no indent = depth 1). A
heading can appear on more than one line if it repeats; each line is its own range.

**Pick the chapter depth.** Start at depth 1. If a node's children together hold
all of its chunks (their chunk counts add up to its own), it is a wrapper
("Part II", "Book One"): go one level deeper. The chapter depth is the shallowest
level whose nodes hold their own text. Let the heading names break ties: a level
named like chapters ("Chapter 3", "3. Title") is the chapter level even when a
Part above it has a short intro, or its own text all sits in sub-sections. If the
outline is thin, see
[Books without usable chapters](#books-without-usable-chapters).

**Check the kind.** Read the first chunk: `get_book_chunks(book_id, 0, 0)`. If it
clearly isn't fiction (a manual, a textbook, an essay collection), say so and ask
before going on.

### 2. Fix the target point

The target is the last chunk sequence the reader has finished. Decide it before
anything else; never treat "the end of the book" as a default.

1. Call `get_summaries(book_id, "fiction", depth)` with no `through_sequence` and
   read only the last line:
   - `Position: <label>` — the saved position. The section's last seq is in the
     outline (or the label is `seq N` for a book without headings).
   - `Position uncertain …` — the outline changed since it was saved. **Stop and
     ask the user where they are.** Don't summarize or recap until they answer.
   - No position line — nothing saved yet.
2. The target is, in order: what the user says now ("I just finished chapter 9" →
   that chapter's last seq from the outline), else the saved position, else
   **ask**.
   No outline to look the chapter up in (a book without usable chapters)? Read
   forward from the end of the last saved range (or the start) in calls of at most 20 chunks
   until the next chapter's marker appears; the target is the last chunk holding
   that chapter's text. Use nothing after the break. With no markers, ask.
3. If the user names a point *earlier* than the saved position, it's a re-read:
   use it as this run's target, but it's **recap-only** — keep the saved
   position unless they say to move it back.

From here on, every `get_summaries` call passes `through_sequence` = target.

### 3. Summarize what's missing

Call `get_summaries(book_id, "fiction", depth, through_sequence=target)`.

- **`### Not yet summarized`** lists the units to write, in reading order, with
  their seq ranges. Units past the target are already cut off at the target.
- **`### Stale`** lists units whose text changed since they were summarized.
  Tell the user and offer to redo them. Don't redo them unless they say yes.
- `Untitled (seq a–b)` units are text with no heading (front matter, a prologue).
  Summarize them like chapters, with `section_path` `[]` and a label that says
  what they are (e.g. "Prologue (seq 0–3)"), or skip them if they are only
  copyright pages or a contents list, and say so.

For each missing unit, one at a time:

1. Read it with `get_book_chunks(book_id, start, end)`, at most 20 chunks per
   call (e.g. 40–59, then 60–71). Never pass an `end` past the target.
2. Write the summary (format below).
3. Save it with `save_section_summary(book_id, "fiction", section_path, label,
   start_sequence, end_sequence, content)` **before reading the next unit**.
   `section_path` is the heading path from the outline (e.g. `["Part One",
   "Chapter 3"]`); the label is the heading.

To find a chapter break that falls inside a chunk, you may look at that chunk,
but use nothing after the break.

### 4. Update the overview and position

Run this step when the target is at or past the saved position, when nothing
was saved (an uncertain position counts as nothing saved), or when the user
asked to move the position back. Skip it on a recap-only re-read: its overview
would hide the newer one in later recaps.

1. Rewrite the overview from the old overview plus the saved chapter summaries,
   then `save_book_overview(book_id, "fiction", through_sequence=target, content)`.
2. `set_reading_position(book_id, "fiction", section_path)` with the path of the
   last chapter finished. Check the reply's `through seq N` equals the target; if
   not (a repeated heading, a thin outline), call it again with `section_path`
   `[]` and `through_sequence=target`. Move the position forward only, unless the
   user asked to move it back.

### 5. Present the recap

Call `get_summaries(book_id, "fiction", depth, through_sequence=target)` and
present, in this order:

1. **The story so far** (from the overview).
2. **Cast.**
3. **The last one or two chapters:** their saved summaries, in full.

If there is no overview for this point (a re-read), compose the story so far and
cast from the section summaries shown, in chat only.

**Book club.** On request, add 3–5 discussion threads drawn only from the text up
to the target: tensions, choices characters made, open questions the text itself
raises. No predictions about what comes next.

## What to write

**Chapter summary** (one per unit):

```markdown
**Chapter 7 (seq 88–101)**

What happens: 3–6 sentences, in order.
Who appears: names, with a few words on each one's role here.
Key moments: 2–4 bullets — reveals, decisions, turns.
```

Plain past tense. No foreshadowing, no "this will matter later", no hints about
anything past this chapter.

**Overview:** a cast list (who each person is, how they're connected, as of the
target), then the story so far in a few paragraphs.

Every entry names its section and seq range, so the user can jump in with
`get_book_chunks`.

## Books without usable chapters

If `get_book_structure` returns "No sections found.", a single section, or no
level that looks like chapters:

1. Scan the text for chapter markers ("Chapter 12", "XII", "* * *") by reading
   in 20-chunk calls, never past the target. If you find them, use those as units
   with `section_path` `[]` (or the nearest real heading path) and labels like
   "Chapter 12 (chunks 140–152)".
2. If that fails, split the text into even ranges of about 20 chunks, labelled
   `"Part k (chunks a–b)"`. Save each with the nearest real `section_path`, or
   `[]`. **The last range ends exactly at the target.** Tell the user you did this.
3. `get_summaries` keeps listing the whole span as one unit (`Untitled (seq a–b)`,
   or the single heading) until it is fully covered, so resume from the end of
   the last saved range plus one, not from the start of the listed unit.
4. For the position, always call `set_reading_position(book_id, "fiction", [],
   through_sequence=target)`.

## Common mistakes

| Mistake | Instead |
|---|---|
| Summarizing to the end of the book because no position was saved | Ask where the reader is |
| Recapping when `get_summaries` says position uncertain | Ask first |
| Mentioning a later chapter's title from the outline | Show nothing past the target |
| Filling gaps with what you know about the book | Use only the text read |
| Reading or saving several chapters, then saving | Save each before reading the next |
| Moving the position back for a re-read | Keep it unless the user says so |
| Redoing stale units automatically | Offer, and wait for a yes |
