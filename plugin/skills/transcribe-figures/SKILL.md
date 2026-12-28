---
name: transcribe-figures
description: Use when the user wants the figures in an EPUB in their mnemo library read, such as "transcribe the figures in …" or "read the music examples in …", or when a search lands on an untranscribed notation placeholder ("Figure 7-2 [figure, not yet transcribed]") in a book they are working with.
---

# Transcribe Figures

## Overview

Reads the images in an EPUB and saves what they show, so search and
`get_book_chunks` can return it as text. Music notation becomes structured notes
and chords; drum-machine grids become instruments by step; diagrams and photos
become a short description. Each figure is saved
as it is done, so an interrupted run keeps its work.

Write only what the image shows. Never fill in notes from the surrounding text
or from what you know of the piece.

Pass `prompt_version: transcribe-figures/3`, and `transcribed_by`: your model name.

## Steps

### 1. Survey the book

Find the `book_id` with `list_available_books` or `search_books`, then call
`list_figures(book_id)`. Say how many figures there are, by kind and status (the
summary line has the counts). Narrow with `kind`, `status` or `section`, e.g.
`list_figures(book_id, status="untranscribed", section="Chapter 7")`.

### 2. Confirm the scope

A book can hold hundreds of figures. Before starting, ask whether to do the whole
book or chosen chapters, and wait for the answer. Figures whose status is
`stale` (the image changed) are worth redoing; ones already `transcribed` are
left alone unless the user asks.

### 3. Transcribe each figure

For each figure in scope, call `get_figure(book_id, figure)`. It returns a header
(id, label, section, kind, status), the whole image, then each staff row
enlarged; a figure without staves has no rows. Classify the figure as `notation`, `drum_grid`
(a step-sequencer grid of instruments by step), `diagram`, `photo` or `other`.

For notation, read the notes from the enlarged rows, not the original. The
original is for layout: which rows belong together, and any printed labels.

### 4. Save as you go

Call `save_figure_transcription` right after each figure, before opening the
next. Its `figure_id` is the id from `list_figures` or the `get_figure` header,
not the label.

- **Notation:** `kind` `"notation"`, a `description` that is the key name (e.g.
  `"C major"`), and `transcription` (schema below). `confidence` defaults to the
  lowest among the events.
- **Drum grid:** `kind` `"drum_grid"`, `description` empty, and `transcription`
  (see Drum grids). `confidence` defaults to the lowest among the grids.
- **Diagram, photo or other:** `kind`, a prose `description` of what is shown,
  and `confidence`. No `transcription`.

If the reply starts with `Error:`, fix what it names and save again.

## Reading rules

- Report what is printed, never what the symbol suggests.
- Two noteheads side by side are a second.
- An accidental lasts to the end of the bar.
- Apply the key signature.
- Read each note against the staff it belongs to.
- Mark what can't be placed as unreadable, and grade confidence honestly.

## Schema

`staves` has one entry per staff, top to bottom. `events` has one entry per
chord or melodic moment, in reading order.

- Note names are scientific pitch with middle C = C4, like `F3`, `Bb4`, `C#5`,
  with the key signature and accidentals already applied. `chord_notes` runs
  bottom to top; `melody` runs in time order.
- `clef` is `treble`, `bass`, `alto`, `tenor` or `percussion`.
- `bar` counts from the first full bar; a pickup is bar 0. `ending` is 1 or 2
  under a repeat bracket.
- `symbol` is the chord symbol exactly as printed.
- `degrees` is optional. Use `degrees_source` `"printed"` when the figure prints
  them, `"derived"` when you worked them out from the symbol. It is required
  whenever `degrees` is set.
- `labels` holds printed text tied to the event (fingerings, annotations).
- `confidence` is `high`, `medium` or `low`. Put what you could not place in
  `unreadable`.

```json
{
  "staves": [{"clef": "bass", "key_signature": "none", "time_signature": "4/4"}],
  "events": [
    {"bar": 1, "symbol": "D-7",
     "chord_notes": ["F3", "A3", "C4", "E4"],
     "degrees": ["3", "5", "7", "9"], "degrees_source": "printed",
     "labels": ["little finger: 3rd"],
     "confidence": "high"},
    {"bar": 2, "symbol": "G7",
     "melody": ["A4", "G4"],
     "chord_notes": ["F3", "A3", "B3", "E4"],
     "confidence": "low",
     "unreadable": "second chord's top note is smudged"}
  ]
}
```

## Drum grids

Save a page of step grids as `drum_grid`, one grid per pattern, in page order.

- Identify rows by position and the printed arrows; small stencil labels blur
  (`SD` and `BD` both read as "8D"). Write the label as printed.
- Count long runs cell by cell against the step numbers.
- Cross-check each grid against its drum staff when there is one; put cells
  where they disagree, or you are unsure, in `unsure` as `"BD 9"`.
- Use the enlarged strips when they cover the grid; otherwise read the whole
  page and grade confidence accordingly.
- List a row's flams in `flams`, as steps that are also in `hits`. Look for the
  book's own mark, such as a small `F` just left of a filled cell (in the margin
  for step 1), and for a grace note on the staff. If only the staff shows it,
  leave it out of `flams` and put `"SD 9 flam"` in `unsure`; a bare `"SD 9"`
  means the hit itself is in doubt.
- Leave out rows with no hits. Steps count from 1.
- Give `time_signature` only when the page prints one; otherwise leave it out.

```json
{"grids": [
  {"name": "Bossa: 4", "style": "Bossa Nova", "time_signature": "4/4", "steps": 16,
   "rows": [{"instrument": "CY", "hits": [1, 3, 5, 7, 9, 11, 13, 15]},
            {"instrument": "BD", "hits": [1, 7, 9, 15]}],
   "confidence": "high", "unsure": []},
  {"name": "Break: 1", "steps": 16,
   "rows": [{"instrument": "SD", "hits": [5, 9, 13], "flams": [9]}],
   "confidence": "high", "unsure": []}
]}
```

## Common mistakes

| Mistake | Instead |
|---|---|
| Reading notes from the original image | Read them from the enlarged rows |
| Writing the chord a symbol implies | Write the notes printed |
| Forgetting the key signature | Apply it to every note |
| Guessing an unclear note | Leave it out and say so in `unreadable` |
| Transcribing everything, then saving | Save after every figure |
| Starting on a whole book unasked | Confirm the scope first |
